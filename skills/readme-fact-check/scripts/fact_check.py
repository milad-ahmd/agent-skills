#!/usr/bin/env python3
"""Fact-check a README against the repo it describes: every claim the docs make that the code contradicts.
Stdlib only, offline, read-only: it reads files and never runs, installs, imports or changes anything.

Usage: python3 fact_check.py [PATH] [--readme FILE] [--docs]
                             [--json | --md | --fix-suggestions]
                             [--svg card.svg [--square] [--theme dark|light] [--no-credit]]
  PATH               repo root (default: current directory)
  --readme FILE      the doc to check, relative to PATH (default: the README GitHub would show)
  --docs             also check CONTRIBUTING.md and docs/*.md
  --json / --md      machine-readable JSON, or a markdown report, on stdout
  --fix-suggestions  a unified diff of the unambiguous fixes (git apply-able), plus the fixes a human must write
  --svg FILE         also write a shareable 1200x630 card (--square: 1080x1080). Numbers and check names only:
                     no paths, script names or env var names. --no-credit leaves the credit line off.

Checks (each finding carries a confidence: high, medium or low):
  scripts    `npm run x`, `pnpm x`, `yarn x`, `bun run x` name a script in some package.json (workspaces included)
  make       `make x` names a target in the Makefile it would run
  commands   `python -m pkg`, `python x.py`, `node x.js`, `bash x.sh`, `./x`, `cp SRC` name things that exist
  paths      file and folder paths in inline code exist (markdown link targets are left to readme-glow-up)
  env        env vars the code reads but no doc or .env example mentions; documented vars nothing reads
  flags      `--flags` passed to the repo's own CLI appear somewhere in its source
  versions   Node/Python versions in the docs agree with engines, .nvmrc, requires-python, .python-version
  install    the install command matches the lockfile (README says npm, repo has only pnpm-lock.yaml)
  badges     CI badges point at workflow files that exist in .github/workflows
  ports      localhost ports in the docs appear in code or config, or are the framework's default
Truth score: 100 x (claims that hold, weighted) / claims checked, minus 5 per high and 2 per medium finding (at
  most 50 off). In the share a finding weighs 1 (high), 0.6 (medium), 0.25 (low).
"Lies" counts high and medium findings; low ones are listed as worth a look.

Exit codes: 0 checked, no high-confidence lie · 1 at least one high-confidence lie · 2 no README, bad path,
or the card could not be written
"""
from __future__ import annotations

import argparse
import difflib
import fnmatch
import json
import os
import re
import sys
from xml.sax.saxutils import escape

try:
    import tomllib  # Python 3.11+
except ImportError:  # pragma: no cover - exercised by a test that hides it
    tomllib = None

SKIP_DIRS = {"node_modules", "vendor", "dist", "build", ".git", ".hg", ".svn", ".next", ".nuxt", ".output", "out",
             "coverage", "__pycache__", ".venv", "venv", "env", ".env", "target", ".turbo", ".cache", "site-packages",
             "bower_components", ".tox", ".mypy_cache", ".pytest_cache", ".ruff_cache", "Pods", ".gradle", ".idea",
             ".svelte-kit", "storybook-static", ".parcel-cache", ".expo", ".dart_tool", ".terraform", "_build", "deps"}
MAX_FILE = 1_000_000
DOC_EXT = (".md", ".mdx", ".markdown", ".rst", ".adoc", ".txt")
CODE_EXT = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".mts", ".cts", ".vue", ".svelte", ".astro", ".py", ".rb",
            ".go", ".rs", ".php", ".java", ".kt", ".kts", ".cs", ".swift", ".ex", ".exs", ".scala", ".dart",
            ".sh", ".bash", ".zsh", ".ps1", ".lua", ".pl", ".r", ".jl", ".clj", ".erl", ".c", ".cc", ".cpp", ".h")
CONFIG_EXT = (".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env", ".prisma", ".tf", ".hcl",
              ".properties", ".xml", ".gradle", ".nix", ".service", ".lock")
CONFIG_NAMES = {"Dockerfile", "Makefile", "makefile", "GNUmakefile", "Procfile", "Justfile", "justfile", "Caddyfile",
                "Vagrantfile", "Gemfile", "Rakefile", "Taskfile", ".nvmrc", ".node-version", ".python-version",
                ".tool-versions", "fly.toml", "nginx.conf"}
LOCK_NAMES = {"package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lockb", "bun.lock", "poetry.lock", "uv.lock",
              "Pipfile.lock", "pdm.lock", "Cargo.lock", "go.sum", "composer.lock", "Gemfile.lock"}
ENV_EXAMPLE_RX = re.compile(r"^\.?env(\.[\w-]+)*\.(example|sample|template|dist|defaults)(\.[\w-]+)?$|"
                            r"^(example|sample)\.env$", re.I)
CONF = {"high": 1.0, "medium": 0.6, "low": 0.25}
SCORE_FIXED, SCORE_FIXED_CAP = {"high": 5, "medium": 2, "low": 0}, 50  # a lie costs points however long the README
CHECK_ORDER = ["install", "scripts", "make", "commands", "versions", "paths", "badges", "flags", "ports", "env"]
CHECK_LABEL = {"install": "install command", "scripts": "package scripts", "make": "make targets",
               "commands": "run commands", "versions": "runtime versions", "paths": "file paths",
               "badges": "CI badges", "flags": "CLI flags", "ports": "ports", "env": "env vars"}
PLACEHOLDER = re.compile(r"[<>{}\[\]*?$~|]|\.\.\.|path/to|/path/|your[-_]|my[-_]|example|foo|bar\b|xxx|yyyy|"
                         r"\bMM\b|\bDD\b|\bN{2,}\b", re.I)
GENERATED = {"dist", "build", "out", "release", "releases", "coverage", "target", "artifacts", "tmp", "logs",
             "output", "node_modules", ".next", "venv", ".venv", "site", "public/build", "storybook-static"}
SHELL_LANGS = {"", "bash", "sh", "shell", "zsh", "console", "terminal", "shell-session", "shellsession", "fish",
               "cmd", "powershell", "ps1", "pwsh", "bat", "text", "txt", "plain", "plaintext", "sh-session"}
CMD_WORDS = {"npm", "pnpm", "yarn", "bun", "make", "python", "python3", "py", "node", "tsx", "ts-node", "deno",
             "bash", "sh", "zsh", "cp", "uv", "poetry", "pipenv", "pdm", "rye", "npx", "bunx", "pip", "pip3", "sudo",
             "env", "time", "cd", "source"}


# --------------------------------------------------------------------------------------------- repo reading
class Repo:
    def __init__(self, root):
        self.root = os.path.abspath(root)
        self.files = []          # relative paths, "/" separated
        self.dirs = set()
        for dp, dns, fns in os.walk(self.root):
            rel_dir = os.path.relpath(dp, self.root).replace(os.sep, "/")
            dns[:] = sorted(d for d in dns if d not in SKIP_DIRS and not d.endswith(".egg-info")
                            and not (d == "worktrees" and rel_dir.endswith(".claude")))  # agent worktree copies
            if rel_dir != ".":
                self.dirs.add(rel_dir)
            for f in sorted(fns):
                self.files.append(f if rel_dir == "." else rel_dir + "/" + f)
        self.fileset = set(self.files)
        self._text = {}
        self.ignore = self._gitignore()

    def read(self, rel):
        if rel not in self._text:
            p = os.path.join(self.root, rel)
            try:
                if os.path.getsize(p) > MAX_FILE:
                    raise OSError
                with open(p, encoding="utf-8", errors="replace") as fh:
                    self._text[rel] = fh.read()
            except OSError:
                self._text[rel] = ""
        return self._text[rel]

    def exists(self, rel):
        """Case-sensitive, like git and GitHub, even on a case-insensitive disk."""
        rel = os.path.normpath(rel).replace(os.sep, "/").strip("/")
        if rel in ("", "."):
            return True
        if rel.startswith("../"):
            return None  # outside the repo: unknown
        return rel in self.fileset or rel in self.dirs or self._exists_on_disk(rel)

    def _exists_on_disk(self, rel):
        # skipped folders (node_modules, dist ...) are not walked, so fall back to the disk, case-checked per part
        cur = self.root
        for part in rel.split("/"):
            try:
                if part not in os.listdir(cur):
                    return False
            except OSError:
                return False
            cur = os.path.join(cur, part)
        return True

    def _gitignore(self):
        pats = []
        for rel in self.files:
            if rel.endswith(".gitignore"):
                base = os.path.dirname(rel)
                for ln in self.read(rel).splitlines():
                    ln = ln.strip()
                    if ln and not ln.startswith(("#", "!")):
                        pats.append((base, ln))
        return pats

    def ignored(self, rel):
        rel = rel.strip("/").lstrip("./")
        parts = rel.split("/")
        if any(p in SKIP_DIRS for p in parts) or parts[-1].startswith(".env") and not ENV_EXAMPLE_RX.match(parts[-1]):
            return True
        for base, pat in self.ignore:
            sub = rel[len(base) + 1:] if base and rel.startswith(base + "/") else (rel if not base else None)
            if sub is None:
                continue
            p = pat.strip("/")
            if not p:
                continue
            if "/" in p:
                if fnmatch.fnmatch(sub, p) or fnmatch.fnmatch(sub, p + "/*") or sub.startswith(p + "/"):
                    return True
            elif any(fnmatch.fnmatch(seg, p) for seg in sub.split("/")):
                return True
        return False

    def kind(self, rel):
        name = rel.rsplit("/", 1)[-1]
        low = name.lower()
        if low.endswith(DOC_EXT) or low.startswith(("license", "changelog", "readme")):
            return "doc"
        if ENV_EXAMPLE_RX.match(name):
            return "envdoc"
        if name in LOCK_NAMES:
            return "lock"
        if low.endswith(CODE_EXT):
            return "code"
        if low.endswith(CONFIG_EXT) or name in CONFIG_NAMES or name.startswith("Dockerfile") \
                or re.match(r"(docker-)?compose.*\.ya?ml$", low):
            return "config"
        return "other"

    def by_kind(self, *kinds):
        return [r for r in self.files if self.kind(r) in kinds]


