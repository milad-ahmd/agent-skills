#!/usr/bin/env python3
"""A 4-letter developer type computed from how you write code and commits, with a shareable card.
Stdlib only, read-only.

Usage: python3 personality.py [--repos PATH ...] [--email ADDR ...] [--since WHEN]
                              [--json | --md] [--svg card.svg] [--square] [--theme dark|light]
                              [--no-credit] [--show-repos]
  --repos PATH   git repos, or folders searched for repos (default: current directory), --depth levels
                 deep (default 4). Hidden dirs, node_modules, vendor, venvs and build output are skipped.
  --email ADDR   your author email; repeat for each address. Default: each repo's `git config user.email`.
                 Only commits whose author email matches exactly (case-insensitive) are counted.
  --since WHEN   only commits authored after WHEN ("2026-01-01", "6 months ago"), by author date
  --json         every metric as JSON on stdout
  --md           a short markdown summary on stdout
  --svg FILE     write a 1200x630 card (--square: 1080x1080; dark by default, --theme light)
  --no-credit    leave the "made with agent-skills" line off the card
  --show-repos   allow repo names on the card and in --md (off by default)

Four axes, each one number with a fixed cut-off (heuristics, see references/sources.md):
  T/C Tidy vs Chaotic      messiness of code files your commits touched, as they are at HEAD
  D/S Documenter vs Silent comment density, documented definitions, commits touching docs
  G/W Guarded vs Wild      test files among the files you touched, commits touching tests
  E/N Early vs Night       commits between 22:00 and 04:59 in the commit's own timezone

Exit codes: 0 report written · 1 git not found or an output file could not be written
            2 no repos, or no commits by these emails
"""
from __future__ import annotations

import argparse
import datetime as dt
import fnmatch
import json
import math
import os
import re
import statistics
import subprocess
import sys
import textwrap
from collections import Counter
from xml.sax.saxutils import escape

GIT_ENV = dict(os.environ, LC_ALL="C", LANG="C", GIT_TERMINAL_PROMPT="0", GIT_PAGER="cat")
SKIP_DIRS = {"node_modules", "vendor", "venv", "env", "__pycache__", "dist", "build", "target",
             "Pods", "bower_components", "site-packages"}
EXCLUDED = ["package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb",
            "Cargo.lock", "poetry.lock", "Pipfile.lock", "uv.lock", "Gemfile.lock", "composer.lock",
            "go.sum", "mix.lock", "flake.lock", "Podfile.lock", "packages.lock.json", "*.min.js",
            "*.min.css", "*.map", "*.pb.go", "*_pb2.py", "*.generated.*", "*.snap", "*.svg", "*.ipynb"]
EXCLUDED_DIRS = {"node_modules", "vendor", "third_party", "dist", "build", "__generated__", "generated"}
HASH, SLASH, DASH = "#", "//", "--"
LANGS = {  # extension: (language, line-comment family)
    ".py": ("Python", HASH), ".rb": ("Ruby", HASH), ".sh": ("Shell", HASH), ".bash": ("Shell", HASH),
    ".zsh": ("Shell", HASH), ".r": ("R", HASH), ".jl": ("Julia", HASH), ".ex": ("Elixir", HASH),
    ".exs": ("Elixir", HASH), ".ps1": ("PowerShell", HASH), ".pl": ("Perl", HASH),
    ".go": ("Go", SLASH), ".java": ("Java", SLASH), ".kt": ("Kotlin", SLASH), ".kts": ("Kotlin", SLASH),
    ".scala": ("Scala", SLASH), ".js": ("JavaScript", SLASH), ".jsx": ("JavaScript", SLASH),
    ".mjs": ("JavaScript", SLASH), ".cjs": ("JavaScript", SLASH), ".ts": ("TypeScript", SLASH),
    ".tsx": ("TypeScript", SLASH), ".rs": ("Rust", SLASH), ".php": ("PHP", SLASH), ".c": ("C", SLASH),
    ".h": ("C", SLASH), ".cc": ("C++", SLASH), ".cpp": ("C++", SLASH), ".hpp": ("C++", SLASH),
    ".cs": ("C#", SLASH), ".swift": ("Swift", SLASH), ".m": ("Objective-C", SLASH), ".dart": ("Dart", SLASH),
    ".vue": ("Vue", SLASH), ".svelte": ("Svelte", SLASH), ".css": ("CSS", SLASH), ".scss": ("CSS", SLASH),
    ".less": ("CSS", SLASH), ".zig": ("Zig", SLASH), ".groovy": ("Groovy", SLASH),
    ".sql": ("SQL", DASH), ".lua": ("Lua", DASH), ".hs": ("Haskell", DASH),
}
DOC_EXT = {".md", ".mdx", ".rst", ".adoc", ".txt"}
TEST_NAME = re.compile(r"(^test_.*\.py$|_test\.(py|go|rb|exs?)$|\.(test|spec)\.[a-z]+$|"
                       r"(Test|Tests|Spec)\.(java|kt|swift|cs|scala|php|m)$|_spec\.rb$)")
