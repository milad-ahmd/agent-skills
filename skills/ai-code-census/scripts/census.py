#!/usr/bin/env python3
"""How much of a repo came from commits that disclose AI help: Co-authored-by trailers, AI bot accounts
and commit-message markers. Shares of commits, of lines added, and of the current lines at HEAD (git blame),
per tool and per month, plus a shareable SVG card. Stdlib only, read-only.

Disclosed AI only. Undisclosed AI use leaves no trace, so every number is a floor, not a measurement of
how much AI wrote.

Usage: python3 census.py [PATH] [--max-files N] [--exclude GLOB] [--json] [--md] [--svg card.svg]
                         [--theme dark|light] [--no-credit] [--show-paths] [--show-authors]
  PATH            a git repo (default: current directory). Only history reachable from HEAD is read.
  --max-files N   blame at most N files, the largest first (default 2000, 0 = all); the report says when capped
  --exclude GLOB  leave matching paths out of line counts and blame, e.g. 'fixtures/*' (repeatable)
  --json          every number as JSON on stdout
  --md            a short markdown summary on stdout
  --svg FILE      write a 1200x630 card (dark by default, --theme light)
  --no-credit     leave the "made with agent-skills" line off the card
  --show-paths    list the files with the highest AI-line share (off by default)
  --show-authors  list author names with their AI-assisted commit counts (off by default; emails never)

Signals (any one marks a non-merge commit as AI-assisted; every match is recorded):
  trailer          Co-authored-by naming a known AI tool address, e.g. <noreply@anthropic.com>
  bot-account      author or committer is a known AI agent account, e.g. copilot-swe-agent[bot]
  aider-name       author or committer name ends in "(aider)"
  message-marker   "Generated with Claude Code", a Claude-Session trailer, an Agent-Logs-Url trailer, or
                   an "aider: " subject prefix
Dependabot, Renovate, GitHub Actions and similar are counted as automation bots, never as AI.
Lockfiles, vendored, minified, generated and binary files are left out of line counts and blame.

Exit codes: 0 report written
            1 git not found or an output file could not be written
            2 not a git repository, or no commits at HEAD
"""
from __future__ import annotations

import argparse
import datetime as dt
import fnmatch
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from xml.sax.saxutils import escape

GIT_ENV = dict(os.environ, LC_ALL="C", LANG="C", GIT_TERMINAL_PROMPT="0", GIT_PAGER="cat")
CAVEAT = "Disclosed AI only. Undisclosed AI use leaves no trace."

# Exact co-author addresses. Sources and confidence: references/sources.md.
TRAILER_EMAILS = {
    "noreply@anthropic.com": "Claude",
    "noreply@openai.com": "Codex",
    "cursoragent@cursor.com": "Cursor",
    "aider@aider.chat": "Aider",
    "noreply@aider.chat": "Aider",      # heuristic: older or hand-written variant
    "noreply@windsurf.com": "Windsurf",  # heuristic: seen in public commits
}
# AI agent accounts on GitHub: login -> tool. Matched as author, committer, or a co-author's
# <id>+<login>@users.noreply.github.com address. Sources and confidence: references/sources.md.
AI_BOTS = {
    "copilot-swe-agent[bot]": "Copilot",
    "copilot": "Copilot",                       # heuristic: the Copilot user in co-author trailers
    "devin-ai-integration[bot]": "Devin",
    "claude[bot]": "Claude",
    "chatgpt-codex-connector[bot]": "Codex",
    "codex[bot]": "Codex",                      # heuristic: no GitHub App by that slug was found
    "cursor[bot]": "Cursor",
    "google-labs-jules[bot]": "Jules",
    "gemini-code-assist[bot]": "Gemini",
    "amazon-q-developer[bot]": "Amazon Q",
    "windsurf-bot[bot]": "Windsurf",            # heuristic: seen in public commits
}
# Co-author display names that only an AI tool uses (never plain human first names like Claude or Jules).
AI_NAMES = {"github copilot": "Copilot", "copilot": "Copilot", "claude code": "Claude", "cursor agent": "Cursor",
            "devin ai": "Devin", "gemini": "Gemini", "gemini cli": "Gemini", "gemini code assist": "Gemini",
            "windsurf": "Windsurf", "codeium": "Windsurf", "amazon q": "Amazon Q", "amazon q developer": "Amazon Q",
            "codex": "Codex", "openai codex": "Codex", "google jules": "Jules"}