def is_test_file(rel):
    return bool(re.search(r"(^|/)(tests?|__tests__|spec|e2e|fixtures?|__mocks__|testdata)/|\.(test|spec)\.\w+$|"
                          r"(^|/)test_[^/]*\.py$|_test\.(py|go)$|(^|/)conftest\.py$", rel))


def load_json(repo, rel):
    try:
        return json.loads(repo.read(rel))
    except ValueError:
        return {}


def mini_toml(text):
    """Fallback for Python < 3.11: tables, string values and string arrays only. Enough for pyproject."""
    data, cur = {}, None
    cur = data
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        ln = lines[i].split(" #")[0].strip()
        i += 1
        m = re.match(r"^\[\[?([^\]]+)\]\]?$", ln)
        if m:
            cur = data
            for k in m.group(1).split("."):
                cur = cur.setdefault(k.strip().strip('"'), {})
            continue
        m = re.match(r'^("?[\w.-]+"?)\s*=\s*(.*)$', ln)
        if not m:
            continue
        key, val = m.group(1).strip('"'), m.group(2).strip()
        if val.startswith("[") and "]" not in val:
            while i < len(lines) and "]" not in lines[i - 1]:
                val += " " + lines[i].split(" #")[0].strip()
                i += 1
        if val.startswith("["):
            cur[key] = re.findall(r'"([^"]*)"|\'([^\']*)\'', val) and \
                [a or b for a, b in re.findall(r'"([^"]*)"|\'([^\']*)\'', val)]
        elif val[:1] in "\"'":
            cur[key] = val[1:].split(val[0])[0]
        elif val.startswith("{"):
            cur[key] = dict(re.findall(r'([\w-]+)\s*=\s*"([^"]*)"', val))
        else:
            cur[key] = val
    return data


def load_toml(repo, rel):
    text = repo.read(rel)
    if tomllib is not None:
        try:
            return tomllib.loads(text)
        except Exception:  # noqa: BLE001 - malformed TOML: fall back to the forgiving reader
            pass
    return mini_toml(text)


# --------------------------------------------------------------------------------------------- markdown
class Doc:
    """Prose lines, fenced blocks and inline code spans, each with its line number."""

    def __init__(self, rel, text):
        self.rel, self.text = rel, text
        self.lines = text.splitlines()
        self.fences = []   # (lang, [(lineno, text)])
        self.prose = []    # (lineno, text)
        fence, lang, body, in_comment = None, "", [], False
        for n, ln in enumerate(self.lines, 1):
            s = ln.strip()
            if fence:
                if s.startswith(fence) and s.strip(fence[0]) == "":
                    self.fences.append((lang, body))
                    fence = None
                else:
                    body.append((n, ln))
                continue
            if in_comment:
                if "-->" in s:
                    in_comment = False
                continue
            m = re.match(r"^\s{0,3}(`{3,}|~{3,})\s*([\w+-]*)", ln)
            if m:
                fence, lang, body = m.group(1), m.group(2).lower(), []
                continue
            if s.startswith("<!--") and "-->" not in s:
                in_comment = True
                continue
            self.prose.append((n, re.sub(r"<!--.*?-->", "", ln)))
        if fence:
            self.fences.append((lang, body))

    def spans(self):
        for n, ln in self.prose:
            for m in re.finditer(r"(`+)(.+?)\1", ln):
                before = ln[:m.start()]
                in_link_text = before.count("[") > before.count("]")
                yield n, m.group(2).strip(), in_link_text, ln

    def shell_lines(self):
        """(lineno, command, cwd-hint-from-earlier-cd) from shell fences and command-looking inline code."""
        for lang, body in self.fences:
            if lang not in SHELL_LANGS:
                continue
            cwd, buf, start = "", "", 0
            for n, ln in body:
                s = ln.strip()
                if not buf:
                    start = n
                if s.endswith("\\"):
                    buf += s[:-1] + " "
                    continue
                s = (buf + s).strip()
                buf = ""
                s = re.sub(r"^(\$|>|%|PS [^>]*>|❯|➜)\s+", "", s)
                s = re.sub(r"\s+#.*$", "", s)  # trailing shell comment
                if not s or s.startswith(("#", "//", "REM ")):
                    continue
                first = re.split(r"\s+", s)[0]
                if lang in ("", "text", "txt", "plain", "plaintext") and first not in CMD_WORDS \
                        and not first.startswith("./"):
                    continue
                for part in re.split(r"\s*(?:&&|\|\||;|\|)\s*", s):
                    if not part:
                        continue
                    m = re.match(r"^cd\s+(\S+)$", part)
                    if m:
                        cwd = "" if m.group(1) in ("..", "~", "-", "/") else os.path.join(cwd, m.group(1))
                        continue
                    yield start, part, cwd, "fence"
        cwd, cwd_line = "", 0
        for n, span, link, _ in self.spans():
            first = span.split()[0] if span.split() else ""
            if n - cwd_line > 3:
                cwd = ""  # an inline `cd x` carries over to the next few lines of the same paragraph only
            if first in CMD_WORDS and len(span.split()) > 1 and not link:
                for part in re.split(r"\s*(?:&&|\|\||;)\s*", span):
                    m = re.match(r"^cd\s+(\S+)$", part)
                    if m:
                        cwd, cwd_line = ("" if m.group(1) in ("..", "~", "-", "/") else m.group(1)), n
                    elif part:
                        yield n, part, cwd, "inline"


def pick_readme(repo):
    for d in (".github", "", "docs"):
        cands = sorted(f for f in repo.files if os.path.dirname(f) == d
                       and re.match(r"readme(\.(md|markdown|mdx))?$", os.path.basename(f), re.I))
        if cands:
            return cands[0]
    return None


# --------------------------------------------------------------------------------------------- facts
class Facts:
    def __init__(self, repo):
        self.repo = repo
        self.packages = {}  # dir -> package.json dict
        for rel in repo.files:
            if os.path.basename(rel) == "package.json":
                self.packages[os.path.dirname(rel)] = load_json(repo, rel)
        self.root_pkg = self.packages.get("", {})
        self.scripts = {}  # name -> [dirs]
        self.js_deps = set()
        self.bins = set()
        for d, pkg in self.packages.items():
            if not isinstance(pkg, dict):
                continue
            for s in (pkg.get("scripts") or {}):
                self.scripts.setdefault(s, []).append(d or ".")
            for k in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
                self.js_deps |= set((pkg.get(k) or {}).keys())
            b = pkg.get("bin")
            if isinstance(b, str) and pkg.get("name"):
                self.bins.add(pkg["name"].split("/")[-1])
            elif isinstance(b, dict):
                self.bins |= set(b)
        self.py_deps, self.py_scripts, self.requires_python = set(), set(), None
        self.poetry = False
        for rel in repo.files:
            base = os.path.basename(rel)
            if base == "pyproject.toml":
                t = load_toml(repo, rel)
                proj = t.get("project", {}) if isinstance(t.get("project"), dict) else {}
                self.requires_python = self.requires_python or proj.get("requires-python")
                self.py_scripts |= set((proj.get("scripts") or {}).keys())
                for dep in (proj.get("dependencies") or []):
                    self.py_deps.add(norm_dist(dep))
                for grp in (proj.get("optional-dependencies") or {}).values():
                    self.py_deps |= {norm_dist(x) for x in grp if isinstance(x, str)}
                poetry = (t.get("tool") or {}).get("poetry") if isinstance(t.get("tool"), dict) else None
                if isinstance(poetry, dict):
                    self.poetry = True
                    self.py_scripts |= set((poetry.get("scripts") or {}).keys())
                    deps = poetry.get("dependencies") or {}
                    self.py_deps |= {norm_dist(k) for k in deps if k != "python"}
                    py = deps.get("python")
                    if isinstance(py, str):
                        self.requires_python = self.requires_python or py
                    for grp in ((poetry.get("group") or {}).values()):
                        if isinstance(grp, dict):
                            self.py_deps |= {norm_dist(k) for k in (grp.get("dependencies") or {})}
                for k in ((t.get("dependency-groups") or {}) if isinstance(t.get("dependency-groups"), dict)
                          else {}).values():
                    self.py_deps |= {norm_dist(x) for x in k if isinstance(x, str)}
            elif re.match(r"requirements.*\.(txt|in)$", base) or base in ("Pipfile",):
                for ln in repo.read(rel).splitlines():
                    ln = ln.split("#")[0].strip()
                    if ln and not ln.startswith("-"):
                        self.py_deps.add(norm_dist(ln.strip('"').split("=")[0] if base == "Pipfile" else ln))
            elif base in ("setup.py", "setup.cfg"):
                txt = repo.read(rel)
                m = re.search(r"python_requires\s*=\s*['\"]?([^'\"\n]+)", txt)
                if m:
                    self.requires_python = self.requires_python or m.group(1).strip()
                for m in re.finditer(r"['\"]?([A-Za-z][\w.-]*)\s*=\s*[\w.]+:\w+", txt):
                    self.py_scripts.add(m.group(1))
                for m in re.finditer(r"install_requires\s*=\s*\[([^\]]*)\]", txt, re.S):
                    self.py_deps |= {norm_dist(x) for x in re.findall(r"['\"]([^'\"]+)['\"]", m.group(1))}
        self.locks = {lock_manager(f) for f in repo.files if os.path.dirname(f) == "" and lock_manager(f)}
        pm = self.root_pkg.get("packageManager") if isinstance(self.root_pkg, dict) else None
        self.package_manager = pm.split("@")[0] if isinstance(pm, str) else None
        self.remote = git_remote(repo.root)


