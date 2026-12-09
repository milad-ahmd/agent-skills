#!/usr/bin/env python3
"""Rank every public repo of a GitHub user or org into an S-F tier list (stdlib only).

Usage:
  python3 tier_list.py USER [--json | --md] [--svg FILE] [--theme dark|light] [--no-credit]
                       [--include-forks] [--include-archived]
  python3 tier_list.py --local DIR [same output flags]   score local clones instead, no network
Env: GITHUB_TOKEN or GH_TOKEN (optional, raises the 60 requests/hour anonymous limit)

Only public endpoints are called (never /user/repos), and any repo marked private is dropped.
README, CI and tests come from one recursive git-tree call per repo. Those calls go to the top repos
by (stars, last push), as many as the X-RateLimit-Remaining header of the listing allows minus a
margin of 5. Repos beyond that are scored on listing data only and marked "(partial)".

Exit codes: 0 tier list written · 1 GitHub unreachable or rate limited before the listing, or output
file not writable · 2 unknown user, no repos left after filters, or --local DIR without git repos
"""
import argparse
import json
import math
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from xml.sax.saxutils import escape

API = "https://api.github.com"
# The formula. Weights add up to 100; a signal that is unknown for a repo leaves the denominator.
WEIGHTS = {"readme": 20, "tests": 15, "recent": 15, "description": 10, "license": 10, "ci": 10,
           "stars": 10, "homepage": 5, "topics": 5}
TIERS = [("S", 85), ("A", 70), ("B", 55), ("C", 40), ("D", 25), ("F", 0)]
RECENT_DAYS = 90
STAR_FULL = 100  # log-scaled: 1 star = 15%, 10 = 52%, 100+ = full 10 points, so stars never dominate
MARGIN = 5  # rate-limit requests left unspent for whatever the user runs next
TREE_CAP = 5000  # paths scanned per repo
README_RX = re.compile(r"^(docs/|\.github/)?readme(\.[a-z]+)?$", re.I)
TEST_RX = re.compile(r"(^|/)(tests?|__tests__|specs?)(/|$)|(^|/)(test_[^/]+\.py|[^/]+_test\.(py|go|rs)"
                     r"|[^/]+\.(test|spec)\.[cm]?[jt]sx?|[^/]+Tests?\.(java|kt|swift|cs))$", re.I)
LABEL = {"readme": "no README", "tests": "no tests found", "description": "no description",
         "license": "no license", "ci": "no CI", "homepage": "no homepage", "topics": "no topics"}
MOVE = {"description": ("add a one-line description", 1), "topics": ("add 3 topics", 1),
        "license": ("add a LICENSE", 1), "homepage": ("set a homepage or Pages link", 2),
        "readme": ("write a README", 2), "ci": ("add a CI workflow", 3), "recent": ("ship a small update", 3),
        "tests": ("add a few tests", 5)}


class RateLimited(Exception):
    pass


class NotFound(Exception):
    pass


class GitHubError(Exception):
    pass


def now_utc():
    return datetime.now(timezone.utc)


def token():
    return os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")


def api(path, with_headers=False):
    req = urllib.request.Request(API + path, headers={"Accept": "application/vnd.github+json",
                                                      "User-Agent": "repo-tier-list"})
    if token():
        req.add_header("Authorization", "Bearer " + token())
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            body = json.load(r)
            return (body, r.headers) if with_headers else body
    except urllib.error.HTTPError as e:
        e.close()
        if e.code == 404:
            raise NotFound(path)
        if e.code in (403, 429):
            raise RateLimited(path)
        raise GitHubError("GitHub API error %d for %s" % (e.code, path))
    except urllib.error.URLError as e:
        raise GitHubError("Could not reach GitHub: %s" % e.reason)


def list_repos(user):
    """Public repos plus the X-RateLimit-Remaining value after the last listing page (None if absent)."""
    repos, remaining = [], None
    for page in range(1, 11):  # shortcut: stops at 1,000 repos, raise if someone has more
        batch, headers = api("/users/%s/repos?per_page=100&type=owner&page=%d" % (urllib.parse.quote(user), page), True)
        remaining = (headers or {}).get("X-RateLimit-Remaining")
        repos += batch
        if len(batch) < 100:
            break
    left = int(remaining) if remaining is not None and str(remaining).isdigit() else None
    return [r for r in repos if not r.get("private")], left