TEST_DIRS = {"test", "tests", "__tests__", "spec", "specs", "testing", "e2e", "integration_tests"}
VERBS = {"feat": "add", "added": "add", "adds": "add", "adding": "add", "fixed": "fix", "fixes": "fix",
         "fixing": "fix", "bugfix": "fix", "hotfix": "fix", "updated": "update", "updates": "update",
         "removed": "remove", "removes": "remove", "delete": "remove", "deleted": "remove",
         "refactored": "refactor", "refactors": "refactor", "refactoring": "refactor",
         "implemented": "implement", "implements": "implement", "improved": "improve",
         "improves": "improve", "tests": "test", "doc": "docs", "moved": "move", "renamed": "rename",
         "bumped": "bump", "bumps": "bump", "cleaned": "clean", "cleanup": "clean"}
REFACTOR_VERBS = {"refactor", "rename", "move", "clean", "simplify", "extract", "restructure", "reorganize"}
EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B50\u2B06\u2705\u274C]|:[a-z0-9_+-]+:")
NIGHT = set(range(22, 24)) | set(range(0, 5))   # 22:00-04:59 in the commit's own offset
MAX_FILES, MAX_BYTES = 400, 300_000             # per repo: most-touched code files, skip bigger blobs

# Cut-offs, all heuristic. Each axis has one raw number; the first letter (T, D, G, E) wins at the cut-off.
SD_FREE = 30   # median per-file line-length standard deviation (chars) allowed before it counts as mess
CUTS = {"T": 20.0, "D": 20.0, "G": 20.0, "N": 25.0}
AXES = [("T", "C", "Tidy", "Chaotic"), ("D", "S", "Documenter", "Silent"),
        ("G", "W", "Guarded", "Wild"), ("E", "N", "Early", "Night")]