def norm_dist(spec):
    name = re.split(r"[\s<>=!~;\[@(]", spec.strip(), maxsplit=1)[0]
    return name.lower().replace("-", "_").replace(".", "_")


def lock_manager(rel):
    return {"package-lock.json": "npm", "npm-shrinkwrap.json": "npm", "pnpm-lock.yaml": "pnpm",
            "yarn.lock": "yarn", "bun.lockb": "bun", "bun.lock": "bun"}.get(rel)


def git_remote(root):
    try:
        with open(os.path.join(root, ".git", "config"), encoding="utf-8") as fh:
            m = re.search(r"url\s*=\s*\S*github\.com[:/]([\w.-]+)/([\w.-]+?)(?:\.git)?\s*$", fh.read(), re.M)
            return (m.group(1).lower(), m.group(2).lower()) if m else None
    except OSError:
        return None


# --------------------------------------------------------------------------------------------- the checker
class Checker:
    def __init__(self, root, readme=None, with_docs=False):
        self.repo = Repo(root)
        self.facts = Facts(self.repo)
        self.readme = readme or pick_readme(self.repo)
        self.docs = []
        if self.readme:
            self.docs.append(Doc(self.readme, self.repo.read(self.readme)))
        if with_docs:
            extra = [f for f in self.repo.files if f.lower() in ("contributing.md", ".github/contributing.md")
                     or (os.path.dirname(f) == "docs" and f.lower().endswith(".md"))]
            self.docs += [Doc(f, self.repo.read(f)) for f in extra if f != self.readme]
        self.findings, self.claims = [], {k: 0 for k in CHECK_ORDER}
        self.not_checked = []
        self._corpus = None

    # helpers ----------------------------------------------------------------------------------
    def add(self, check, conf, doc, line, claim, evidence, fix, replace=None):
        key = (check, doc, line, claim)
        if any(f["_key"] == key for f in self.findings):
            return
        self.findings.append(dict(_key=key, check=check, confidence=conf, doc=doc, line=line, claim=claim,
                                  evidence=evidence, fix=fix, replace=replace))

    def corpus(self):
        """All non-doc text (code + config), for 'does this name appear anywhere' questions."""
        if self._corpus is None:
            rels = [r for r in self.repo.by_kind("code", "config") if not self.repo.ignored(r)]
            self._corpus = [(r, self.repo.read(r)) for r in rels]
        return self._corpus

    def appears(self, rx, flags=0):
        pat = re.compile(rx, flags)
        for rel, text in self.corpus():
            m = pat.search(text)
            if m:
                return rel, text.count("\n", 0, m.start()) + 1
        return None

    def resolve(self, doc_rel, cwd, path):
        """Does a path in a doc exist? Tries the command's cwd, the doc's folder and the repo root."""
        path = path.strip().strip("'\"")
        if path.startswith("/"):
            return self.repo.exists(path.lstrip("/"))
        bases = [cwd, os.path.dirname(doc_rel), ""] if cwd else [os.path.dirname(doc_rel), ""]
        results = [self.repo.exists(os.path.join(b, path)) for b in bases]
        if any(r for r in results):
            return True
        return None if all(r is None for r in results) else False

    def basename_elsewhere(self, path):
        base = path.rstrip("/").rsplit("/", 1)[-1]
        return [f for f in self.repo.files if f.rsplit("/", 1)[-1] == base][:3]

    # checks -----------------------------------------------------------------------------------
    def run(self):
        for doc in self.docs:
            self.check_commands(doc)
            self.check_paths(doc)
            self.check_versions(doc)
            self.check_badges(doc)
            self.check_ports(doc)
        self.check_install()
        self.check_env()
        for f in self.findings:
            del f["_key"]
        rank = {c: i for i, c in enumerate(CHECK_ORDER)}
        self.findings.sort(key=lambda f: (-CONF[f["confidence"]], rank[f["check"]], f["doc"], f["line"]))
        return self.result()

    def shell_lines(self, doc):
        for line, cmd, cwd, where in doc.shell_lines():
            if cwd and not self.repo.exists(cwd):
                cwd = ""  # `git clone .../x && cd x` lands in the repo root, not in a folder named x inside it
            yield line, cmd, cwd, where

    def check_commands(self, doc):
        for line, cmd, cwd, where in self.shell_lines(doc):
            self._inline = where == "inline"
            if self._inline and re.search(r"\b(image|container|docker|pod|server runs)\b", doc.lines[line - 1], re.I):
                continue  # prose about what runs inside an image, not a command for the reader
            toks = cmd.split()
            toks = strip_prefix(toks)
            if not toks or toks[0] == "docker" or "docker" in toks[:3]:
                continue
            head = toks[0]
            if head in ("npm", "pnpm", "yarn", "bun"):
                self.check_pm(doc, line, cmd, head, toks[1:], cwd)
            elif head == "make" or head == "gmake":
                self.check_make(doc, line, cmd, toks[1:], cwd)
            elif re.match(r"^python(3(\.\d+)?)?$|^py$", head):
                self.check_python(doc, line, cmd, toks[1:], cwd)
            elif head in ("node", "tsx", "ts-node", "bash", "sh", "zsh", "source", ".") or \
                    (head == "deno" and len(toks) > 1 and toks[1] == "run"):
                args = [t for t in toks[1:] if t != "run" or head != "deno"]
                args = [t for t in args if not t.startswith("-")]
                if args and re.search(r"\.(m?[jt]sx?|cjs|sh|bash|zsh)$", args[0]):
                    self.check_file_arg(doc, line, cmd, args[0], cwd, toks)
            elif head.startswith("./") and "/" in head:
                self.check_file_arg(doc, line, cmd, head, cwd, toks)
            elif head == "cp" and len(toks) >= 3:
                src = [t for t in toks[1:] if not t.startswith("-")]
                if len(src) >= 2:
                    self.check_file_arg(doc, line, cmd, src[0], cwd, None, generated_ok=False)
            if head in self.facts.bins | self.facts.py_scripts or head.startswith("./"):
                self.check_flags(doc, line, cmd, toks)

    def check_pm(self, doc, line, cmd, pm, args, cwd):
        builtins = {"install", "i", "ci", "add", "remove", "rm", "uninstall", "un", "up", "upgrade", "update",
                    "dlx", "exec", "x", "create", "init", "link", "unlink", "publish", "pack", "why", "list", "ls",
                    "outdated", "audit", "store", "config", "global", "info", "view", "import", "rebuild",
                    "prune", "licenses", "set", "version", "cache", "bin", "root", "patch", "patch-commit", "env",
                    "setup", "fetch", "deploy", "help", "login", "logout", "whoami", "dedupe", "plugin",
                    "constraints", "npm", "node", "workspaces", "doctor", "fund", "ping", "search", "owner",
                    "dist-tag", "explain", "query", "sbom", "shrinkwrap", "pkg", "prefix", "edit", "explore",
                    "completion", "token", "access", "team", "hook", "org", "star", "stars", "unstar", "docs",
                    "repo", "bugs", "find-dupes", "approve-builds", "self-update", "upgrade-interactive", "tag",
                    "build", "-v", "--version", "-h", "--help", "start", "test", "t", "stop", "restart", "run",
                    "run-script", "rum", "urn", "-r", "--recursive", "-w", "--workspace", "workspace", "--filter",
                    "-F", "-C", "--dir", "--prefix", "--cwd", "turbo", "nx", "lerna", "upgrade"}
        a = list(args)
        recursive = False
        while a and a[0].startswith("-"):  # leading options, some with a value
            opt = a.pop(0)
            if opt in ("-r", "--recursive", "-ws", "--workspaces"):
                recursive = True
            if opt in ("--filter", "-F", "-C", "--dir", "-w", "--workspace", "--prefix", "--cwd") and a \
                    and "=" not in opt:
                if opt in ("-C", "--dir", "--prefix", "--cwd"):
                    cwd = a[0]
                a.pop(0)
        if pm == "yarn" and a[:1] == ["workspace"] and len(a) >= 3:
            a = a[2:]
        if pm == "yarn" and a[:1] == ["workspaces"]:
            return
        if not a:
            return
        sub, rest = a[0], a[1:]
        explicit = sub in ("run", "run-script", "rum", "urn") or (pm == "bun" and sub == "run")
        if explicit:
            rest = [t for t in rest if not t.startswith("-") or t == "--"]
            if not rest or rest[0] == "--":
                return
            name = rest[0]
            if pm == "bun" and re.search(r"\.\w+$", name):
                return  # bun run file.ts
            conf = "high"
        elif pm == "npm":
            if sub not in ("start", "test", "t", "stop", "restart"):
                return
            name = {"t": "test"}.get(sub, sub)
            if name == "start" and self.repo.exists(os.path.join(cwd, "server.js")):
                return
            if name in ("stop", "restart"):
                return  # restart falls back to stop+start, stop is rarely defined; not a lie
            conf = "high"
        elif pm in ("pnpm", "yarn"):
            if sub in builtins - {"start", "test", "t", "build"} or sub.startswith("-"):
                return
            if sub in ("start", "test", "t", "build"):
                name, conf = {"t": "test"}.get(sub, sub), "high"
                if name == "start" and self.repo.exists(os.path.join(cwd, "server.js")):
                    return
            else:
                name, conf = sub, "medium"
                if sub in self.facts.js_deps or sub in self.facts.bins or "/" in sub or "." in sub \
                        and not sub.startswith(".") and re.search(r"\.\w+$", sub):
                    return  # yarn/pnpm run binaries from node_modules/.bin too
        else:
            return
        if PLACEHOLDER.search(name) or not self.facts.packages:
            if not self.facts.packages:
                self.claims["scripts"] += 1
                self.add("scripts", "high", doc.rel, line, cmd, "no package.json anywhere in the repo",
                         "remove the command or point it at the real one")
            return
        self.claims["scripts"] += 1
        if name in self.facts.scripts:
            return
        known = sorted(self.facts.scripts)
        close = difflib.get_close_matches(name, known, n=1, cutoff=0.75)
        ev = "no \"%s\" script in any package.json (%s)" % (
            name, ("scripts: " + ", ".join(known[:12]) + (" ..." if len(known) > 12 else "")) if known else "none")
        if recursive:
            conf = "medium"
        fix = ("use `%s`" % cmd.replace(name, close[0], 1)) if close else \
            "add a \"%s\" script or drop the command" % name
        rep = (cmd, cmd.replace(name, close[0], 1)) if close else None
        self.add("scripts", conf, doc.rel, line, cmd, ev, fix, rep)

    def makefile_for(self, cwd):
        for n in ("GNUmakefile", "makefile", "Makefile"):
            rel = os.path.join(cwd, n) if cwd else n
            if self.repo.exists(rel) and rel.replace(os.sep, "/") in self.repo.fileset:
                return rel.replace(os.sep, "/")
        return None

    def check_make(self, doc, line, cmd, args, cwd):
        targets, a = [], list(args)
        while a:
            t = a.pop(0)
            if t in ("-C", "--directory", "-f", "--file") and a:
                v = a.pop(0)
                if t in ("-C", "--directory"):
                    cwd = os.path.join(cwd, v)
                else:
                    return
            elif t.startswith("-") or "=" in t:
                continue
            else:
                targets.append(t)
        mk = self.makefile_for(cwd)
        self.claims["make"] += 1
        if not mk:
            gen = any(self.repo.exists(os.path.join(cwd, g)) for g in
                      ("CMakeLists.txt", "configure", "configure.ac", "Makefile.am", "Makefile.in", "meson.build",
                       "Makefile.PL", "binding.gyp"))
            if not gen:
                self.add("make", "high", doc.rel, line, cmd, "no Makefile in %s" % (cwd or "the repo root"),
                         "add the Makefile or replace `make` with the real command")
            return
        text = self.repo.read(mk)
        found = set()
        for m in re.finditer(r"^([^\s#:=][^:=#\n]*?)\s*::?(?!=)", text, re.M):
            found |= set(m.group(1).split())
        dynamic = bool(re.search(r"^\s*-?s?include\s", text, re.M) or "%" in "".join(found) or "$(" in "".join(found))
        for t in targets:
            if PLACEHOLDER.search(t) or t in found:
                continue
            close = difflib.get_close_matches(t, sorted(x for x in found if not x.startswith(".")), n=1, cutoff=0.75)
            fix = ("use `make %s`" % close[0]) if close else "add a `%s` target or drop the command" % t
            self.add("make", "medium" if dynamic else "high", doc.rel, line, cmd,
                     "no `%s` target in %s%s" % (t, mk, " (it includes other makefiles or has pattern rules)"
                                                  if dynamic else ""),
                     fix, (cmd, cmd.replace(t, close[0], 1)) if close else None)

    def check_python(self, doc, line, cmd, args, cwd):
        a = list(args)
        while a and a[0].startswith("-") and a[0] not in ("-m", "-c"):
            opt = a.pop(0)
            if opt in ("-X", "-W") and a:
                a.pop(0)
        if not a or a[0] == "-c":
            return
        if a[0] == "-m" and len(a) > 1:
            mod = a[1]
            top = mod.split(".")[0]
            if PLACEHOLDER.search(mod) or top in getattr(sys, "stdlib_module_names", ()) or \
                    norm_dist(top) in self.facts.py_deps or top in KNOWN_PY_TOOLS:
                return
            self.claims["commands"] += 1
            path = mod.replace(".", "/")
            hits = [f for f in self.repo.files if f.endswith(path + ".py") or f.endswith(path + "/__init__.py")
                    or f.endswith(path + "/__main__.py") or f == path + ".py"]
            hits = [f for f in hits if f == path + ".py" or f.startswith(path + "/") or
                    ("/" + path + ".py") in "/" + f or ("/" + path + "/") in "/" + f]
            if hits:
                return
            top_hit = any(("/" + top + "/") in "/" + f or f.endswith("/" + top + ".py") or f == top + ".py"
                          for f in self.repo.files)
            self.add("commands", "medium" if top_hit else "high", doc.rel, line, cmd,
                     "no module `%s` in the repo (no %s.py or %s/ package)" % (mod, path, path),
                     "point the command at the module that exists")
            return
        if re.search(r"\.py$", a[0]):
            self.check_file_arg(doc, line, cmd, a[0], cwd, None)

    def check_file_arg(self, doc, line, cmd, path, cwd, toks, generated_ok=True):
        if placeholder(path) or path.startswith(("http", "-", "~", "/")) or "$" in path:
            return  # absolute paths live on a server or in a container, not in the repo
        self.claims["commands"] += 1
        ok = self.resolve(doc.rel, cwd, path)
        if ok or ok is None:
            return
        clean = os.path.normpath(os.path.join(cwd, path)).replace(os.sep, "/")
        if generated_ok and (self.repo.ignored(clean) or any(seg in GENERATED | {"lib", "bin"}
                                                             for seg in clean.split("/")[:-1])):
            return
        if not generated_ok and self.repo.ignored(clean) and not ENV_EXAMPLE_RX.match(os.path.basename(clean)):
            return
        other = self.basename_elsewhere(path)
        fix = ("did you mean `%s`?" % other[0]) if len(other) == 1 else "fix the path or drop the command"
        rep = (path, other[0]) if len(other) == 1 and not cwd else None
        self.add("commands", "medium" if other or cwd or getattr(self, "_inline", False) else "high", doc.rel, line,
                 cmd,
                 "%s does not exist%s" % (path, (" (found: %s)" % ", ".join(other)) if other else ""), fix, rep)

    def check_flags(self, doc, line, cmd, toks):
        flags = []
        for t in toks[1:]:
            if t == "--":
                break
            m = re.match(r"^--([a-zA-Z][\w-]*)", t)
            if m and m.group(1) not in ("help", "version", "verbose"):
                flags.append(m.group(1))
        if not flags:
            return
        src = [(r, t) for r, t in self.corpus() if self.repo.kind(r) == "code" and not is_test_file(r)]
        if not src:
            return
        dashed_style = any(re.search(r"['\"`]--[a-z]", t) or re.search(r"\.option\(|add_argument\(|click\.option",
                                                                         t) for _, t in src)
        for f in flags:
            self.claims["flags"] += 1
            variants = {f, f.replace("-", "_"), camel(f)}
            rx = re.compile(r"(?<![\w-])(--)?(%s)(?![\w-])" % "|".join(re.escape(v) for v in variants))
            if any(rx.search(t) for _, t in src):
                continue
            self.add("flags", "medium" if dashed_style else "low", doc.rel, line, cmd,
                     "`--%s` (or %s) appears nowhere in the source" % (f, "/".join(sorted(variants - {f}))),
                     "drop the flag or name the one the CLI defines")

    def check_paths(self, doc):
        for line, span, in_link, raw in doc.spans():
            s = span.strip().rstrip(".,:;")
            if " " in s or len(s) < 3 or len(s) > 150 or in_link:
                continue
            if re.match(r"^[a-z]+://|^[\w.+-]+@|^@|^-|^\.\.?$|^#|^[A-Z][A-Z0-9_]+(=.*)?$", s) or placeholder(s):
                continue
            if re.search(r"[(),=\"'`:;]", s):
                continue
            has_ext = re.search(r"\.(md|json|ya?ml|toml|py|[cm]?[jt]sx?|sh|go|rs|rb|txt|cfg|ini|lock|sql|html|css|"
                                r"scss|env\.example|example|sample|conf|dockerfile|prisma|graphql|proto|ipynb|csv)$",
                                s, re.I)
            path = s[2:] if s.startswith("./") else s.lstrip("/")
            first = path.split("/")[0]
            if s.startswith("/") and not (has_ext and self.repo.exists(first)):
                continue  # a URL route or slash command, not a repo path
            if re.match(r"^\.\w{1,6}$", s) or re.match(r"^[\w.-]+/$", s):
                continue  # a file extension, or a bare folder name that may be a prefix or route
            if "/" in path.rstrip("/"):
                # a repo path only when its first folder exists; otherwise it is likely a package or route
                if not (self.repo.exists(first) or self.repo.exists(os.path.join(os.path.dirname(doc.rel), first))):
                    if not s.startswith("./"):
                        continue
            elif not (has_ext or s.startswith("./") or s.endswith("/")):
                continue
            if re.match(r"^v?\d+(\.\d+)+$", path) or re.match(r"^[\w-]+\.(com|org|io|dev|net|app|co|ai|sh)$", path):
                continue
            ok = self.resolve(doc.rel, "", path)
            if ok or ok is None or self.repo.ignored(path.rstrip("/")):
                continue
            if any(seg in GENERATED for seg in path.strip("/").split("/")):
                continue  # build output that exists only after a build
            self.claims["paths"] += 1
            other = self.basename_elsewhere(path)
            if "/" not in path.rstrip("/") and other:
                continue  # a bare name that exists somewhere is a generic mention, not a location claim
            if "/" not in path.rstrip("/"):
                conf = "low"  # a bare file name may be one the user creates
            elif other:
                conf = "medium"
            else:
                conf = "high"
            fix = ("did you mean `%s`?" % other[0]) if len(other) == 1 else "update or remove the path"
            self.add("paths", conf, doc.rel, line, "`%s`" % span,
                     "%s does not exist%s" % (path, (" (found: %s)" % ", ".join(other)) if other else ""),
                     fix, ("`%s`" % span, "`%s`" % other[0]) if len(other) == 1 else None)
        # count the paths that held too, so the score has a denominator
        for line, span, in_link, raw in doc.spans():
            s = span.strip()
            if "/" in s and " " not in s and not PLACEHOLDER.search(s) and self.resolve(doc.rel, "", s.lstrip("./")):
                self.claims["paths"] += 1

    def check_versions(self, doc):
        facts = self.version_facts()
        for n, ln in doc.prose + [x for _, body in doc.fences for x in body]:
            for runtime, rx in (("node", r"\bnode(?:\.?js)?\s*(?:version\s*)?(>=|≥|\^|~|v|version)?\s*v?(\d{1,2})"
                                         r"(?:\.\d+|\.x)*\s*(\+|or (?:higher|later|newer|above))?"),
                                ("python", r"\bpython\s*(>=|≥|\^|~|version)?\s*(3\.\d{1,2}|2\.7)(?:\.\d+|\.x)*\s*"
                                           r"(\+|or (?:higher|later|newer|above))?")):
                ms = [m for m in re.finditer(rx, ln, re.I)]
                if len({m.group(2) for m in ms}) != 1 or re.search(r"https?://\S*" + runtime, ln, re.I):
                    continue
                m = ms[0]
                if runtime == "python" and re.match(r"^python3?(\.\d+)?\s+-", ln.strip()):
                    continue
                if runtime == "node" and m.group(0).lower().startswith("node") and re.search(
                        r"node[\s_-]?modules|nodes?\b\s+\d+\s+(?:and|to)", ln, re.I):
                    continue
                said = ver(m.group(2))
                at_least = bool(m.group(3)) or (m.group(1) or "") in (">=", "≥", "^")
                if not (at_least or re.search(r"requir|prerequisite|need|install|support|minimum|use|tested|"
                                              r"engine|version|runtime", ln, re.I)):
                    continue
                f = facts.get(runtime)
                if not f:
                    continue
                self.claims["versions"] += 1
                minimum, min_src, pins = f
                shown = m.group(0).strip()
                if minimum and said < minimum:
                    newv = fmt_ver(minimum, runtime)
                    self.add("versions", "high", doc.rel, n, shown,
                             "%s requires %s %s" % (min_src, runtime_name(runtime), min_src_val(f)),
                             "say %s %s+" % (runtime_name(runtime), newv),
                             (shown, shown.replace(m.group(2), newv, 1)))
                    continue
                for pin, src in pins:
                    if pin == said or (at_least and pin >= said) or tuple(pin[:len(said)]) == said:
                        continue
                    if at_least and pin < said:
                        self.add("versions", "medium", doc.rel, n, shown,
                                 "%s pins %s %s, below what the docs require" % (src, runtime_name(runtime),
                                                                                fmt_ver(pin, runtime)),
                                 "align %s with the docs, or lower the docs' minimum" % src)
                    elif not at_least and not minimum:
                        self.add("versions", "medium", doc.rel, n, shown,
                                 "%s pins %s %s" % (src, runtime_name(runtime), fmt_ver(pin, runtime)),
                                 "say %s %s" % (runtime_name(runtime), fmt_ver(pin, runtime)),
                                 (shown, shown.replace(m.group(2), fmt_ver(pin, runtime), 1)))
                    break

    def version_facts(self):
        if hasattr(self, "_vf"):
            return self._vf
        out = {}
        eng = ((self.facts.root_pkg.get("engines") or {}) if isinstance(self.facts.root_pkg, dict) else {}).get("node")
        nmin = min_from_spec(eng, "node") if isinstance(eng, str) else None
        npins = []
        for f in (".nvmrc", ".node-version"):
            if f in self.repo.fileset:
                m = re.search(r"(\d+)(?:\.(\d+))?", self.repo.read(f))
                if m:
                    npins.append(((int(m.group(1)),), f))
        tv = self.repo.read(".tool-versions") if ".tool-versions" in self.repo.fileset else ""
        m = re.search(r"^nodejs\s+(\d+)", tv, re.M)
        if m:
            npins.append(((int(m.group(1)),), ".tool-versions"))
        if nmin or npins:
            out["node"] = (nmin, "package.json engines.node" if nmin else None, npins)
        pmin = min_from_spec(self.facts.requires_python, "python") if self.facts.requires_python else None
        ppins = []
        if ".python-version" in self.repo.fileset:
            m = re.search(r"(\d)\.(\d+)", self.repo.read(".python-version"))
            if m:
                ppins.append(((int(m.group(1)), int(m.group(2))), ".python-version"))
        m = re.search(r"^python\s+(\d)\.(\d+)", tv, re.M)
        if m:
            ppins.append(((int(m.group(1)), int(m.group(2))), ".tool-versions"))
        if "runtime.txt" in self.repo.fileset:
            m = re.search(r"python-(\d)\.(\d+)", self.repo.read("runtime.txt"))
            if m:
                ppins.append(((int(m.group(1)), int(m.group(2))), "runtime.txt"))
        if pmin or ppins:
            out["python"] = (pmin, "requires-python" if pmin else None, ppins)
        self._vf = out
        return out

    def check_badges(self, doc):
        rx = re.compile(r"github\.com/([\w.-]+)/([\w.-]+)/actions/workflows/([\w.-]+\.ya?ml)|"
                        r"img\.shields\.io/github/(?:actions/)?workflow/status/([\w.-]+)/([\w.-]+)/([\w.-]+\.ya?ml)")
        wf = {f.rsplit("/", 1)[-1] for f in self.repo.files if f.startswith(".github/workflows/")}
        for n, ln in enumerate(doc.lines, 1):
            for m in rx.finditer(ln):
                owner, repo, file = (m.group(1), m.group(2), m.group(3)) if m.group(3) else \
                    (m.group(4), m.group(5), m.group(6))
                if self.facts.remote and (owner.lower(), repo.lower()) != self.facts.remote:
                    continue  # a badge for another repo
                self.claims["badges"] += 1
                if file in wf:
                    continue
                close = difflib.get_close_matches(file, sorted(wf), n=1, cutoff=0.5)
                self.add("badges", "high" if self.facts.remote else "medium", doc.rel, n, file,
                         ".github/workflows/%s does not exist (workflows: %s)" % (file, ", ".join(sorted(wf)) or
                                                                                  "none"),
                         ("point the badge at %s" % close[0]) if close else "remove the badge or add the workflow",
                         (file, close[0]) if len(wf) == 1 and close else None)
            if re.search(r"travis-ci\.(org|com)/", ln) and ".travis.yml" not in self.repo.fileset:
                self.claims["badges"] += 1
                self.add("badges", "medium", doc.rel, n, "Travis CI badge", "no .travis.yml in the repo",
                         "remove the badge or point it at the CI you use")
            if re.search(r"circleci\.com/", ln) and not any(f.startswith(".circleci/") for f in self.repo.files):
                self.claims["badges"] += 1
                self.add("badges", "medium", doc.rel, n, "CircleCI badge", "no .circleci/ config in the repo",
                         "remove the badge or point it at the CI you use")

    def check_ports(self, doc):
        rx = re.compile(r"(?:localhost|127\.0\.0\.1|0\.0\.0\.0):(\d{2,5})\b")
        for n, ln in doc.prose + [x for _, body in doc.fences for x in body]:
            for m in rx.finditer(ln):
                port = m.group(1)
                if port in SERVICE_PORTS:
                    continue
                self.claims["ports"] += 1
                if self.appears(r"(?<![\d.])%s(?![\d])" % port):
                    continue
                if any(port in FRAMEWORK_PORTS.get(d, ()) for d in self.facts.js_deps | self.facts.py_deps):
                    continue
                defaults = self.code_ports()
                if not defaults:
                    continue  # no clear default in code: cannot say the docs are wrong
                ports = sorted({p for p, _, _ in defaults})
                conf = "medium" if len(ports) == 1 else "low"
                p0, rel, l0 = defaults[0]
                self.add("ports", conf, doc.rel, n, m.group(0),
                         "%s appears nowhere in code or config; the code defaults to %s (%s:%d)" % (
                             port, " or ".join(ports), rel, l0),
                         "use port %s" % ports[0] if len(ports) == 1 else "check which port the app listens on",
                         (m.group(0), m.group(0).replace(port, ports[0])) if len(ports) == 1 else None)

    def code_ports(self):
        if not hasattr(self, "_ports"):
            pats = [r"\bPORT\b[^\n]{0,40}?(?:\|\||\?\?|,|or|:-|default=?)\s*['\"]?(\d{4,5})\b",
                    r"\.listen\(\s*(\d{4,5})\b", r"\bport\s*[:=]\s*['\"]?(\d{4,5})\b",
                    r"--port[ =](\d{4,5})\b", r"^EXPOSE\s+(\d{4,5})", r"['\"](\d{4,5}):\d{4,5}['\"]",
                    r"-p\s+(\d{4,5})\b"]
            found = []
            for rel, text in self.corpus():
                if is_test_file(rel):
                    continue
                for p in pats:
                    for m in re.finditer(p, text, re.M | re.I):
                        if m.group(1) not in SERVICE_PORTS:
                            found.append((m.group(1), rel, text.count("\n", 0, m.start()) + 1))
            self._ports = found
        return self._ports

    def check_install(self):
        js = self.facts.locks | ({self.facts.package_manager} if self.facts.package_manager else set())
        uses = {}
        for doc in self.docs:
            for line, cmd, cwd, _ in self.shell_lines(doc):
                toks = strip_prefix(cmd.split())
                if len(toks) < 1 or toks[0] not in ("npm", "pnpm", "yarn", "bun") or cwd:
                    continue
                rest = [t for t in toks[1:] if not t.startswith("-")]
                if any(t in ("-g", "--global") for t in toks) or "global" in rest:
                    continue
                if toks[0] == "yarn" and not rest:
                    uses.setdefault("yarn", []).append((doc.rel, line, cmd))
                elif rest and rest[0] in ("install", "i", "ci") and len(rest) == 1:
                    uses.setdefault(toks[0], []).append((doc.rel, line, cmd))
            for line, cmd, cwd, _ in self.shell_lines(doc):
                self.check_py_install(doc, line, cmd, cwd)
        if not uses or not js:
            return
        self.claims["install"] += 1
        if len(js) != 1 or len(uses) != 1:
            return
        real, said = next(iter(js)), next(iter(uses))
        if real == said:
            return
        src = ("packageManager in package.json" if not self.facts.locks else
               "the only lockfile is " + next(f for f in self.repo.files if lock_manager(f) == real))
        for rel, line, cmd in uses[said]:
            new = "%s install" % real
            self.add("install", "high", rel, line, cmd, "%s, so `%s` ignores the pinned versions" % (src, cmd),
                     "use `%s`" % new, (cmd, new))

    def check_py_install(self, doc, line, cmd, cwd=""):
        toks = strip_prefix(cmd.split())
        if not toks:
            return
        head, rest = toks[0], toks[1:]
        has = {f[len(cwd.rstrip("/")) + 1:] for f in self.repo.files if f.startswith(cwd.rstrip("/") + "/")} \
            if cwd else self.repo.fileset
        bad = None
        if head == "poetry" and rest[:1] == ["install"] and not self.facts.poetry and "poetry.lock" not in has:
            bad = "no [tool.poetry] section or poetry.lock"
        elif head == "pipenv" and rest[:1] == ["install"] and len(rest) == 1 and "Pipfile" not in has:
            bad = "no Pipfile"
        elif head == "uv" and rest[:1] == ["sync"] and "pyproject.toml" not in has:
            bad = "no pyproject.toml"
        elif head in ("pip", "pip3") and rest[:1] == ["install"]:
            for i, t in enumerate(rest):
                if t in ("-r", "--requirement") and i + 1 < len(rest):
                    req = rest[i + 1]
                    if not PLACEHOLDER.search(req) and not self.resolve(doc.rel, cwd, req):
                        bad = "%s does not exist" % req
                if t in ("-e", "--editable") and i + 1 < len(rest) and rest[i + 1] in (".", "./") and not (
                        "pyproject.toml" in has or "setup.py" in has or "setup.cfg" in has):
                    bad = "no pyproject.toml, setup.py or setup.cfg to install from"
        elif head in ("bundle",) or head not in ("poetry", "pipenv", "uv", "pip", "pip3"):
            return
        if head in ("poetry", "pipenv", "uv") or (head in ("pip", "pip3") and
                                                 any(t in rest for t in ("-r", "--requirement", "-e", "--editable"))):
            self.claims["install"] += 1
        if bad:
            self.add("install", "high", doc.rel, line, cmd, bad, "use the install command the repo supports")

    def check_env(self):
        reads = {}
        rxs = [r"process\.env\.([A-Z_][A-Z0-9_]*)", r"process\.env\[\s*['\"]([A-Z_][A-Z0-9_]*)['\"]",
               r"import\.meta\.env\.([A-Z_][A-Z0-9_]*)", r"Deno\.env\.get\(\s*['\"]([A-Z_][A-Z0-9_]*)",
               r"Bun\.env\.([A-Z_][A-Z0-9_]*)",
               r"os\.environ\[\s*['\"]([A-Z_][A-Z0-9_]*)", r"os\.environ\.get\(\s*['\"]([A-Z_][A-Z0-9_]*)",
               r"os\.getenv\(\s*['\"]([A-Z_][A-Z0-9_]*)", r"environ\.get\(\s*['\"]([A-Z_][A-Z0-9_]*)",
               r"\bENV\[\s*['\"]([A-Z_][A-Z0-9_]*)", r"\bENV\.fetch\(\s*['\"]([A-Z_][A-Z0-9_]*)",
               r"os\.(?:Getenv|LookupEnv)\(\s*\"([A-Z_][A-Z0-9_]*)", r"env::var\(\s*\"([A-Z_][A-Z0-9_]*)",
               r"System\.getenv\(\s*\"([A-Z_][A-Z0-9_]*)", r"\bgetenv\(\s*['\"]([A-Z_][A-Z0-9_]*)",
               r"\$_ENV\[\s*['\"]([A-Z_][A-Z0-9_]*)", r"Environment\.GetEnvironmentVariable\(\s*\"([A-Z_][A-Z0-9_]*)"]
        big = re.compile("|".join("(?:%s)" % r for r in rxs))
        for rel, text in self.corpus():
            if self.repo.kind(rel) != "code" or is_test_file(rel):
                continue
            for m in big.finditer(text):
                name = next(g for g in m.groups() if g)
                if name not in reads:
                    reads[name] = (rel, text.count("\n", 0, m.start()) + 1)
        documented_text = "\n".join(self.repo.read(f) for f in self.repo.files
                                    if self.repo.kind(f) in ("doc", "envdoc") and not self.repo.ignored(f))
        documented_text += "\n".join(t for r, t in self.corpus() if re.search(r"compose.*\.ya?ml$|\.ya?ml$", r))
        missing = sorted(n for n in reads if n not in PLATFORM_ENV and not n.startswith(PLATFORM_PREFIX)
                         and not re.search(r"(?<![A-Z0-9_])%s(?![A-Z0-9_])" % n, documented_text))
        if reads:
            self.claims["env"] += 1
        if missing:
            ex = next((f for f in self.repo.files if ENV_EXAMPLE_RX.match(os.path.basename(f))), None)
            ev = "; ".join("%s (%s:%d)" % (n, reads[n][0], reads[n][1]) for n in missing[:8])
            ev += " ..." if len(missing) > 8 else ""
            target = ex or ".env.example"
            self.add("env", "medium", self.readme or "README.md", 0,
                     "%d env var%s the code reads" % (len(missing), "" if len(missing) == 1 else "s"),
                     "read in code, mentioned in no doc, .env example or compose file: " + ev,
                     "document them in %s:\n%s" % (target, "\n".join("%s=" % n for n in missing)))
        # documented vars that nothing reads
        for doc in self.docs:
            names = {}
            for n, ln in [x for _, body in doc.fences for x in body]:
                m = re.match(r"^\s*(?:export\s+|set\s+|\$env:)?([A-Z][A-Z0-9]*_[A-Z0-9_]+)\s*=", ln)
                if m:
                    names.setdefault(m.group(1), (n, "medium"))
            for n, span, _, _ in doc.spans():
                m = re.match(r"^([A-Z][A-Z0-9]*_[A-Z0-9_]+)(=.*)?$", span)
                if m:
                    names.setdefault(m.group(1), (n, "low"))
            for name, (n, conf) in sorted(names.items()):
                if name in PLATFORM_ENV or name.startswith(PLATFORM_PREFIX) or name in reads:
                    continue
                if re.search(r"\$\{?%s\b" % name, doc.text):
                    continue  # a shell variable the doc's own commands use
                self.claims["env"] += 1
                if self.env_mentioned(name, reads, names):
                    continue
                self.add("env", conf if conf == "low" else "low" if len(name) < 6 else "medium", doc.rel, n, name,
                         "no code or config file mentions %s, in any letter case" % name,
                         "remove it from the docs, or wire it up in the code")
        for f in self.repo.files:
            if not ENV_EXAMPLE_RX.match(os.path.basename(f)):
                continue
            for n, ln in enumerate(self.repo.read(f).splitlines(), 1):
                m = re.match(r"^\s*(?:export\s+)?([A-Z][A-Z0-9_]*)\s*=", ln)
                if not m or m.group(1) in reads or m.group(1) in PLATFORM_ENV or \
                        m.group(1).startswith(PLATFORM_PREFIX):
                    continue
                self.claims["env"] += 1
                if self.env_mentioned(m.group(1), reads, {}):
                    continue
                self.add("env", "low", f, n, m.group(1), "no code or config file mentions %s" % m.group(1),
                         "delete the line, or wire it up in the code")

    def env_mentioned(self, name, reads, documented):
        """Read anywhere in code or config, in any letter case, or through a settings prefix (pydantic env_prefix)."""
        if any(o != name and o.endswith("_" + name) for o in list(reads) + list(documented)):
            return True  # shorthand for a longer documented name
        word = r"(?i)(?<![A-Za-z0-9_])%s(?![A-Za-z0-9_])"
        if self.appears(word % re.escape(name)):
            return True
        if "_" in name:
            prefix, rest = name.split("_", 1)
            if len(rest) > 2 and self.appears(r"(?i)['\"]%s_['\"]" % re.escape(prefix)) and \
                    self.appears(word % re.escape(rest)):
                return True
        return False

    # result -----------------------------------------------------------------------------------
    def result(self):
        claims = sum(self.claims.values())
        weight = sum(CONF[f["confidence"]] for f in self.findings)
        lies = [f for f in self.findings if f["confidence"] != "low"]
        fixed = min(SCORE_FIXED_CAP, sum(SCORE_FIXED[f["confidence"]] for f in self.findings))
        score = None if not claims else max(0, round(100 * (claims - min(weight, claims)) / claims - fixed))
        counts = {c: sum(1 for f in self.findings if f["confidence"] == c) for c in CONF}
        by = {}
        for f in lies:
            by[f["check"]] = by.get(f["check"], 0) + 1
        for i, f in enumerate(self.findings, 1):
            f["rank"] = i
        return {"readme": self.readme, "docs": [d.rel for d in self.docs], "score": score, "lies": len(lies),
                "confidence": counts, "claims_checked": claims, "claims_by_check": dict(self.claims),
                "lies_by_check": by, "findings": self.findings, "verdict": verdict(score, len(lies)),
                "score_rule": "100 x (claims - weighted findings) / claims, minus 5 per high and 2 per medium "
                              "finding (at most 50); weights high 1, medium 0.6, low 0.25",
                "not_checked": ["external URLs and badge images (never fetched)",
                                "markdown link and anchor targets (see readme-glow-up)",
                                "commands inside docker or remote shells", "prose claims about behaviour"]}


