#!/usr/bin/env python3
"""Find spelling mistakes in a repo where they hurt: user-facing strings, docs, identifiers and
comments. Ranks them by visibility, names the most repeated one, prints a fix plan, and with --fix
corrects only prose (markdown, comments, i18n values). Stdlib only, offline.

Usage: python3 typo_hunt.py [PATH] [--json | --md] [--fix] [--exclude GLOB ...] [--top N]
                            [--svg card.svg [--square] [--theme dark|light] [--no-credit] [--show-paths]]
  PATH            repository, folder or file to scan (default: current directory)
  --json / --md   machine-readable JSON, or a markdown report, on stdout
  --fix           apply the safe fixes: markdown/rst prose, code comments, i18n values. Never renames
                  identifiers and never edits string literals in source code (tests may assert them)
  --exclude GLOB  skip paths matching GLOB (repeatable), e.g. 'docs/legacy/*'
  --top N         typos listed in the text report (default 15; --json always lists all)
  --svg FILE      also write a shareable 1200x630 card (--square: 1080x1080): counts and dictionary
                  words only, no file paths unless --show-paths, never a line of your code
  --no-credit     leave the "made with agent-skills" line off the card

Only words in the bundled dictionary (misspellings.tsv, misspelling -> correction) are reported, so
every finding has one known correction. Words listed in .typo-hunter-allow at the scan root are
skipped. Where a word sits decides its visibility:
  ui 4          i18n values, string literals in source, text in HTML/JSX/Vue templates
                (strings in test files rank as comments: test names are not UI)
  docs 3        markdown and rst prose (code fences, inline code and link targets are skipped)
  identifier 2  a part of a camelCase/snake_case name (`recieveData` -> `recieve`); i18n keys
  comment 1     code comments and Python docstrings
Headline count: every prose occurrence counts once; a misspelled identifier counts once however many
times it is referenced (the references are listed with the rename).

Exit codes: 0 report printed (even if clean) · 1 the SVG could not be written · 2 path missing or no
scannable files
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
from xml.sax.saxutils import escape

HERE = os.path.dirname(os.path.abspath(__file__))
DICT_FILE = os.path.join(HERE, "misspellings.tsv")
ALLOW_FILE = ".typo-hunter-allow"
GIT_ENV = dict(os.environ, LC_ALL="C", LANG="C", GIT_TERMINAL_PROMPT="0", GIT_PAGER="cat")
MAX_BYTES = 2 * 1024 * 1024
WEIGHT = {"ui": 4, "docs": 3, "identifier": 2, "comment": 1}
KINDS = ["ui", "docs", "identifier", "comment"]
MIN_IDENT_PART = 4   # dictionary words shorter than this ("teh") only count in prose

# --- languages (comment splitter adapted from code-confessions; skills are self-contained) -----
C_STR = ['"""', "`", '"', "'"]
FAMILIES = {
    "hash": (["#"], [], ['"""', "'''", '"', "'"]),
    "c": (["//"], [("/*", "*/")], C_STR),
    "rust": (["//"], [("/*", "*/")], ['"']),
    "php": (["//", "#"], [("/*", "*/")], ['"', "'"]),
    "sql": (["--"], [("/*", "*/")], ["'", '"']),
    "lua": (["--"], [("--[[", "]]")], ['"', "'"]),
    "haskell": (["--"], [("{-", "-}")], ['"']),
    "html": ([], [("<!--", "-->")], ['"']),
    "vue": (["//"], [("<!--", "-->"), ("/*", "*/")], ["`", '"']),
}
MULTILINE_STRINGS = {'"""', "'''", "`"}
EXT = {}
for _fam, _exts in {
    "hash": "py pyi pyx rb rake sh bash zsh fish ksh pl pm r yaml yml toml cfg conf ini tf tfvars hcl nim ex "
            "exs jl cmake ps1 psm1 nix coffee mk properties bzl star gemspec dockerfile",
    "c": "c h cc cpp cxx hpp hh hxx m mm cs java kt kts scala sc go swift js jsx mjs cjs ts tsx mts cts "
         "dart groovy gradle proto sol zig css scss sass less fs fsx v d",
    "rust": "rs", "php": "php", "sql": "sql", "lua": "lua", "haskell": "hs elm",
    "html": "html htm xhtml", "vue": "vue svelte astro",
}.items():
    for _e in _exts.split():
        EXT[_e] = _fam
NAMES = {"makefile": "hash", "gnumakefile": "hash", "dockerfile": "hash", "containerfile": "hash",
         "rakefile": "hash", "gemfile": "hash", "cmakelists.txt": "hash", "jenkinsfile": "c",
         "vagrantfile": "hash", "procfile": "hash"}
