#!/usr/bin/env python3
"""Score a git change for scope creep: how far it reaches past what the task needed. Read-only, stdlib only.

Usage:
  python3 scope_meter.py [--dir PATH] [--base REF | --staged | --range A..B]
                         [--task "text"] [--allow GLOB[,GLOB...]] [--json | --md | --receipt]
                         [--svg badge.svg] [--fail-above N] [--hook]

What is compared:
  (default)      working tree vs HEAD, untracked files included (git diff HEAD + git ls-files --others)
  --base REF     working tree vs REF, untracked files included
  --staged       index vs HEAD (git diff --cached)
  --range A..B   commit A vs commit B (git diff A B); A...B uses the merge base of A and B

Signals: files touched, files outside --allow, lines added/removed (tests and lock files not counted),
new and deleted files, whitespace-only lines and files (git diff vs git diff -w), renamed definitions,
new dependencies in manifests, new config or flag files, new classes/interfaces/factories, comment-only
lines, and whether any test file was touched. Every weight, cap and verdict threshold is in WEIGHTS and
VERDICTS below. They are heuristics: tune them, don't quote them as facts.

Exit codes: 0 report written · 1 score above --fail-above · 2 not a git repo, bad ref or bad arguments.
With --hook (Claude Code Stop hook) it always exits 0 and prints {"systemMessage": receipt} or nothing.
"""
import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
from xml.sax.saxutils import escape

try:
    import tomllib  # Python 3.11+
except ImportError:  # pragma: no cover
    tomllib = None

# signal: (points per unit, free units before points start, cap). Score = min(100, sum of capped points).
# Heuristic weights, labelled as such in references/sources.md.
WEIGHTS = {
    "outside_allow":    (12, 0, 36),   # files outside --allow
    "files_touched":    (3, 3, 15),    # non-test files beyond the first 3
    "lines_changed":    (1, 60, 15),   # per 20 non-test lines beyond 60 (unit = 20 lines, see LINE_UNIT)
    "new_files":        (4, 1, 12),    # non-test new files beyond the first
    "deleted_files":    (5, 0, 10),
    "formatting_lines": (1, 3, 15),    # whitespace-only changed lines beyond 3 (unit = 1 line)
    "renamed_symbols":  (6, 0, 18),
    "new_deps":         (10, 0, 20),
    "new_config_files": (6, 0, 12),
    "new_abstractions": (6, 0, 18),
    "comment_churn":    (1, 5, 10),    # comment-only changed lines beyond 5
}
LINE_UNIT = 20
VERDICTS = [(15, "surgical"), (40, "a bit wide"), (100, "scope creep")]  # score <= limit -> verdict

# When --task names the kind of change, the matching signal is expected, so it scores 0 (still listed).
TASK_WAIVERS = {
    "renamed_symbols": ("rename",),
    "formatting_lines": ("format", "reformat", "prettify", "whitespace", "indent", "prettier", "lint"),
    "new_deps": ("dependenc", "install", "package", "library", "upgrade", "bump"),
    "deleted_files": ("delete", "remove", "drop", "clean up", "cleanup"),
    "new_abstractions": ("refactor", "extract", "abstraction", "interface"),
    "new_config_files": ("config", "flag", "setting"),
    "comment_churn": ("comment", "docstring", "document"),
}

TEST_RX = re.compile(r"(^|/)(tests?|__tests__|spec|specs)/|(^|/)test_[^/]*$|_test\.[^/]+$|\.(test|spec)\.[^/]+$"
                     r"|(^|/)[^/]*Tests?\.(cs|java|kt|swift)$")
LOCK_FILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "uv.lock", "Pipfile.lock",
              "go.sum", "Cargo.lock", "composer.lock", "Gemfile.lock", "packages.lock.json", "bun.lockb"}
DOC_EXT = (".md", ".rst", ".txt", ".adoc")
CONFIG_RX = re.compile(r"(^|/)(\.env[^/]*|\.[^/]*rc(\.[a-z]+)?|[^/]*(config|settings|flags?|features?)[^/]*"
                       r"|[^/]*\.(ya?ml|toml|ini|cfg|conf|properties))$", re.I)