# name, one-liner, strength, growth tip. {placeholders} come from the metrics in compute().
# Names are this skill's own; none comes from any commercial personality test.
TYPES = {
    "TDGE": ("The Cartographer", "Maps every road before driving it, in daylight.",
             "Test score {guard} and messiness only {mess}: reviewers love you.",
             "Comments are {comment_pct}% of lines; check a few still say what the code now does."),
    "TDGN": ("The Lighthouse Keeper", "Keeps the whole coast lit, mostly after dark.",
             "Clean, explained and tested (test score {guard}) even at night.",
             "{night_pct}% of commits land after 22:00; try one daytime review before merging those."),
    "TDWE": ("The Editor", "Every line clear and explained; the tests can wait for draft two.",
             "Comment density of {comment_pct}% makes your code easy to pick up.",
             "Only {test_files_pct}% of files touched are tests; add one test for the next bug you fix."),
    "TDWN": ("The Night Scribe", "Writes beautiful, annotated code by lamplight.",
             "Readable code with {comment_pct}% comments: future you will be grateful.",
             "Tests are {test_files_pct}% of files; one test per late-night change catches the 2am typos."),
    "TSGE": ("The Watchmaker", "Precise, quiet, and every gear is tested.",
             "Messiness score {mess} and test score {guard}: rock-solid craft.",
             "Comments are {comment_pct}% of lines; a one-line 'why' on tricky code helps the next person."),
    "TSGN": ("The Night Watch", "Silent guardian of clean, tested code at midnight.",
             "Tidy and tested (test score {guard}) at any hour.",
             "Comments are {comment_pct}% of lines; leave notes for the daytime crew."),
    "TSWE": ("The Minimalist", "Clean code, few words, ships before lunch.",
             "Messiness score {mess}: your files are a pleasure to open.",
             "Tests are {test_files_pct}% of files; a small test for each feature keeps it minimal and safe."),
    "TSWN": ("The Ghost", "Neat commits appear overnight. Nobody saw who wrote them.",
             "Messiness score {mess}: tidy even in the small hours.",
             "{night_pct}% night commits and {test_files_pct}% test files: one test is cheaper than a 3am rollback."),
    "CDGE": ("The Field Researcher", "Messy notebook, careful notes, every result double-checked.",
             "Well documented ({comment_pct}% comments) and tested (test score {guard}).",
             "Messiness score {mess}; turn on a formatter and let it fix whitespace for you."),
    "CDGN": ("The Midnight Professor", "Lectures in comments, proves it in tests, after hours.",
             "Comments ({comment_pct}%) and tests (test score {guard}) make your work trustworthy.",
             "Messiness score {mess}; a format-on-save setting tidies late-night code for free."),
    "CDWE": ("The Storyteller", "Every function has a backstory. The plot moves fast.",
             "Comment density of {comment_pct}% makes your intent clear.",
             "Tests are {test_files_pct}% of files and messiness is {mess}; a formatter plus one test per bug fix."),
    "CDWN": ("The Midnight Bard", "Sings long ballads in the comments at 2am.",
             "You explain yourself: {comment_pct}% comment lines.",
             "{night_pct}% night commits, {test_files_pct}% test files; protect the night shift with a test."),
    "CSGE": ("The Mechanic", "Grease on the bench, but every part passes inspection.",
             "Test score {guard}: you trust nothing you have not checked.",
             "Comments are {comment_pct}% and messiness is {mess}; a formatter and a 'why' comment go far."),
    "CSGN": ("The Bug Hunter", "Prowls the codebase at night with a test suite and a flashlight.",
             "Guarded: {test_commits_pct}% of your commits touch tests.",
             "Messiness score {mess}; let a formatter clean up after the hunt."),
    "CSWE": ("The Improviser", "Plays it by ear and ships before the music stops.",
             "You move fast and keep commits flowing in daylight.",
             "Tests are {test_files_pct}% of files; start with one test on the code that breaks most."),
    "CSWN": ("The Jazz Soloist", "Pure improvisation after midnight. Sometimes it is genius.",
             "Fearless: you ship ideas while everyone else sleeps.",
             "{night_pct}% night commits, {test_files_pct}% test files; one test and a formatter keep the solo in tune."),
}


# ---------------------------------------------------------------- finding repos and commits

def git(repo, *args, data=None):
    r = subprocess.run(["git", "-C", repo, *args], env=GIT_ENV, capture_output=True, input=data)
    return r.stdout if r.returncode == 0 else b""


def gits(repo, *args):
    return git(repo, *args).decode("utf-8", "replace")


def find_repos(paths, depth=4):
    found = []
    for root in paths:
        root = os.path.abspath(os.path.expanduser(root))
        base = root.rstrip(os.sep).count(os.sep)
        for cur, dirs, files in os.walk(root):
            if ".git" in dirs or ".git" in files:
                found.append(cur)
                dirs[:] = []
                continue
            if cur.count(os.sep) - base >= depth:
                dirs[:] = []
                continue
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
    out, seen = [], set()
    for r in found:
        top = gits(r, "rev-parse", "--show-toplevel").strip()
        key = os.path.realpath(top or r)
        if top and key not in seen:
            seen.add(key)
            out.append(key)
    return out


def excluded(path):
    parts = path.split("/")
    if any(p in EXCLUDED_DIRS for p in parts[:-1]):
        return True
    return any(fnmatch.fnmatch(parts[-1], pat) for pat in EXCLUDED)


def lang_of(path):
    return LANGS.get(os.path.splitext(path)[1].lower())


def is_test(path):
    parts = path.lower().split("/")
    return bool(TEST_NAME.search(path.rsplit("/", 1)[-1])) or any(p in TEST_DIRS for p in parts[:-1])


def is_doc(path):
    name = path.rsplit("/", 1)[-1].lower()
    return (name.startswith("readme") or os.path.splitext(name)[1] in DOC_EXT and
            ("docs" in path.lower().split("/")[:-1] or os.path.splitext(name)[1] != ".txt"))