PROSE_EXT = {"md", "markdown", "mdx", "rst"}
MARKUP_EXT = {"html", "htm", "xhtml", "vue", "svelte", "astro", "jsx", "tsx"}
CONFIG_EXT = {"yaml", "yml", "toml", "cfg", "conf", "ini", "properties", "tf", "tfvars", "hcl"}  # comments only
I18N_DIRS = {"locales", "locale", "i18n", "l10n", "lang", "langs", "languages", "translations", "translation",
             "messages", "intl", "strings"}
LANGS = set("en ar bg bn ca cs da de el es et eu fa fi fr ga gl he hi hr hu hy id is it ja ka kk ko lt lv mk "
            "ms mt nb nl nn no pl pt ro ru sk sl sq sr sv sw ta th tl tr uk ur uz vi zh".split())
LOCALE = re.compile(r"([a-z]{2})(?:[-_][a-z0-9]{2,4})?")
LOOSE_LOCALE = re.compile(r"([a-z]{2,3})(?:[-_][a-z0-9]{2,4})*")

SKIP_DIRS = {"node_modules", "vendor", "vendored", "third_party", "third-party", "thirdparty", "dist", "build",
             "out", "target", "coverage", "bower_components", "Pods", "Carthage", "site-packages", "venv", "env",
             "__pycache__", "generated", "__generated__", "__snapshots__", "external", "fixtures", "__fixtures__", "testdata"}
LOCKFILES = {"package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock",
             "Cargo.lock", "poetry.lock", "uv.lock", "Pipfile.lock", "Gemfile.lock", "composer.lock",
             "go.sum", "flake.lock", "mix.lock", "pubspec.lock", "Podfile.lock", "packages.lock.json"}
GENERATED_NAME = re.compile(r"(\.min\.(js|css)|\.map|_pb2(_grpc)?\.py|\.pb\.go|\.pb\.(cc|h)|\.g\.dart|"
                            r"\.generated\.\w+|\.designer\.cs|\.lock|\.d\.ts)$", re.I)
GENERATED_HEADER = re.compile(r"@generated|DO NOT EDIT|<auto-generated|^\W*(this file (is|was) )?"
                              r"(auto-?generated|generated (by|from))\b", re.I)

# --- what is not prose: blanked to spaces (same length) so every finding keeps its exact column --
JUNK = re.compile("|".join([
    r"\b[a-zA-Z][\w+.-]*://\S+", r"\bwww\.\S+",                       # URLs
    r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+",                                  # e-mails
    r"(`+)[^`\n]*?\1",                                                # code spans
    r"\{\{.*?\}\}|%\{[^}]*\}|\$\{[^}]*\}|\{[^{}\s]*\}|%\(\w+\)\w",    # placeholders
    r"\\u[0-9a-fA-F]{4}|\\x[0-9a-fA-F]{2}|\\.",                       # escape sequences
    r"(?<![\w@])@[\w-]+",                                             # @handles, decorators
    r"(?<!\S)--?[A-Za-z]\S*",                                         # CLI flags
    r"\S*[0-9_/\\=<>{}$|~^]\S*",                                      # hashes, base64, paths, names, code
    r"\S*\w\(\S*", r"\S*[A-Za-z]\.[A-Za-z]\S*",                       # calls, dotted names
]))
WORD = re.compile(r"[A-Za-z]+")
PART = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+")
IDENT = re.compile(r"(?<![\w$])[A-Za-z_$][\w$]*")
TEXT_INNER = re.compile(r">([^<>{}]+)<")
CODEY = re.compile(r"[=;(){}\[\]&|]")
FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})\s*([\w+-]*)")
PROSE_FENCES = {"text", "txt", "markdown", "md", "plain", "plaintext", "prose"}
MD_MASK = re.compile(r"<!--|-->|<[^>\n]*>|\]\([^)\n]*\)|^\s*\[[^\]\n]+\]:\s*\S+.*$")
JS_IMPORT = re.compile(r"""\bfrom\s+['"]([^'"]+)['"]|\brequire\(\s*['"]([^'"]+)['"]""")
PY_IMPORT = re.compile(r"^\s*(?:from\s+([\w.]+)\s+import\b|import\s+([\w.]+))")
TEST_FILE = re.compile(r"(^|/)(tests?|spec|specs|__tests__|e2e)/|[._-](test|spec)\.\w+$|(^|/)test_[^/]*\.py$")
VERDICTS = [(0, "Spotless. Your English teacher would be proud."),
            (1, "A few slips. Spell check would like a word."),
            (10, "The dictionary has noticed."),
            (30, "The dictionary has filed a complaint."),
            (100, "Misspelling is now the house style.")]