COMMENT_RX = re.compile(r"^\s*(#(?!!|include|define|if|endif|else|pragma|import|region|endregion)|//|/\*|\*|--|<!--|\"\"\"|''')")
DEF_RX = re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:public\s+|private\s+|protected\s+|internal\s+)?"
                    r"(?:static\s+)?(?:async\s+)?(?:def|function|class|func|fn|const|let|var|interface|type|struct|enum)"
                    r"\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)")
ABSTRACTION_RX = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:public\s+|internal\s+)?(?:abstract\s+|sealed\s+)?"
    r"(?:class|interface|trait|protocol)\s+([A-Za-z_]\w*)"
    r"|^\s*type\s+([A-Za-z_]\w*)\s+interface\b"
    r"|^\s*(?:export\s+)?(?:async\s+)?(?:def|function|func)\s+((?:create|make|build|get)?\w*[Ff]actory\w*)")


# ---------------------------------------------------------------- git

class GitError(Exception):
    pass


def git(cwd, *args, ok=False):
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    r = subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=cwd, env=env,
                       capture_output=True, text=True, errors="replace")
    if r.returncode != 0 and not ok:
        raise GitError(r.stderr.strip() or "git %s failed" % " ".join(args))
    return r.stdout if r.returncode == 0 else ""


def diff_spec(cwd, base=None, staged=False, rng=None):
    """Return (git diff args, before ref, after source, include untracked). after: 'worktree', 'index' or a ref."""
    if rng:
        if "..." in rng:
            a, b = rng.split("...", 1)
            a, b = a or "HEAD", b or "HEAD"
            a = git(cwd, "merge-base", a, b).strip()
        elif ".." in rng:
            a, b = rng.split("..", 1)
            a, b = a or "HEAD", b or "HEAD"
        else:
            a, b = rng, "HEAD"
        for ref in (a, b):
            git(cwd, "rev-parse", "--verify", "--quiet", ref + "^{commit}")
        return [a, b], a, b, False
    if staged:
        return ["--cached", "HEAD"], "HEAD", "index", False
    ref = base or "HEAD"
    git(cwd, "rev-parse", "--verify", "--quiet", ref + "^{commit}")
    return [ref], ref, "worktree", True


def parse_diff(text):
    """-U0 unified diff -> {path: {"added": [...], "removed": [...], "status": A|D|R|M, "old": path}}."""
    files, cur, in_hunk = {}, None, False
    for line in text.splitlines():
        if line.startswith("diff --git "):
            head = line[len("diff --git "):]
            path = head.rsplit(" b/", 1)[-1] if " b/" in head else head
            cur, in_hunk = files.setdefault(path, {"added": [], "removed": [], "status": "M", "old": path}), False
        elif cur is None:
            continue
        elif line.startswith("@@"):
            in_hunk = True
        elif in_hunk and line[:1] in "+-":
            (cur["added"] if line[0] == "+" else cur["removed"]).append(line[1:])
        elif line.startswith("new file mode"):
            cur["status"] = "A"
        elif line.startswith("deleted file mode"):
            cur["status"] = "D"
        elif line.startswith("rename from "):
            cur["status"], cur["old"] = "R", line[len("rename from "):]
    return files


def read_text(path, limit=2_000_000):
    try:
        with open(path, "rb") as f:
            data = f.read(limit)
    except OSError:
        return None
    if b"\0" in data[:8000]:
        return None  # binary
    return data.decode("utf-8", "replace")


def collect(cwd, args, untracked):
    base = ["diff", "--no-color", "--no-ext-diff", "-M", "-U0"]
    files = parse_diff(git(cwd, *base, *args))
    ws = parse_diff(git(cwd, *base, "-w", *args))
    for path, f in files.items():
        w = ws.get(path, {"added": [], "removed": []})
        f["ws_lines"] = max(0, len(f["added"]) + len(f["removed"]) - len(w["added"]) - len(w["removed"]))
    if untracked:
        for path in git(cwd, "ls-files", "--others", "--exclude-standard", "-z").split("\0"):
            if path and path not in files:
                body = read_text(os.path.join(cwd, path))
                files[path] = {"added": body.splitlines() if body else [], "removed": [], "status": "A",
                               "old": path, "ws_lines": 0}
    return files


def file_at(cwd, source, path):
    if source == "worktree":
        return read_text(os.path.join(cwd, path)) or ""
    spec = ":" + path if source == "index" else "%s:%s" % (source, path)
    return git(cwd, "show", spec, ok=True)