def verb(subject):
    m = re.match(r"\s*([A-Za-z]+)(\([^)]*\))?!?:", subject)
    word = m.group(1) if m else (re.match(r"\s*\W*([A-Za-z]{2,})\b", subject) or [None, None])[1]
    return VERBS.get(word.lower(), word.lower()) if word else None


def since_epoch(repo, spec):
    """Let git parse --since ("6 months ago" too) so the rule matches git's own. Needs a repo to run in."""
    m = re.search(r"--max-age=(\d+)", gits(repo, "rev-parse", "--since=" + spec))
    return int(m.group(1)) if m else None


def read_commits(repo, emails, since=None):
    """Own non-merge commits; `since` (epoch) is checked against the author date."""
    fmt = "%x1e%H%x1f%ae%x1f%aI%x1f%B%x1d"
    args = ["-c", "core.quotePath=false", "log", "--branches", "--tags", "--remotes", "--no-merges",
            "--no-renames", "--numstat", "--format=" + fmt]
    raw = gits(repo, *args)
    commits = []
    for chunk in raw.split("\x1e")[1:]:
        head, _, stat = chunk.partition("\x1d")
        sha, email, date, message = head.split("\x1f", 3)
        when = dt.datetime.fromisoformat(date.replace("Z", "+00:00"))
        if email.lower() not in emails or (since is not None and when.timestamp() < since):
            continue
        files = []
        for line in stat.strip().splitlines():
            parts = line.split("\t", 2)
            if len(parts) != 3:
                continue
            path = parts[2].strip('"')
            if excluded(path):
                continue
            a, r = (0, 0) if parts[0] == "-" else (int(parts[0]), int(parts[1]))
            files.append((path, a, r))
        commits.append({"sha": sha, "repo": os.path.basename(repo), "when": when,
                        "message": message.strip(), "files": files})
    return commits


def read_blobs(repo, paths):
    """Contents at HEAD of the given paths, via one `git cat-file --batch`. Missing paths are skipped."""
    if not paths:
        return {}
    raw = git(repo, "cat-file", "--batch", data="".join("HEAD:%s\n" % p for p in paths).encode())
    out, pos = {}, 0
    for p in paths:
        nl = raw.find(b"\n", pos)
        if nl < 0:
            break
        header = raw[pos:nl].split()
        pos = nl + 1
        if len(header) != 3:
            continue  # "<name> missing": no body follows
        size = int(header[2])
        body = raw[pos:pos + size]
        pos += size + 1
        if header[1] == b"blob" and size <= MAX_BYTES and b"\0" not in body:
            out[p] = body.decode("utf-8", "replace")
    return out


# ---------------------------------------------------------------- code style metrics

NAME_DEFS = [re.compile(r"\b(?:def|fn|func|function|fun|const|let|var|val)\s+(?:mut\s+)?([A-Za-z_]\w*)"),
             re.compile(r"^\s*([A-Za-z_]\w*)\s*(?::=|=(?!=))")]
DEF_RX = re.compile(r"^\s*(?:export\s+|pub(?:\([^)]*\))?\s+|async\s+|public\s+|private\s+|protected\s+|"
                    r"internal\s+|static\s+|override\s+)*(?:def|fn|func|function|fun|class)\s+\w")
SNAKE = re.compile(r"^_*[a-z][a-z0-9]*(?:_[a-z0-9]+)+$")
CAMEL = re.compile(r"^_*[a-z][a-z0-9]*(?:[A-Z][a-z0-9]*)+$")


