#!/usr/bin/env python3
"""Audit agent instruction files (CLAUDE.md, AGENTS.md, GEMINI.md, .cursorrules, .cursor/rules/*.mdc,
.claude/rules/*.md, .github/copilot-instructions.md, .windsurfrules) for what wastes tokens or
confuses the agent. Stdlib only and read-only: it never edits, runs or imports what it reads.

Usage: python3 doctor_md.py [PATH ...] [--user] [--json] [--svg card.svg] [--theme dark|light]
                            [--no-credit] [--compare OLD] [--fail-below N] [--max-lines 200] [--max-tokens 3000]
  PATH            folders to search (default: .) or single files; node_modules, .git, venvs, build output skipped
  --user          also read ~/.claude/CLAUDE.md and ~/.claude/rules/*.md (ask the user first)
  --compare OLD   the same files before your edit (a file or folder): adds before/after tokens and score
  --svg FILE      write a 1200x630 "context diet" card: counts only, never file contents or paths
  --no-credit     leave the "made with agent-skills" line off the card
  --fail-below N  exit 1 when the score is below N (for CI)

Tokens are approximate: characters / 4, rounded up. Real tokenizers differ by roughly +-20%.
Every threshold and the score are heuristics; see references/sources.md for what is documented.

Exit codes: 0 report written · 1 score below --fail-below · 2 no instruction files found, or --svg not writable
"""
import argparse
import json
import math
import os
import re
import sys
from xml.sax.saxutils import escape

SKIP_DIRS = {"node_modules", ".git", ".hg", ".venv", "venv", "env", "__pycache__", "dist", "build", "out", ".next",
             ".nuxt", "vendor", "target", ".turbo", ".cache", "coverage", ".tox", ".mypy_cache", ".pytest_cache", "Pods"}
ROOT_NAMES = {"CLAUDE.md": "claude", "CLAUDE.local.md": "claude", "AGENTS.md": "agents", "GEMINI.md": "gemini",
              ".cursorrules": "cursor", ".windsurfrules": "windsurf"}
DOC_LINES = 200          # documented target for CLAUDE.md (code.claude.com/docs/en/memory)
IMPORT_HOPS = 4          # documented maximum import depth
IMPORT_EXT = r"(?:md|mdc|txt|json|ya?ml|toml|py|ts|tsx|js|jsx|mjs|sh|rb|go|rs|sql|css|html)"

# score weights (heuristic): points per finding x confidence; each kind capped so one noisy check can't sink the score
WEIGHT = {"secret": 15, "contradiction": 8, "too-long": 8, "import-cycle": 5, "dead-path": 4, "stale-version": 4,
          "duplicate": 3, "shouting": 3, "vague": 2, "orphan-file": 2, "default-behaviour": 1}
CONF = {"high": 1.0, "medium": 0.75, "low": 0.5}
KIND_CAP = 25
TOKEN_FREE, TOKEN_STEP, TOKEN_CAP = 2000, 500, 20


def tokens(chars):
    return math.ceil(chars / 4)


def read(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


# ------------------------------------------------------------------ discovery

def tool_of(path):
    base, norm = os.path.basename(path), path.replace(os.sep, "/")
    if base in ROOT_NAMES:
        return ROOT_NAMES[base]
    if norm.endswith(".github/copilot-instructions.md"):
        return "copilot"
    if "/.cursor/rules/" in norm and base.endswith(".mdc"):
        return "cursor"
    if "/.claude/rules/" in norm and base.endswith(".md"):
        return "claude"
    return None


def discover(root):
    found = []
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not (x.startswith(".") and x not in (".claude", ".cursor", ".github", "rules")))
        found += [os.path.join(d, f) for f in sorted(files) if tool_of(os.path.join(d, f))]
    return found


def frontmatter(text):
    m = re.match(r"^---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", text, re.S)
    if not m:
        return {}, 0
    fm = {}
    for line in m.group(1).splitlines():
        km = re.match(r"^([A-Za-z_-]+)\s*:\s*(.*)$", line)
        if km:
            fm[km.group(1)] = km.group(2).strip().strip("\"'")
        elif line.strip().startswith("- ") and fm:
            k = list(fm)[-1]
            fm[k] = (fm[k] + " " + line.strip()[2:]).strip()
    return fm, m.group(0).count("\n")


def load_mode(path, root, user_files):
    """'every turn' when the tool loads it at session start; 'on demand' when it loads only for matching work."""
    if path in user_files:
        return "every turn"
    fm, _ = frontmatter(read(path))
    rel = os.path.relpath(path, root).replace(os.sep, "/")
    if path.endswith(".mdc"):
        return "every turn" if fm.get("alwaysApply", "").lower() == "true" else "on demand"
    if "/.claude/rules/" in "/" + rel:
        return "on demand" if fm.get("paths") else "every turn"
    parent = os.path.dirname(rel)
    return "every turn" if parent in ("", ".claude", ".github") else "on demand"


# ------------------------------------------------------------------ text helpers

def strip_comments(text):
    """Block-level HTML comments are stripped by Claude Code before loading, so they cost nothing."""
    return re.sub(r"(?m)^[ \t]*<!--.*?-->[ \t]*\n?", "", text, flags=re.S)