# ---------------------------------------------------------------- dependencies

MANIFEST_RX = re.compile(r"(^|/)(package\.json|requirements[^/]*\.txt|pyproject\.toml|go\.mod|Cargo\.toml|[^/]+\.csproj)$")


def deps_of(path, text):
    """Dependency names declared in one manifest. Unparseable text gives an empty set."""
    name = path.rsplit("/", 1)[-1]
    out = set()
    if not text.strip():
        return out
    if name == "package.json":
        try:
            data = json.loads(text)
        except ValueError:
            return out
        for key in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
            if isinstance(data.get(key), dict):
                out |= set(data[key])
    elif name.startswith("requirements") and name.endswith(".txt"):
        for line in text.splitlines():
            line = line.split("#", 1)[0].strip()
            m = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)", line) if line and not line.startswith("-") else None
            if m:
                out.add(m.group(1).lower())
    elif name == "pyproject.toml" and tomllib:
        try:
            data = tomllib.loads(text)
        except ValueError:
            return out
        proj = data.get("project", {})
        reqs = list(proj.get("dependencies", []))
        for group in proj.get("optional-dependencies", {}).values():
            reqs += group
        for group in data.get("dependency-groups", {}).values():
            reqs += [r for r in group if isinstance(r, str)]
        out |= {re.match(r"[A-Za-z0-9._-]+", r).group(0).lower() for r in reqs if re.match(r"[A-Za-z0-9._-]+", r)}
        poetry = data.get("tool", {}).get("poetry", {})
        out |= {k.lower() for k in poetry.get("dependencies", {}) if k.lower() != "python"}
        for group in poetry.get("group", {}).values():
            out |= {k.lower() for k in group.get("dependencies", {})}
    elif name == "Cargo.toml" and tomllib:
        try:
            data = tomllib.loads(text)
        except ValueError:
            return out
        for key in ("dependencies", "dev-dependencies", "build-dependencies"):
            out |= set(data.get(key, {}))
    elif name == "go.mod":
        block = False
        for line in text.splitlines():
            s = line.split("//", 1)[0].strip()
            if s.startswith("require ("):
                block = True
            elif block and s == ")":
                block = False
            elif block and s:
                out.add(s.split()[0])
            elif s.startswith("require "):
                out.add(s.split()[1])
    elif name.endswith(".csproj"):
        out |= set(re.findall(r'<PackageReference\s+Include="([^"]+)"', text, re.I))
    return out


# ---------------------------------------------------------------- signals

def is_test(path):
    return bool(TEST_RX.search(path))


def is_lock(path):
    return path.rsplit("/", 1)[-1] in LOCK_FILES


def allowed(path, globs):
    for g in globs:
        g = g.strip()
        g = g[2:] if g.startswith("./") else g
        if not g:
            continue
        if fnmatch.fnmatch(path, g) or path == g.rstrip("/") or path.startswith(g.rstrip("/") + "/"):
            return True
    return False


def renamed_defs(f):
    """Pairs (old, new) where a removed definition line equals an added one except for the name."""
    shape = lambda line, name: re.sub(r"\b%s\b" % re.escape(name), "§", line.strip())
    old = {}
    for line in f["removed"]:
        m = DEF_RX.match(line)
        if m:
            old.setdefault(shape(line, m.group(1)), []).append(m.group(1))
    added_names = {m.group(1) for m in map(DEF_RX.match, f["added"]) if m}
    pairs = []
    for line in f["added"]:
        m = DEF_RX.match(line)
        if not m:
            continue
        for cand in old.get(shape(line, m.group(1)), []):
            if cand != m.group(1) and cand not in added_names:
                pairs.append((cand, m.group(1)))
                old[shape(line, m.group(1))].remove(cand)
                break
    return pairs