def file_metrics(text, lang, family):
    """Per-file raw counts used by the T/C and D/S axes."""
    m = Counter()
    lengths, tabs, spaces = [], 0, 0
    in_block = in_doc = in_str = False
    lines = [l[:-1] if l.endswith("\r") else l for l in text.split("\n")]
    nonblank = [i for i, l in enumerate(lines) if l.strip()]
    for pos, i in enumerate(nonblank):
        line = lines[i]
        s = line.strip()
        m["lines"] += 1
        lengths.append(len(line.expandtabs(4)))
        if line != line.rstrip():
            m["trailing"] += 1
        if line.startswith("\t"):
            tabs += 1
        elif line.startswith("  "):
            spaces += 1
        comment = False
        if family == SLASH:
            if in_block:
                comment = True
                in_block = "*/" not in s
            elif s.startswith("/*"):
                comment, in_block = True, "*/" not in s[2:]
            else:
                comment = s.startswith("//")
        elif family == HASH:
            comment = s.startswith("#") and not s.startswith("#!")
            if lang == "Python":
                odd = (s.count('"""') + s.count("'''")) % 2
                if in_str:  # inside a multi-line string that is not a docstring
                    comment, in_str = False, not odd
                elif in_doc or s.startswith(('"""', "'''", 'r"""')):
                    comment = True
                    m["docstring_lines"] += 1
                    in_doc = in_doc != bool(odd)
                elif odd:  # a string opened mid-line, e.g. q = """
                    in_str = True
        else:
            comment = s.startswith("--")
        m["comment"] += comment
        for rx in NAME_DEFS:
            for name in rx.findall(line):
                m["snake"] += bool(SNAKE.match(name))
                m["camel"] += bool(CAMEL.match(name))
        if DEF_RX.match(line):
            m["defs"] += 1
            if lang == "Python":
                nxt = lines[nonblank[pos + 1]].strip() if pos + 1 < len(nonblank) else ""
                m["documented"] += nxt.startswith(('"""', "'''", 'r"""'))
            else:
                j = pos - 1
                while j >= 0 and lines[nonblank[j]].strip().startswith(("@", "#[")):
                    j -= 1  # skip decorators and attributes
                prev = lines[nonblank[j]].strip() if j >= 0 else ""
                m["documented"] += prev.endswith("*/") or prev.startswith(("//", "#", "--", "*"))
    m["mixed"] = int(tabs > 0 and spaces > 0)
    m["indented"] = int(tabs + spaces > 0)
    if len(lengths) > 1:
        mean = sum(lengths) / len(lengths)
        m["sd"] = math.sqrt(sum((x - mean) ** 2 for x in lengths) / len(lengths))
    return m


def pct(part, whole):
    return round(100.0 * part / whole, 1) if whole else 0.0


def clamp(x):
    return max(0, min(100, round(x)))


# ---------------------------------------------------------------- the four axes