def lines_outside_fences(text):
    """Yield (line_no, line, in_fence)."""
    fence = None
    for i, line in enumerate(text.splitlines(), 1):
        m = re.match(r"^\s*(```|~~~)", line)
        if m:
            fence = None if fence == m.group(1) else (fence or m.group(1))
            yield i, line, True
            continue
        yield i, line, fence is not None


STOP = set("a an the and or to of for in on with is are be it this that by from as at your you our we use using all any "
           "when if then so not no do don't does can should must always never only also before after into via".split())


def stem(w):
    for suf in ("ing", "ed", "es", "s"):
        if len(w) > len(suf) + 2 and w.endswith(suf):
            return w[:-len(suf)]
    return w


def content_words(s):
    return [stem(w) for w in re.findall(r"[a-z0-9][a-z0-9+#.-]*", s.lower().replace("`", "")) if w not in STOP]


def rules_of(text, fm_lines=0):
    """Instruction lines: list items and prose, not headings, tables, fences or comments."""
    out = []
    for i, line, fenced in lines_outside_fences(text):
        s = line.strip()
        if fenced or i <= fm_lines or not s or s.startswith(("#", "|", "<!--", ">", "---")):
            continue
        s = re.sub(r"^(?:[-*+]|\d+[.)])\s+(?:\[[ x]\]\s+)?", "", s)
        if len(s.split()) >= 3:
            out.append((i, s))
    return out


def snippet(s, n=70):
    s = re.sub(r"\s+", " ", s)
    return s if len(s) <= n else s[:n - 1] + "…"


# ------------------------------------------------------------------ secrets (masked; mirrors skills-doctor's shapes)