def analyse(cwd, base=None, staged=False, rng=None, task="", allow=()):
    args, before, after, untracked = diff_spec(cwd, base, staged, rng)
    files = collect(cwd, args, untracked)
    allow = [g for item in allow for g in item.split(",") if g.strip()]
    s = {"files": [], "outside_allow": [], "new_files": [], "deleted_files": [], "formatting_files": [],
         "renamed_symbols": [], "new_deps": [], "new_config_files": [], "new_abstractions": [],
         "tests_touched": [], "lock_files": []}
    added = removed = fmt_lines = comment_lines = 0
    for path in sorted(files):
        f = files[path]
        test, lock = is_test(path), is_lock(path)
        s["files"].append(path)
        if allow and not allowed(path, allow):
            s["outside_allow"].append(path)
        if test:
            s["tests_touched"].append(path)
        if lock:
            s["lock_files"].append(path)
        if f["status"] == "A" and not test:
            s["new_files"].append(path)
            if CONFIG_RX.search(path) and not MANIFEST_RX.search(path) and not lock:
                s["new_config_files"].append(path)
        if f["status"] == "D":
            s["deleted_files"].append(path)
        if test or lock:
            continue
        added += len(f["added"])
        removed += len(f["removed"])
        fmt_lines += f["ws_lines"]
        if f["ws_lines"] and f["ws_lines"] == len(f["added"]) + len(f["removed"]):
            s["formatting_files"].append(path)
        if not path.endswith(DOC_EXT):
            changed = [ln for ln in f["added"] + f["removed"] if ln.strip()]
            comment_lines += sum(1 for ln in changed if COMMENT_RX.match(ln))
            s["renamed_symbols"] += ["%s: %s -> %s" % (path, a, b) for a, b in renamed_defs(f)]
            removed_text = "\n".join(f["removed"])
            for line in f["added"]:
                m = ABSTRACTION_RX.match(line)
                if m:
                    name = next(g for g in m.groups() if g)
                    if not re.search(r"\b%s\b" % re.escape(name), removed_text):
                        s["new_abstractions"].append("%s: %s" % (path, name))
        if MANIFEST_RX.search(path) and f["status"] != "D":
            new = deps_of(path, file_at(cwd, after, path)) - deps_of(f["old"], file_at(cwd, before, f["old"]))
            s["new_deps"] += ["%s: %s" % (path, d) for d in sorted(new)]
    s.update(lines_added=added, lines_removed=removed, formatting_lines=fmt_lines, comment_lines=comment_lines)
    return score(s, task, allow)


def score(s, task="", allow=()):
    t = (task or "").lower()
    code_files = [p for p in s["files"] if not is_test(p) and not is_lock(p)]
    counts = {
        "outside_allow": len(s["outside_allow"]),
        "files_touched": len(code_files),
        "lines_changed": (s["lines_added"] + s["lines_removed"]),
        "new_files": len(s["new_files"]),
        "deleted_files": len(s["deleted_files"]),
        "formatting_lines": s["formatting_lines"],
        "renamed_symbols": len(s["renamed_symbols"]),
        "new_deps": len(s["new_deps"]),
        "new_config_files": len(s["new_config_files"]),
        "new_abstractions": len(s["new_abstractions"]),
        "comment_churn": s["comment_lines"],
    }
    points, waived = {}, []
    for key, (per, free, cap) in WEIGHTS.items():
        units = max(0, counts[key] - free)
        if key == "lines_changed":
            units = units // LINE_UNIT
        pts = min(cap, per * units)
        if pts and any(re.search(r"\b" + re.escape(w), t) for w in TASK_WAIVERS.get(key, ())):
            waived.append(key)
            pts = 0
        points[key] = pts
    total = max(0, min(100, sum(points.values())))
    verdict = verdict_for(total)
    s.update(task=task, allow=list(allow), counts=counts, points=points, waived=waived, score=total,
             verdict=verdict, tests_note=tests_note(s, code_files))
    s["offenders"] = offenders(s)
    return s


def verdict_for(total):
    return next(v for limit, v in VERDICTS if total <= limit)


def tests_note(s, code_files):
    if s["tests_touched"]:
        return "tests touched: %d file(s)" % len(s["tests_touched"])
    if any(not p.endswith(DOC_EXT) for p in code_files):
        return "no test file touched"
    return "no code changed"


EXAMPLES = {"outside_allow": "outside_allow", "files_touched": "files", "new_files": "new_files",
            "deleted_files": "deleted_files", "formatting_lines": "formatting_files", "renamed_symbols": "renamed_symbols",
            "new_deps": "new_deps", "new_config_files": "new_config_files", "new_abstractions": "new_abstractions"}
LABELS = {"outside_allow": "files outside --allow", "files_touched": "files touched", "lines_changed": "lines changed",
          "new_files": "new files", "deleted_files": "deleted files", "formatting_lines": "whitespace-only lines",
          "renamed_symbols": "renamed definitions", "new_deps": "new dependencies", "new_config_files": "new config files",
          "new_abstractions": "new classes/interfaces/factories", "comment_churn": "comment-only lines"}