def tree_signals(full, branch):
    """README, CI and tests from one recursive tree: True, False, or None when unknown ({} on error)."""
    try:
        tree = api("/repos/%s/git/trees/%s?recursive=1" % (full, urllib.parse.quote(branch)))
    except (NotFound, GitHubError):  # 409 on an empty repo, or a branch that moved
        return {}
    items = tree.get("tree", [])
    paths = [t.get("path", "") for t in items[:TREE_CAP]]
    complete = not tree.get("truncated") and len(items) <= TREE_CAP
    found = {"readme": any(README_RX.match(p) for p in paths),
             "ci": any(p.startswith(".github/workflows/") and p.endswith((".yml", ".yaml")) for p in paths),
             "tests": any(TEST_RX.search(p) for p in paths)}
    return {k: True if v else (False if complete else None) for k, v in found.items()}


def days_since(iso, now):
    return (now - datetime.fromisoformat(iso.replace("Z", "+00:00"))).days


def api_signals(r, now):
    days = days_since(r["pushed_at"], now) if r.get("pushed_at") else None
    s = {"description": bool((r.get("description") or "").strip()), "license": bool(r.get("license")),
         "recent": days is not None and days <= RECENT_DAYS, "stars": r.get("stargazers_count", 0),
         "homepage": bool((r.get("homepage") or "").strip()) or bool(r.get("has_pages")),
         "topics": bool(r.get("topics")), "readme": None, "ci": None, "tests": None}
    return s, days


def value(key, v):
    if key == "stars":
        return min(1.0, math.log10(v + 1) / math.log10(STAR_FULL + 1))
    if isinstance(v, float):  # imputed share for an unchecked signal, see from_github
        return v
    return 1.0 if v else 0.0


def score(sig):
    avail = {k: w for k, w in WEIGHTS.items() if sig.get(k) is not None}
    total = sum(avail.values())
    return round(100 * sum(w * value(k, sig[k]) for k, w in avail.items()) / total) if total else 0


def tier(points):
    return next(t for t, cut in TIERS if points >= cut)