SECRET_SHAPES = [
    ("AWS access key id", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ("OpenAI/Anthropic key", r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}"),
    ("GitHub token", r"\b(?:gh[pousr]_[A-Za-z0-9]{36}|github_pat_\w{50,})"),
    ("Slack token", r"\bxox[baprs]-[\w-]{10,}"),
    ("Google API key", r"\bAIza[\w-]{35}"),
    ("Stripe live key", r"\b[rs]k_live_[0-9a-zA-Z]{24,}"),
    ("Private key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]
URL_CRED = re.compile(r"\b[a-z][a-z0-9+.-]{1,20}://[^\s:/@'\"]+:([^\s@/'\"]{3,})@")
ASSIGN = re.compile(r"(?i)(?<![\w`])(?:[A-Z0-9]+[_-])*(?:SECRET|PASSWORD|PASSWD|TOKEN|API_?KEY|ACCESS_KEY|PRIVATE_KEY)"
                    r"(?:[_-][A-Z0-9]+)*(?![\w`])[\"']?[ \t]*[:=][ \t]*[\"']?([^\s\"'#,;`]{8,})")
PLACEHOLDER = re.compile(r"(?i)^(<.*>|\$\{?.*|x{4,}.*|\*{3,}.*|changeme.*|your[_-].*|example.*|dummy.*|placeholder.*|redacted|"
                         r"password|pass|process\.env.*|os\.environ.*|env\(.*|getenv.*|\.\.\..*)$")


def mask(v):
    return v[:4] + "****"


def find_secrets(text):
    hits = []
    for i, line in enumerate(text.splitlines(), 1):
        for kind, rx in SECRET_SHAPES:
            hits += [(i, kind, mask(m.group(0))) for m in re.finditer(rx, line)]
        for m in URL_CRED.finditer(line):
            if not PLACEHOLDER.match(m.group(1)):
                hits.append((i, "credentials in URL", mask(m.group(0).split("://")[0] + "://")))
        for m in ASSIGN.finditer(line):
            v = m.group(1)
            if not (PLACEHOLDER.match(v) or re.search(r"[()\[\]{}\\]", v) or re.fullmatch(r"[A-Za-z_.]+", v)) \
                    and not any(h[0] == i for h in hits):
                hits.append((i, "secret assignment", mask(v)))
    return hits


# ------------------------------------------------------------------ imports

IMPORT_RX = re.compile(r"(?<![\w`@/])@((?:~|\.{1,2})?/?[\w.~/-]*?\.%s|(?:~|\.{1,2})/[\w.~/-]+)(?![\w/])" % IMPORT_EXT)


def imports_in(text):
    """@path imports outside code spans and fences (Claude Code skips those)."""
    out = []
    for i, line, fenced in lines_outside_fences(text):
        if fenced:
            continue
        out += [(i, m.group(1)) for m in IMPORT_RX.finditer(re.sub(r"`[^`]*`", "", line))]
    return out


def resolve_import(src, p):
    p = os.path.expanduser(p) if p.startswith("~") else p
    return os.path.normpath(p if os.path.isabs(p) else os.path.join(os.path.dirname(src), p))


def inside(path, roots):
    return any(os.path.commonpath([os.path.abspath(path), os.path.abspath(r)]) == os.path.abspath(r) for r in roots)


def walk_imports(path, allowed, findings, chain=(), depth=0):
    """Return {resolved_path: chars} for everything this file imports (recursively), recording problems."""
    got = {}
    if depth > IMPORT_HOPS:
        return got
    for ln, raw in imports_in(read(path)):
        tgt = resolve_import(path, raw)
        if not inside(tgt, allowed):
            findings.append(F("dead-path", path, ln, f"@{raw} is outside the scanned folders: not read (counted as 0)", "low", external=True))
            continue
        if not os.path.isfile(tgt):
            findings.append(F("dead-path", path, ln, f"@{raw} does not exist: the import loads nothing", "high"))
            continue
        if tgt in chain or tgt == path:
            findings.append(F("import-cycle", path, ln, f"@{raw} imports a file already in this import chain", "high"))
            continue
        if depth + 1 > IMPORT_HOPS:
            findings.append(F("dead-path", path, ln, f"@{raw} is more than {IMPORT_HOPS} hops deep: Claude Code stops there", "medium"))
            continue
        got[tgt] = len(strip_comments(read(tgt)))
        got.update(walk_imports(tgt, allowed, findings, chain + (path,), depth + 1))
    return got


# ------------------------------------------------------------------ findings

def F(kind, path, line, msg, confidence, **extra):
    return dict(kind=kind, file=path, line=line, msg=scrub(msg), confidence=confidence, **extra)


def scrub(msg):
    """Mask key-shaped text in any message, so quoting a rule or path never prints a secret."""
    for _, rx in SECRET_SHAPES:
        msg = re.sub(rx, lambda m: mask(m.group(0)), msg)
    msg = URL_CRED.sub(lambda m: m.group(0).replace(m.group(1), "****"), msg)
    return ASSIGN.sub(lambda m: m.group(0) if PLACEHOLDER.match(m.group(1)) else m.group(0).replace(m.group(1), mask(m.group(1))), msg)


PATH_RX = re.compile(r"`([^`\s]+)`")
PATH_EXT = re.compile(r"\.(?:md|mdc|json|ya?ml|toml|py|tsx?|jsx?|mjs|cjs|sh|rb|go|rs|sql|css|scss|html|lock|env|ini|cfg|txt|prisma|graphql|proto)$")
CREATE_WORDS = re.compile(r"(?i)\b(creat|generat|output|writes? (?:to|into)|will be|gitignor|ignored|never commit|do not commit|don't commit|not committed|legacy|uncommitted|on (?:each|the|your) (?:machine|server)|e\.g\.|example|such as|like `|new file|add a)")
PM_BUILTIN = set("install i add remove rm uninstall up update upgrade dlx exec x create init why outdated audit link unlink publish "
                 "pack list ls config store env info patch import rebuild prune dedupe global set version help login logout "
                 "bin root cache run test-only workspace workspaces -w --filter node".split())


def nearest(start, root, name):
    d = start
    while True:
        p = os.path.join(d, name)
        if os.path.isfile(p):
            return p
        if os.path.abspath(d) == os.path.abspath(root) or os.path.dirname(d) == d:
            return None
        d = os.path.dirname(d)


def scripts_of(pkg):
    try:
        return set((json.loads(read(pkg)).get("scripts") or {}).keys())
    except (ValueError, OSError, AttributeError):
        return None


def make_targets(mk):
    text = read(mk)
    if re.search(r"(?m)^-?include\s", text):
        return None  # targets may come from included files
    return set(re.findall(r"(?m)^([A-Za-z0-9_./-]+)\s*:(?!=)", text))


_INDEX = {}


def repo_index(root):
    """Every relative file and folder path under root (skip dirs excluded), so `modules/x` written relative to src/ still resolves."""
    if root not in _INDEX:
        idx = set()
        for d, dirs, files in os.walk(root):
            dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
            r = os.path.relpath(d, root).replace(os.sep, "/")
            idx.update(("" if r == "." else r + "/") + n for n in dirs + files)
        _INDEX[root] = idx
    return _INDEX[root]


def exists_somewhere(p, root):
    p = p.strip("/")
    return any(x == p or x.endswith("/" + p) for x in repo_index(root))


def check_paths(path, root, text):
    out, base = [], os.path.dirname(path)
    for i, line, fenced in lines_outside_fences(text):
        if not fenced and not CREATE_WORDS.search(line):
            found, missing = False, []
            for m in PATH_RX.finditer(line):
                p = re.sub(r"(?:::|#)[\w.()-]+$|:\d+(?::\d+)?$", "", m.group(1)).rstrip("/.,")
                segs = p.split("/")
                if re.match(r"^(?:node_modules|origin|upstream|feature|release|hotfix|bugfix)/", p) or any(x.isdigit() for x in segs) or (len(segs) > 1 and re.match(r"^\w+\.\w+$", segs[0]) and not PATH_EXT.search(segs[0])):
                    continue  # installed deps, git refs, ticket ids like A-1/2/3, Class.method/alt
                if ("=" in p or ("/" not in p and not PATH_EXT.search(p)) or re.search(r"[*?{}<>\[\]$|]|://|\.\.\.|path/to|^[-@~]|^\w+\(", p)
                        or p.startswith(("http", "www.", "/", ".")) or p.count(".") > 3 or len(p) < 4 or p.endswith((".example", ".sample"))):
                    continue  # leading / is usually a slash command or URL route; leading . is an extension or dotfile pattern
                cands = [os.path.join(base, p), os.path.join(root, p)]
                if any(os.path.exists(c) for c in cands) or exists_somewhere(p, root):
                    found = True
                else:
                    missing.append(p)
            if not (found and re.search(r"(?i)\bor\b", line)):  # "`a.tsx` or `b.tsx`": one existing alternative is enough
                out += [F("dead-path", path, i, f"`{p}` not found anywhere under the scan root", "medium") for p in missing]
        for m in re.finditer(r"(?<![\w-])(npm|pnpm|yarn|bun)\s+(?:run(?:-script)?\s+)?([A-Za-z0-9:_.-]+)", line):
            pm, name = m.group(1), m.group(2)
            explicit = bool(re.match(r"\S+\s+run", m.group(0)))
            if name in PM_BUILTIN or name.startswith("-") or (pm == "npm" and not explicit and name not in ("test", "start")):
                continue
            if re.search(r"--filter|\s-w\b|--workspace|\s-C\s|--prefix|\bcd\s", line):
                continue
            pkg = nearest(base, root, "package.json")
            names = scripts_of(pkg) if pkg else None
            if names is not None and name not in names and not (pm == "npm" and name == "start"):
                out.append(F("dead-path", path, i, f"`{m.group(0).strip()}`: no \"{name}\" script in {os.path.relpath(pkg, root)}", "high"))
        for m in re.finditer(r"(?<![\w-])make\s+([A-Za-z][\w.-]*)", line):
            mk = nearest(base, root, "Makefile")
            tg = make_targets(mk) if mk else None
            if tg is not None and m.group(1) not in tg and re.search(r"[`$]|^\s*make\b", line):
                out.append(F("dead-path", path, i, f"`make {m.group(1)}`: no such target in {os.path.relpath(mk, root)}", "high"))
    return out


VAGUE = re.compile(r"(?i)\b(clean code|best practices?|be careful|high[- ]quality code|good code|readable code|maintainable code|"
                   r"make sure (?:it|everything|the code) works|do your best|use common sense|be thorough|write good|"
                   r"(?:follow|use) (?:the |good |proper )?(?:coding )?(?:standards|conventions|patterns)$|as needed|when appropriate|"
                   r"properly|appropriately|robust code|elegant)\b")
CHECKABLE = re.compile(r"`|\d|/|\"|\b[A-Z][a-zA-Z]+[A-Z]\w*|\.\w{2,4}\b|\be\.g\.|:")
DEFAULT = re.compile(r"(?i)^(?:you are (?:an?|the) (?:expert|senior|world[- ]class|helpful|experienced)|be helpful|be (?:accurate|honest|precise)\b|"
                     r"think (?:step by step|carefully)|(?:do not|don't|never) (?:hallucinate|make things up|make up)|"
                     r"read (?:the )?(?:file|code|files)s? before (?:editing|changing|modifying)|write (?:clear|descriptive|meaningful) "
                     r"(?:variable|function)? ?names|(?:understand|analy[sz]e) the (?:codebase|code|problem) before)")
EMPHASIS = re.compile(r"\b(?:IMPORTANT|CRITICAL|NEVER|ALWAYS|MUST(?: NOT)?|DO NOT|WARNING|MANDATORY|REQUIRED)\b|!!+|\b(?:[A-Z]{3,}\s+){3,}[A-Z]{3,}\b")
NEG = re.compile(r"(?i)\b(never|don'?t|do not|must not|mustn'?t|should not|shouldn'?t|avoid|no longer)\b")
POS = re.compile(r"(?i)\b(always|must|should|prefer|use)\b")
EXCEPT = re.compile(r"(?i)\b(without|unless|except|only|instead|rather than|but)\b")
PMS = ("npm", "pnpm", "yarn", "bun")


def polarity_pairs(rules):
    """Rules on the same subject with opposite polarity: 'always X' vs 'never X' (heuristic)."""
    pos, neg, out = [], [], []
    for r in rules:
        text = r[2]
        if EXCEPT.search(text):
            continue
        m = NEG.search(text)
        if m:
            neg.append((r, set(content_words(text[m.end():]))))
            continue
        m = POS.search(text)
        if m:
            obj = set(content_words(text[m.end():] if m.group(1).lower() != "use" else text[m.start():]))
            pos.append((r, obj))
    for a, oa in pos:
        for b, ob in neg:
            if len(oa) >= 2 and len(ob) >= 2 and len(oa & ob) / len(oa | ob) >= 0.75:
                out.append((a, b, "opposite polarity on the same subject"))
    return out


def style_pairs(rules):
    """Keyword pairs: package managers, tabs vs spaces, indent width, quotes, semicolons."""
    picks = {}
    for r in rules:
        t = r[2]
        if NEG.search(t):
            continue
        for pm in PMS:
            if re.search(r"(?i)\b(?:use|with|prefer|via)\s+`?%s`?\b|`?%s (?:install|add|i)\b" % (pm, pm), t):
                picks.setdefault("package manager", {}).setdefault(pm, r)
        if re.search(r"(?i)\bindent\w*\b.*\btabs?\b|\buse tabs\b", t):
            picks.setdefault("indentation", {}).setdefault("tabs", r)
        m = re.search(r"(?i)\b([248])[- ]space|\bindent\w*\b.*?\b([248]) spaces|\buse spaces\b", t)
        if m:
            picks.setdefault("indentation", {}).setdefault(((m.group(1) or m.group(2) or "") + " spaces").strip(), r)
        m = re.search(r"(?i)\b(single|double)[- ]quot", t)
        if m and re.search(r"(?i)string|quot", t):
            picks.setdefault("quotes", {}).setdefault(m.group(1).lower(), r)
        if re.search(r"(?i)\b(?:use|add|with|always use) semicolons\b", t):
            picks.setdefault("semicolons", {}).setdefault("yes", r)
        if re.search(r"(?i)\bno semicolons\b|\bwithout semicolons\b|\bomit semicolons\b", t):
            picks.setdefault("semicolons", {}).setdefault("no", r)
    out = []
    for subject, choice in picks.items():
        vals = list(choice.items())
        for (va, a), (vb, b) in zip(vals, vals[1:]):
            if a is not b:
                out.append((a, b, f"{subject}: {va} vs {vb}"))
    return out


def shingles(words):
    return {" ".join(words[i:i + 2]) for i in range(len(words) - 1)} if len(words) > 1 else set(words)


VERSIONED = [  # (pattern in prose, package names in package.json)
    (r"React(?! Native)", ("react",)), (r"Next(?:\.js)?", ("next",)), (r"Vue(?:\.js)?", ("vue",)), (r"Angular", ("@angular/core",)),
    (r"Svelte", ("svelte",)), (r"TypeScript", ("typescript",)), (r"Tailwind(?:\s?CSS)?", ("tailwindcss",)), (r"Express", ("express",)),
    (r"Prisma", ("prisma", "@prisma/client")), (r"Vite", ("vite",)), (r"Jest", ("jest",)), (r"Vitest", ("vitest",)),
    (r"ESLint", ("eslint",)), (r"Expo(?: SDK)?", ("expo",)), (r"React Native", ("react-native",)), (r"Nuxt", ("nuxt",)),
    (r"Astro", ("astro",)), (r"Storybook", ("storybook",)), (r"Node(?:\.js)?", ("@node",)),
]
HISTORY = re.compile(r"(?i)\b(from|upgrad|migrat|legacy|older|deprecat|prior|previous|used to|was on|downgrad|compat)")


def manifest_majors(root):
    """{package: set(major)} from every package.json under root plus .nvmrc / .node-version / engines.node."""
    majors = {}
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS and not x.startswith(".")]
        if "package.json" in files:
            try:
                pj = json.loads(read(os.path.join(d, "package.json")))
            except (ValueError, OSError):
                continue
            deps = {**(pj.get("dependencies") or {}), **(pj.get("devDependencies") or {}), **(pj.get("peerDependencies") or {})}
            node = (pj.get("engines") or {}).get("node")
            if node:
                deps["@node"] = node
            for name, spec in deps.items():
                m = re.match(r"^\s*(?:npm:[^@]+@)?[\^~=v]*\s*(\d+)(?:\.\d+)*(?:\.x)?\s*$", str(spec))
                if m:  # skip ranges (>=, ||, *), tags and workspace: links
                    majors.setdefault(name, set()).add(int(m.group(1)))
        for f in (".nvmrc", ".node-version"):
            if f in files:
                m = re.match(r"\s*v?(\d+)", read(os.path.join(d, f)))
                if m:
                    majors.setdefault("@node", set()).add(int(m.group(1)))
    return majors


def stale_versions(path, text, majors):
    out = []
    for i, line, fenced in lines_outside_fences(text):
        if fenced or HISTORY.search(line):
            continue
        for label, pkgs in VERSIONED:
            for m in re.finditer(r"\b(%s)\s*v?(\d{1,2})(?:\.\d+)*(?![\d.]*\s*(?:%%|px|ms|MB|GB))\b" % label, line):
                have = set().union(*(majors.get(p, set()) for p in pkgs))
                if have and int(m.group(2)) not in have:
                    out.append(F("stale-version", path, i, f"says {m.group(1)} {m.group(2)}, manifests have {', '.join(str(x) for x in sorted(have))}", "high"))
    return out


# ------------------------------------------------------------------ analysis

def collect(paths, use_user):
    roots, files, user_files = [], [], set()
    for p in paths:
        p = os.path.abspath(os.path.expanduser(p))
        if os.path.isfile(p):
            roots.append(os.path.dirname(p))
            files.append(p)
        elif os.path.isdir(p):
            roots.append(p)
            files += discover(p)
    if use_user:
        home = os.path.expanduser("~/.claude")
        cands = [os.path.join(home, "CLAUDE.md")]
        rules = os.path.join(home, "rules")
        for d, _, fs in os.walk(rules):
            cands += [os.path.join(d, f) for f in sorted(fs) if f.endswith(".md")]
        for c in cands:
            if os.path.isfile(c):
                files.append(c)
                user_files.add(c)
        roots.append(home)
    seen, uniq = set(), []
    for f in files:
        r = os.path.realpath(f)
        if r not in seen:  # CLAUDE.md symlinked to AGENTS.md is one file
            seen.add(r)
            uniq.append(f)
    return roots, uniq, user_files


def root_of(path, roots):
    return max((r for r in roots if inside(path, [r])), key=len, default=os.path.dirname(path))


def project_of(path, root):
    """Nearest folder with .git between the file and the scan root, else the scan root: files only load together within one project."""
    d = os.path.dirname(path)
    while inside(d, [root]) and d != root:
        if os.path.exists(os.path.join(d, ".git")):
            return d
        d = os.path.dirname(d)
    return root


def analyse(paths, use_user=False, max_lines=DOC_LINES, max_tokens=3000):
    roots, files, user_files = collect(paths, use_user)
    explicit = {os.path.abspath(os.path.expanduser(p)) for p in paths if os.path.isfile(os.path.expanduser(p))}
    findings, report, groups, user_rules = [], [], {}, []
    majors_cache = {}
    imported = {}
    for path in files:
        root = root_of(path, roots) if path in user_files else project_of(path, root_of(path, roots))
        text = read(path)
        fm, fm_lines = frontmatter(text)
        live = strip_comments(text)
        imp = walk_imports(path, roots, findings) if tool_of(path) in ("claude", "agents") or path in user_files or (path in explicit and not tool_of(path)) else {}
        imported.update(imp)
        own = len(live)
        nlines = text.count("\n") + (0 if text.endswith("\n") or not text else 1)
        total_tok = tokens(own + sum(imp.values()))
        mode = load_mode(path, root, user_files)
        report.append(dict(file=path, tool=tool_of(path) or "claude", load=mode, lines=nlines, chars=own,
                           tokens=tokens(own), imported_tokens=tokens(sum(imp.values())), imports=sorted(imp)))
        if nlines > max_lines:
            findings.append(F("too-long", path, 1, f"{nlines} lines (> {max_lines}): longer files cost context and get followed less", "high"))
        elif total_tok > max_tokens:
            findings.append(F("too-long", path, 1, f"~{total_tok} tokens with imports (> {max_tokens}, heuristic)", "medium"))
        for ln, kind, masked in find_secrets(text):
            findings.append(F("secret", path, ln, f"{kind} {masked}: remove it and rotate the key", "high"))
        findings += check_paths(path, root, text)
        if root not in majors_cache:
            majors_cache[root] = manifest_majors(root)
        findings += stale_versions(path, text, majors_cache[root])
        rules = [(path, ln, s) for ln, s in rules_of(text, fm_lines)]
        (user_rules if path in user_files else groups.setdefault(root, [])).extend(rules)
        for _, ln, s in rules:
            if len(s.split()) <= 15 and VAGUE.search(s) and not CHECKABLE.search(VAGUE.sub("", s)):
                findings.append(F("vague", path, ln, f"no checkable action: \"{snippet(s)}\"", "medium"))
            elif DEFAULT.search(s):
                findings.append(F("default-behaviour", path, ln, f"the model does this anyway: \"{snippet(s)}\"", "low"))
        shout = [ln for ln, line, fenced in lines_outside_fences(re.sub(r"`[^`]*`", "", text)) if not fenced and EMPHASIS.search(line)]
        if len(shout) >= 5:
            findings.append(F("shouting", path, shout[0], f"{len(shout)} lines of ALL-CAPS/MUST/!!! emphasis (lines {', '.join(map(str, shout[:5]))}"
                              f"{'…' if len(shout) > 5 else ''}): recent models can over-apply shouted rules", "medium"))
        if path.endswith(".mdc") and fm.get("alwaysApply", "").lower() != "true" and not fm.get("globs") and not fm.get("description"):
            findings.append(F("orphan-file", path, 1, "no alwaysApply, globs or description: Cursor never attaches this rule on its own", "medium"))
        if not rules and own < 40 and not imp:
            findings.append(F("orphan-file", path, 1, "empty or near-empty rules file", "medium"))
        if os.path.basename(path) == ".cursorrules" and os.path.isdir(os.path.join(os.path.dirname(path), ".cursor", "rules")):
            findings.append(F("orphan-file", path, 1, "legacy .cursorrules next to .cursor/rules/: keep one (status unverified, see sources)", "low"))
    # duplicates and contradictions within each project (user-level rules load with every project)
    for proj_rules in (list(groups.values()) or [[]]):
        findings += pair_findings(proj_rules + user_rules, roots)
    seen = set()
    findings = [f for f in findings if not ((f["kind"], f["file"], f["line"], f["msg"]) in seen
                                            or seen.add((f["kind"], f["file"], f["line"], f["msg"])))]
    per_tool = {}
    for r in report:  # every-turn cost per tool, each file (and each import) counted once
        if r["load"] == "every turn":
            bucket = per_tool.setdefault(r["tool"], {})
            bucket[r["file"]] = r["chars"]
            for p in r["imports"]:
                bucket[p] = imported[p]
    tool_tokens = {t: tokens(sum(v.values())) for t, v in per_tool.items()}
    on_demand = tokens(sum(r["chars"] for r in report if r["load"] == "on demand"))
    heaviest = max(tool_tokens.values(), default=0)
    return dict(roots=roots, files=report, findings=findings, every_turn_tokens=tool_tokens, heaviest_every_turn=heaviest,
                on_demand_tokens=on_demand, score=score(findings, heaviest))


def pair_findings(all_rules, roots):
    findings = []
    sh = [(r, shingles(content_words(r[2]))) for r in all_rules if len(content_words(r[2])) >= 3]
    for x in range(len(sh)):
        for y in range(x + 1, len(sh)):
            (a, sa), (b, sb) = sh[x], sh[y]
            j = len(sa & sb) / len(sa | sb)
            if j >= 0.6:
                cross = tool_of(a[0]) != tool_of(b[0])
                findings.append(F("duplicate", a[0], a[1], f"near-duplicate ({j:.2f}) of {rel(b[0], roots)}:{b[1]}" +
                                  (" (different tools: may be intentional; prefer one file plus an import or symlink)" if cross else ""),
                                  "low" if cross else "high", other=f"{b[0]}:{b[1]}"))
    for a, b, why in polarity_pairs(all_rules) + style_pairs(all_rules):
        conf = "medium" if os.path.dirname(a[0]) == os.path.dirname(b[0]) else "low"
        findings.append(F("contradiction", a[0], a[1], f"{why}: \"{snippet(a[2], 50)}\" vs {rel(b[0], roots)}:{b[1]} \"{snippet(b[2], 50)}\"",
                          conf, other=f"{b[0]}:{b[1]}"))
    return findings


def score(findings, every_turn):
    """100 minus weighted findings (each kind capped at 25) minus 1 point per 500 every-turn tokens over 2,000 (cap 20)."""
    by_kind = {}
    for f in findings:
        by_kind[f["kind"]] = by_kind.get(f["kind"], 0) + WEIGHT.get(f["kind"], 2) * CONF[f["confidence"]]
    penalty = sum(min(KIND_CAP, v) for v in by_kind.values())
    penalty += min(TOKEN_CAP, max(0, every_turn - TOKEN_FREE) // TOKEN_STEP)
    return int(max(0, min(100, round(100 - penalty))))


def rel(p, roots):
    r = root_of(p, roots)
    return os.path.relpath(p, os.path.dirname(r) if p.startswith(os.path.expanduser("~/.claude")) else r)


# ------------------------------------------------------------------ output

ICON = {"high": "!", "medium": "~", "low": "?"}


def text_report(res, cmp=None):
    out = []
    for r in res["files"]:
        imp = f" + {r['imported_tokens']:,} imported" if r["imports"] else ""
        out.append(f"{rel(r['file'], res['roots'])}  [{r['tool']}, {r['load']}]  {r['lines']} lines · {r['chars']:,} chars · ~{r['tokens']:,} tokens{imp}")
        for f in sorted((f for f in res["findings"] if f["file"] == r["file"]), key=lambda f: (f["line"], f["kind"])):
            out.append(f"   {ICON[f['confidence']]} L{f['line']:<4} {f['kind']:<17} {f['msg']}")
    kinds = {}
    for f in res["findings"]:
        kinds[f["kind"]] = kinds.get(f["kind"], 0) + 1
    per = " · ".join(f"{t} ~{n:,}" for t, n in sorted(res["every_turn_tokens"].items())) or "none"
    out += ["", f"{len(res['files'])} files · {len(res['findings'])} findings · score {res['score']}/100",
            f"every-turn tokens by tool (approx., chars/4): {per} · on demand ~{res['on_demand_tokens']:,}",
            "findings: " + (", ".join(f"{k} {n}" for k, n in sorted(kinds.items())) or "none"),
            "confidence: ! high · ~ medium · ? low. Every check is a heuristic: read the line before acting on it."]
    if cmp:
        out.append(f"compare: ~{cmp['before_tokens']:,} -> ~{cmp['after_tokens']:,} tokens every turn ({cmp['saved_pct']:+.0f}%), "
                   f"score {cmp['before_score']} -> {cmp['after_score']}")
    return "\n".join(out)


THEMES = {
    "dark": {"bg": "#111318", "panel": "#1c1f27", "fg": "#f4f4f5", "muted": "#a1a1aa", "accent": "#22c55e"},
    "light": {"bg": "#faf7f2", "panel": "#efe9df", "fg": "#18181b", "muted": "#52525b", "accent": "#15803d"},
}
FONT = "Inter, 'Helvetica Neue', Arial, sans-serif"
CREDIT = "made with github.com/milad-ahmd/agent-skills"


def credit(svg, on=True):
    if not on:
        return svg
    return svg.replace("</svg>", '<text x="1160" y="44" font-size="16" fill="#71717a" text-anchor="end">%s</text>\n</svg>' % CREDIT)


def svg_card(res, cmp=None, theme="dark"):
    t, el = THEMES[theme], []

    def text(x, y, body, size, color, weight="400", anchor="start"):
        el.append('<text x="%d" y="%d" font-size="%d" font-weight="%s" fill="%s" text-anchor="%s">%s</text>'
                  % (x, y, size, weight, color, anchor, escape(str(body))))

    el.append('<rect width="1200" height="630" fill="%s"/>' % t["bg"])
    el.append('<rect x="0" y="0" width="12" height="630" fill="%s"/>' % t["accent"])
    text(60, 72, "CONTEXT DIET", 24, t["accent"], "700")
    if cmp:
        text(60, 160, "~%s → ~%s tokens" % (format(cmp["before_tokens"], ","), format(cmp["after_tokens"], ",")), 64, t["fg"], "800")
        text(60, 204, "loaded on every turn, %+.0f%% after the rewrite (approx., chars/4)" % cmp["saved_pct"], 24, t["muted"])
    else:
        text(60, 160, "~%s tokens" % format(res["heaviest_every_turn"], ","), 68, t["fg"], "800")
        text(60, 204, "of instructions loaded on every turn (approx., chars/4)", 24, t["muted"])
    kinds = {}
    for f in res["findings"]:
        kinds[f["kind"]] = kinds.get(f["kind"], 0) + 1
    tiles = [(str(res["score"]) + ("" if not cmp else " (was %d)" % cmp["before_score"]), "score / 100"),
             (str(len(res["files"])), "instruction files"), (str(len(res["findings"])), "findings")]
    for i, (big, label) in enumerate(tiles):
        x = 60 + i * 370
        el.append('<rect x="%d" y="250" width="350" height="130" rx="14" fill="%s"/>' % (x, t["panel"]))
        text(x + 24, 323, big, 48 if len(big) <= 6 else 34, t["fg"], "800")
        text(x + 24, 360, label, 22, t["muted"])
    text(60, 440, "Top findings", 24, t["fg"], "700")
    top = sorted(kinds.items(), key=lambda kv: (-kv[1], kv[0]))[:4]
    peak = max([n for _, n in top] or [1])
    for i, (k, n) in enumerate(top):
        y = 466 + i * 38
        w = max(4, int(420 * n / peak))
        el.append('<rect x="60" y="%d" width="%d" height="24" rx="6" fill="%s"/>' % (y, w, t["accent"]))
        text(72 + w, y + 20, "%s %d" % (k, n), 20, t["fg"])
    if not top:
        text(60, 484, "no findings", 22, t["muted"])
    tools = " · ".join("%s ~%s" % (k, format(v, ",")) for k, v in sorted(res["every_turn_tokens"].items()))
    text(640, 440, "Every turn, by tool", 24, t["fg"], "700")
    text(640, 484, tools[:48] or "none", 20, t["muted"])
    text(640, 520, "on demand ~%s" % format(res["on_demand_tokens"], ","), 20, t["muted"])
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="630" viewBox="0 0 1200 630" font-family="%s">\n'
            '<title>Context diet: score %d</title>\n%s\n</svg>\n' % (escape(FONT, {'"': "&quot;"}), res["score"], "\n".join(el)))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog="Exit codes: 0 report written, 1 score below --fail-below, 2 nothing found or --svg not writable")
    ap.add_argument("paths", nargs="*", default=["."])
    ap.add_argument("--user", action="store_true", help="also read ~/.claude/CLAUDE.md and ~/.claude/rules (ask first)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--svg")
    ap.add_argument("--theme", choices=sorted(THEMES), default="dark")
    ap.add_argument("--no-credit", action="store_true", help="leave the \"made with agent-skills\" line off the card")
    ap.add_argument("--compare", metavar="OLD")
    ap.add_argument("--fail-below", type=int)
    ap.add_argument("--max-lines", type=int, default=DOC_LINES)
    ap.add_argument("--max-tokens", type=int, default=3000)
    a = ap.parse_args(argv)
    res = analyse(a.paths, a.user, a.max_lines, a.max_tokens)
    if not res["files"]:
        print("No instruction files found in: " + ", ".join(a.paths), file=sys.stderr)
        return 2
    cmp = None
    if a.compare:
        old = analyse([a.compare], False, a.max_lines, a.max_tokens)
        b, n = old["heaviest_every_turn"], res["heaviest_every_turn"]
        cmp = dict(before_tokens=b, after_tokens=n, saved_pct=(n - b) * 100.0 / b if b else 0.0,
                   before_score=old["score"], after_score=res["score"])
    if a.json:
        json.dump(dict(res, compare=cmp, estimate_note="tokens are approximate: chars/4"), sys.stdout, indent=2, ensure_ascii=False)
        print()
    else:
        print(text_report(res, cmp))
    if a.svg:
        try:
            with open(a.svg, "w", encoding="utf-8") as fh:
                fh.write(credit(svg_card(res, cmp, a.theme), not a.no_credit))
        except OSError as e:
            print("could not write %s: %s" % (a.svg, e), file=sys.stderr)
            return 2
        print("card written to " + a.svg, file=sys.stderr if a.json else sys.stdout)
    if a.fail_below is not None and res["score"] < a.fail_below:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