KNOWN_PY_TOOLS = {"pip", "pytest", "venv", "virtualenv", "uvicorn", "gunicorn", "black", "mypy", "build", "twine",
                  "flake8", "pylint", "ruff", "isort", "coverage", "alembic", "celery", "streamlit", "jupyter",
                  "ipykernel", "playwright", "spacy", "nltk", "django", "flask", "pipx", "poetry", "hatch", "tox",
                  "nox", "pre_commit", "pre-commit", "mkdocs", "sphinx", "grpc_tools", "pyinstaller", "uv",
                  "torch", "pdb", "debugpy", "locust", "behave", "manim", "rasa", "gradio", "fastapi", "httpx"}
SERVICE_PORTS = {"5432", "3306", "6379", "27017", "9200", "5672", "15672", "11211", "2181", "9092", "1025", "8025",
                 "9000", "9001", "5050", "4317", "4318", "16686", "9090", "3100", "8086", "1433", "1521", "26257",
                 "7687", "7474", "8200", "8500", "2379", "4566", "54321", "54322", "54323", "54324"}
FRAMEWORK_PORTS = {"next": ("3000",), "react-scripts": ("3000",), "vite": ("5173", "4173"), "nuxt": ("3000",),
                   "@sveltejs/kit": ("5173",), "astro": ("4321",), "@angular/cli": ("4200",), "@angular/core": ("4200",),
                   "gatsby": ("8000", "9000"), "@remix-run/dev": ("3000", "5173"), "storybook": ("6006",),
                   "@storybook/react": ("6006",), "expo": ("8081", "19006", "19000"), "react-native": ("8081",),
                   "express": ("3000",), "@nestjs/core": ("3000",), "django": ("8000",), "flask": ("5000",),
                   "fastapi": ("8000",), "uvicorn": ("8000",), "streamlit": ("8501",), "gradio": ("7860",),
                   "jupyter": ("8888",), "mkdocs": ("8000",), "@docusaurus/core": ("3000",), "vitepress": ("5173",),
                   "webpack-dev-server": ("8080",), "parcel": ("1234",), "wrangler": ("8787",), "hono": ("3000",),
                   "@vue/cli-service": ("8080",), "electron-vite": ("5173",), "eleventy": ("8080",),
                   "@11ty/eleventy": ("8080",), "serve": ("3000",), "http-server": ("8080",), "firebase-tools":
                   ("5000", "4000"), "vercel": ("3000",), "netlify-cli": ("8888",), "@tauri-apps/cli": ("1420",)}
