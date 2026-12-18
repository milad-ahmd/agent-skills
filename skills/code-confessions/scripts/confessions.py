#!/usr/bin/env python3
"""Find the confessions developers left in source comments ("sorry", "no idea why this works",
"don't touch", "here be dragons", prayers, profanity), age them with git blame and rank them by a
transparent desperation score. Stdlib only, offline, read-only.

Usage: python3 confessions.py [PATH] [--top N] [--exclude GLOB ...] [--uncensored] [--show-names]
                              [--json | --md] [--svg card.svg [--square] [--theme dark|light] [--no-credit]]
  PATH            repository or folder to scan (default: current directory)
  --top N         confessions printed in the booth (default 10; --json always lists all)
  --exclude GLOB  skip paths matching GLOB (repeatable), e.g. 'docs/*'
  --uncensored    print profanity as written (default: f**k, s**t)
  --show-names    show who last touched each confession line, and file names on the card.
                  Off by default: no author appears in any output, and @handles and e-mails in
                  comment text are masked
  --json / --md   machine-readable JSON, or a markdown report, on stdout
  --svg FILE      also write a shareable 1200x630 card (--square: 1080x1080) with the top quotes
  --no-credit     leave the "made with agent-skills" line off the card

What counts: only comment text, found per language: # (Python, shell, Ruby, YAML ...), // and /* */
(C family, JS/TS, Go, Rust, Java, Kotlin, Swift ...), -- (SQL, Lua, Haskell), <!-- --> (HTML, XML,
Markdown, Vue). Strings are skipped, and so are quoted text, URLs and code spans inside comments, so
`// shows "Sorry, try again"` is not a confession. Consecutive comment lines are read as one
comment. A bare TODO/FIXME/HACK/XXX marker scores nothing: that is tech-debt-receipt's job. Python
docstrings are strings, so confessions in them are missed.

Desperation score = the strongest phrase weight in each category, summed (PATTERNS)
                  + 1 per category beyond the first
                  + 1 if it shouts (!!, ?! or an ALL-CAPS phrase)
                  + 1 per full year since git blame last touched the line (max 5)
A comment is listed when its phrase points reach MIN_SCORE (3), or reach 2 and it is 2+ years old
(OLD_WEAK), so age amplifies a confession but never invents one. Identical comments are listed once with a
copy count. Every weight is a heuristic (references/sources.md).

Exit codes: 0 booth printed (even if empty) · 1 the SVG could not be written · 2 path missing or no
scannable files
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
from xml.sax.saxutils import escape

GIT_ENV = dict(os.environ, LC_ALL="C", LANG="C", GIT_TERMINAL_PROMPT="0", GIT_PAGER="cat")
MAX_BYTES = 2 * 1024 * 1024
MIN_SCORE = 3
OLD_WEAK = (2, 2)   # a weak comment (phrase points 2) is still listed once it is 2+ full years old
AGE_CAP = 5
MAX_BLOCK = 12   # longer comment runs (license headers, doc blocks) are split into windows of this many lines

# --- languages (comment splitter copied from tech-debt-receipt; skills are self-contained) ---
C_STR = ['"""', "`", '"', "'"]
FAMILIES = {
    "hash": (["#"], [], ['"""', "'''", '"', "'"]),
    "c": (["//"], [("/*", "*/")], C_STR),
    "rust": (["//"], [("/*", "*/")], ['"']),
    "php": (["//", "#"], [("/*", "*/")], ['"', "'"]),
    "sql": (["--"], [("/*", "*/")], ["'", '"']),
    "lua": (["--"], [("--[[", "]]")], ['"', "'"]),
    "haskell": (["--"], [("{-", "-}")], ['"']),
    "html": ([], [("<!--", "-->")], []),
    "markdown": ([], [("<!--", "-->")], ["`"]),
    "vue": (["//"], [("<!--", "-->"), ("/*", "*/")], ["`", '"']),
}
MULTILINE_STRINGS = {'"""', "'''", "`"}
EXT = {}
for _fam, _exts in {
    "hash": "py pyi pyx rb rake sh bash zsh fish ksh pl pm r yaml yml toml cfg conf tf tfvars hcl nim ex exs "
            "jl cmake ps1 psm1 nix coffee mk properties bzl star gemspec dockerfile",
    "c": "c h cc cpp cxx hpp hh hxx m mm cs java kt kts scala sc go swift js jsx mjs cjs ts tsx mts cts "
         "dart groovy gradle proto sol zig css scss sass less fs fsx v d",
    "rust": "rs", "php": "php", "sql": "sql", "lua": "lua", "haskell": "hs elm",
    "html": "html htm xml xhtml", "markdown": "md markdown mdx", "vue": "vue svelte astro",
}.items():
    for _e in _exts.split():
        EXT[_e] = _fam