def load_dictionary(path=DICT_FILE):
    words = {}
    with open(path, encoding="utf-8") as fh:
        for row in fh:
            row = row.strip()
            if row and not row.startswith("#"):
                wrong, right = row.split("\t")
                words[wrong] = right
    return words


DICTIONARY = load_dictionary()


def load_allow(base):
    words = set()
    try:
        with open(os.path.join(base, ALLOW_FILE), encoding="utf-8") as fh:
            for row in fh:
                words.update(w.lower() for w in row.split("#", 1)[0].split())
    except OSError:
        pass
    return words


def lookup(word, allow=frozenset(), dictionary=None):
    """Correction (lowercase) for a misspelled word, or None. Handles a plain plural 's'."""
    d = DICTIONARY if dictionary is None else dictionary
    lw = word.lower()
    if lw in allow:
        return None
    if lw in d:
        return d[lw]
    if lw.endswith("s") and len(lw) > 5 and lw[:-1] in d and lw[:-1] not in allow:
        return d[lw[:-1]] + "s"
    return None


def match_case(found, right):
    """recieve->receive, Recieve->Receive, RECIEVE->RECEIVE."""
    if len(found) > 1 and found.isupper():
        return right.upper()
    if found[:1].isupper():
        return right[:1].upper() + right[1:]
    return right


def plain(word):
    return word.islower() or word.isupper() or (word[:1].isupper() and word[1:].islower())


def blank(text, rx=JUNK):
    return rx.sub(lambda m: " " * len(m.group(0)), text)


# --- files ---------------------------------------------------------------------------------------
def ext_of(rel):
    base = os.path.basename(rel).lower()
    return base.rsplit(".", 1)[-1] if "." in base else ""


def family_for(rel):
    base = os.path.basename(rel).lower()
    if base in NAMES:
        return NAMES[base]
    if base.startswith("dockerfile") or base.startswith("containerfile"):
        return "hash"
    return EXT.get(ext_of(rel))


def locale_of(rel, dirs=True, loose=False):
    """Language code named by the file stem (fr.json, messages_de.yml, README.es.md) or a folder.
    loose=True (i18n files) accepts any 2-3 letter code (ia, lad, nan-TW), not only LANGS."""
    parts = rel.lower().split("/")
    stem = parts[-1].rsplit(".", 1)[0]
    cands = [stem, stem.split(".")[-1], re.split(r"[_.]", stem)[-1]] + (parts[:-1] if dirs else [])
    for c in cands:
        m = (LOOSE_LOCALE if loose else LOCALE).fullmatch(c)
        if m and (loose or m.group(1) in LANGS):
            return m.group(1)
    return None


def is_i18n(rel):
    return any(p.lower() in I18N_DIRS for p in rel.split("/")[:-1]) or locale_of(rel, dirs=False) is not None


def mode_for(rel):
    ext = ext_of(rel)
    if ext in PROSE_EXT:
        return "prose"
    if ext in ("json", "yaml", "yml") and is_i18n(rel):
        return "i18n"
    return "code" if family_for(rel) else None


def skipped(rel, excludes=()):
    parts = rel.split("/")
    if any(p in SKIP_DIRS or p.endswith(".egg-info") or (p.startswith(".") and p not in (".", ".."))
           for p in parts[:-1]):
        return True
    name = parts[-1]
    mode = mode_for(rel)
    if name in LOCKFILES or GENERATED_NAME.search(name) or mode is None:
        return True
    if mode in ("prose", "i18n") and locale_of(rel, loose=mode == "i18n") not in (None, "en"):
        return True   # other languages: words like `existant` are correct there
    return any(fnmatch.fnmatch(rel, g) or fnmatch.fnmatch(name, g) for g in excludes)