def offenders(s):
    rows = []
    for key in sorted(WEIGHTS, key=lambda k: -s["points"][k]):
        if not s["points"][key]:
            continue
        ex = s.get(EXAMPLES.get(key, ""), [])
        rows.append({"signal": key, "label": LABELS[key], "count": s["counts"][key], "points": s["points"][key],
                     "examples": ex[:3]})
    return rows[:5]


# ---------------------------------------------------------------- output

def receipt(s):
    files = [p for p in s["files"]]
    shown = ", ".join(files[:4]) + (" +%d more" % (len(files) - 4) if len(files) > 4 else "")
    changed = "Changed: %d file(s), +%d/-%d (%s)" % (len(files), s["lines_added"], s["lines_removed"], shown or "nothing")
    flags = ["%s %d" % (o["label"], o["count"]) for o in s["offenders"][:3]]
    flagged = "Scope: %d/100 %s%s; %s" % (s["score"], s["verdict"], " (" + ", ".join(flags) + ")" if flags else "",
                                          s["tests_note"])
    return changed + "\n" + flagged


def text_report(s):
    out = ["Scope creep score: %d/100  (%s)" % (s["score"], s["verdict"])]
    if s["task"]:
        out.append("Task: " + s["task"])
    out.append("%d file(s) touched, +%d/-%d lines (tests and lock files not counted); %s"
               % (len(s["files"]), s["lines_added"], s["lines_removed"], s["tests_note"]))
    if s["allow"]:
        out.append("Allowed: %s  ->  %d file(s) outside" % (", ".join(s["allow"]), len(s["outside_allow"])))
    if s["offenders"]:
        out.append("\nTop offenders:")
        for o in s["offenders"]:
            ex = ("  e.g. " + "; ".join(o["examples"])) if o["examples"] else ""
            out.append("  +%-3d %s: %d%s" % (o["points"], o["label"], o["count"], ex))
    if s["waived"]:
        out.append("\nWaived by --task: " + ", ".join(LABELS[w] for w in s["waived"]))
    return "\n".join(out)


def md_report(s):
    out = ["### Scope: %d/100, %s" % (s["score"], s["verdict"]), ""]
    if s["task"]:
        out += ["**Task:** " + s["task"], ""]
    out += ["| Signal | Count | Points |", "|---|---:|---:|"]
    for key in WEIGHTS:
        mark = " (waived by task)" if key in s["waived"] else ""
        out.append("| %s%s | %d | %d |" % (LABELS[key], mark, s["counts"][key], s["points"][key]))
    out += ["", "+%d/-%d lines in %d file(s); %s." % (s["lines_added"], s["lines_removed"], len(s["files"]), s["tests_note"])]
    for o in s["offenders"]:
        if o["examples"]:
            out.append("- **%s:** %s" % (o["label"], ", ".join("`%s`" % e for e in o["examples"])))
    out += ["", "_Heuristic score from scope_meter.py; weights are in its WEIGHTS dict._"]
    return "\n".join(out)


THEME = {"bg": "#111318", "panel": "#1c1f27", "fg": "#f4f4f5", "muted": "#a1a1aa", "accent": "#ff7a45"}
VERDICT_COLOR = {"surgical": "#4ade80", "a bit wide": "#facc15", "scope creep": "#ff7a45"}
FONT = "Inter, 'Helvetica Neue', Arial, sans-serif"


def fit(s, n):
    return s if len(s) <= n else s[: n - 1] + "…"