NAMES = {"makefile": "hash", "gnumakefile": "hash", "dockerfile": "hash", "containerfile": "hash",
         "rakefile": "hash", "gemfile": "hash", "cmakelists.txt": "hash", "jenkinsfile": "c",
         "vagrantfile": "hash", "procfile": "hash"}

SKIP_DIRS = {"node_modules", "vendor", "vendored", "third_party", "third-party", "thirdparty", "dist", "build",
             "out", "target", "coverage", "bower_components", "Pods", "Carthage", "site-packages", "venv", "env",
             "__pycache__", "generated", "__generated__", "__snapshots__"}
LOCKFILES = {"package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock",
             "Cargo.lock", "poetry.lock", "uv.lock", "Pipfile.lock", "Gemfile.lock", "composer.lock",
             "go.sum", "flake.lock", "mix.lock", "pubspec.lock", "Podfile.lock", "packages.lock.json"}
GENERATED_NAME = re.compile(r"(\.min\.(js|css)|\.map|_pb2(_grpc)?\.py|\.pb\.go|\.pb\.(cc|h)|\.g\.dart|"
                            r"\.generated\.\w+|\.designer\.cs|\.lock|\.d\.ts)$", re.I)
GENERATED_HEADER = re.compile(r"@generated|DO NOT EDIT|<auto-generated|^\W*(this file (is|was) )?"
                              r"(auto-?generated|generated (by|from))\b", re.I)