def list_files(root):
    """Paths relative to root. Uses git ls-files inside a repo (respects .gitignore), else os.walk."""
    if os.path.isfile(root):
        return [os.path.basename(root)], os.path.dirname(os.path.abspath(root)), False
    try:
        r = subprocess.run(["git", "-C", root, "ls-files", "-co", "--exclude-standard", "-z"], env=GIT_ENV,
                           capture_output=True, text=True, errors="replace")
        files = sorted(p for p in r.stdout.split("\0") if p) if r.returncode == 0 else []
        if files:
            return files, root, True
    except OSError:
        pass
    paths = []
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x not in SKIP_DIRS)
        paths += [os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/") for f in sorted(files)]
    return paths, root, False


def read_text(full, mode):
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
    if mode != "prose" and head and sum(len(h) for h in head) / len(head) > 300:
        return None   # minified
    return text


# --- extraction: each yields (line_no, start, end, kind, fixable, prose) regions of one line ------
def split_spans(line, fam, state):
    """Split one line into ("comment"|"string"|"code", start, end, delimiter) spans. state carries an
    open block comment or multi-line string into the next line."""
    line_starts, blocks, strings = FAMILIES[fam]
    spans, i, n, code_from = [], 0, len(line), None

    def flush(upto):
        if code_from is not None and upto > code_from:
            spans.append(("code", code_from, upto, ""))

    while i < n:
        if state:
            kind, end = state
            if kind == "block":
                j = line.find(end, i)
                if j < 0:
                    spans.append(("comment", i, n, ""))
                    return spans, state
                spans.append(("comment", i, j, ""))
                i, state = j + len(end), None
                continue
            j = i
            while j < n and not line.startswith(end, j):
                j += 2 if line[j] == "\\" else 1
            if j >= n:
                spans.append(("string", i, n, end))
                return spans, state if end in MULTILINE_STRINGS else None
            spans.append(("string", i, j, end))
            i, state = j + len(end), None
            continue
        hit = next((b for b in blocks if line.startswith(b[0], i)), None)
        lc = None if hit else next((s for s in line_starts if line.startswith(s, i)), None)
        q = None if hit or lc else next((s for s in strings if line.startswith(s, i)), None)
        if hit or lc or q:
            flush(i)
            code_from = None
        if hit:
            state, i = ("block", hit[1]), i + len(hit[0])
        elif lc:
            spans.append(("comment", i + len(lc), n, ""))
            return spans, None
        elif q:
            state, i = ("str", q), i + len(q)
        else:
            if code_from is None:
                code_from = i
            i += 1
    flush(n)
    if state and state[0] == "str" and state[1] not in MULTILINE_STRINGS:
        state = None
    return spans, state


def text_nodes(line, s, e):
    """Template text inside a code span of an HTML/JSX/Vue line: (start, end) pairs."""
    seg, out = line[s:e], []
    for m in TEXT_INNER.finditer(seg):
        if not CODEY.search(m.group(1)) and re.search(r"[A-Za-z]", m.group(1)):
            out.append((s + m.start(1), s + m.end(1)))
    if not out:   # a text line inside a multi-line element
        m = re.fullmatch(r"([^<>]*?)(<.*)?", seg)
        head = m.group(1) if m else ""
        m2 = re.search(r">([^<>]*)$", seg)
        for a, b in ((s, s + len(head)),) + (((s + m2.start(1), s + m2.end(1)),) if m2 else ()):
            t = line[a:b]
            if len(t.split()) >= 2 and not CODEY.search(t) and re.search(r"[A-Za-z]", t):
                out.append((a, b))
    return out


def code_regions(text, rel):
    """Yield (line_no, line, kind, start, end, fixable) prose regions and ("ident", ...) code regions."""
    fam, ext = family_for(rel), ext_of(rel)
    markup, config = ext in MARKUP_EXT, ext in CONFIG_EXT
    string_kind = "comment" if TEST_FILE.search(rel) else "ui"   # test names and asserts are not UI
    state = None
    for no, line in enumerate(text.split("\n"), 1):
        spans, state = split_spans(line, fam, state)
        for kind, s, e, delim in spans:
            if kind == "comment":
                yield no, line, "comment", s, e, True
            elif kind == "string":
                if config:
                    continue
                if delim in ('"""', "'''") and fam == "hash":
                    yield no, line, "comment", s, e, False   # docstring: documentation, but still a string
                else:
                    yield no, line, string_kind, s, e, False
            elif not config:
                nodes = text_nodes(line, s, e) if markup else []
                for a, b in nodes:
                    yield no, line, "ui", a, b, False
                if fam != "html":
                    cur = s
                    for a, b in nodes + [(e, e)]:
                        if a > cur:
                            yield no, line, "ident", cur, a, False
                        cur = max(cur, b)


def prose_regions(text, rel):
    ext, fence, front = ext_of(rel), None, False
    lines = text.split("\n")
    for no, line in enumerate(lines, 1):
        if no == 1 and line.strip() == "---" and ext != "rst":
            front = True
            continue
        if front:
            front = line.strip() not in ("---", "...")
            continue
        m = FENCE.match(line)
        if fence:
            if m and m.group(1)[0] == fence[0][0] and len(m.group(1)) >= len(fence[0]) and not m.group(2):
                fence = None
            elif fence[1] in PROSE_FENCES:
                yield no, line, "docs", 0, len(line), True
            continue
        if m:
            fence = (m.group(1), m.group(2).lower())
            continue
        if line.startswith("\t") or line.startswith("    ") and (ext == "rst" or not line.strip()[:1] in "-*+"):
            continue   # indented code block
        if ext == "rst" and line.lstrip().startswith(".."):
            continue
        yield no, blank(line, MD_MASK), "docs", 0, len(line), True


JSON_STR = re.compile(r'"((?:[^"\\\n]|\\.)*)"(\s*:)?')
YAML_KEY = re.compile(r"""^(\s*(?:-\s+)?)(["']?)([^\s:#"'][^:#"']*?)\2\s*:(?=\s|$)""")


def i18n_regions(text, rel):
    yaml = ext_of(rel) != "json"
    for no, line in enumerate(text.split("\n"), 1):
        if not yaml:
            for m in JSON_STR.finditer(line):
                key = bool(m.group(2))
                s, e = m.span(1)
                if key and " " not in m.group(1):
                    yield no, line, "ident", s, e, False
                else:
                    yield no, line, "ui", s, e, not key
            continue
        st = line.lstrip()
        if not st or st.startswith("#"):
            if st:
                yield no, line, "comment", line.index("#") + 1, len(line), True
            continue
        m = YAML_KEY.match(line)
        vs = 0
        if m:
            ks, ke = m.span(3)
            yield no, line, ("ui" if " " in m.group(3) else "ident"), ks, ke, False
            vs = m.end()
        elif st.startswith("- "):
            vs = line.index("- ") + 2
        rest = line[vs:]
        if rest.strip()[:1] not in ("'", '"') and " #" in rest:
            cut = vs + rest.index(" #")
            yield no, line, "comment", cut + 2, len(line), True
            rest_end = cut
        else:
            rest_end = len(line)
        if rest.strip() not in ("|", ">", "|-", ">-", ""):
            yield no, line, "ui", vs, rest_end, True


# --- finding typos -------------------------------------------------------------------------------
def prose_hits(line, s, e, allow):
    masked = blank(line[s:e])
    for m in WORD.finditer(masked):
        w = m.group(0)
        if not plain(w):
            continue
        right = lookup(w, allow)
        if right:
            yield s + m.start(), w, right


def ident_hits(line, s, e, allow, whole=False):
    """Typos inside names. whole=True treats the span as one name (an i18n key like form.adress)."""
    for m in ([re.match(r".*", line[s:e])] if whole else IDENT.finditer(line, s, e)):
        tok, start = m.group(0), (s if whole else m.start())
        for p in PART.finditer(tok):
            w = p.group(0)
            if len(w) < MIN_IDENT_PART:
                continue
            right = lookup(w, allow)
            if right:
                fixed = match_case(w, right)
                yield start + p.start(), w, right, tok, tok[:p.start()] + fixed + tok[p.end():]


def external_source(line, rel, local):
    """True if this line imports from a third-party package (so names on it are not yours)."""
    m = JS_IMPORT.search(line)
    if m:
        src = m.group(1) or m.group(2)
        return not src.startswith((".", "/", "@/", "~/", "#", "src/"))
    if rel.endswith((".py", ".pyi")):
        m = PY_IMPORT.match(line)
        if m:
            mod = m.group(1) or m.group(2)
            return not mod.startswith(".") and mod.split(".")[0] not in local
    return False


def hunt(root, excludes=()):
    paths, base, in_git = list_files(root)
    allow = load_allow(base)
    local = {os.path.splitext(seg)[0] for p in paths for seg in p.split("/")}
    scanned, found, external = 0, [], set()
    for rel in paths:
        if skipped(rel, excludes):
            continue
        mode = mode_for(rel)
        text = read_text(os.path.join(base, rel), mode)
        if text is None:
            continue
        scanned += 1
        lines = text.split("\n")
        regions = {"prose": prose_regions, "i18n": i18n_regions, "code": code_regions}[mode](text, rel)
        first = len(found)
        for no, line, kind, s, e, fixable in regions:
            context = lines[no - 1].strip()[:120]
            if kind == "ident":
                for col, w, right, tok, sugg in ident_hits(line, s, e, allow, whole=mode == "i18n"):
                    found.append(dict(file=rel, line=no, col=col, kind="identifier", found=w, word=w.lower(),
                                      fix=match_case(w, right), right=right, fixable=False,
                                      identifier=tok, suggested=sugg, context=context))
                    if mode == "code" and external_source(line, rel, local):
                        external.add(tok)
                continue
            for col, w, right in prose_hits(line, s, e, allow):
                found.append(dict(file=rel, line=no, col=col, kind=kind, found=w, word=w.lower(),
                                  fix=match_case(w, right), right=right, fixable=fixable, context=context))
        if mode == "code" and len(found) > first:   # multi-line `import {\n a,\n} from 'pkg'`
            start = None
            for no, line in enumerate(lines, 1):
                if re.match(r"^\s*import\s+(type\s+)?\{[^}]*$", line):
                    start = no
                elif start and "}" in line:
                    if external_source(line, rel, local):
                        external.update(f["identifier"] for f in found[first:]
                                        if f["kind"] == "identifier" and start <= f["line"] <= no)
                    start = None
    return summarize(found, external, root, scanned, in_git, base)


def summarize(found, external, root, scanned, in_git, base):
    idents = {}
    for f in found:
        if f["kind"] == "identifier":
            it = idents.setdefault(f["identifier"], dict(name=f["identifier"], suggested=f["suggested"],
                                                         word=f["word"], refs=0, files=set(),
                                                         external=False))
            it["refs"] += 1
            it["files"].add(f["file"])
    for name, it in idents.items():
        it["external"] = name in external
        it["files"] = len(it["files"])
    # names imported from a third-party package are not yours to rename: listed, never counted
    found = [f for f in found if not (f["kind"] == "identifier" and f["identifier"] in external)]
    groups = {}
    for f in found:
        g = groups.setdefault(f["word"], dict(word=f["word"], fix=f["right"], count=0, occurrences=0,
                                              kinds={}, fixable=0, locations=[], identifiers=[]))
        g["occurrences"] += 1
        g["fixable"] += f["fixable"]
        g["locations"].append({k: f[k] for k in ("file", "line", "col", "kind", "found", "fix", "fixable",
                                                 "context") if k in f})
        if f["kind"] == "identifier":
            g["locations"][-1]["identifier"] = f["identifier"]
            if f["identifier"] in [i["name"] for i in g["identifiers"]]:
                continue
            g["identifiers"].append(idents[f["identifier"]])
        g["count"] += 1
        g["kinds"][f["kind"]] = g["kinds"].get(f["kind"], 0) + 1
    for g in groups.values():
        g["tier"] = max(WEIGHT[k] for k in g["kinds"])
        g["visibility"] = [k for k in KINDS if k in g["kinds"]][0]
        for loc in g["locations"]:
            loc["col"] += 1
        g["identifiers"].sort(key=lambda i: (-i["refs"], i["name"]))
    typos = sorted(groups.values(), key=lambda g: (-g["tier"], -g["count"], g["word"]))
    total = sum(g["count"] for g in typos)
    worst = max(typos, key=lambda g: (g["count"], g["tier"]), default=None)
    by_kind = {k: sum(g["kinds"].get(k, 0) for g in typos) for k in KINDS}
    renames = sorted((i for i in idents.values() if not i["external"]), key=lambda i: (-i["refs"], i["name"]))
    ext = sorted((i for i in idents.values() if i["external"]), key=lambda i: (-i["refs"], i["name"]))
    fixable = [f for f in found if f["fixable"]]
    manual = [f for f in found if not f["fixable"] and f["kind"] != "identifier"]
    return {"path": os.path.basename(os.path.abspath(root)), "git": in_git, "files_scanned": scanned,
            "total": total, "distinct": len(typos), "verdict": verdict(total), "by_kind": by_kind,
            "worst": {"word": worst["word"], "fix": worst["fix"], "count": worst["count"]} if worst else None,
            "count_rule": "each prose occurrence counts once; a misspelled identifier counts once however "
                          "often it is referenced",
            "plan": {"safe_fixes": len(fixable), "safe_fix_files": len({f["file"] for f in fixable}),
                     "manual_strings": len(manual), "renames": renames, "external": ext},
            "typos": typos, "_found": found, "_base": base}


def verdict(n):
    return [v for lo, v in VERDICTS if n >= lo][-1]


# --- fixing ---------------------------------------------------------------------------------------
def apply_fixes(base, found):
    """Replace the fixable spans in place. Files that are not strict UTF-8 are left alone; every byte
    outside a fixed span stays as it was (line endings, BOM, final newline)."""
    by_file, fixed, files, skipped_files = {}, 0, 0, []
    for f in found:
        if f["fixable"]:
            by_file.setdefault(f["file"], []).append(f)
    for rel, items in sorted(by_file.items()):
        full = os.path.join(base, rel)
        try:
            with open(full, "rb") as fh:
                text = fh.read().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            skipped_files.append(rel)
            continue
        lines, n = text.split("\n"), 0
        for f in sorted(items, key=lambda x: (x["line"], -x["col"])):
            ln, col, w = lines[f["line"] - 1], f["col"], f["found"]
            if ln[col:col + len(w)] == w:
                lines[f["line"] - 1] = ln[:col] + f["fix"] + ln[col + len(w):]
                n += 1
        if n:
            with open(full, "wb") as fh:
                fh.write("\n".join(lines).encode("utf-8"))
            fixed, files = fixed + n, files + 1
    return {"typos": fixed, "files": files, "skipped_files": skipped_files}


# --- output -------------------------------------------------------------------------------------
def kinds_text(g):
    return ", ".join("%s %d" % (k, g["kinds"][k]) for k in KINDS if k in g["kinds"])


def plan_lines(data):
    p, out = data["plan"], []
    out.append("1. --fix: %d safe prose fix(es) in %d file(s) (markdown, comments, i18n values)"
               % (p["safe_fixes"], p["safe_fix_files"]))
    out.append("2. by hand: %d in string literals or docstrings (a test or snapshot may assert the text)"
               % p["manual_strings"])
    if p["renames"]:
        out.append("3. rename carefully, with approval (never automatic):")
        for r in p["renames"][:10]:
            out.append("   %s -> %s  (%d ref%s in %d file%s)" % (
                r["name"], r["suggested"], r["refs"], "" if r["refs"] == 1 else "s", r["files"],
                "" if r["files"] == 1 else "s"))
        if len(p["renames"]) > 10:
            out.append("   ... and %d more (--json)" % (len(p["renames"]) - 10))
    else:
        out.append("3. renames: none")
    if p["external"]:
        out.append("not counted, imported from a package you do not own: " + ", ".join(
            "%s (%d ref%s)" % (r["name"], r["refs"], "" if r["refs"] == 1 else "s") for r in p["external"][:5]))
    return out


def report(data, top=15):
    w = data["worst"]
    out = ["TYPO HUNTER", "=" * 11, "%d typo%s (%d distinct) in %d files.%s %s" % (
        data["total"], "" if data["total"] == 1 else "s", data["distinct"], data["files_scanned"],
        "  Worst: '%s' x%d." % (w["word"], w["count"]) if w else "", data["verdict"])]
    if data["total"]:
        out.append("where: " + ", ".join("%s %d" % (k, n) for k, n in data["by_kind"].items() if n))
    for i, g in enumerate(data["typos"][:top], 1):
        out += ["", "#%d  %s -> %s  x%d  [%s]" % (i, g["word"], g["fix"], g["count"], kinds_text(g))]
        shown = set()
        for loc in g["locations"]:
            key = loc.get("identifier") or (loc["file"], loc["line"], loc["col"])
            if key in shown:
                continue
            shown.add(key)
            if len(shown) > 4:
                out.append("    ...")
                break
            out.append("    %s:%d  %-10s  %s" % (loc["file"], loc["line"], loc["kind"],
                                                loc.get("identifier") or loc["context"][:70]))
    if len(data["typos"]) > top:
        out.append("\n... and %d more (--top N or --json)" % (len(data["typos"]) - top))
    if data["total"] or data["plan"]["external"]:
        out += ["", "FIX PLAN"] + plan_lines(data)
    out += ["", "Count rule: " + data["count_rule"] + ". Visibility: ui > docs > identifier > comment."]
    return "\n".join(out) + "\n"


def markdown(data, top=15):
    w = data["worst"]
    out = ["# Typo hunt", "", "**%d typo(s)** (%d distinct) in %d files.%s %s" % (
        data["total"], data["distinct"], data["files_scanned"],
        " Worst: `%s` x%d." % (w["word"], w["count"]) if w else "", data["verdict"]), ""]
    if data["typos"]:
        out += ["| # | Typo | Fix | Count | Where | First seen |", "|---:|---|---|---:|---|---|"]
        for i, g in enumerate(data["typos"][:top], 1):
            loc = g["locations"][0]
            out.append("| %d | `%s` | `%s` | %d | %s | `%s:%d` |" % (
                i, g["word"], g["fix"], g["count"], kinds_text(g), loc["file"], loc["line"]))
        out += ["", "## Fix plan", ""] + plan_lines(data)
    out += ["", "Count rule: " + data["count_rule"] + "."]
    return "\n".join(out) + "\n"


def public(data):
    return {k: v for k, v in data.items() if not k.startswith("_")}


# --- card (helpers follow roast-my-code's card) ----------------------------------------------
CREDIT = "made with github.com/milad-ahmd/agent-skills"
THEMES = {"dark": dict(bg="#111318", panel="#1c1f27", fg="#f4f4f5", muted="#a1a1aa", accent="#f87171"),
          "light": dict(bg="#ffffff", panel="#f4f4f5", fg="#18181b", muted="#52525b", accent="#b91c1c")}
CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def svg_card(data, theme="dark", square=False, show_paths=False, credit=True):
    """Counts and dictionary words only. A file name appears only with show_paths."""
    t = THEMES[theme]
    W, H = (1080, 1080) if square else (1200, 630)
    el = ['<rect width="%d" height="%d" fill="%s"/>' % (W, H, t["bg"]),
          '<rect x="0" y="0" width="12" height="%d" fill="%s"/>' % (H, t["accent"])]

    def text(x, y, body, size, color, weight="400", anchor="start"):
        el.append('<text x="%d" y="%d" font-size="%d" font-weight="%s" fill="%s" text-anchor="%s">%s</text>'
                  % (x, y, size, weight, color, anchor, escape(CTRL.sub("", body))))

    text(60, 72, "TYPO HUNTER", 24, t["accent"], "700")
    text(60, 165 if not square else 200, "%d typo%s" % (data["total"], "" if data["total"] == 1 else "s"),
         72 if not square else 96, t["fg"], "800")
    w = data["worst"]
    sub = "worst: '%s' \u00d7%d" % (w["word"], w["count"]) if w else data["verdict"]
    text(60, 212 if not square else 255, sub[:60], 28, t["accent"], "700")
    y, h = (240, 96) if not square else (300, 120)
    items = data["typos"][:3 if not square else 5]
    if not items:
        text(60, y + 50, "Not one 'recieve' in the whole repo. Suspicious.", 30, t["fg"], "700")
    for i, g in enumerate(items):
        el.append('<rect x="60" y="%d" width="%d" height="%d" rx="10" fill="%s"/>' % (y, W - 120, h, t["panel"]))
        text(84, y + 46, "%d" % (i + 1), 30, t["accent"], "800")
        text(130, y + 44, "%s  \u2192  %s" % (g["word"], g["fix"]), 30 if not square else 34, t["fg"], "700")
        meta = "\u00d7%d  \u00b7  %s" % (g["count"], kinds_text(g))
        if show_paths:
            meta += "  \u00b7  %s" % os.path.basename(g["locations"][0]["file"])
        text(130, y + h - 16, meta[:90], 18, t["muted"])
        y += h + 10
    text(60, H - 56, data["verdict"][:70], 22, t["fg"], "700")
    p = data["plan"]
    text(60, H - 22, "%d files scanned  \u00b7  %d safe auto-fixes  \u00b7  %d rename%s to review" % (
        data["files_scanned"], p["safe_fixes"], len(p["renames"]), "" if len(p["renames"]) == 1 else "s"),
        18, t["muted"])
    if credit:
        text(W - 40, 44, CREDIT, 16, t["muted"], anchor="end")
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" '
            'font-family="Inter, \'Helvetica Neue\', Arial, sans-serif">\n<title>%s</title>\n%s\n</svg>\n'
            % (W, H, W, H, escape("Typo hunter: %d typos" % data["total"]), "\n".join(el)))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog="Exit codes: 0 report printed, 1 SVG could not be written, 2 nothing to scan")
    p.add_argument("path", nargs="?", default=".")
    fmt = p.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true")
    fmt.add_argument("--md", action="store_true")
    p.add_argument("--fix", action="store_true", help="apply safe prose fixes (never identifiers)")
    p.add_argument("--exclude", action="append", default=[])
    p.add_argument("--top", type=int, default=15)
    p.add_argument("--svg")
    p.add_argument("--square", action="store_true", help="1080x1080 card instead of 1200x630")
    p.add_argument("--theme", choices=sorted(THEMES), default="dark")
    p.add_argument("--no-credit", action="store_true", help="leave the \"made with agent-skills\" line off the card")
    p.add_argument("--show-paths", action="store_true", help="put file names on the card")
    a = p.parse_args(argv)
    if not os.path.exists(a.path):
        print("typo_hunt: no such file or directory: %s" % a.path, file=sys.stderr)
        return 2
    data = hunt(a.path, a.exclude)
    if not data["files_scanned"]:
        print("typo_hunt: no scannable files under %s" % a.path, file=sys.stderr)
        return 2
    if a.fix:
        data["fixed"] = apply_fixes(data["_base"], data["_found"])
    if a.svg:
        try:
            with open(a.svg, "w", encoding="utf-8") as fh:
                fh.write(svg_card(data, a.theme, a.square, a.show_paths, not a.no_credit))
        except OSError as e:
            print("could not write %s: %s" % (a.svg, e), file=sys.stderr)
            return 1
    if a.json:
        print(json.dumps(public(data), indent=2))
    else:
        sys.stdout.write(markdown(data, a.top) if a.md else report(data, a.top))
        if a.fix:
            fx = data["fixed"]
            print("\nfixed %d typo(s) in %d file(s)%s. Identifiers and source strings were not touched." % (
                fx["typos"], fx["files"], "; skipped (not UTF-8): " + ", ".join(fx["skipped_files"])
                if fx["skipped_files"] else ""))
        if a.svg:
            print("\ncard written to " + a.svg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