PLATFORM_ENV = {"NODE_ENV", "PATH", "HOME", "USER", "CI", "PWD", "SHELL", "TERM", "LANG", "TZ", "HOSTNAME", "TMPDIR",
                "TEMP", "TMP", "DEBUG", "NODE_OPTIONS", "EDITOR", "VISUAL", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
                "XDG_CACHE_HOME", "APPDATA", "LOCALAPPDATA", "USERPROFILE", "COLUMNS", "LINES", "NO_COLOR",
                "FORCE_COLOR", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "VIRTUAL_ENV", "PYTHONPATH", "LOGNAME",
                "DISPLAY", "SSH_AUTH_SOCK", "LC_ALL", "BASE_URL", "MODE", "DEV", "PROD", "SSR", "VERCEL", "NETLIFY",
                "PORT", "HOST", "KUBERNETES_SERVICE_HOST", "DYNO", "RENDER", "FLY_APP_NAME", "JEST_WORKER_ID",
                "VITEST", "PLAYWRIGHT_TEST_BASE_URL", "PYTEST_CURRENT_TEST", "COMPUTERNAME", "WINDIR", "SystemRoot"}
PLATFORM_PREFIX = ("npm_", "GITHUB_", "RUNNER_", "VERCEL_", "NETLIFY_", "RAILWAY_", "RENDER_", "LC_", "XDG_",
                   "AWS_LAMBDA_", "FLY_", "CF_PAGES", "GITLAB_", "CI_", "BUILDKITE", "CIRCLE", "TRAVIS", "ACTIONS_",
                   "RUNNER", "HEROKU_", "K_SERVICE", "GOOGLE_CLOUD_", "PYTHON", "CONDA_", "VSCODE_", "TERM_")