AUTOMATION = {"dependabot[bot]", "dependabot-preview[bot]", "renovate[bot]", "renovate-bot", "github-actions[bot]",
              "pre-commit-ci[bot]", "greenkeeper[bot]", "snyk-bot", "mergify[bot]", "allcontributors[bot]",
              "imgbot[bot]", "semantic-release-bot", "release-please[bot]"}
AUTOMATION_EMAILS = {"bot@renovateapp.com", "support@dependabot.com"}
MARKERS = [(re.compile(r"generated with \[?claude code\]?", re.I), "Claude"),
           (re.compile(r"^claude-session:", re.I | re.M), "Claude"),
           (re.compile(r"^agent-logs-url:", re.I | re.M), "Copilot")]
COAUTHOR = re.compile(r"^co-authored-by:\s*(.*?)\s*<([^>]*)>", re.I | re.M)
NOREPLY = re.compile(r"^(?:\d+\+)?([^@]+)@users\.noreply\.github\.com$", re.I)

LOCKFILES = {"package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "bun.lockb",
             "Cargo.lock", "poetry.lock", "Pipfile.lock", "uv.lock", "Gemfile.lock", "composer.lock", "go.sum",
             "mix.lock", "flake.lock", "Podfile.lock", "packages.lock.json", "pubspec.lock", "gradle.lockfile"}
GENERATED = ["*.min.js", "*.min.css", "*.map", "*.pb.go", "*_pb2.py", "*_pb2_grpc.py", "*.generated.*",
             "*.g.dart", "*.snap", "*.svg", "*.ipynb", "*.csv", "*.tsv", "*.lock"]
VENDOR_DIRS = {"node_modules", "vendor", "third_party", "third-party", "dist", "build", "__generated__",
               "generated", "bower_components", "Pods", ".yarn"}
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


class GitError(Exception):
    pass


def git(repo, *args, check=True):
    r = subprocess.run(["git", "-C", repo, *args], env=GIT_ENV, capture_output=True, stdin=subprocess.DEVNULL)
    if check and r.returncode:
        raise GitError(r.stderr.decode("utf-8", "replace").strip() or "git %s failed" % args[0])
    return r


def skipped(path, extra=()):
    parts = path.split("/")
    name = parts[-1]
    return (name in LOCKFILES or any(p in VENDOR_DIRS for p in parts[:-1])
            or any(fnmatch.fnmatch(name, g) for g in GENERATED) or any(fnmatch.fnmatch(path, g) for g in extra))


# ---------------------------------------------------------------- classifying commits

def bot_login(name, email):
    """The GitHub login behind a name/email pair, lowercased, or ''."""
    m = NOREPLY.match(email.strip())
    if m:
        return m.group(1).lower()
    return name.strip().lower() if name.strip().lower().endswith("[bot]") else ""


def classify(author, committer, message):
    """(kind, signals) where kind is "ai", "automation" or "none" and signals is a list of
    {"signal": type, "tool": tool}. Raw names and emails are never kept."""
    signals = []

    def add(kind, tool):
        if {"signal": kind, "tool": tool} not in signals:
            signals.append({"signal": kind, "tool": tool})

    for name, email in COAUTHOR.findall(message):
        email = email.strip().lower()
        login = bot_login(name, email)
        if email in TRAILER_EMAILS:
            add("trailer", TRAILER_EMAILS[email])
        elif login in AI_BOTS:
            add("trailer", AI_BOTS[login])
        elif " ".join(name.lower().split()) in AI_NAMES:
            add("trailer", AI_NAMES[" ".join(name.lower().split())])
        elif name.strip().lower().endswith("(aider)") or (name.strip().lower().startswith("aider (")
                                                           and email.endswith("@aider.chat")):
            add("trailer", "Aider")
    for name, email in (author, committer):
        login = bot_login(name, email)
        if login in AI_BOTS:
            add("bot-account", AI_BOTS[login])
        elif email.strip().lower() in TRAILER_EMAILS:  # e.g. Cursor cloud agents commit as the agent
            add("bot-account", TRAILER_EMAILS[email.strip().lower()])
        if name.strip().lower().endswith("(aider)"):
            add("aider-name", "Aider")
    for rx, tool in MARKERS:
        if rx.search(message):
            add("message-marker", tool)
    if message.lstrip().lower().startswith("aider:"):
        add("message-marker", "Aider")
    if signals:
        return "ai", signals
    for name, email in (author, committer):
        login = bot_login(name, email) or name.strip().lower()
        if login in AUTOMATION or email.strip().lower() in AUTOMATION_EMAILS:
            return "automation", []
    return "none", []