def compute(commits, files_by_lang):
    """files_by_lang: list of (text, language, family) for code files the commits touched, at HEAD."""
    n = len(commits)
    style, naming, sds = Counter(), {}, []
    for text, lang, family in files_by_lang:
        fm = file_metrics(text, lang, family)
        if "sd" in fm:
            sds.append(fm.pop("sd"))
        style.update(fm)
        naming.setdefault(lang, Counter()).update({"snake": fm["snake"], "camel": fm["camel"]})
    named = sum(c["snake"] + c["camel"] for c in naming.values())
    minority = sum(min(c["snake"], c["camel"]) for c in naming.values())

    touches = test_touches = test_commits = doc_commits = 0
    night = 0
    verbs, emoji, msg_len, refactor = Counter(), 0, 0, None
    for c in commits:
        paths = [p for p, _, _ in c["files"]]
        touches += len(paths)
        tests = sum(1 for p in paths if is_test(p))
        test_touches += tests
        test_commits += tests > 0
        doc_commits += any(is_doc(p) for p in paths)
        night += c["when"].hour in NIGHT
        subject = c["message"].splitlines()[0] if c["message"] else ""
        v = verb(subject)
        if v:
            verbs[v] += 1
        emoji += bool(EMOJI.search(c["message"]))
        msg_len += len(c["message"])
        size = sum(a + r for _, a, r in c["files"])
        if v in REFACTOR_VERBS and size and (refactor is None or size > refactor["lines"]):
            refactor = {"lines": size, "sha": c["sha"][:10], "repo": c["repo"], "subject": subject}

    raw = {
        "code_files": len(files_by_lang), "code_lines": style["lines"],
        "mixed_indent_pct": pct(style["mixed"], style["indented"]),
        "trailing_ws_pct": pct(style["trailing"], style["lines"]),
        "line_length_sd": round(statistics.median(sds), 1) if sds else 0.0,
        "naming_mix_pct": pct(minority, named), "identifiers": named,
        "comment_pct": pct(style["comment"], style["lines"]), "docstring_lines": style["docstring_lines"],
        "definitions": style["defs"], "documented_defs_pct": pct(style["documented"], style["defs"]),
        "doc_commits_pct": pct(doc_commits, n),
        "files_touched": touches, "test_files_pct": pct(test_touches, touches),
        "test_commits_pct": pct(test_commits, n), "night_pct": pct(night, n), "commits": n,
    }
    mess = round(raw["mixed_indent_pct"] + 3 * raw["trailing_ws_pct"]
                 + max(0.0, raw["line_length_sd"] - SD_FREE) + raw["naming_mix_pct"], 1)
    doc = round(raw["comment_pct"] + 0.25 * raw["documented_defs_pct"] + 0.25 * raw["doc_commits_pct"], 1)
    guard = round((raw["test_files_pct"] + raw["test_commits_pct"]) / 2, 1)
    code_ok = style["lines"] >= 200
    axes = [
        axis("T", "C", mess <= CUTS["T"], clamp(100 - 2.5 * mess), mess,
             "messiness %.1f, at most %.0f is Tidy" % (mess, CUTS["T"]),
             "mixed-indent files %.1f%% + 3 x trailing-space lines %.1f%% + median line-length sd over %d (%.1f) "
             "+ naming mix %.1f%%" % (raw["mixed_indent_pct"], raw["trailing_ws_pct"], SD_FREE, raw["line_length_sd"],
                                      raw["naming_mix_pct"]), code_ok),
        axis("D", "S", doc >= CUTS["D"], clamp(2.5 * doc), doc,
             "docs score %.1f, %.0f or more is Documenter" % (doc, CUTS["D"]),
             "comment lines %.1f%% + 0.25 x documented definitions %.1f%% + 0.25 x commits touching docs %.1f%%"
             % (raw["comment_pct"], raw["documented_defs_pct"], raw["doc_commits_pct"]), code_ok),
        axis("G", "W", guard >= CUTS["G"], clamp(2.5 * guard), guard,
             "test score %.1f, %.0f or more is Guarded" % (guard, CUTS["G"]),
             "mean of test files among files touched %.1f%% and commits touching tests %.1f%%"
             % (raw["test_files_pct"], raw["test_commits_pct"]), touches > 0 and n >= 10),
        axis("E", "N", raw["night_pct"] <= CUTS["N"], clamp(100 - 2 * raw["night_pct"]), raw["night_pct"],
             "%.1f%% of commits 22:00-05:00, over %.0f%% is Night" % (raw["night_pct"], CUTS["N"]),
             "commits with author-local hour 22-04 / all commits", n >= 10),
    ]
    code = "".join(a["letter"] for a in axes)
    name, line, strength, tip = TYPES[code]
    fill = {k: raw[k] for k in ("test_files_pct", "test_commits_pct", "comment_pct", "night_pct")}
    fill.update(mess=mess, guard=guard)
    flavour = {"avg_message_chars": round(msg_len / n, 1) if n else 0,
               "favourite_verb": verbs.most_common(1)[0][0] if verbs else None,
               "emoji_pct": pct(emoji, n), "biggest_refactor": refactor}
    return {"type": code, "name": name, "line": line, "strength": strength.format(**fill),
            "growth_tip": tip.format(**fill), "axes": axes, "raw": raw, "flavour": flavour,
            "note": "Heuristic: four counted habits with fixed cut-offs, not a psychometric test."}


def axis(first, second, is_first, score, value, rule, formula, enough):
    """score leans toward the first letter (T, D, G, E): 100 is all the way, 50 is the cut-off."""
    score = max(score, 50) if is_first else min(score, 49)  # rounding must not cross the cut-off
    return {"axis": first + "/" + second, "letter": first if is_first else second,
            "score": score, "value": value, "rule": rule, "formula": formula, "enough_data": enough}


# ---------------------------------------------------------------- output

def lean(a):
    """'T 78' style: the winning letter and how far toward it, 50-100."""
    s = a["score"] if a["letter"] == a["axis"][0] else 100 - a["score"]
    return "%s %d" % (a["letter"], max(s, 50))