def placeholder(path):
    """`<name>.json`, `path/to/x`, `your-app/` ... but not a real `.env.example`."""
    return bool(PLACEHOLDER.search(path)) and not ENV_EXAMPLE_RX.match(path.rstrip("/").rsplit("/", 1)[-1])


def strip_prefix(toks):
    """Drop wrappers that do not change what runs: sudo, env VAR=x, VAR=x, time, uv/poetry run, npx."""
    t = list(toks)
    while t:
        if t[0] in ("sudo", "time", "exec", "command", "nohup", "env") or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", t[0]):
            t.pop(0)
        elif t[0] in ("uv", "poetry", "pipenv", "pdm", "rye", "hatch") and t[1:2] == ["run"]:
            t = t[2:]
        elif t[0] in ("npx", "bunx", "pnpx") or t[:2] in (["pnpm", "exec"], ["yarn", "exec"]):
            t = t[1:] if t[0] in ("npx", "bunx", "pnpx") else t[2:]
            while t and t[0].startswith("-"):
                t.pop(0)
        else:
            break
    return t


def camel(s):
    parts = s.split("-")
    return parts[0] + "".join(p[:1].upper() + p[1:] for p in parts[1:])


def ver(s):
    return tuple(int(x) for x in s.split(".") if x.isdigit())