def read_commits(repo, extra=()):
    """Every commit reachable from HEAD, oldest first, merges included (blame can land on one)."""
    fmt = "%x1e%H%x1f%P%x1f%an%x1f%ae%x1f%cn%x1f%ce%x1f%aI%x1f%B%x1d"
    raw = git(repo, "-c", "core.quotePath=false", "log", "HEAD", "--reverse", "--no-renames", "--numstat",
              "--format=" + fmt).stdout.decode("utf-8", "replace")
    commits = []
    for chunk in raw.split("\x1e")[1:]:
        head, _, stat = chunk.partition("\x1d")
        sha, parents, an, ae, cn, ce, date, message = head.split("\x1f", 7)
        kind, signals = classify((an, ae), (cn, ce), message)
        added = 0
        for line in stat.strip().splitlines():
            parts = line.split("\t", 2)
            if len(parts) == 3 and parts[0] != "-" and not skipped(parts[2].strip('"'), extra):
                added += int(parts[0])
        commits.append({"sha": sha, "merge": len(parents.split()) > 1, "author": an,
                        "when": dt.datetime.fromisoformat(date.replace("Z", "+00:00")),
                        "kind": kind, "signals": signals, "added": added,
                        "agent_author": bool(bot_login(an, ae) in AI_BOTS or ae.strip().lower() in TRAILER_EMAILS)})
    return commits


# ---------------------------------------------------------------- blame

def list_files(repo, extra=()):
    """(path, lines) for text files at HEAD that are not skipped, plus the number skipped."""
    empty = git(repo, "hash-object", "-t", "tree", "--stdin").stdout.decode().strip()  # sha1 or sha256
    out = git(repo, "diff", "--numstat", "-z", "--no-renames", empty, "HEAD").stdout.decode("utf-8", "replace")
    files, skip = [], 0
    for rec in out.split("\0"):
        if not rec:
            continue
        added, _, path = rec.split("\t", 2)
        if added == "-" or skipped(path, extra):
            skip += 1
        elif int(added):
            files.append((path, int(added)))
    return files, skip


HEADER = re.compile(rb"^([0-9a-f]{40}|[0-9a-f]{64}) \d+ \d+")


def blame(repo, path):
    """Counter of sha -> lines at HEAD, or None if git could not blame the file."""
    r = git(repo, "blame", "--line-porcelain", "-w", "HEAD", "--", path, check=False)
    if r.returncode:
        return None
    counts = Counter()
    for line in r.stdout.split(b"\n"):
        m = HEADER.match(line)
        if m:
            counts[m.group(1).decode()] += 1
    return counts


# ---------------------------------------------------------------- stats

def pct(part, whole):
    """Percent, one decimal; two below 1% so a handful of AI commits does not print as 0%."""
    if not whole:
        return 0.0
    v = 100.0 * part / whole
    return round(v, 1) if v >= 1 else round(v, 2)