def ago(days):
    if days < 60:
        return "%d days ago" % days
    if days < 730:
        return "%d months ago" % (days // 30)
    return "%d years ago" % (days // 365)


def reason(sig, days):
    """Misses in weight order, e.g. "no README, last push 2 years ago". Unknown signals are never blamed."""
    parts = []
    for k in WEIGHTS:
        if k == "recent" and sig.get(k) is False:
            parts.append("last push " + ago(days) if days is not None else "no commits yet")
        elif k in LABEL and sig.get(k) is False:
            parts.append(LABEL[k])
    if parts:
        return ", ".join(parts[:3])
    stars = sig.get("stars") or 0
    return ("every box ticked" if all(v is not None and not isinstance(v, float) for v in sig.values()) else "every checked box ticked") + \
        (", %d star%s" % (stars, "" if stars == 1 else "s") if stars else "")


def next_tier(sig):
    """Cheapest missing signals that lift the repo one tier, or None if already S or out of reach."""
    now = tier(score(sig))
    if now == "S":
        return None
    target = TIERS[[t for t, _ in TIERS].index(now) - 1]
    todo = sorted((k for k in MOVE if sig.get(k) is False), key=lambda k: (MOVE[k][1], -WEIGHTS[k]))
    trial, moves = dict(sig), []
    for k in todo:
        trial[k] = True
        moves.append(k)
        if score(trial) >= target[1]:
            return {"tier": target[0], "moves": moves, "cost": sum(MOVE[m][1] for m in moves)}
    return None


def build(rows, owner, source, skipped, note=None):
    """rows: (name, url, signals, days since last push, fully checked?)"""
    out = []
    for name, url, sig, days, full in rows:
        pts = score(sig)
        out.append({"name": name, "url": url, "score": pts, "tier": tier(pts), "stars": sig.get("stars"),
                    "checked": "full" if full else "partial",
                    "reason": reason(sig, days) + ("" if full else " (partial)"), "signals": sig, "next": next_tier(sig)})
    out.sort(key=lambda r: (-r["score"], -(r["stars"] or 0), r["name"].lower()))
    moves = sorted((r for r in out if r["next"]), key=lambda r: (r["next"]["cost"], -(r["stars"] or 0), r["name"].lower()))
    return {"owner": owner, "source": source, "weights": WEIGHTS, "cutoffs": dict(TIERS), "skipped": skipped,
            "note": note, "fully_checked": sum(r["checked"] == "full" for r in out),
            "tiers": {t: [r["name"] for r in out if r["tier"] == t] for t, _ in TIERS}, "repos": out,
            "cheapest_moves": [{"repo": r["name"], "from": r["tier"], "to": r["next"]["tier"],
                                "do": [MOVE[m][0] for m in r["next"]["moves"]]} for r in moves[:3]]}


def from_github(user, forks=False, archived=False, now=None):
    now = now or now_utc()
    listed, remaining = list_repos(user)
    repos = [r for r in listed if (forks or not r.get("fork")) and (archived or not r.get("archived"))]
    budget = max(0, (remaining or 0) - MARGIN)  # shortcut: no header (odd proxy) means no tree calls
    order = sorted((r for r in repos if r.get("size") != 0),  # size 0: likely empty, not worth a call
                   key=lambda r: (r.get("stargazers_count", 0), r.get("pushed_at") or ""), reverse=True)
    extra, limited = {}, False
    for r in order[:budget]:
        try:
            extra[r["name"]] = tree_signals(r["full_name"], r.get("default_branch") or "main")
        except RateLimited:
            limited = True
            break
    rows = []
    for r in repos:
        sig, days = api_signals(r, now)
        sig.update(extra.get(r["name"], {}))
        rows.append((r["name"], r.get("html_url"), sig, days, bool(extra.get(r["name"]))))
    n = sum(1 for row in rows if row[4])
    note = None
    if n < len(repos):
        why = "rate limit hit" if limited else ("no GitHub token" if not token() else "rate-limit budget")
        note = ("README, CI and tests not checked: %s" % why if n == 0 else
                "README, CI and tests checked for %d of %d repos (%s); unchecked repos scored at the checked "
                "repos' README/CI/test rates" % (n, len(repos), why))
        impute(rows)
    return build(rows, user, "github", [note] if note else [], note)


def impute(rows):
    """Heuristic: an unknown README/CI/tests signal is worth its weight times the share of fully checked
    repos that have it (expected value), so unchecked repos are neither favoured nor punished."""
    for k in ("readme", "ci", "tests"):
        seen = [row[2][k] for row in rows if row[4] and isinstance(row[2][k], bool)]
        if seen:
            rate = round(sum(seen) / len(seen), 3)
            for row in rows:
                if row[2][k] is None:
                    row[2][k] = float(rate)


def git(repo, *args):
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1")
    r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, env=env)
    return r.stdout.strip() if r.returncode == 0 else ""


def local_signals(path, now):
    names = os.listdir(path)
    low = [n.lower() for n in names]
    wf = os.path.join(path, ".github", "workflows")
    ci = (os.path.isdir(wf) and any(f.endswith((".yml", ".yaml")) for f in os.listdir(wf))) \
        or ".gitlab-ci.yml" in names or os.path.isfile(os.path.join(path, ".circleci", "config.yml"))
    tests, seen = False, 0
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", "vendor", ".venv", "venv", "dist", "build")]
        rel = os.path.relpath(root, path)
        for f in files + dirs:
            seen += 1
            if TEST_RX.search(f if rel == "." else rel + "/" + f):
                tests = True
        if tests or seen > TREE_CAP:
            break
    ts = git(path, "log", "-1", "--format=%ct")
    days = (now - datetime.fromtimestamp(int(ts), timezone.utc)).days if ts else None
    sig = {"readme": any(n.startswith("readme") for n in low),
           "license": any(n.startswith(("license", "licence", "copying")) for n in low),
           "ci": bool(ci), "tests": tests or (None if seen > TREE_CAP else False),
           "recent": days is not None and days <= RECENT_DAYS,
           "description": None, "stars": None, "homepage": None, "topics": None}
    return sig, days


def from_local(base, now=None):
    now = now or now_utc()
    base = os.path.abspath(base)
    if not os.path.isdir(base):
        return None
    if os.path.exists(os.path.join(base, ".git")):
        paths = [base]
    else:
        paths = sorted(os.path.join(base, d) for d in os.listdir(base)
                       if not d.startswith(".") and os.path.exists(os.path.join(base, d, ".git")))
    rows = [(os.path.basename(p), None) + local_signals(p, now) + (True,) for p in paths]
    note = "local mode: description, stars, homepage and topics are GitHub-only and not scored"
    return build(rows, os.path.basename(base), "local", [note], note) if rows else None


# ---------------------------------------------------------------- output

def text_report(d):
    out = ["%s: %d repos ranked" % (d["owner"], len(d["repos"])), ""]
    for r in d["repos"]:
        out.append("%s  %3d  %-32s %s" % (r["tier"], r["score"], r["name"][:32], r["reason"]))
    out.append("")
    out.append("  ".join("%s %d" % (t, len(n)) for t, n in d["tiers"].items()))
    for s in d["skipped"]:
        out.append("note: " + s)
    if d["cheapest_moves"]:
        out += ["", "Cheapest moves up a tier:"]
        out += ["- %s (%s to %s): %s" % (m["repo"], m["from"], m["to"], ", ".join(m["do"])) for m in d["cheapest_moves"]]
    return "\n".join(out)


def markdown(d):
    out = ["## %s repo tier list" % d["owner"], "", "| Tier | Score | Repo | Why |", "|---|---:|---|---|"]
    for r in d["repos"]:
        name = "[%s](%s)" % (r["name"], r["url"]) if r["url"] else r["name"]
        out.append("| %s | %d | %s | %s |" % (r["tier"], r["score"], name, r["reason"]))
    if d["cheapest_moves"]:
        out += ["", "**Cheapest moves up a tier**", ""]
        out += ["- %s (%s to %s): %s" % (m["repo"], m["from"], m["to"], ", ".join(m["do"])) for m in d["cheapest_moves"]]
    if d["skipped"]:
        out += ["", "_" + "; ".join(d["skipped"]) + "_"]
    return "\n".join(out)


ROW_COLORS = {"S": "#ff7f7f", "A": "#ffbf7f", "B": "#ffdf7f", "C": "#ffff7f", "D": "#bfff7f", "F": "#7fbfff"}
THEMES = {"dark": {"bg": "#111318", "row": "#1c1f27", "chip": "#2a2e39", "fg": "#f4f4f5", "muted": "#a1a1aa"},
          "light": {"bg": "#faf7f2", "row": "#efe9df", "chip": "#ffffff", "fg": "#18181b", "muted": "#52525b"}}
FONT = "Inter, 'Helvetica Neue', Arial, sans-serif"
CREDIT = "made with github.com/milad-ahmd/agent-skills"
W, H, TOP, ROW_H, LEFT = 1200, 675, 66, 96, 130


def chip_w(name):
    return int(len(name) * 9.6) + 26  # shortcut: width guessed from length, fine for 18px sans names


def svg_card(d, theme="dark", show_credit=True):
    t, el = THEMES[theme], []
    el.append('<rect width="%d" height="%d" fill="%s"/>' % (W, H, t["bg"]))
    el.append('<text x="24" y="46" font-size="30" font-weight="800" fill="%s">%s</text>'
              % (t["fg"], escape("%s's repo tier list" % d["owner"])))
    if show_credit:
        el.append('<text x="%d" y="44" font-size="16" fill="#71717a" text-anchor="end">%s</text>' % (W - 24, CREDIT))
    for i, (tr, _) in enumerate(TIERS):
        y = TOP + i * ROW_H
        el.append('<rect x="12" y="%d" width="%d" height="%d" rx="6" fill="%s"/>' % (y, W - 24, ROW_H - 6, t["row"]))
        el.append('<rect x="12" y="%d" width="106" height="%d" rx="6" fill="%s"/>' % (y, ROW_H - 6, ROW_COLORS[tr]))
        el.append('<text x="65" y="%d" font-size="44" font-weight="800" fill="#1a1a1a" text-anchor="middle">%s</text>'
                  % (y + 60, tr))
        names = [n if len(n) <= 28 else n[:27] + "\u2026" for n in d["tiers"][tr]]
        placed, x, line = [], LEFT + 6, 0
        for n in names:  # two lines of chips per row, then "+N more"
            if x + chip_w(n) > W - 24:
                line, x = line + 1, LEFT + 6
            if line > 1:
                break
            placed.append((x, line, n))
            x += chip_w(n) + 8
        rest = len(names) - len(placed)
        while rest and placed and placed[-1][0] + chip_w(placed[-1][2]) + 8 + chip_w("+%d more" % rest) > W - 24:
            placed.pop()
            rest += 1
        for cx, ln, n in placed:
            cy = y + 8 + ln * 42
            el.append('<rect x="%d" y="%d" width="%d" height="34" rx="17" fill="%s"/>' % (cx, cy, chip_w(n), t["chip"]))
            el.append('<text x="%d" y="%d" font-size="18" fill="%s">%s</text>' % (cx + 13, cy + 23, t["fg"], escape(n)))
        if rest:
            cx, ln = (placed[-1][0] + chip_w(placed[-1][2]) + 8, placed[-1][1]) if placed else (LEFT + 6, 0)
            el.append('<text x="%d" y="%d" font-size="18" fill="%s">+%d more</text>' % (cx + 4, y + 31 + ln * 42, t["muted"], rest))
    if d.get("note"):  # say on the image itself when scores rest on fewer signals
        el.append('<text x="24" y="%d" font-size="15" fill="%s">%s</text>' % (H - 9, t["muted"], escape(d["note"])))
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" font-family="%s">\n'
            '<title>%s</title>\n%s\n</svg>\n' % (W, H, W, H, escape(FONT, {'"': "&quot;"}),
                                                 escape("%s repo tier list" % d["owner"]), "\n".join(el)))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog="Exit codes: 0 written, 1 GitHub unreachable/rate limited or write error, "
                                       "2 unknown user, no repos, or bad --local dir")
    p.add_argument("user", nargs="?")
    p.add_argument("--local")
    p.add_argument("--json", action="store_true")
    p.add_argument("--md", action="store_true")
    p.add_argument("--svg")
    p.add_argument("--theme", choices=sorted(THEMES), default="dark")
    p.add_argument("--no-credit", action="store_true", help="leave the \"made with agent-skills\" line off the image")
    p.add_argument("--include-forks", action="store_true")
    p.add_argument("--include-archived", action="store_true")
    a = p.parse_args(argv)
    if bool(a.user) == bool(a.local):
        p.print_usage(sys.stderr)
        print("give a GitHub USER or --local DIR, not both", file=sys.stderr)
        return 2
    if a.local:
        d = from_local(a.local)
        if d is None:
            print("No git repositories found in %s" % a.local, file=sys.stderr)
            return 2
    else:
        try:
            d = from_github(a.user, a.include_forks, a.include_archived)
        except NotFound:
            print("GitHub user or org not found: %s" % a.user, file=sys.stderr)
            return 2
        except RateLimited:
            print("GitHub rate limit hit before the repo list loaded. Set GITHUB_TOKEN and retry.", file=sys.stderr)
            return 1
        except GitHubError as e:
            print(str(e), file=sys.stderr)
            return 1
        if not d["repos"]:
            print("%s has no public repos left after filters (try --include-forks or --include-archived)" % a.user,
                  file=sys.stderr)
            return 2
    if a.svg:
        try:
            with open(a.svg, "w", encoding="utf-8") as fh:
                fh.write(svg_card(d, a.theme, not a.no_credit))
        except OSError as e:
            print("could not write %s: %s" % (a.svg, e), file=sys.stderr)
            return 1
    if a.json:
        print(json.dumps(d, indent=2))
    elif a.md:
        print(markdown(d))
    else:
        print(text_report(d))
        if a.svg:
            print("\nimage written to " + a.svg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