def fmt_ver(v, runtime):
    return ".".join(str(x) for x in (v[:2] if runtime == "python" else v[:1]))


def runtime_name(r):
    return {"node": "Node.js", "python": "Python"}[r]


def min_src_val(f):
    return "(declared minimum %s)" % ".".join(str(x) for x in f[0])


def min_from_spec(spec, runtime):
    """Lowest version a spec allows: '>=18', '^20.1', '~3.11', '>=3.10,<4', '18.x', '3.11.*'. None if unclear."""
    if not spec:
        return None
    lows = []
    for part in re.split(r"\s*\|\|\s*", str(spec)):
        m = re.search(r"(?:>=|\^|~=?|==)?\s*v?(\d+)(?:\.(\d+|x|\*))?", part)
        if not m or re.match(r"^\s*<", part):
            continue
        major = int(m.group(1))
        minor = int(m.group(2)) if m.group(2) and m.group(2).isdigit() else 0
        if re.match(r"^\s*>\s*\d", part):
            minor += 1 if runtime == "python" else 0
            major += 1 if runtime == "node" else 0
        lows.append((major, minor) if runtime == "python" else (major,))
    return min(lows) if lows else None


def verdict(score, lies):
    if score is None:
        return "Nothing checkable: the docs make no claims this script can test."
    if lies == 0:
        return "Every checkable claim holds."
    if score >= 90:
        return "Mostly honest. A few claims drifted."
    if score >= 70:
        return "Drifting. New contributors will hit these."
    if score >= 50:
        return "Your README is writing fiction."
    return "Your README and your code have stopped talking."