def compute(repo, commits, max_files=2000, extra=(), show_paths=False, show_authors=False, progress=None):
    by_sha = {c["sha"]: c for c in commits}
    own = [c for c in commits if not c["merge"]]
    kinds = Counter(c["kind"] for c in own)
    added = Counter()
    for c in own:
        added[c["kind"]] += c["added"]
    tools_commits, signal_types = Counter(), Counter()
    months = defaultdict(lambda: [0, 0])
    authors = Counter()
    for c in own:
        key = c["when"].strftime("%Y-%m")
        months[key][0] += 1
        if c["kind"] == "ai":
            months[key][1] += 1
            if not c["agent_author"]:  # people only, not agent accounts
                authors[c["author"]] += 1
            for t in sorted({s["tool"] for s in c["signals"]}):
                tools_commits[t] += 1
            for s in sorted({s["signal"] for s in c["signals"]}):
                signal_types[s] += 1
    if months:  # fill quiet months so the trend's x axis is real time
        y, m = map(int, min(months).split("-"))
        while "%04d-%02d" % (y, m) < max(months):
            months["%04d-%02d" % (y, m)]
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    first_ai = min((c for c in own if c["kind"] == "ai"), key=lambda c: c["when"], default=None)

    files, skip = list_files(repo, extra)
    files.sort(key=lambda f: (-f[1], f[0]))
    total_files = len(files)
    if max_files and len(files) > max_files:
        files = files[:max_files]
    if progress and files:
        progress("blaming %d files at HEAD..." % len(files))
    lines = Counter()
    tool_lines = Counter()
    per_file = []
    with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 2)) as pool:
        for n, ((path, _), counts) in enumerate(zip(files, pool.map(lambda f: blame(repo, f[0]), files)), 1):
            if progress and n % 500 == 0:
                progress("  %d/%d files" % (n, len(files)))
            if not counts:
                continue
            ai = 0
            for sha, k in counts.items():
                c = by_sha.get(sha)
                kind = c["kind"] if c else "unclassified"
                lines[kind] += k
                if kind == "ai":
                    ai += k
                    for t in {s["tool"] for s in c["signals"]}:
                        tool_lines[t] += k
            per_file.append((path, ai, sum(counts.values())))
    current = sum(lines.values())
    tools = [{"tool": t, "commits": n, "current_lines": tool_lines[t], "current_lines_pct": pct(tool_lines[t], current)}
             for t, n in sorted(tools_commits.items(), key=lambda kv: (-tool_lines[kv[0]], -kv[1], kv[0]))]
    hot = sorted((f for f in per_file if f[1]), key=lambda f: (-f[1] / f[2], -f[1], f[0]))
    stats = {
        "caveat": CAVEAT,
        "headline": {"current_lines_ai_pct": pct(lines["ai"], current), "current_lines": current,
                     "current_lines_ai": lines["ai"],
                     "files_blamed": len(files), "files_total": total_files,
                     "capped": len(files) < total_files},
        "commits": {"total": len(own), "ai": kinds["ai"], "automation": kinds["automation"],
                    "no_ai_disclosure": kinds["none"], "ai_pct": pct(kinds["ai"], len(own)),
                    "merges_skipped": len(commits) - len(own)},
        "lines_added": {"total": sum(added.values()), "ai": added["ai"], "automation": added["automation"],
                        "ai_pct": pct(added["ai"], sum(added.values()))},
        "current_lines": {"ai": lines["ai"], "automation": lines["automation"], "no_ai_disclosure": lines["none"],
                          "unclassified": lines["unclassified"]},
        "tools": tools,
        "signals": dict(sorted(signal_types.items())),
        "first_ai_commit": first_ai["when"].date().isoformat() if first_ai else None,
        "months": [{"month": m, "commits": v[0], "ai": v[1], "ai_pct": pct(v[1], v[0])} for m, v in sorted(months.items())],
        "files_skipped": skip,
        "files_with_ai_lines": len(hot),
        "files_majority_ai": sum(1 for f in per_file if f[1] * 2 > f[2]),
        "people_with_ai_commits": len(authors),
    }
    if show_paths:
        stats["top_files"] = [{"path": p, "ai_lines": a, "lines": n, "ai_pct": pct(a, n)} for p, a, n in hot[:10]]
    if show_authors:
        stats["authors"] = [{"name": a, "ai_commits": n} for a, n in authors.most_common(10)]
    return stats


# ---------------------------------------------------------------- output

def headline_text(s):
    h = s["headline"]
    scope = " of the %d largest files scanned" % h["files_blamed"] if h["capped"] else ""
    return ("%s%% of the current lines%s were last touched by commits marked as AI-assisted"
            % (fmt_pct(h["current_lines_ai_pct"]), scope))


def fmt_pct(v):
    return (("%.1f" if v >= 1 else "%.2f") % v).rstrip("0").rstrip(".")