# --- confessions -----------------------------------------------------------------------------
# (category, weight, regex). Matched case-insensitively against comment text with quotes, code spans
# and URLs removed. Weights are heuristics; phrases that are often innocent weigh less than MIN_SCORE
# so they only show up with company, age or shouting.
_P = [
    ("apology", 3, r"(?<!than\s)\bsorry\b(?!\s+state)"),   # not "safer than sorry", "sorry state"
    ("apology", 3, r"\b(?:i|we)\s+apologi[sz]e\b|\bmy\s+apologies\b"),
    ("apology", 4, r"\bforgive\s+(?:me|us)\b|\bplease\s+forgive\b"),
    ("apology", 4, r"\bnot\s+proud\s+of\b|\bi'?m\s+not\s+proud\b"),
    ("apology", 2, r"\bmy\s+bad\b|\bshameful\b|\bshame\s+on\s+(?:me|us)\b"),
    ("bewildered", 4, r"\bno\s+(?:idea|clue)\s+(?:why|how)\b"),
    ("bewildered", 3, r"\bi\s+(?:don'?t|do\s+not|dont)\s+(?:know|understand)\s+why\b"),
    ("bewildered", 4, r"\b(?:don'?t|do\s+not|dont)\s+(?:know|understand)\s+(?:why|how)\s+(?:this|it)\s+(?:even\s+)?works\b"),
    ("bewildered", 4, r"\bwhy\s+(?:does|did|do|is)\s+(?:this|it|that)\s+(?:even\s+|actually\s+)?work"),
    ("bewildered", 3, r"\bsomehow\s+(?:this\s+|it\s+)?(?:works|worked|fixes|fixed)\b|\bmagically\s+(?:works|fixes)\b"),
    ("bewildered", 3, r"\b(?:black|dark|pure|deep|voodoo|arcane)\s+magic\b|\bmagic\s+happens\b|"
                      r"\bvoodoo\b|\bwitchcraft\b|\bsorcery\b"),
    ("bewildered", 4, r"\b(?:nobody|no\s+one)\s+(?:knows|understands|remembers)\b|\bonly\s+god\s+knows\b"),
    ("bewildered", 2, r"\bnot\s+sure\s+why\b|\bshould\s+never\s+happen\b|\bthis\s+(?:can'?t|cannot)\s+happen\b"),
    ("warning", 4, r"\b(?:don'?t|do\s+not|dont|never)\s+(?:ever\s+)?touch\s+(?:this|it|these|that|anything)\b"),
    ("warning", 5, r"\bhere\s+be\s+dragons\b|\babandon\s+all\s+hope\b"),
    ("warning", 4, r"\byou(?:'ve|\s+have)\s+been\s+warned\b|\benter\s+at\s+your\s+own\s+risk\b"),
    ("warning", 3, r"\bdon'?t\s+ask(?:\s+(?:why|me))?\s*(?:[.!]|$)"),
    ("warning", 4, r"\bif\s+you\s+(?:touch|change|remove|move)\s+(?:this|it)\b.{0,40}\b(?:break|die|cry|explode|"
                   r"burn|everything|regret)"),
    ("warning", 4, r"\bhours\s+(?:wasted|lost)\b|\bwasted\s+(?:\w+\s+)?(?:hours|days)\b"),
    ("prayer", 3, r"\b(?:i|we|let\s+us|just)\s+pray\b|\bpraying\b|\bsay\s+a\s+prayer\b"),
    ("prayer", 4, r"\bplease\s+(?:just\s+|god\s+)?(?:work|don'?t\s+break)\b"),
    ("prayer", 3, r"\bfingers\s+crossed\b|\bwish\s+(?:me|us)\s+luck\b|\bgodspeed\b"),
    ("prayer", 3, r"\b(?:god|lord)\s+help\b|\b(?:dear|oh|oh\s+my)\s+god\b|\bfor\s+the\s+love\s+of\s+god\b"),
    ("prayer", 2, r"\bhope(?:fully)?\s+(?:this|it|that)\s+(?:works|holds)\b|\bgood\s+luck\b"),
    ("despair", 3, r"\bwtf\b|\bwth\b|\bfml\b|\bwhat\s+the\s+(?:hell|heck)\b"),
    ("despair", 4, r"\bkill\s+me\b|\bsend\s+help\b|\bi\s+hate\s+(?:this|it|my|everything|you)\b|\bi\s+give\s+up\b|"
                   r"\bkill\s+it\s+with\s+fire\b|\blost\s+my\s+mind\b|\bmy\s+sanity\b"),
    ("despair", 2, r"\bthis\s+is\s+fine\s*(?:[.!\U0001F525]|$)|\b(?:abomination|monstrosity|atrocity|horrendous|cursed)\b|"
                   r"\bugh+\b|\bsigh\b|\bnightmare\b"),
    ("despair", 1, r"\bugly\b|\bhorrible\b|\bterrible\b|\bawful\b"),
    ("profanity", 3, r"\bf+u+c+k+(?:s|ed|ing|ings|er|ers|in|it)?\b|\bshit(?:s|ty|ting|show)?\b|\bbullshit\b|\b(?:god)?damn(?:ed|it)?\b|\bcrap(?:py)?\b|\bpiss(?:ed)?\b|"
                     r"\bbastard\w*|\basshole\w*|\bbloody\s+\w+"),
    ("profanity", 2, r"\b(?:callback|dependency|config|merge|regex)\s+hell\b|\bhell\b"),
    ("hack", 4, r"\b(?:ugly|dirty|horrible|terrible|awful|nasty|disgusting|filthy|evil|gross|shameful|stupid)\s+hacks?\b"),
    ("hack", 3, r"\bthis\s+is\s+(?:a|such\s+a)\s+hack\b|\bquick\s+(?:and|&|n)\s+dirty\b"),
    ("hack", 4, r"\bi\s+know\s+(?:this|it)\s+is\s+(?:a\s+)?(?:hack|bad|ugly|wrong|terrible|awful|stupid|dumb|gross)"),
    ("hack", 2, r"\bhacky\b|\bkludge\b|\bkluge\b|\bduct[\s-]tape\b"),
    ("temporary", 3, r"\b(?:i'?ll|i\s+will|we'?ll|will)\s+(?:fix|clean|refactor|rewrite)\s+(?:this|it)\s+(?:up\s+)?later\b"),
    ("temporary", 3, r"\bi\s+promise\b|\bi\s+swear\b|\b(?:nobody|no\s+one)\s+will\s+(?:ever\s+)?notice\b"),
    ("temporary", 2, r"\b(?:this\s+is|it'?s|only|just)\s+(?:a\s+)?temporar(?:y|ily)\b(?!\s+(?:file|dir|copy))"),
]
PATTERNS = [(c, w, re.compile(rx, re.I)) for c, w, rx in _P]
CATEGORIES = ["warning", "bewildered", "apology", "prayer", "despair", "profanity", "hack", "temporary"]
RISKY = {"warning", "bewildered", "hack", "temporary"}
ACTIONS = {
    "warning": "find out what breaks if this changes, write it in the comment, and pin it with a test",
    "bewildered": "add a characterisation test, work out why it works, and replace the shrug with the reason",
    "hack": "replace the workaround, or write down the constraint that forces it",
    "temporary": "it outlived its promise: make it permanent properly or delete it",
}
PROFANE = re.compile(r"\b(f+u+c+k+|bullshit|shit|goddamn|damn|crap|piss|bastard|asshole|bloody)"
                     r"(s|ty|ting|show|ed|it|py|ing|ings|er|ers|in)?\b", re.I)