def flavour_bits(f):
    bits = ["avg message %d chars" % round(f["avg_message_chars"])]
    if f["favourite_verb"]:
        bits.append("favourite verb: %s" % f["favourite_verb"])
    if f["biggest_refactor"]:
        n = f["biggest_refactor"]["lines"]
        bits.append("biggest refactor %s lines" % ("%dk" % (n // 1000) if n >= 10000 else n))
    bits.append("emoji %.0f%%" % f["emoji_pct"])
    return bits


def text_report(s, repos):
    out = ["Your dev type: %s  %s" % (s["type"], s["name"]), s["line"], ""]
    for a in s["axes"]:
        out.append("%-4s %-7s %s%s" % (a["axis"], lean(a), a["rule"],
                                       "" if a["enough_data"] else "  (little data: treat as a guess)"))
        out.append("              " + a["formula"])
    out += ["", "strength     " + s["strength"], "growth tip   " + s["growth_tip"],
            "flavour      " + " · ".join(flavour_bits(s["flavour"]))]
    r = s["flavour"]["biggest_refactor"]
    if r:
        out.append("refactor     %s %s: %s" % (r["repo"], r["sha"], r["subject"]))
    out += ["sample       %d commits, %d code files (%d non-blank lines) read at HEAD"
            % (s["raw"]["commits"], s["raw"]["code_files"], s["raw"]["code_lines"]),
            "repos        " + ", ".join("%s (%d)" % kv for kv in repos.most_common(8)), "", s["note"]]
    return "\n".join(out)


def markdown(s, repos, show_repos=False):
    out = ["## My dev type: %s, %s" % (s["type"], s["name"]), "", "_%s_" % s["line"], ""]
    for a in s["axes"]:
        out.append("- **%s** (%s): %s" % (a["axis"], lean(a), a["rule"]))
    out += ["", "Strength: " + s["strength"], "", "Growth tip: " + s["growth_tip"], "",
            "Also: " + ", ".join(flavour_bits(s["flavour"])) + "."]
    if show_repos:
        out.append("Repos: " + ", ".join(k for k, _ in repos.most_common(5)) + ".")
    out += ["", "_%s_" % s["note"]]
    return "\n".join(out)


THEMES = {
    "dark": {"bg": "#111318", "panel": "#1c1f27", "fg": "#f4f4f5", "muted": "#a1a1aa", "accent": "#ff7a45"},
    "light": {"bg": "#faf7f2", "panel": "#efe9df", "fg": "#18181b", "muted": "#52525b", "accent": "#c2410c"},
}
FONT = "Inter, 'Helvetica Neue', Arial, sans-serif"
CREDIT = "made with github.com/milad-ahmd/agent-skills"


def fit(text, chars):
    return text if len(text) <= chars else text[:chars - 1] + "…"


def svg_card(s, theme="dark", square=False, credit=True, repos=None):
    t = THEMES[theme]
    W, H = (1080, 1080) if square else (1200, 630)
    el = []

    def text(x, y, body, size, color, weight="400", anchor="start"):
        el.append('<text x="%d" y="%d" font-size="%d" font-weight="%s" fill="%s" text-anchor="%s">%s</text>'
                  % (x, y, size, weight, color, anchor, escape(body)))

    el.append('<rect width="%d" height="%d" fill="%s"/>' % (W, H, t["bg"]))
    el.append('<rect width="12" height="%d" fill="%s"/>' % (H, t["accent"]))
    text(60, 72, "MY DEV TYPE", 24, t["accent"], "700")
    if credit:
        text(W - 40, 44, CREDIT, 16, "#71717a", anchor="end")
    text(56, 200, s["type"], 136, t["fg"], "800")
    text(60, 262, fit(s["name"], 26), 44, t["fg"], "700")
    for i, ln in enumerate(textwrap.wrap(s["line"], 40 if not square else 70)[:2]):
        text(60, 304 + i * 32, ln, 24, t["muted"])
    # axis bars: landscape on the right half, square below the title
    bx, by, bw, gap = (620, 120, 520, 100) if not square else (60, 400, 960, 120)
    for i, a in enumerate(s["axes"]):
        y = by + i * gap
        first, second = [x for x in AXES if x[0] == a["axis"][0]][0][2:]
        text(bx, y, first, 22, t["fg"] if a["letter"] == a["axis"][0] else t["muted"], "700")
        text(bx + bw, y, second, 22, t["fg"] if a["letter"] != a["axis"][0] else t["muted"], "700", "end")
        el.append('<rect x="%d" y="%d" width="%d" height="14" rx="7" fill="%s"/>' % (bx, y + 14, bw, t["panel"]))
        mid = bx + bw // 2
        el.append('<rect x="%d" y="%d" width="2" height="22" fill="%s"/>' % (mid - 1, y + 10, t["muted"]))
        pos = bx + int(bw * (100 - a["score"]) / 100.0)
        el.append('<circle cx="%d" cy="%d" r="11" fill="%s"/>' % (max(bx + 11, min(bx + bw - 11, pos)), y + 21, t["accent"]))
        text(bx, y + 62, fit("%s · %s" % (lean(a), a["rule"]), 62 if not square else 90), 18, t["muted"])
    fy = H - 110 if not square else H - 130
    lines = textwrap.wrap("Strength: " + s["strength"], 100 if not square else 90)[:2]
    if square:
        lines += textwrap.wrap("Try: " + s["growth_tip"], 90)[:2]
    for i, ln in enumerate(lines):
        text(60, fy - (len(lines) - 1 - i) * 28 - (0 if not square else 20), ln, 20, t["fg"])
    foot = flavour_bits(s["flavour"])
    if repos:
        text(W - 40, H - 28, fit("repos: " + ", ".join(k for k, _ in repos.most_common(3)), 50), 16, t["muted"],
             anchor="end")
    text(60, H - 64, fit("  ·  ".join(foot), 100 if not square else 90), 20, t["muted"])
    text(60, H - 28, "Heuristic: counted habits with fixed cut-offs, not a psychometric test.", 16, t["muted"])
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" '
            'font-family="%s">\n<title>%s</title>\n%s\n</svg>\n'
            % (W, H, W, H, escape(FONT, {'"': "&quot;"}), escape("My dev type: %s, %s" % (s["type"], s["name"])),
               "\n".join(el)))


# ---------------------------------------------------------------- main

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog="Exit codes: 0 report written, 1 git missing or write error, "
                                       "2 no repos or no commits by these emails")
    p.add_argument("--repos", nargs="+", default=["."])
    p.add_argument("--email", action="append", default=[])
    p.add_argument("--since")
    p.add_argument("--depth", type=int, default=4)
    p.add_argument("--json", action="store_true")
    p.add_argument("--md", action="store_true")
    p.add_argument("--svg")
    p.add_argument("--square", action="store_true", help="1080x1080 card instead of 1200x630")
    p.add_argument("--theme", choices=sorted(THEMES), default="dark")
    p.add_argument("--no-credit", action="store_true", help="leave the \"made with agent-skills\" line off the card")
    p.add_argument("--show-repos", action="store_true")
    args = p.parse_args(argv)

    try:
        subprocess.run(["git", "--version"], capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        print("git not found", file=sys.stderr)
        return 1
    repos = find_repos(args.repos, args.depth)
    if not repos:
        print("No git repositories found under: " + ", ".join(args.repos), file=sys.stderr)
        return 2
    since = None
    if args.since:
        since = since_epoch(repos[0], args.since)
        if since is None:
            print("could not read --since %r" % args.since, file=sys.stderr)
            return 2
    given = {e.lower() for e in args.email}
    commits, seen, code_files, per_repo = [], set(), [], Counter()
    for repo in repos:
        emails = given or {gits(repo, "config", "user.email").strip().lower()} - {""}
        if not emails:
            print("skipped %s: no user.email set, pass --email" % os.path.basename(repo), file=sys.stderr)
            continue
        mine = [c for c in read_commits(repo, emails, since) if c["sha"] not in seen]
        if not mine:
            continue
        seen.update(c["sha"] for c in mine)
        commits += mine
        per_repo[os.path.basename(repo)] += len(mine)
        touched = Counter(path for c in mine for path, _, _ in c["files"] if lang_of(path))
        paths = [path for path, _ in touched.most_common(MAX_FILES)]
        for path, body in read_blobs(repo, paths).items():
            code_files.append((body,) + lang_of(path))
    if not commits:
        print("No commits by %s across %d repos." % (", ".join(sorted(given)) or "the configured user.email",
                                                   len(repos)), file=sys.stderr)
        return 2
    stats = compute(commits, code_files)
    if args.svg:
        try:
            with open(args.svg, "w", encoding="utf-8") as fh:
                fh.write(svg_card(stats, args.theme, args.square, not args.no_credit,
                                  per_repo if args.show_repos else None))
        except OSError as e:
            print("could not write %s: %s" % (args.svg, e), file=sys.stderr)
            return 1
    if args.json:
        print(json.dumps(dict(stats, repos=dict(per_repo)), indent=2))
    elif args.md:
        print(markdown(stats, per_repo, args.show_repos))
    else:
        print(text_report(stats, per_repo))
        if args.svg:
            print("\ncard written to " + args.svg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