def text_report(s):
    c, la, h = s["commits"], s["lines_added"], s["headline"]
    out = ["AI code census: " + headline_text(s), CAVEAT, "",
           "commits        %d of %d AI-assisted (%s%%), %d automation bot, %d with no AI disclosure"
           % (c["ai"], c["total"], fmt_pct(c["ai_pct"]), c["automation"], c["no_ai_disclosure"]),
           "lines added    %d of %d from AI-assisted commits (%s%%)" % (la["ai"], la["total"], fmt_pct(la["ai_pct"])),
           "current lines  %d of %d at HEAD (%d files blamed, %d skipped as lockfile/vendored/generated/binary)"
           % (h["current_lines_ai"], h["current_lines"], h["files_blamed"], s["files_skipped"])]
    if h["capped"]:
        out.append("Capped: blamed the %d largest of %d files (--max-files)" % (h["files_blamed"], h["files_total"]))
    if s["current_lines"]["unclassified"]:
        out.append("unclassified   %d lines from commits not reachable in the log (shallow clone?)"
                   % s["current_lines"]["unclassified"])
    out.append("first AI commit %s" % (s["first_ai_commit"] or "none found"))
    if s["tools"]:
        out.append("by tool        " + ", ".join("%s %d commits, %s%% of lines" % (t["tool"], t["commits"],
                                                  fmt_pct(t["current_lines_pct"])) for t in s["tools"]))
        out.append("by signal      " + ", ".join("%s %d" % kv for kv in s["signals"].items()))
    ai_months = [m for m in s["months"] if m["ai"]]
    if ai_months:
        out.append("by month       " + ", ".join("%s %s%%" % (m["month"], fmt_pct(m["ai_pct"])) for m in s["months"][-12:]))
    out.append("files          %d with AI lines, %d where they are the majority"
               % (s["files_with_ai_lines"], s["files_majority_ai"]))
    out.append("people         %d with at least one AI-assisted commit" % s["people_with_ai_commits"])
    for f in s.get("top_files", []):
        out.append("  %5s%%  %s (%d/%d lines)" % (fmt_pct(f["ai_pct"]), f["path"], f["ai_lines"], f["lines"]))
    for a in s.get("authors", []):
        out.append("  %s: %d AI-assisted commits" % (a["name"], a["ai_commits"]))
    return "\n".join(out)


def markdown(s):
    c, la = s["commits"], s["lines_added"]
    out = ["## AI code census", "",
           "**%s.**" % headline_text(s), "",
           "- %s%% of commits (%d of %d) are marked as AI-assisted" % (fmt_pct(c["ai_pct"]), c["ai"], c["total"]),
           "- %s%% of lines added came from those commits" % fmt_pct(la["ai_pct"])]
    if s["tools"]:
        out.append("- Tools: " + ", ".join("%s (%d commits)" % (t["tool"], t["commits"]) for t in s["tools"]))
    if s["first_ai_commit"]:
        out.append("- First AI-assisted commit: %s" % s["first_ai_commit"][:7])
    for f in s.get("top_files", [])[:5]:
        out.append("- `%s`: %s%% of lines AI-assisted" % (f["path"], fmt_pct(f["ai_pct"])))
    out += ["", "_%s Counts come from Co-authored-by trailers, AI bot accounts and commit markers._" % CAVEAT]
    return "\n".join(out)


THEMES = {
    "dark": {"bg": "#111318", "panel": "#1c1f27", "fg": "#f4f4f5", "muted": "#a1a1aa", "accent": "#a78bfa"},
    "light": {"bg": "#faf7f2", "panel": "#efe9df", "fg": "#18181b", "muted": "#52525b", "accent": "#6d28d9"},
}
FONT = "Inter, 'Helvetica Neue', Arial, sans-serif"
CREDIT = "made with github.com/milad-ahmd/agent-skills"


def credit(svg, on=True):
    """Sign the card in its free top-right corner so a shared card links back; --no-credit turns it off."""
    if not on:
        return svg
    return svg.replace("</svg>", '<text x="1160" y="44" font-size="16" fill="#71717a" text-anchor="end">%s</text>\n</svg>' % CREDIT)