SCRUB = [(re.compile(r"https?://\S+|www\.\S+"), " "),
         (re.compile(r"`[^`]*`"), " "),
         (re.compile(r"\"[^\"\n]{0,200}\"|“[^”\n]{0,200}”"), " ")]
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
DOC_TAGS = ("param|params|returns?|throws?|type|typedef|see|example|deprecated|since|author|property|override|"
            "link|ts-\\w+|internal|private|public|protected|default|todo|fixme|generated|license|copyright|file|"
            "module|class|callback|template|description|brief|note|inheritdoc|component|input|output|injectable|"
            "testing|types|jest|vitest|babel|angular|nestjs|react|vue")
HANDLE = re.compile(r"(?<![\w@./])@(?!(?:%s)\b)[A-Za-z0-9][\w-]{1,38}\b" % DOC_TAGS, re.I)
DIRECTIVE = re.compile(r"^\s*(?:eslint|prettier|noqa|type:|pylint|rubocop|nolint|@ts-|istanbul|c8|jshint|"
                       r"global\s|jscs|tslint|biome-ignore|pragma)", re.I)
SHOUT = re.compile(r"[!?]{2,}")
VERDICTS = [(0, "The booth is empty. Suspiciously holy."),
            (1, "A few quiet sins. Three Hail Marys and a unit test."),
            (5, "A regular at the booth."),
            (15, "The priest knows this codebase by name."),
            (40, "Excommunication is on the table.")]


def git(repo, *args, check=True):
    r = subprocess.run(["git", "-C", repo, *args], env=GIT_ENV, capture_output=True, text=True, errors="replace")
    if check and r.returncode:
        raise RuntimeError("git %s: %s" % (" ".join(args[:2]), r.stderr.strip()))
    return r.stdout


def family_for(path):
    base = os.path.basename(path).lower()
    if base in NAMES:
        return NAMES[base]
    if base.startswith("dockerfile") or base.startswith("containerfile"):
        return "hash"
    return EXT.get(base.rsplit(".", 1)[-1]) if "." in base else None


def skipped(rel, excludes=()):
    parts = rel.split("/")
    if any(p in SKIP_DIRS or p.endswith(".egg-info") or (p.startswith(".") and p not in (".", "..") and i < len(parts) - 1)
           for i, p in enumerate(parts[:-1])):
        return True
    name = parts[-1]
    if name in LOCKFILES or GENERATED_NAME.search(name) or family_for(rel) is None:
        return True
    return any(fnmatch.fnmatch(rel, g) or fnmatch.fnmatch(name, g) for g in excludes)


