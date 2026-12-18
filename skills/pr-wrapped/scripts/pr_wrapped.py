#!/usr/bin/env python3
"""A "Wrapped" for a GitHub repo's pull requests: how fast PRs get reviewed and merged, how big they
are, who carries the review load, and how often approvals are rubber stamps. Stdlib only, read-only.

Usage: python3 pr_wrapped.py [--repo owner/name] [--since YYYY-MM-DD] [--limit N] [--from-json FILE]
                             [--save-json FILE] [--tz ZONE] [--stamp-lines N] [--include-bots]
                             [--json | --md] [--svg card.svg [--square] [--theme dark|light]
                             [--no-credit] [--show-names]]
  --repo R        owner/name (default: the repo `gh repo view` finds in the current directory)
  --since DATE    PRs created on or after this date (default: 365 days ago)
  --limit N       fetch at most N PRs, newest first (default 500; GitHub search stops at 1,000)
  --from-json F   read PRs from a file instead of GitHub: a list of PR objects as saved by
                  --save-json (GraphQL shape), or the output of `gh pr list --json ...`
  --save-json F   also save the fetched PRs to F, to rerun offline with --from-json
  --tz ZONE       timezone for weekend and late-night merges: UTC (default), local, an IANA name
                  like Europe/Berlin, or an offset like +03:30
  --stamp-lines N a rubber stamp needs a PR over N changed lines (default 200)
  --include-bots  count PRs and reviews by bots (dependabot, renovate, *[bot]); left out by default
  --json / --md   every stat as JSON, or a short markdown recap, on stdout
  --svg FILE      a shareable 1200x630 card (--square: 1080x1080). Logins appear on the card and in
                  --md only with --show-names; PR titles never appear on the card. The text report
                  and --json are for you, not for posting: they include logins and PR titles.

Data comes from `gh api graphql` (search API, 50 PRs a page). Every page reports its GraphQL cost;
fetching stops early, keeping what it has, when fewer than 100 points remain in the hour.

Exit codes: 0 report written
            1 gh missing or failed, bad input file, bad --since or --tz, or an output file could not be written
            2 no PRs in the period
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import re
import subprocess
import sys
from collections import Counter
from xml.sax.saxutils import escape

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover - python < 3.9
    ZoneInfo = None

BOT_LOGINS = {"dependabot", "renovate", "dependabot-preview", "greenkeeper", "snyk-bot", "github-actions",
              "pre-commit-ci", "codecov", "imgbot", "allcontributors", "mergify", "copilot"}
NIGHT = set(range(22, 24)) | set(range(0, 6))   # 22:00-05:59 in --tz
STAMP_MINUTES = 5
PAGE = 50
MIN_POINTS = 100
QUERY = """query($q: String!, $n: Int!, $after: String) {
  rateLimit { cost remaining resetAt }
  search(query: $q, type: ISSUE, first: $n, after: $after) {
    issueCount
    pageInfo { hasNextPage endCursor }
    nodes { ... on PullRequest {
      number title url state isDraft createdAt mergedAt closedAt additions deletions changedFiles
      author { login __typename }
      mergedBy { login __typename }
      comments { totalCount }
      reviews(first: 50) { totalCount nodes { author { login __typename } state submittedAt body
                                              comments { totalCount } } }
    } }
  }
}"""


# ---------------------------------------------------------------- fetching

class GhError(Exception):
    pass


def gh(*args):
    try:
        r = subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError:
        raise GhError("gh not found: install GitHub CLI (https://cli.github.com) and run `gh auth login`")
    if r.returncode:
        msg = (r.stderr or r.stdout).strip().splitlines()
        raise GhError("gh %s failed: %s" % (args[0], msg[-1] if msg else "exit %d" % r.returncode))
    return r.stdout


def default_repo():
    return gh("repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner").strip()


def fetch(repo, since, limit, log=None):
    """Newest-first PRs created on or after `since`. Returns (prs, meta)."""
    log = log or sys.stderr
    q = "repo:%s is:pr created:>=%s sort:created-desc" % (repo, since.isoformat())
    prs, after, meta = [], None, {"total_matching": 0, "points_used": 0, "stopped": None}
    while len(prs) < limit:
        args = ["api", "graphql", "-f", "query=" + QUERY, "-f", "q=" + q, "-F", "n=%d" % min(PAGE, limit - len(prs))]
        if after:
            args += ["-f", "after=" + after]
        try:
            try:
                data = json.loads(gh(*args))
            except ValueError:
                raise GhError("gh api graphql returned something that is not JSON")
            if data.get("errors"):
                raise GhError("GitHub GraphQL error: %s" % data["errors"][0].get("message", data["errors"][0]))
        except GhError as e:
            if not prs:
                raise
            meta["stopped"] = "fetch failed after %d PRs (%s)" % (len(prs), e)  # keep the pages we have
            print("pr_wrapped: " + meta["stopped"], file=log)
            break
        d = data["data"]
        rl, s = d.get("rateLimit") or {}, d["search"]
        meta["total_matching"] = s["issueCount"]
        meta["points_used"] += rl.get("cost", 0)
        prs += [n for n in s["nodes"] if n]  # non-PR hits come back as {}
        if not s["pageInfo"]["hasNextPage"]:
            break
        after = s["pageInfo"]["endCursor"]
        if rl.get("remaining", MIN_POINTS) < MIN_POINTS:
            meta["stopped"] = "rate limit: %s points left until %s" % (rl.get("remaining"), rl.get("resetAt"))
            print("pr_wrapped: stopping early, " + meta["stopped"], file=log)
            break
    if not meta["stopped"] and meta["total_matching"] > len(prs):  # --limit hit, or search's 1,000 cap
        meta["stopped"] = "fetched the newest %d of %d matching PRs" % (len(prs), meta["total_matching"])
    return prs, meta


# ---------------------------------------------------------------- normalising

def ts(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def count(v):
    """GraphQL {totalCount} or a `gh pr list` list."""
    if isinstance(v, dict):
        return v.get("totalCount", len(v.get("nodes") or []))
    return len(v or [])


def person(a):
    if not a:
        return {"login": "ghost", "bot": False}
    login = a.get("login") or "ghost"
    bot = (a.get("__typename") == "Bot" or bool(a.get("is_bot")) or login.lower() in BOT_LOGINS
           or bool(re.search(r"(\[bot\]|[-_]bot)$", login, re.I)))  # machine users like zigpy-review-bot
    return {"login": login.replace("[bot]", "") if bot else login, "bot": bot}


def normalise(raw):
    """Accept the GraphQL node shape (--save-json) or `gh pr list --json` output."""
    out = []
    for p in raw:
        reviews = p.get("reviews") or []
        reviews = reviews.get("nodes") or [] if isinstance(reviews, dict) else reviews
        state = (p.get("state") or "").upper()
        out.append({
            "number": p["number"], "title": p.get("title", ""), "url": p.get("url", ""),
            "author": person(p.get("author")), "draft": bool(p.get("isDraft")),
            "created": ts(p["createdAt"]), "merged": ts(p.get("mergedAt")),
            "closed": ts(p.get("closedAt")), "state": state,
            "lines": (p.get("additions") or 0) + (p.get("deletions") or 0),
            "comments": count(p.get("comments")),
            "reviews": [{"author": person(r.get("author")), "state": (r.get("state") or "").upper(),
                         "at": ts(r.get("submittedAt")), "body": (r.get("body") or "").strip(),
                         "comments": count(r.get("comments"))} for r in reviews if r.get("submittedAt")],
        })
    return out


# ---------------------------------------------------------------- stats

def median(xs):
    xs = sorted(xs)
    n = len(xs)
    if not n:
        return None
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2.0


def p90(xs):
    """Nearest-rank 90th percentile."""
    xs = sorted(xs)
    return xs[max(0, math.ceil(0.9 * len(xs)) - 1)] if xs else None


def pct(part, whole):
    return round(100.0 * part / whole, 1) if whole else 0.0


def hours(a, b):
    return round((b - a).total_seconds() / 3600.0, 2)


def zone(name):
    if name in (None, "", "UTC", "utc", "Z"):
        return dt.timezone.utc
    if name == "local":
        return dt.datetime.now().astimezone().tzinfo
    m = re.fullmatch(r"([+-])(\d{1,2}):?(\d{2})", name)
    if m:
        delta = dt.timedelta(hours=int(m.group(2)), minutes=int(m.group(3)))
        return dt.timezone(-delta if m.group(1) == "-" else delta)
    if ZoneInfo is None:
        raise ValueError("IANA zone names need Python 3.9+; use an offset like +03:30")
    try:
        return ZoneInfo(name)
    except Exception:
        raise ValueError("unknown timezone %r: use UTC, local, an IANA name or +HH:MM" % name)


def reviewers(pr, bots):
    """Reviews by people other than the author, oldest first."""
    return sorted((r for r in pr["reviews"] if r["author"]["login"] != pr["author"]["login"]
                   and (bots or not r["author"]["bot"])), key=lambda r: r["at"])


def is_rubber_stamp(pr, stamp_lines, bots=False):
    """First outside approval came within STAMP_MINUTES of opening, on a PR over stamp_lines lines, with
    no review body, no inline comments and no earlier review from anyone else."""
    if pr["lines"] <= stamp_lines:
        return False
    revs = reviewers(pr, bots)
    first = next((r for r in revs if r["state"] == "APPROVED"), None)
    if not first or revs[0] is not first:
        return False
    quick = (first["at"] - pr["created"]).total_seconds() < STAMP_MINUTES * 60
    return quick and not first["body"] and first["comments"] == 0


def brief(pr, show_names, **extra):
    d = {"number": pr["number"], "url": pr["url"], "title": pr["title"]}
    if show_names:
        d["author"] = pr["author"]["login"]
    d.update(extra)
    return d


def compute(prs, since, now=None, tz=dt.timezone.utc, stamp_lines=200, include_bots=False):
    now = now or dt.datetime.now(dt.timezone.utc)
    bots_out = sum(1 for p in prs if p["author"]["bot"]) if not include_bots else 0
    prs = [p for p in prs if include_bots or not p["author"]["bot"]]
    merged = [p for p in prs if p["merged"]]
    authors = Counter(p["author"]["login"] for p in prs)
    ttm = [hours(p["created"], p["merged"]) for p in merged]
    ttfr, review_load, unreviewed = [], Counter(), 0
    for p in prs:
        revs = reviewers(p, include_bots)
        if revs:
            ttfr.append(hours(p["created"], revs[0]["at"]))
        for login in {r["author"]["login"] for r in revs}:  # one per reviewer per PR
            review_load[login] += 1
        if p["merged"] and not revs:
            unreviewed += 1
    sizes = [p["lines"] for p in merged]
    big = [p for p in merged if p["lines"] > stamp_lines and any(r["state"] == "APPROVED" for r in reviewers(p, include_bots))]
    stamps = [p for p in big if is_rubber_stamp(p, stamp_lines, include_bots)]
    off_hours = {"weekend": 0, "late_night": 0, "either": 0}
    for p in merged:
        local = p["merged"].astimezone(tz)
        wk, night = local.weekday() >= 5, local.hour in NIGHT
        off_hours["weekend"] += wk
        off_hours["late_night"] += night
        off_hours["either"] += wk or night
    total_reviews = sum(review_load.values())
    top = review_load.most_common()
    cover, acc = 0, 0
    for _, c in top:  # fewest reviewers who did half the reviews
        if acc * 2 >= total_reviews:
            break
        acc += c
        cover += 1

    def age(p):
        return (p["merged"] or p["closed"] or now) - p["created"]

    longest = max(prs, key=age, default=None)
    biggest = max(merged or prs, key=lambda p: p["lines"], default=None)
    talk = lambda p: p["comments"] + sum(r["comments"] + (1 if r["body"] else 0) for r in p["reviews"])  # noqa: E731
    loudest = max(prs, key=talk, default=None)
    s = {
        "since": since.isoformat(), "timezone": str(tz), "prs": len(prs), "merged": len(merged),
        "open": sum(1 for p in prs if not p["merged"] and not p["closed"]),
        "closed_unmerged": sum(1 for p in prs if p["closed"] and not p["merged"]),
        "bot_prs_excluded": bots_out, "authors": len(authors),
        "window": {"first_created": min(p["created"] for p in prs).date().isoformat() if prs else None,
                   "last_created": max(p["created"] for p in prs).date().isoformat() if prs else None},
        "time_to_first_review_h": {"median": median(ttfr), "p90": p90(ttfr), "prs_reviewed": len(ttfr)},
        "time_to_merge_h": {"median": median(ttm), "p90": p90(ttm)},
        "size_lines": {"median": median(sizes), "p90": p90(sizes)},
        "merged_without_review_pct": pct(unreviewed, len(merged)),
        "rubber_stamp": {"rate_pct": pct(len(stamps), len(big)), "count": len(stamps), "eligible": len(big),
                         "rule": "first outside review is an approval with no body and no inline comments, "
                                 "under %d min after opening, on a merged PR over %d lines" % (STAMP_MINUTES, stamp_lines),
                         "prs": [p["number"] for p in stamps][:20]},
        "off_hours_merges": dict(off_hours, weekend_pct=pct(off_hours["weekend"], len(merged)),
                                 late_night_pct=pct(off_hours["late_night"], len(merged)),
                                 either_pct=pct(off_hours["either"], len(merged))),
        "review_load": {"reviews": total_reviews, "reviewers": len(review_load),
                        "top_reviewer_share_pct": pct(top[0][1], total_reviews) if top else 0.0,
                        "reviewers_for_half": cover,
                        "top": [{"login": k, "reviews": v, "share_pct": pct(v, total_reviews)} for k, v in top[:5]]},
        "longest_open": brief(longest, True, days=round(age(longest).total_seconds() / 86400, 1),
                              still_open=not (longest["merged"] or longest["closed"])) if longest else None,
        "biggest": brief(biggest, True, lines=biggest["lines"]) if biggest else None,
        "most_discussed": brief(loudest, True, comments=talk(loudest)) if loudest else None,
        "top_authors": [{"login": k, "prs": v} for k, v in authors.most_common(5)],
    }
    s["archetype"] = archetype(s)
    s["fixes"] = fixes(s)
    return s


def archetype(s):
    """First matching rule wins; the rule text is shown next to the title."""
    m, rs, rl = s["merged"], s["rubber_stamp"], s["review_load"]
    ttm, ttfr, size = s["time_to_merge_h"]["median"], s["time_to_first_review_h"]["median"], s["size_lines"]["median"]
    if m < 5:
        return {"name": "The Quiet Repo", "rule": "fewer than 5 merged PRs in the period"}
    rules = [
        (rs["eligible"] >= 5 and rs["rate_pct"] >= 25, "The Rubber Stamp Factory",
         "%.0f%% of big approved PRs were approved in under %d minutes, silently" % (rs["rate_pct"], STAMP_MINUTES)),
        (s["merged_without_review_pct"] >= 50, "The Self-Merge Society",
         "%.0f%% of merged PRs had no review from anyone else" % s["merged_without_review_pct"]),
        (s["authors"] >= 3 and rl["reviews"] >= 10 and rl["top_reviewer_share_pct"] >= 50, "The One-Reviewer Band",
         "one person did %.0f%% of all reviews" % rl["top_reviewer_share_pct"]),
        (size is not None and size >= 400, "The Mega-PR Club", "the median merged PR changes %d lines" % size),
        (ttm is not None and ttm >= 7 * 24, "The Slow Cookers", "the median PR takes %.0f days to merge" % (ttm / 24)),
        (s["off_hours_merges"]["either_pct"] >= 30, "The Night Shift",
         "%.0f%% of merges landed on a weekend or between 22:00 and 06:00" % s["off_hours_merges"]["either_pct"]),
        (ttm is not None and ttm <= 4, "The Speed Mergers", "the median PR merges %s after opening" % human(ttm)),
        (size is not None and size <= 60 and ttfr is not None and ttfr <= 8, "The Small-Batch Pros",
         "median PR of %d lines, first review within %s" % (size, human(ttfr))),
    ]
    for hit, name, rule in rules:
        if hit:
            return {"name": name, "rule": rule}
    return {"name": "The Steady Shippers", "rule": "no single habit dominated: reviews and merges at a steady pace"}


def fixes(s):
    """Process changes tied to a number. Thresholds are heuristics (references/sources.md)."""
    out, rl = [], s["review_load"]
    size, ttfr, ttm = s["size_lines"], s["time_to_first_review_h"], s["time_to_merge_h"]
    if size["median"] is not None and (size["median"] > 200 or (size["p90"] or 0) > 1000):
        out.append(("PR size limit", "median PR is %d lines, p90 %d: warn in CI above ~400 changed lines and split "
                    "big changes into stacked PRs" % (size["median"], size["p90"])))
    if rl["reviews"] >= 10 and rl["top_reviewer_share_pct"] >= 40:
        out.append(("Review rotation", "one reviewer did %.0f%% of reviews: use CODEOWNERS with team review "
                    "assignment (round robin or load balance)" % rl["top_reviewer_share_pct"]))
    if ttfr["median"] is not None and ttfr["median"] > 24:
        out.append(("First-review SLA", "median wait for a first review is %s: agree on one business day and "
                    "make review the first task of the day" % human(ttfr["median"])))
    if s["merged_without_review_pct"] >= 20:
        out.append(("Required reviews", "%.0f%% of merges had no outside review: turn on branch protection with "
                    "1 required approval" % s["merged_without_review_pct"]))
    if s["rubber_stamp"]["count"] and s["rubber_stamp"]["rate_pct"] >= 10:
        out.append(("Slow down big approvals", "%.0f%% of big approved PRs were silent approvals within %d minutes: "
                    "ask for one comment or a checklist on PRs over the size limit" % (s["rubber_stamp"]["rate_pct"], STAMP_MINUTES)))
    if s["off_hours_merges"]["either_pct"] >= 20:
        out.append(("Merge window", "%.0f%% of merges were on weekends or late at night: hold non-urgent merges "
                    "to working hours" % s["off_hours_merges"]["either_pct"]))
    if ttm["p90"] is not None and ttm["p90"] > 14 * 24:
        out.append(("Stale PR sweep", "1 in 10 PRs takes over %.0f days to merge: review open PRs weekly and "
                    "close or finish anything older than two weeks" % (ttm["p90"] / 24)))
    return [{"fix": a, "why": b} for a, b in out]


# ---------------------------------------------------------------- output

def human(h):
    if h is None:
        return "n/a"
    if h < 1:
        return "%dm" % round(h * 60)
    if h < 48:
        return ("%.1fh" % h).replace(".0h", "h")
    return ("%.1fd" % (h / 24)).replace(".0d", "d")


def num(x):
    return "n/a" if x is None else "%d" % x if x == int(x) else "%.1f" % x


def short(n):
    for div, suffix in ((1e6, "M"), (1e3, "k")):
        if n >= div:
            v = n / div
            return (("%.1f" % v).rstrip("0").rstrip(".") if v < 100 else "%d" % v) + suffix
    return "%d" % n


def who(login, show_names):
    return "@" + login if show_names else "One reviewer"


def text_report(s, repo):
    a, t, m = s["archetype"], s["time_to_first_review_h"], s["time_to_merge_h"]
    rs, oh, rl = s["rubber_stamp"], s["off_hours_merges"], s["review_load"]
    lines = ["PR Wrapped: %s since %s (%s)" % (repo, s["since"], s["timezone"]),
             "%s: %s" % (a["name"], a["rule"]), "",
             "PRs              %d opened (%s to %s), %d merged, %d open, %d closed unmerged, %d authors" % (
                 s["prs"], s["window"]["first_created"], s["window"]["last_created"], s["merged"], s["open"],
                 s["closed_unmerged"], s["authors"]),
             "first review     median %s, p90 %s (%d PRs reviewed)" % (human(t["median"]), human(t["p90"]), t["prs_reviewed"]),
             "time to merge    median %s, p90 %s" % (human(m["median"]), human(m["p90"])),
             "size (lines)     median %s, p90 %s" % (num(s["size_lines"]["median"]), num(s["size_lines"]["p90"])),
             "no outside review %.0f%% of merges" % s["merged_without_review_pct"],
             "rubber stamps    %.0f%% (%d of %d big approved PRs)" % (rs["rate_pct"], rs["count"], rs["eligible"]),
             "off-hours merges weekend %.0f%%, late night %.0f%%" % (oh["weekend_pct"], oh["late_night_pct"]),
             "review load      %d reviews by %d people; top reviewer %.0f%%, %d %s did half" % (
                 rl["reviews"], rl["reviewers"], rl["top_reviewer_share_pct"], rl["reviewers_for_half"],
                 "person" if rl["reviewers_for_half"] == 1 else "people"),
             "top reviewers    " + ", ".join("%s %.0f%%" % (r["login"], r["share_pct"]) for r in rl["top"])]
    for label, key, fmt in (("longest open", "longest_open", "%(days)s days"), ("biggest PR", "biggest", "%(lines)s lines"),
                            ("most discussed", "most_discussed", "%(comments)s comments")):
        p = s[key]
        if p:
            lines.append("%-16s #%d, %s%s: %s" % (label, p["number"], fmt % p,
                                                   " (still open)" if p.get("still_open") else "", p["title"]))
    if s["bot_prs_excluded"]:
        lines.append("bots             %d bot PRs left out (--include-bots to count them)" % s["bot_prs_excluded"])
    if s.get("fetch", {}).get("stopped"):
        lines.append("partial          " + s["fetch"]["stopped"])
    if s["fixes"]:
        lines += ["", "Process fixes:"] + ["- %s: %s" % (f["fix"], f["why"]) for f in s["fixes"]]
    return "\n".join(lines)


def markdown(s, repo, show_names=False):
    a, rl = s["archetype"], s["review_load"]
    top = rl["top"][0]["login"] if rl["top"] else None
    out = ["## PR Wrapped: %s" % repo, "", "**%s**: %s." % (a["name"], a["rule"]), "",
           "- %d PRs merged since %s" % (s["merged"], s["since"]),
           "- First review: median %s (p90 %s)" % (human(s["time_to_first_review_h"]["median"]), human(s["time_to_first_review_h"]["p90"])),
           "- Time to merge: median %s (p90 %s)" % (human(s["time_to_merge_h"]["median"]), human(s["time_to_merge_h"]["p90"])),
           "- Median PR size: %s lines" % num(s["size_lines"]["median"]),
           "- Rubber-stamp rate: %.0f%% of big approved PRs" % s["rubber_stamp"]["rate_pct"],
           "- Weekend or late-night merges: %.0f%%" % s["off_hours_merges"]["either_pct"]]
    if top:
        out.append("- %s did %.0f%% of %d reviews" % (who(top, show_names),
                                                     rl["top_reviewer_share_pct"], rl["reviews"]))
    for label, key, unit in (("Biggest PR", "biggest", "lines"), ("Longest open", "longest_open", "days"),
                             ("Most discussed", "most_discussed", "comments")):
        p = s[key]
        if p:
            out.append("- %s: #%d (%s %s)" % (label, p["number"], p[unit], unit))
    if s["fixes"]:
        out += ["", "### Fixes", ""] + ["- **%s**: %s" % (f["fix"], f["why"]) for f in s["fixes"]]
    return "\n".join(out)


THEMES = {"dark": dict(bg="#111318", panel="#1c1f27", fg="#f4f4f5", muted="#a1a1aa", accent="#7c5cff"),
          "light": dict(bg="#faf7f2", panel="#efe9df", fg="#18181b", muted="#52525b", accent="#5b3fd6")}
CREDIT = "made with github.com/milad-ahmd/agent-skills"


def fit(text, chars):
    return text if len(text) <= chars else text[:chars - 1] + "…"


def svg_card(s, repo, theme="dark", square=False, show_names=False, credit=True):
    """Numbers only. Logins only with show_names. Never PR titles."""
    t = THEMES[theme]
    W, H = (1080, 1080) if square else (1200, 630)
    a, rl = s["archetype"], s["review_load"]
    el = ['<rect width="%d" height="%d" fill="%s"/>' % (W, H, t["bg"]),
          '<rect x="0" y="0" width="12" height="%d" fill="%s"/>' % (H, t["accent"])]

    def text(x, y, body, size, color, weight="400", anchor="start"):
        el.append('<text x="%d" y="%d" font-size="%d" font-weight="%s" fill="%s" text-anchor="%s">%s</text>'
                  % (x, y, size, weight, color, anchor, escape(body)))

    text(60, 72, fit("PR WRAPPED · %s" % repo, 48 if not square else 42), 24, t["accent"], "700")
    text(60, 148, fit(a["name"], 28 if not square else 24), 64, t["fg"], "800")
    text(60, 190, fit(a["rule"], 82 if not square else 72), 24, t["muted"])
    tiles = [(short(s["merged"]), "PRs merged"), (human(s["time_to_first_review_h"]["median"]), "median first review"),
             (human(s["time_to_merge_h"]["median"]), "median to merge"),
             ("%.0f%%" % s["rubber_stamp"]["rate_pct"], "rubber stamps")]
    cols, tw, th = (4, 255, 130) if not square else (2, 465, 150)
    for i, (big, label) in enumerate(tiles):
        x, y = 60 + (i % cols) * (tw + 20), 225 + (i // cols) * (th + 20)
        el.append('<rect x="%d" y="%d" width="%d" height="%d" rx="14" fill="%s"/>' % (x, y, tw, th, t["panel"]))
        text(x + 24, y + 73, big, 48 if len(big) <= 6 else 38, t["fg"], "800")
        text(x + 24, y + 109, label, 22, t["muted"])
    top = rl["top"][0]["login"] if rl["top"] else None
    facts = []
    if top:
        facts.append("%s did %.0f%% of %d reviews" % (who(top, show_names),
                                                       rl["top_reviewer_share_pct"], rl["reviews"]))
    for key, fmt in (("biggest", "Biggest PR: #%(number)d, %(lines)s lines"),
                     ("longest_open", "Longest open: #%(number)d, %(days)s days"),
                     ("most_discussed", "Most discussed: #%(number)d, %(comments)s comments")):
        if s[key]:
            facts.append(fmt % dict(s[key], lines="{:,}".format(s[key].get("lines", 0))))
    facts.append("%.0f%% of merges on weekends or 22:00-06:00" % s["off_hours_merges"]["either_pct"])
    y = 400 if not square else 620
    for f in facts[:5 if not square else 6]:
        el.append('<rect x="60" y="%d" width="10" height="10" rx="2" fill="%s"/>' % (y - 10, t["accent"]))
        text(84, y, fit(f, 80 if not square else 70), 24, t["fg"])
        y += 40 if not square else 72
    text(60, H - 26, "%d PRs by %d authors since %s · median size %s lines" % (
        s["prs"], s["authors"], s["since"], num(s["size_lines"]["median"])), 18, t["muted"])
    if credit:
        text(W - 40, 44, CREDIT, 16, t["muted"], anchor="end")
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" '
            'font-family="Inter, \'Helvetica Neue\', Arial, sans-serif">\n<title>%s</title>\n%s\n</svg>\n'
            % (W, H, W, H, escape("PR Wrapped: %s" % a["name"]), "\n".join(el)))


# ---------------------------------------------------------------- main

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog="Exit codes: 0 report written, 1 gh/input/write error, 2 no PRs in the period")
    p.add_argument("--repo")
    p.add_argument("--since")
    p.add_argument("--limit", type=int, default=500)
    p.add_argument("--from-json")
    p.add_argument("--save-json")
    p.add_argument("--tz", default="UTC")
    p.add_argument("--stamp-lines", type=int, default=200)
    p.add_argument("--include-bots", action="store_true")
    fmt = p.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true")
    fmt.add_argument("--md", action="store_true")
    p.add_argument("--svg")
    p.add_argument("--square", action="store_true", help="1080x1080 card instead of 1200x630")
    p.add_argument("--theme", choices=sorted(THEMES), default="dark")
    p.add_argument("--no-credit", action="store_true", help="leave the \"made with agent-skills\" line off the card")
    p.add_argument("--show-names", action="store_true", help="logins on the card and in --md")
    a = p.parse_args(argv)
    try:
        tz = zone(a.tz)
        a.since = dt.date.fromisoformat(a.since) if a.since else dt.date.today() - dt.timedelta(days=365)
    except ValueError as e:
        print("pr_wrapped: %s" % e, file=sys.stderr)
        return 1
    meta = {}
    try:
        if a.from_json:
            with open(a.from_json, encoding="utf-8") as fh:
                raw = json.load(fh)
            raw = raw.get("prs", raw) if isinstance(raw, dict) else raw
            repo = a.repo or "this repo"
        else:
            repo = a.repo or default_repo()
            raw, meta = fetch(repo, a.since, a.limit)
        prs = [x for x in normalise(raw) if x["created"].date() >= a.since]
    except GhError as e:
        print("pr_wrapped: %s" % e, file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        print("pr_wrapped: could not read PRs from %s: %s" % (a.from_json or "gh", e), file=sys.stderr)
        return 1
    if a.save_json and not a.from_json:
        try:
            with open(a.save_json, "w", encoding="utf-8") as fh:
                json.dump(raw, fh)
        except OSError as e:
            print("could not write %s: %s" % (a.save_json, e), file=sys.stderr)
            return 1
    s = compute(prs, a.since, tz=tz, stamp_lines=a.stamp_lines, include_bots=a.include_bots)
    if not s["prs"]:
        print("pr_wrapped: no PRs in %s created since %s%s" % (
            repo, a.since, "" if a.include_bots else " (bots excluded)"), file=sys.stderr)
        return 2
    s["repo"], s["fetch"] = repo, meta
    if meta.get("stopped"):  # the card must not claim a longer period than was fetched
        s["since"] = s["window"]["first_created"]
    if a.svg:
        try:
            with open(a.svg, "w", encoding="utf-8") as fh:
                fh.write(svg_card(s, repo, a.theme, a.square, a.show_names, not a.no_credit))
        except OSError as e:
            print("could not write %s: %s" % (a.svg, e), file=sys.stderr)
            return 1
    if a.json:
        print(json.dumps(s, indent=2, default=str))
    elif a.md:
        print(markdown(s, repo, a.show_names))
    else:
        print(text_report(s, repo))
        if a.svg:
            print("\ncard written to " + a.svg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