def svg_badge(s):
    """600x200 badge in the dark house style."""
    t, col = THEME, VERDICT_COLOR[s["verdict"]]
    el = ['<rect width="600" height="200" fill="%s"/>' % t["bg"],
          '<rect x="0" y="0" width="10" height="200" fill="%s"/>' % col]

    def text(x, y, body, size, color, weight="400", anchor="start"):
        el.append('<text x="%d" y="%d" font-size="%d" font-weight="%s" fill="%s" text-anchor="%s">%s</text>'
                  % (x, y, size, weight, color, anchor, escape(body)))

    text(36, 44, "SCOPE METER", 18, t["accent"], "700")
    text(36, 120, str(s["score"]), 72, t["fg"], "800")
    text(36 + 44 * len(str(s["score"])), 120, "/100", 26, t["muted"])
    text(36, 160, s["verdict"], 28, col, "700")
    el.append('<rect x="300" y="28" width="270" height="144" rx="12" fill="%s"/>' % t["panel"])
    lines = ["%d files  +%d/-%d" % (len(s["files"]), s["lines_added"], s["lines_removed"])]
    lines += ["%s: %d" % (o["label"], o["count"]) for o in s["offenders"][:3]] or ["no scope flags"]
    for i, line in enumerate(lines[:4]):
        text(318, 60 + i * 32, fit(line, 30), 18, t["fg"] if i == 0 else t["muted"], "700" if i == 0 else "400")
    title = "Scope creep score %d/100: %s" % (s["score"], s["verdict"])
    if s["task"]:
        title += " (task: %s)" % s["task"]
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="600" height="200" viewBox="0 0 600 200" '
            'font-family="%s">\n<title>%s</title>\n%s\n</svg>\n' % (escape(FONT, {'"': "&quot;"}), escape(title), "\n".join(el)))


def to_json(s):
    return json.dumps({k: v for k, v in s.items()}, indent=2, sort_keys=True)


# ---------------------------------------------------------------- main

def hook_cwd():
    try:
        data = json.loads(sys.stdin.read() or "{}")
        return data.get("cwd") if isinstance(data, dict) else None
    except (ValueError, OSError):
        return None


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                epilog="Exit codes: 0 ok, 1 score above --fail-above, 2 not a git repo / bad ref / bad args.")
    p.add_argument("--dir", help="repository to read (default: current directory)")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--base", help="compare the working tree with this ref instead of HEAD")
    mode.add_argument("--staged", action="store_true", help="only staged changes (index vs HEAD)")
    mode.add_argument("--range", dest="rng", help="A..B or A...B: compare two commits, ignoring the working tree")
    p.add_argument("--task", default="", help="one-line task; waives signals the task asks for (see TASK_WAIVERS)")
    p.add_argument("--allow", action="append", default=[], help="globs or folders the task may touch (repeatable, comma list)")
    fmt = p.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true")
    fmt.add_argument("--md", action="store_true", help="markdown table to paste into a PR")
    fmt.add_argument("--receipt", action="store_true", help="two-line receipt: what changed, what was flagged")
    p.add_argument("--svg", help="write a 600x200 badge to this file")
    p.add_argument("--fail-above", type=int, help="exit 1 when the score is above N")
    p.add_argument("--hook", action="store_true", help="Claude Code Stop hook mode: read stdin, print systemMessage JSON, exit 0")
    a = p.parse_args(argv)

    cwd = a.dir or (hook_cwd() if a.hook else None) or os.getcwd()
    try:
        if git(cwd, "rev-parse", "--is-inside-work-tree", ok=True).strip() != "true":
            raise GitError("not a git repository: %s" % cwd)
        cwd = git(cwd, "rev-parse", "--show-toplevel").strip()
        s = analyse(cwd, a.base, a.staged, a.rng, a.task, a.allow)
    except (GitError, OSError) as e:
        if a.hook:
            return 0
        print("scope_meter: %s" % e, file=sys.stderr)
        return 2

    if a.hook:
        if s["files"]:
            print(json.dumps({"systemMessage": receipt(s)}))
        return 0
    if a.svg:
        try:
            with open(a.svg, "w", encoding="utf-8") as fh:
                fh.write(svg_badge(s))
        except OSError as e:
            print("could not write %s: %s" % (a.svg, e), file=sys.stderr)
            return 2
    print(to_json(s) if a.json else md_report(s) if a.md else receipt(s) if a.receipt else text_report(s))
    if a.svg and not a.json:
        print("\nbadge written to " + a.svg)
    if a.fail_above is not None and s["score"] > a.fail_above:
        return 1
    return 0


def safe_main(argv=None):
    """In --hook mode nothing may exit non-zero: exit 2 from a Stop hook would keep the agent running."""
    argv = sys.argv[1:] if argv is None else argv
    if "--hook" not in argv:
        return main(argv)
    try:
        main(argv)
    except BaseException:  # noqa: BLE001 - bad flags, git errors, anything
        pass
    return 0


if __name__ == "__main__":
    sys.exit(safe_main())