def split_line(line, fam, state):
    """Split one line into comment text and code text. state carries an open block comment or a
    multi-line string into the next line. Returns (comments, code, state)."""
    line_starts, blocks, strings = FAMILIES[fam]
    comments, code, i, n = [], [], 0, len(line)
    while i < n:
        if state:
            kind, end = state
            if kind == "block":
                j = line.find(end, i)
                if j < 0:
                    comments.append(line[i:])
                    return comments, "".join(code), state
                comments.append(line[i:j])
                i, state = j + len(end), None
                continue
            j = i
            while j < n and not line.startswith(end, j):
                j += 2 if line[j] == "\\" else 1
            if j >= n:
                return comments, "".join(code), state if end in MULTILINE_STRINGS else None
            i, state = j + len(end), None
            continue
        hit = next((b for b in blocks if line.startswith(b[0], i)), None)
        if hit:
            state, i = ("block", hit[1]), i + len(hit[0])
            continue
        lc = next((s for s in line_starts if line.startswith(s, i)), None)
        if lc:
            comments.append(line[i + len(lc):])
            return comments, "".join(code), None
        q = next((s for s in strings if line.startswith(s, i)), None)
        if q:
            state, i = ("str", q), i + len(q)
            continue
        code.append(line[i])
        i += 1
    if state and state[0] == "str" and state[1] not in MULTILINE_STRINGS:
        state = None
    return comments, "".join(code), state


def comment_blocks(text, path):
    """Yield (first_line, [(line_no, text), ...]) for each run of consecutive comment lines.
    A comment after code on the same line is its own run."""
    fam = family_for(path)
    if not fam:
        return []
    state, runs, cur = None, [], []
    for no, line in enumerate(text.split("\n"), 1):
        comments, code, state = split_line(line.rstrip("\r"), fam, state)
        ctext = " ".join(c.strip().lstrip("*/#-!;<> ").rstrip("*/ ") for c in comments).strip()
        if code.strip() and cur:
            runs.append(cur)
            cur = []
        if ctext and not DIRECTIVE.match(ctext):
            cur.append((no, ctext))
            if code.strip() or len(cur) >= MAX_BLOCK:
                runs.append(cur)
                cur = []
        elif not comments and cur:
            runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)
    return runs


def clean(text):
    for rx, rep in SCRUB:
        text = rx.sub(rep, text)
    return re.sub(r"\s+", " ", text).strip()


def censor(text):
    def star(m):
        w = m.group(1)
        return w[0] + "*" * (len(w) - 2) + w[-1] + (m.group(2) or "")
    return PROFANE.sub(star, text)


def mask_people(text):
    return HANDLE.sub("@someone", EMAIL.sub("<email>", text))


def judge(text):
    """Score one cleaned comment. Returns (base, categories {cat: weight}, phrases, shout) or None."""
    cats, phrases, shout = {}, [], bool(SHOUT.search(text))
    for cat, w, rx in PATTERNS:
        for m in rx.finditer(text):
            phrase = m.group(0).strip()
            if cat == "profanity" and phrase.lower() == "hell" and re.search(r"\bwhat\s+the\s+hell\b", text, re.I):
                continue   # already counted as despair
            cats[cat] = max(cats.get(cat, 0), w)
            phrases.append(phrase)
            if len(phrase) >= 4 and phrase.isupper():
                shout = True
    if not cats:
        return None
    return sum(cats.values()), cats, phrases, shout