def svg_card(s, theme="dark"):
    t = THEMES[theme]
    h, c, la = s["headline"], s["commits"], s["lines_added"]
    el = []

    def text(x, y, body, size, color, weight="400", anchor="start"):
        el.append('<text x="%d" y="%d" font-size="%d" font-weight="%s" fill="%s" text-anchor="%s">%s</text>'
                  % (x, y, size, weight, color, anchor, escape(body)))

    el.append('<rect width="1200" height="630" fill="%s"/>' % t["bg"])
    el.append('<rect x="0" y="0" width="12" height="630" fill="%s"/>' % t["accent"])
    text(60, 72, "AI CODE CENSUS", 24, t["accent"], "700")
    big = fmt_pct(h["current_lines_ai_pct"]) + "%"
    text(60, 180, big, 120, t["fg"], "800")
    x = 100 + sum(30 if ch == "." else 72 for ch in big)  # rough glyph widths at 120px, bold
    sub = "of the current lines" + (" (largest %d files)" % h["files_blamed"] if h["capped"] else "")
    text(x, 140, sub, 26, t["fg"], "700")
    text(x, 176, "came from commits marked as AI-assisted", 26, t["muted"])
    tiles = [(fmt_pct(c["ai_pct"]) + "%", "of commits"), (fmt_pct(la["ai_pct"]) + "%", "of lines added"),
             ("{:,}".format(c["ai"]), "AI-assisted commits"),
             (MONTHS[int(s["first_ai_commit"][5:7]) - 1] + " " + s["first_ai_commit"][:4] if s["first_ai_commit"] else "none",
              "first AI commit")]
    for i, (big, label) in enumerate(tiles):
        x = 60 + i * 275
        el.append('<rect x="%d" y="220" width="255" height="120" rx="14" fill="%s"/>' % (x, t["panel"]))
        text(x + 24, 288, big, 44 if len(big) <= 8 else 34, t["fg"], "800")
        text(x + 24, 322, label, 20, t["muted"])
    text(60, 392, "By tool (share of current lines)", 22, t["fg"], "700")
    for i, tool in enumerate(s["tools"][:3]):
        y = 412 + i * 44
        w = max(4, int(300 * tool["current_lines_pct"] / 100.0))
        el.append('<rect x="60" y="%d" width="%d" height="26" rx="6" fill="%s"/>' % (y, w, t["accent"]))
        text(72 + w, y + 21, "%s %s%%" % (tool["tool"], fmt_pct(tool["current_lines_pct"])), 20, t["fg"])
    if not s["tools"]:
        text(60, 432, "no disclosed AI commits found", 20, t["muted"])
    months = s["months"][-12:]
    text(640, 392, "AI share of commits by month", 22, t["fg"], "700")
    for i, m in enumerate(months):
        bh = max(2, int(110 * m["ai_pct"] / 100.0))
        el.append('<rect x="%d" y="%d" width="32" height="%d" rx="3" fill="%s"/>'
                  % (640 + i * 42, 532 - bh, bh, t["accent"] if m["ai"] else t["muted"]))
    for i in (0, len(months) - 1) if months else ():
        text(640 + i * 42, 558, MONTHS[int(months[i]["month"][5:]) - 1] + " " + months[i]["month"][2:4], 16, t["muted"])
    text(60, 606, CAVEAT + " Counts trailers, bot accounts and commit markers.", 20, t["muted"])
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="630" viewBox="0 0 1200 630" '
            'font-family="%s">\n<title>%s</title>\n%s\n</svg>\n'
            % (escape(FONT, {'"': "&quot;"}), escape("AI code census: " + headline_text(s)), "\n".join(el)))


# ---------------------------------------------------------------- main

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog="Exit codes: 0 report written, 1 git missing or write error, "
                                       "2 not a git repository or no commits")
    p.add_argument("path", nargs="?", default=".")
    p.add_argument("--max-files", type=int, default=2000)
    p.add_argument("--exclude", action="append", default=[])
    p.add_argument("--json", action="store_true")
    p.add_argument("--md", action="store_true")
    p.add_argument("--svg")
    p.add_argument("--theme", choices=sorted(THEMES), default="dark")
    p.add_argument("--no-credit", action="store_true", help="leave the \"made with agent-skills\" line off the card")
    p.add_argument("--show-paths", action="store_true")
    p.add_argument("--show-authors", action="store_true")
    args = p.parse_args(argv)

    try:
        subprocess.run(["git", "--version"], capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        print("git not found", file=sys.stderr)
        return 1
    top = git(args.path, "rev-parse", "--show-toplevel", check=False)
    if top.returncode:
        print("Not a git repository: %s" % args.path, file=sys.stderr)
        return 2
    repo = top.stdout.decode().strip()
    if git(repo, "rev-parse", "--verify", "-q", "HEAD", check=False).returncode:
        print("No commits yet in %s" % repo, file=sys.stderr)
        return 2
    try:
        commits = read_commits(repo, args.exclude)
        stats = compute(repo, commits, args.max_files, args.exclude, args.show_paths, args.show_authors,
                        progress=lambda m: print(m, file=sys.stderr))
    except GitError as e:
        print("git error: %s" % e, file=sys.stderr)
        return 2
    if args.svg:
        try:
            with open(args.svg, "w", encoding="utf-8") as fh:
                fh.write(credit(svg_card(stats, args.theme), not args.no_credit))
        except OSError as e:
            print("could not write %s: %s" % (args.svg, e), file=sys.stderr)
            return 1
    if args.json:
        print(json.dumps(stats, indent=2))
    elif args.md:
        print(markdown(stats))
    else:
        print(text_report(stats))
        if args.svg:
            print("\ncard written to " + args.svg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