# --------------------------------------------------------------------------------------------- output
def where(f):
    return "%s:%d" % (f["doc"], f["line"]) if f["line"] else f["doc"]


def report(data):
    out = ["README fact-check: %s%s" % (data["readme"], (" (+%d docs)" % (len(data["docs"]) - 1))
                                        if len(data["docs"]) > 1 else "")]
    sc = "n/a" if data["score"] is None else "%d/100" % data["score"]
    c = data["confidence"]
    out.append("Truth score %s · %d lie%s (%d high, %d medium) · %d low-confidence note%s · %d claims checked" % (
        sc, data["lies"], "" if data["lies"] == 1 else "s", c["high"], c["medium"], c["low"],
        "" if c["low"] == 1 else "s", data["claims_checked"]))
    out.append(data["verdict"])
    out.append("")
    for f in data["findings"]:
        out.append("%d. [%s] %s  %s  %s" % (f["rank"], f["confidence"], CHECK_LABEL[f["check"]], where(f),
                                           f["claim"]))
        out.append("   evidence: " + f["evidence"])
        out.append("   fix: " + f["fix"].replace("\n", "\n        "))
    if not data["findings"]:
        out.append("No contradictions found.")
    out.append("")
    out.append("Claims checked: " + ", ".join("%s %d" % (CHECK_LABEL[k], v)
                                              for k, v in data["claims_by_check"].items() if v))
    out.append("Not checked: " + "; ".join(data["not_checked"]))
    out.append("Score: " + data["score_rule"])
    return "\n".join(out) + "\n"


def markdown(data):
    sc = "n/a" if data["score"] is None else "%d/100" % data["score"]
    out = ["# README fact-check: `%s`" % data["readme"], "",
           "**Truth score %s** · %d lies · %d claims checked · %s" % (sc, data["lies"], data["claims_checked"],
                                                                     data["verdict"]), ""]
    if data["findings"]:
        out += ["| # | Confidence | Check | Where | Claim | Evidence | Fix |", "|---:|---|---|---|---|---|---|"]
        for f in data["findings"]:
            cell = [str(f["rank"]), f["confidence"], CHECK_LABEL[f["check"]], "`%s`" % where(f),
                    f["claim"], f["evidence"], f["fix"].replace("\n", "<br>")]
            out.append("| " + " | ".join(x.replace("|", "\\|") for x in cell) + " |")
    else:
        out.append("No contradictions found.")
    out += ["", "Not checked: " + "; ".join(data["not_checked"]) + ".", "", "Score: " + data["score_rule"] + "."]
    return "\n".join(out) + "\n"


def fix_suggestions(data, root):
    """Unified diff of the unambiguous fixes, then the ones a human must write as # comments."""
    out, manual, by_doc = [], [], {}
    for f in data["findings"]:
        if f["replace"] and f["line"] and f["confidence"] != "low":
            by_doc.setdefault(f["doc"], []).append(f)
        else:
            manual.append(f)
    for f in manual:
        out.append("# %s %s [%s]: %s" % (where(f), CHECK_LABEL[f["check"]], f["confidence"],
                                        f["fix"].replace("\n", "\n#   ")))
    for doc, fs in sorted(by_doc.items()):
        try:
            with open(os.path.join(root, doc), encoding="utf-8") as fh:
                old = fh.read().splitlines(keepends=True)
        except OSError:
            continue
        new = list(old)
        for f in fs:
            i = f["line"] - 1
            a, b = f["replace"]
            if 0 <= i < len(new) and a in new[i]:
                new[i] = new[i].replace(a, b, 1)
        out.extend(x.rstrip("\n") for x in difflib.unified_diff(old, new, "a/" + doc, "b/" + doc))
    if not out:
        out.append("# nothing to fix")
    return "\n".join(out) + "\n"


CREDIT = "made with github.com/milad-ahmd/agent-skills"
THEMES = {"dark": dict(bg="#111318", panel="#1c1f27", fg="#f4f4f5", muted="#a1a1aa", accent="#3ddc97",
                       bad="#ff5a36"),
          "light": dict(bg="#ffffff", panel="#f4f4f5", fg="#18181b", muted="#52525b", accent="#0f9d63",
                        bad="#e0401f")}


def svg_card(data, theme="dark", square=False, credit=True):
    """Numbers and check names only. Never paths, script names, env var names or doc text."""
    t = THEMES[theme]
    W, H = (1080, 1080) if square else (1200, 630)
    s = data["score"]
    col = t["accent"] if s is not None and s >= 80 else t["bad"]
    el = ['<rect width="%d" height="%d" fill="%s"/>' % (W, H, t["bg"]),
          '<rect x="0" y="0" width="12" height="%d" fill="%s"/>' % (H, col)]

    def text(x, y, body, size, color, weight="400", anchor="start"):
        el.append('<text x="%d" y="%d" font-size="%d" font-weight="%s" fill="%s" text-anchor="%s">%s</text>'
                  % (x, y, size, weight, color, anchor, escape(body)))

    text(60, 72, "README TRUTH SCORE", 24, col, "700")
    text(60, 175 if not square else 210, "n/a" if s is None else "%d/100" % s, 104 if not square else 140,
         t["fg"], "800")
    lies = data["lies"]
    text(60, 228 if not square else 275, "%d lie%s" % (lies, "" if lies == 1 else "s") if lies else "0 lies found",
         34, col, "700")
    text(60, 268 if not square else 320, data["verdict"][:72], 22, t["muted"])
    y, h = (300, 50) if not square else (370, 70)
    rows = sorted(data["lies_by_check"].items(), key=lambda kv: (-kv[1], CHECK_ORDER.index(kv[0])))
    rows = rows[:4 if not square else 7]
    biggest = max([v for _, v in rows] or [1])
    for name, n in rows:
        el.append('<rect x="60" y="%d" width="%d" height="%d" rx="8" fill="%s"/>' % (y, W - 120, h - 8, t["panel"]))
        bar = int((W - 520) * n / biggest)
        el.append('<rect x="330" y="%d" width="%d" height="%d" rx="6" fill="%s"/>' % (y + 10, max(bar, 6),
                                                                                       h - 28, col))
        text(84, y + h // 2 + 2, CHECK_LABEL[name], 22, t["fg"], "600")
        text(W - 84, y + h // 2 + 2, str(n), 22, t["fg"], "700", "end")
        y += h
    if not rows:
        text(60, y + 40, "Every claim it could test matches the code.", 28, t["fg"], "700")
    c = data["confidence"]
    text(60, H - 56, "%d claims checked against the code" % data["claims_checked"], 22, t["fg"], "700")
    text(60, H - 22, "%d high · %d medium · %d low confidence" % (c["high"], c["medium"], c["low"]), 18, t["muted"])
    if credit:
        text(W - 40, 44, CREDIT, 16, t["muted"], anchor="end")
    title = "README truth score %s, %d lies" % ("n/a" if s is None else "%d/100" % s, lies)
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" '
            'font-family="Inter, \'Helvetica Neue\', Arial, sans-serif">\n<title>%s</title>\n%s\n</svg>\n'
            % (W, H, W, H, escape(title), "\n".join(el)))


def check(path=".", readme=None, docs=False):
    c = Checker(path, readme, docs)
    if not c.readme:
        return None
    return c.run()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog="Exit codes: 0 no high-confidence lie, 1 at least one, 2 no README or bad path")
    p.add_argument("path", nargs="?", default=".")
    p.add_argument("--readme", help="doc to check, relative to PATH")
    p.add_argument("--docs", action="store_true", help="also check CONTRIBUTING.md and docs/*.md")
    fmt = p.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true")
    fmt.add_argument("--md", action="store_true")
    fmt.add_argument("--fix-suggestions", action="store_true", help="unified diff of the unambiguous fixes")
    p.add_argument("--svg")
    p.add_argument("--square", action="store_true", help="1080x1080 card instead of 1200x630")
    p.add_argument("--theme", choices=sorted(THEMES), default="dark")
    p.add_argument("--no-credit", action="store_true", help="leave the \"made with agent-skills\" line off the card")
    a = p.parse_args(argv)
    if not os.path.isdir(a.path):
        print("fact_check: not a directory: %s" % a.path, file=sys.stderr)
        return 2
    readme = None
    if a.readme:
        readme = os.path.relpath(os.path.join(a.path, a.readme), a.path).replace(os.sep, "/")
        if not os.path.isfile(os.path.join(a.path, readme)):
            print("fact_check: no such file: %s" % a.readme, file=sys.stderr)
            return 2
    data = check(a.path, readme, a.docs)
    if data is None:
        print("fact_check: no README found in %s (looked in .github/, the root and docs/)" % a.path, file=sys.stderr)
        return 2
    if a.svg:
        try:
            with open(a.svg, "w", encoding="utf-8") as fh:
                fh.write(svg_card(data, a.theme, a.square, not a.no_credit))
        except OSError as e:
            print("could not write %s: %s" % (a.svg, e), file=sys.stderr)
            return 2
    if a.json:
        print(json.dumps(data, indent=2))
    elif a.fix_suggestions:
        sys.stdout.write(fix_suggestions(data, a.path))
    else:
        sys.stdout.write(markdown(data) if a.md else report(data))
        if a.svg:
            print("\ncard written to " + a.svg)
    return 1 if data["confidence"]["high"] else 0


if __name__ == "__main__":
    sys.exit(main())