def score_of(item):
    years = int(item["age_days"] // 365.25) if item["age_days"] is not None else 0
    parts = {"phrases": sum(item["weights"].values()), "variety": len(item["weights"]) - 1,
             "shout": 1 if item["shout"] else 0, "age": min(years, AGE_CAP)}
    return sum(parts.values()), parts


def list_files(root):
    """Paths relative to root. Uses git ls-files inside a repo (respects .gitignore), else os.walk."""
    if os.path.isfile(root):
        return [os.path.basename(root)], os.path.dirname(os.path.abspath(root)), False
    try:
        out = git(root, "ls-files", "-co", "--exclude-standard", "-z")
        files = sorted(p for p in out.split("\0") if p)
        if files:   # an ignored folder inside a repo lists nothing: walk it instead
            return files, root, True
    except (RuntimeError, OSError):
        pass
    paths = []
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x not in SKIP_DIRS)
        paths += [os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/") for f in sorted(files)]
    return paths, root, False


def read_text(full):
    try:
        if not os.path.isfile(full) or os.path.getsize(full) > MAX_BYTES:
            return None
        with open(full, "rb") as fh:
            raw = fh.read()
    except OSError:
        return None
    if b"\0" in raw[:8192]:
        return None
    text = raw.decode("utf-8", errors="replace")
    head = text.splitlines()[:20]
    if any(GENERATED_HEADER.search(h) for h in head[:5]):
        return None
    if head and sum(len(h) for h in head) / len(head) > 300:
        return None
    return text


def blame(repo, path, lines):
    """Map line -> (author, unix time), one git blame call per file. Empty on any git error."""
    args = ["blame", "--porcelain", "-w"]
    for ln in sorted(set(lines)):
        args += ["-L", "%d,%d" % (ln, ln)]
    try:
        out = git(repo, *args, "--", path)
    except (RuntimeError, OSError):
        return {}
    res, info, cur = {}, {}, None
    for row in out.splitlines():
        if row.startswith("\t"):
            continue
        parts = row.split(" ")
        if len(parts) in (3, 4) and len(parts[0]) in (40, 64) and all(c in "0123456789abcdef" for c in parts[0]):
            cur = parts[0]
            info.setdefault(cur, {})
            res[int(parts[2])] = cur
        elif cur and parts[0] in ("author", "author-time"):
            info[cur][parts[0]] = row.split(" ", 1)[1] if len(parts) > 1 else ""
    zero = "0" * 40
    return {ln: (info[s].get("author", ""), int(info[s].get("author-time", 0) or 0))
            for ln, s in res.items() if s != zero and not s.startswith(zero)}


def find(root, excludes=(), now=None, show_names=False, uncensored=False):
    now = now or dt.datetime.now(dt.timezone.utc)
    paths, base, in_git = list_files(root)
    scanned, found = 0, []
    for rel in paths:
        if skipped(rel, excludes):
            continue
        text = read_text(os.path.join(base, rel))
        if text is None:
            continue
        scanned += 1
        for run in comment_blocks(text, rel):
            raw = " ".join(t for _, t in run)
            cleaned = clean(raw)
            j = judge(cleaned)
            if not j:
                continue
            _, cats, phrases, shout = j
            line = next((no for no, t in run if any(p.lower() in clean(t).lower() for p in phrases)), run[0][0])
            found.append({"file": rel, "line": line, "raw": raw, "key": cleaned.lower(), "weights": cats,
                          "phrases": phrases, "shout": shout, "categories": [c for c in CATEGORIES if c in cats],
                          "copies": 1, "age_days": None, "date": None})
    if in_git:
        by_file = {}
        for it in found:
            by_file.setdefault(it["file"], []).append(it)
        for rel, items in by_file.items():
            b = blame(base, rel, [it["line"] for it in items])
            for it in items:
                if it["line"] in b:
                    author, ts = b[it["line"]]
                    when = dt.datetime.fromtimestamp(ts, dt.timezone.utc)
                    it["age_days"] = max(0, (now - when).days)
                    it["date"] = when.strftime("%Y-%m-%d")
                    if show_names:
                        it["author"] = author
    best = {}   # identical comments: keep the highest-scoring (oldest) copy, count the rest
    for it in found:
        it["score"], it["breakdown"] = score_of(it)
        prev = best.get(it["key"])
        if prev is None or (it["score"], it["age_days"] or 0) > (prev["score"], prev["age_days"] or 0):
            it["copies"] = (prev["copies"] + 1) if prev else 1
            best[it["key"]] = it
        else:
            prev["copies"] += 1
    out = []
    for it in best.values():
        s, parts = it["score"], it.pop("breakdown")
        del it["key"]
        weak_but_old = parts["phrases"] >= OLD_WEAK[0] and parts["age"] >= OLD_WEAK[1]
        if parts["phrases"] < MIN_SCORE and not weak_but_old:
            continue
        text = it.pop("raw")
        text = text if show_names else mask_people(text)
        text = text if uncensored else censor(text)
        it["text"] = text[:240]
        it["phrases"] = [p if uncensored else censor(p) for p in it["phrases"]]
        it["score"], it["breakdown"] = s, parts
        it["risk"] = bool(RISKY & set(it["categories"]))
        it["actions"] = [ACTIONS[c] for c in it["categories"] if c in ACTIONS]
        out.append(it)
    out.sort(key=lambda x: (-x["score"], -(x["age_days"] or 0), x["file"], x["line"]))
    by_cat = {c: sum(1 for it in out if c in it["categories"]) for c in CATEGORIES}
    aged = [it["age_days"] for it in out if it["age_days"] is not None]
    return {"path": os.path.abspath(root) if show_names else os.path.basename(os.path.abspath(root)),
            "git": in_git, "files_scanned": scanned, "total": len(out), "verdict": verdict(len(out)),
            "by_category": by_cat, "risky": sum(1 for it in out if it["risk"]),
            "oldest_days": max(aged) if aged else None, "censored": not uncensored, "names_shown": show_names,
            "formula": "score = strongest phrase weight per category, summed + 1 per extra category "
                       "+ 1 if shouting + 1 per full year since last change (max %d); listed when phrase "
                       "points are %d+, or %d+ and %d+ years old" % (AGE_CAP, MIN_SCORE, OLD_WEAK[0], OLD_WEAK[1]),
            "confessions": out}


def verdict(n):
    return [v for lo, v in VERDICTS if n >= lo][-1]


def age_text(days):
    if days is None:
        return "undated"
    if days < 31:
        return "%dd old" % days
    if days < 365:
        return "%dmo old" % (days // 30)
    y = days / 365.25
    return ("%.1fy old" % y).replace(".0y", "y")


def report(data, top=10):
    out = ["CODE CONFESSIONS BOOTH", "=" * 22,
           "%d confession(s) in %d files. %s" % (data["total"], data["files_scanned"], data["verdict"])]
    if not data["git"]:
        out.append("not a git repository: confessions are undated, so no age points")
    for i, it in enumerate(data["confessions"][:top], 1):
        who = "  by %s" % it["author"] if it.get("author") else ""
        copies = "  (x%d)" % it["copies"] if it["copies"] > 1 else ""
        out += ["", "#%d  score %d  [%s]  %s:%d  %s%s%s" % (
            i, it["score"], ", ".join(it["categories"]), it["file"], it["line"], age_text(it["age_days"]),
            who, copies), '    "%s"' % it["text"]]
        b = it["breakdown"]
        out.append("    = phrases %d + variety %d + shout %d + age %d%s" % (
            b["phrases"], b["variety"], b["shout"], b["age"], "   RISK" if it["risk"] else ""))
    if data["total"] > top:
        out.append("\n... and %d more (--top N or --json)" % (data["total"] - top))
    if data["total"]:
        out += ["", "by category: " + ", ".join("%s %d" % (c, n) for c, n in data["by_category"].items() if n),
                "risky (warning, bewildered, hack, temporary): %d" % data["risky"]]
    out += ["", data["formula"] + ". Weights are heuristics."]
    return "\n".join(out) + "\n"


def markdown(data, top=10):
    out = ["# Code confessions", "", "**%d confession(s)** in %d files. %s" % (
        data["total"], data["files_scanned"], data["verdict"]), ""]
    if data["confessions"]:
        out += ["| # | Score | Age | Where | Confession | Risk |", "|---:|---:|---|---|---|---|"]
        for i, it in enumerate(data["confessions"][:top], 1):
            q = it["text"].replace("|", "\\|")
            out.append("| %d | %d | %s | `%s:%d` | %s | %s |" % (
                i, it["score"], age_text(it["age_days"]), it["file"], it["line"], q, "yes" if it["risk"] else ""))
    out += ["", data["formula"] + ". Weights are heuristics."]
    return "\n".join(out) + "\n"


# --- card (helpers follow roast-my-code's card) ----------------------------------------------
CREDIT = "made with github.com/milad-ahmd/agent-skills"
THEMES = {"dark": dict(bg="#111318", panel="#1c1f27", fg="#f4f4f5", muted="#a1a1aa", accent="#a78bfa"),
          "light": dict(bg="#ffffff", panel="#f4f4f5", fg="#18181b", muted="#52525b", accent="#6d28d9")}
CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")


def wrap(text, width, lines):
    rows, cur = [], ""
    for w in text.split():
        if cur and len(cur) + 1 + len(w) > width:
            rows.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip()
    rows.append(cur)
    if len(rows) > lines:
        rows = rows[:lines]
        rows[-1] = rows[-1][:width - 3].rstrip() + "..."
    return [r[:width] for r in rows]


def svg_card(data, theme="dark", square=False, show_names=False, credit=True):
    """Top quotes (as censored/masked in data), their age and score. File names only with show_names."""
    t = THEMES[theme]
    W, H = (1080, 1080) if square else (1200, 630)
    el = ['<rect width="%d" height="%d" fill="%s"/>' % (W, H, t["bg"]),
          '<rect x="0" y="0" width="12" height="%d" fill="%s"/>' % (H, t["accent"])]

    def text(x, y, body, size, color, weight="400", anchor="start"):
        el.append('<text x="%d" y="%d" font-size="%d" font-weight="%s" fill="%s" text-anchor="%s">%s</text>'
                  % (x, y, size, weight, color, anchor, escape(CTRL.sub("", body))))

    text(60, 72, "CODE CONFESSIONS", 24, t["accent"], "700")
    text(60, 165 if not square else 200, "%d confession%s" % (data["total"], "" if data["total"] == 1 else "s"),
         72 if not square else 96, t["fg"], "800")
    text(60, 212 if not square else 255, data["verdict"][:70], 26, t["accent"], "700")
    width, y, h, row = (78, 240, 96, 26) if not square else (70, 300, 120, 30)
    items = data["confessions"][:3 if not square else 5]
    if not items:
        text(60, y + 50, "Not one sorry, dragon or prayer. Who raised you?", 30, t["fg"], "700")
    for i, it in enumerate(items):
        el.append('<rect x="60" y="%d" width="%d" height="%d" rx="10" fill="%s"/>' % (y, W - 120, h, t["panel"]))
        text(84, y + 40, "%d" % (i + 1), 30, t["accent"], "800")
        for j, part in enumerate(wrap("“%s”" % it["text"], width, 2)):
            text(130, y + 34 + j * row, part, 21 if not square else 23, t["fg"])
        meta = "score %d  ·  %s" % (it["score"], age_text(it["age_days"]))
        if show_names:
            meta += "  ·  %s" % os.path.basename(it["file"])
        text(130, y + h - 14, meta, 16, t["muted"])
        y += h + 10
    oldest = data["oldest_days"]
    foot = "oldest confession: %s" % age_text(oldest).replace(" old", "") if oldest is not None else "undated (no git)"
    text(60, H - 56, foot, 22, t["fg"], "700")
    text(60, H - 22, "%d files scanned  ·  %d risky  ·  %s" % (
        data["files_scanned"], data["risky"], ", ".join("%s %d" % (c, n) for c, n in data["by_category"].items()
                                                        if n)[:70]), 18, t["muted"])
    if credit:
        text(W - 40, 44, CREDIT, 16, t["muted"], anchor="end")
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" '
            'font-family="Inter, \'Helvetica Neue\', Arial, sans-serif">\n<title>%s</title>\n%s\n</svg>\n'
            % (W, H, W, H, escape("Code confessions: %d" % data["total"]), "\n".join(el)))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog="Exit codes: 0 booth printed, 1 SVG could not be written, 2 nothing to scan")
    p.add_argument("path", nargs="?", default=".")
    p.add_argument("--top", type=int, default=10)
    p.add_argument("--exclude", action="append", default=[])
    p.add_argument("--uncensored", action="store_true", help="print profanity as written")
    p.add_argument("--show-names", action="store_true", help="show authors, handles and file names")
    fmt = p.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true")
    fmt.add_argument("--md", action="store_true")
    p.add_argument("--svg")
    p.add_argument("--square", action="store_true", help="1080x1080 card instead of 1200x630")
    p.add_argument("--theme", choices=sorted(THEMES), default="dark")
    p.add_argument("--no-credit", action="store_true", help="leave the \"made with agent-skills\" line off the card")
    a = p.parse_args(argv)
    if not os.path.exists(a.path):
        print("confessions: no such file or directory: %s" % a.path, file=sys.stderr)
        return 2
    data = find(a.path, a.exclude, show_names=a.show_names, uncensored=a.uncensored)
    if not data["files_scanned"]:
        print("confessions: no files with a known comment syntax under %s" % a.path, file=sys.stderr)
        return 2
    if a.svg:
        try:
            with open(a.svg, "w", encoding="utf-8") as fh:
                fh.write(svg_card(data, a.theme, a.square, a.show_names, not a.no_credit))
        except OSError as e:
            print("could not write %s: %s" % (a.svg, e), file=sys.stderr)
            return 1
    if a.json:
        print(json.dumps(data, indent=2))
    else:
        sys.stdout.write(markdown(data, a.top) if a.md else report(data, a.top))
        if a.svg:
            print("\ncard written to " + a.svg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
