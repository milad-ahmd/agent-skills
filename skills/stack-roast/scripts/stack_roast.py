#!/usr/bin/env python3
"""Roast a project's tech stack from its manifests: libraries that do the same job, deprecated picks, a
kitchen-sink dependency list, mixed lockfiles and @types/* shipped to production. Every finding comes with
evidence (package names and manifest path), a roast line and a serious fix. Stdlib only, offline, read-only.

Usage: python3 stack_roast.py [PROJECT] [--json] [--svg card.svg] [--theme dark|light] [--no-credit] [--show-paths]
  PROJECT       project directory (default: current directory); the whole tree is walked, so monorepos work
  --json        everything as JSON on stdout
  --svg FILE    also write a 1200x630 card with the score and the top 3 roasts (package names only)
  --theme       card theme, dark (default) or light
  --no-credit   leave the "made with agent-skills" line off the card
  --show-paths  also print manifest paths on the card (off by default: cards get shared)

Manifests read: package.json (dependencies, devDependencies), requirements*.txt, pyproject.toml ([project],
optional-dependencies, [dependency-groups], Poetry tables), go.mod (indirect requires skipped), Cargo.toml,
Gemfile, composer.json, pubspec.yaml. node_modules, vendor, .git, venvs and build caches are skipped.
TOML uses tomllib on Python 3.11+, otherwise a small built-in reader for the subset manifests use.

Score: 100 minus a fixed penalty per finding (see PENALTY), floored at 0. The formula is printed.

Exit codes: 0 roasted (findings or not)
            1 the SVG file could not be written
            2 not a directory, or no manifest found
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import defaultdict
from xml.sax.saxutils import escape

try:
    import tomllib
except ImportError:  # Python < 3.11
    tomllib = None

SKIP_DIRS = {"node_modules", ".git", ".hg", ".svn", ".venv", "venv", "env", "__pycache__", ".tox", ".nox",
             ".mypy_cache", ".pytest_cache", ".ruff_cache", ".next", ".nuxt", ".svelte-kit", ".output", ".turbo",
             ".cache", ".parcel-cache", ".yarn", ".pnpm-store", "vendor", "third_party", "bower_components",
             "site-packages", ".eggs", ".gradle", ".idea", ".dart_tool", "Pods", "target", "dist", "build"}
REQ_FILE = re.compile(r"^requirements.*\.txt$")
MANIFESTS = ("package.json", "pyproject.toml", "go.mod", "Cargo.toml", "Gemfile", "composer.json", "pubspec.yaml")
JS_LOCKS = ("package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "bun.lockb")
MAX_BYTES = 2000000
KITCHEN_SINK = 100  # direct dependencies in one manifest; a heuristic, not a rule
# same-job-split: the tools sit in different manifests of one repo (workspaces), so half the penalty.
PENALTY = {"same-job": 10, "same-job-split": 5, "deprecated": 8, "kitchen-sink": 10, "both-lockfiles": 8, "types-in-deps": 3}
SEVERITY = {"same-job": 3, "kitchen-sink": 3, "deprecated": 2, "both-lockfiles": 2, "types-in-deps": 1}

# One job -> {ecosystem: {tool: [package names]}}. Packages of one tool count once (redux + @reduxjs/toolkit).
# Go module paths are listed without their /vN major suffix. Add a row here to teach the roast a new overlap. Names are lowercase; Python names are PEP 503-normalised.
SAME_JOB = {
    "state management": {"effort": "high", "npm": {
        "Redux": ["redux", "@reduxjs/toolkit", "react-redux"], "MobX": ["mobx", "mobx-react", "mobx-react-lite"],
        "Zustand": ["zustand"], "Recoil": ["recoil"], "Jotai": ["jotai"], "Valtio": ["valtio"],
        "Pinia": ["pinia"], "Vuex": ["vuex"]},
        "dart": {"provider": ["provider"], "Riverpod": ["riverpod", "flutter_riverpod", "hooks_riverpod"],
                 "BLoC": ["bloc", "flutter_bloc"], "GetX": ["get"], "MobX": ["mobx", "flutter_mobx"]}},
    "date": {"effort": "medium", "npm": {
        "Moment": ["moment", "moment-timezone"], "Day.js": ["dayjs"], "date-fns": ["date-fns", "date-fns-tz"],
        "Luxon": ["luxon"]},
        "python": {"arrow": ["arrow"], "pendulum": ["pendulum"]}},
    "HTTP client": {"effort": "low", "npm": {
        "axios": ["axios"], "node-fetch": ["node-fetch"], "got": ["got"], "superagent": ["superagent"],
        "request": ["request", "request-promise", "request-promise-native"], "ky": ["ky"], "undici": ["undici"]},
        "python": {"requests": ["requests"], "httpx": ["httpx"], "aiohttp": ["aiohttp"], "urllib3": ["urllib3"]},
        "go": {"resty": ["github.com/go-resty/resty"], "req": ["github.com/imroc/req"]},
        "php": {"Guzzle": ["guzzlehttp/guzzle"], "Symfony HttpClient": ["symfony/http-client"]}},
    "test runner": {"effort": "medium", "npm": {
        "Jest": ["jest"], "Vitest": ["vitest"], "Mocha": ["mocha"], "AVA": ["ava"], "Jasmine": ["jasmine"]},
        "python": {"pytest": ["pytest"], "nose": ["nose"], "nose2": ["nose2"], "unittest2": ["unittest2"]},
        "ruby": {"RSpec": ["rspec", "rspec-rails"], "Minitest": ["minitest"]}},
    "CSS framework / CSS-in-JS": {"effort": "high", "npm": {
        "Tailwind": ["tailwindcss"], "Bootstrap": ["bootstrap", "react-bootstrap"], "Bulma": ["bulma"],
        "styled-components": ["styled-components"], "Emotion": ["@emotion/react", "@emotion/styled", "@emotion/css"],
        "Stitches": ["@stitches/react"]}},
    "CSS preprocessor": {"effort": "medium", "npm": {
        "Sass": ["sass", "node-sass", "sass-embedded"], "Less": ["less"], "Stylus": ["stylus"]}},
    "utility belt": {"effort": "medium", "npm": {
        "lodash": ["lodash", "lodash-es"], "underscore": ["underscore"], "Ramda": ["ramda"]}},
    "ORM / query builder": {"effort": "high", "npm": {
        "Prisma": ["prisma", "@prisma/client"], "TypeORM": ["typeorm"], "Sequelize": ["sequelize"], "Knex": ["knex"],
        "Drizzle": ["drizzle-orm", "drizzle-kit"], "Mongoose": ["mongoose"], "MikroORM": ["@mikro-orm/core"]},
        "python": {"SQLAlchemy": ["sqlalchemy"], "Peewee": ["peewee"], "Pony": ["pony"],
                   "Tortoise": ["tortoise-orm"]},
        "go": {"GORM": ["gorm.io/gorm"], "ent": ["entgo.io/ent"], "sqlx": ["github.com/jmoiron/sqlx"]}},
    "logging": {"effort": "low", "npm": {"winston": ["winston"], "pino": ["pino"], "bunyan": ["bunyan"]},
               "python": {"loguru": ["loguru"], "structlog": ["structlog"]},
               "go": {"logrus": ["github.com/sirupsen/logrus"], "zap": ["go.uber.org/zap"],
                      "zerolog": ["github.com/rs/zerolog"]}},
    "schema validation": {"effort": "medium", "npm": {
        "Zod": ["zod"], "Yup": ["yup"], "Joi": ["joi"], "Valibot": ["valibot"], "superstruct": ["superstruct"]}},
    "web framework": {"effort": "high", "npm": {
        "Express": ["express"], "Koa": ["koa"], "Fastify": ["fastify"], "Hapi": ["@hapi/hapi"]},
        "python": {"Django": ["django"], "Flask": ["flask"], "FastAPI": ["fastapi"]},
        "go": {"Gin": ["github.com/gin-gonic/gin"], "Echo": ["github.com/labstack/echo"],
               "Fiber": ["github.com/gofiber/fiber"], "chi": ["github.com/go-chi/chi"]}},
    "async runtime": {"effort": "high", "rust": {"Tokio": ["tokio"], "async-std": ["async-std"], "smol": ["smol"]}},
}
# A package that a listed library requires as a peer is not a second choice (MUI and Chakra need Emotion).
PEER_OF = {"Emotion": ("@mui/material", "@mui/joy", "@chakra-ui/react")}

# Officially deprecated or in maintenance mode, per the maintainers. Sources: references/sources.md.
DEPRECATED = {
    ("npm", "request"): ("deprecated since 2020", "global fetch (Node 18+), undici or ky", "low"),
    ("npm", "tslint"): ("deprecated in 2019 in favour of typescript-eslint", "eslint with typescript-eslint", "low"),
    ("npm", "node-sass"): ("end of life since July 2024 and deprecated on npm", "sass (Dart Sass)", "low"),
    ("npm", "moment"): ("in maintenance mode, a legacy project per its own docs", "Day.js, date-fns or Luxon", "medium"),
    ("python", "nose"): ("unmaintained, its docs point new projects elsewhere", "pytest or nose2",
                         "low"),
}

ROASTS = {
    "same-job": "{n} {job} libraries ({pkgs}). Pick a lane.",
    "deprecated": "{pkgs} is {why}. Still in the manifest.",
    "kitchen-sink": "{n} direct dependencies in one manifest. That is not a stack, that is a buffet.",
    "both-lockfiles": "{pkgs} side by side. Two package managers, zero agreement.",
    "types-in-deps": "{pkgs} shipped as runtime dependencies. Production does not read type definitions.",
}
VERDICTS = [(90, "Tidy. Suspiciously tidy."), (75, "Mostly sane, a few souvenirs from past rewrites."),
            (55, "Every rewrite left a library behind."), (35, "A museum of framework trends, admission free."),
            (0, "This stack has more opinions than a team retro.")]


# ---------------------------------------------------------------- TOML (copied from dependency-doctor)
def _skip(s, i, newlines=True):
    while i < len(s):
        if s[i] in " \t\r" or (newlines and s[i] == "\n"):
            i += 1
        elif s[i] == "#":
            while i < len(s) and s[i] != "\n":
                i += 1
        else:
            break
    return i


def _key(s, i):
    parts = []
    while True:
        i = _skip(s, i, False)
        if s[i] in "\"'":
            q = s[i]
            j = s.index(q, i + 1)
            parts.append(s[i + 1:j])
            i = j + 1
        else:
            m = re.compile(r"[A-Za-z0-9_-]+").match(s, i)
            if not m:
                raise ValueError("bad key at offset %d" % i)
            parts.append(m.group(0))
            i = m.end()
        i = _skip(s, i, False)
        if i < len(s) and s[i] == ".":
            i += 1
            continue
        return parts, i


def _value(s, i):
    for q in ('"""', "'''"):
        if s.startswith(q, i):
            j = s.index(q, i + 3)
            return s[i + 3:j], j + 3
    c = s[i]
    if c == '"':
        j, buf = i + 1, []
        while s[j] != '"':
            if s[j] == "\\":
                buf.append(s[j:j + 2])
                j += 2
            else:
                buf.append(s[j])
                j += 1
        return "".join(buf), j + 1
    if c == "'":
        j = s.index("'", i + 1)
        return s[i + 1:j], j + 1
    if c in "[{":
        close, out = ("]", []) if c == "[" else ("}", {})
        i += 1
        while True:
            i = _skip(s, i)
            if s[i] == close:
                return out, i + 1
            if close == "]":
                v, i = _value(s, i)
                out.append(v)
            else:
                k, i = _key(s, i)
                v, i = _value(s, _skip(s, i + 1))
                _put(out, k, v)
            i = _skip(s, i)
            if s[i] == ",":
                i += 1
    m = re.compile(r"[^\s,\]}#]+").match(s, i)
    if not m:
        raise ValueError("bad value at offset %d" % i)
    return m.group(0), m.end()


def _put(table, keys, value):
    for k in keys[:-1]:
        table = table.setdefault(k, {})
    table[keys[-1]] = value


def mini_toml(text):
    """shortcut: the TOML subset manifests use; numbers, booleans and dates stay raw strings and escapes are not
    decoded. Fine for names and version specifiers, upgrade to tomllib (Python 3.11+) for anything else."""
    root, i, s = {}, 0, text + "\n"
    cur = root
    while True:
        i = _skip(s, i)
        if i >= len(s):
            return root
        if s.startswith("[[", i):
            keys, i = _key(s, i + 2)
            parent = root
            for k in keys[:-1]:
                parent = parent.setdefault(k, {})
                if isinstance(parent, list):
                    parent = parent[-1]
            cur = {}
            parent.setdefault(keys[-1], []).append(cur)
            i = _skip(s, i, False) + 2
        elif s[i] == "[":
            keys, i = _key(s, i + 1)
            cur = root
            for k in keys:
                cur = cur.setdefault(k, {})
                if isinstance(cur, list):
                    cur = cur[-1]
            i = _skip(s, i, False) + 1
        else:
            keys, i = _key(s, i)
            i = _skip(s, i, False)
            if s[i] != "=":
                raise ValueError("expected = at offset %d" % i)
            v, i = _value(s, _skip(s, i + 1, False))
            _put(cur, keys, v)


def load_toml(text):
    return tomllib.loads(text) if tomllib else mini_toml(text)


# ---------------------------------------------------------------- manifests
PEP508 = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def norm_py(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def read(path):
    try:
        if os.path.getsize(path) > MAX_BYTES:
            return None
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return None


def pep508_names(lines):
    return [norm_py(m.group(1)) for m in (PEP508.match(x) for x in lines if isinstance(x, str)) if m]


def parse_package_json(text):
    data = json.loads(text)
    deps = {n.lower(): "prod" for n in data.get("dependencies") or {}}
    deps.update({n.lower(): "dev" for n in data.get("devDependencies") or {} if n.lower() not in deps})
    ws = data.get("workspaces")
    ws = ws.get("packages") if isinstance(ws, dict) else ws
    return "npm", deps, {"workspaces": len(ws or [])}


def parse_requirements(text):
    deps, pinned, total = {}, 0, 0
    for line in re.sub(r"\\\n", " ", text).splitlines():
        line = re.sub(r"(^|\s)#.*", "", line).strip()
        if not line or line.startswith(("-", ".", "/")) or "://" in line.split("@")[0]:
            continue
        m = PEP508.match(line)
        if m:
            deps[norm_py(m.group(1))] = "prod"
            total += 1
            pinned += "==" in line
    # A fully pinned file is usually `pip freeze` output: transitive packages look direct.
    return "python", deps, {"frozen": total >= 10 and pinned == total}


def parse_pyproject(text):
    data = load_toml(text)
    proj = data.get("project") or {}
    deps = {n: "prod" for n in pep508_names(proj.get("dependencies") or [])}
    for lst in list((proj.get("optional-dependencies") or {}).values()) + \
            list((data.get("dependency-groups") or {}).values()):
        deps.update({n: "dev" for n in pep508_names(lst or []) if n not in deps})
    poetry = (data.get("tool") or {}).get("poetry") or {}
    tables = [("prod", poetry.get("dependencies")), ("dev", poetry.get("dev-dependencies"))]
    tables += [("dev", (g or {}).get("dependencies")) for g in (poetry.get("group") or {}).values()]
    for kind, table in tables:
        for name in table or {}:
            if name.lower() != "python":
                deps.setdefault(norm_py(name), kind)
    return "python", deps, {}


def parse_go_mod(text):
    deps = {}
    block = False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("require ("):
            block = True
            continue
        if block and s.startswith(")"):
            block = False
            continue
        m = re.match(r"^(?:require\s+)?(\S+)\s+v\S+(.*)$", s) if block or s.startswith("require ") else None
        if m and "// indirect" not in m.group(2):
            deps[re.sub(r"/v\d+$", "", m.group(1).lower())] = "prod"  # echo/v4 and echo/v5 are one tool
    return "go", deps, {}


def parse_cargo(text):
    data = load_toml(text)
    deps = {}
    for key, kind in (("dependencies", "prod"), ("build-dependencies", "dev"), ("dev-dependencies", "dev")):
        for name in data.get(key) or {}:
            deps.setdefault(name.lower(), kind)
    for name in ((data.get("workspace") or {}).get("dependencies") or {}):
        deps.setdefault(name.lower(), "prod")
    return "rust", deps, {}


def parse_gemfile(text):
    deps = {}
    for m in re.finditer(r"^\s*gem\s+['\"]([^'\"]+)['\"]", text, re.M):
        deps[m.group(1).lower()] = "prod"
    return "ruby", deps, {}


def parse_composer(text):
    data = json.loads(text)
    deps = {}
    for key, kind in (("require", "prod"), ("require-dev", "dev")):
        for name in data.get(key) or {}:
            n = name.lower()
            if n != "php" and not n.startswith("ext-") and n not in deps:
                deps[n] = kind
    return "php", deps, {}


def parse_pubspec(text):
    """shortcut: line-based, reads only the first indentation level under dependencies/dev_dependencies;
    a YAML parser would be needed for anchors or flow mappings, which pubspec files rarely use."""
    deps, section, indent = {}, None, None
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        top = re.match(r"^([A-Za-z_]+):", line)
        if top:
            section = {"dependencies": "prod", "dev_dependencies": "dev"}.get(top.group(1))
            indent = None
            continue
        m = re.match(r"^(\s+)([A-Za-z0-9_]+)\s*:", line)
        if section and m:
            indent = indent or len(m.group(1))
            if len(m.group(1)) == indent and m.group(2) not in ("flutter", "flutter_test", "flutter_localizations"):
                deps.setdefault(m.group(2).lower(), section)
    return "dart", deps, {}


PARSERS = {"package.json": parse_package_json, "pyproject.toml": parse_pyproject, "go.mod": parse_go_mod,
           "Cargo.toml": parse_cargo, "Gemfile": parse_gemfile, "composer.json": parse_composer,
           "pubspec.yaml": parse_pubspec}


def collect(root):
    """[{path, eco, deps: {name: prod|dev}, meta}] for every manifest under root, plus notes and lockfile dirs."""
    manifests, notes, locks = [], [], {}
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not x.endswith(".egg-info"))
        rel_dir = os.path.relpath(d, root)
        found = [f for f in JS_LOCKS if f in files]
        if len(found) > 1:
            locks[rel_dir] = found
        for f in sorted(files):
            parser = PARSERS.get(f) or (parse_requirements if REQ_FILE.match(f) else None)
            if not parser:
                continue
            rel = os.path.normpath(os.path.join(rel_dir, f))
            text = read(os.path.join(d, f))
            if text is None:
                notes.append("%s skipped: unreadable or over 2 MB" % rel)
                continue
            try:
                eco, deps, meta = parser(text)
            except (ValueError, IndexError, AttributeError, TypeError) as e:
                notes.append("%s skipped: could not parse (%s)" % (rel, str(e)[:80]))
                continue
            manifests.append({"path": rel, "eco": eco, "deps": deps, "meta": meta})
            if meta.get("frozen"):
                notes.append("%s looks like `pip freeze` output (every line pinned): transitive packages count as "
                             "direct, so same-job and kitchen-sink hits there may be inflated" % rel)
    return manifests, notes, locks


# ---------------------------------------------------------------- findings
def tool_index():
    """{(eco, package): (job, tool)}"""
    idx = {}
    for job, spec in SAME_JOB.items():
        for eco, tools in spec.items():
            if eco == "effort":
                continue
            for tool, pkgs in tools.items():
                for p in pkgs:
                    idx[(eco, p)] = (job, tool)
    return idx


def finding(kind, packages, manifests, roast, fix, effort, **extra):
    return dict(kind=kind, packages=sorted(packages), manifests=sorted(manifests), roast=roast, fix=fix,
                effort=effort, severity=SEVERITY[kind], **extra)


def find_same_job(manifests):
    """One finding per (ecosystem, job) across the whole repo. `same_manifest` says whether one manifest holds
    2+ tools for the job; a split across workspaces is still reported, with a lower severity."""
    idx = tool_index()
    hits = defaultdict(lambda: defaultdict(lambda: defaultdict(set)))  # (eco, job) -> tool -> pkg -> manifests
    for m in manifests:
        names = set(m["deps"])
        for name in names:
            jt = idx.get((m["eco"], name))
            if not jt:
                continue
            job, tool = jt
            if any(p in names for p in PEER_OF.get(tool, ())):
                continue
            hits[(m["eco"], job)][tool][name].add(m["path"])
    out = []
    for (eco, job), tools in sorted(hits.items()):
        if len(tools) < 2:
            continue
        per_manifest = defaultdict(set)
        for tool, pkgs in tools.items():
            for paths in pkgs.values():
                for p in paths:
                    per_manifest[p].add(tool)
        same = any(len(t) > 1 for t in per_manifest.values())
        pkgs = {p for t in tools.values() for p in t}
        paths = {p for t in tools.values() for ps in t.values() for p in ps}
        names = ", ".join(sorted(min(t, key=len) for t in tools.values()))
        roast = ROASTS["same-job"].format(n=len(tools), job=job, pkgs=names)
        fix = ("Pick one %s library and migrate the rest to it; the most widely imported one is usually the cheapest "
               "to keep. Add a lint rule (no-restricted-imports or similar) so the others do not come back." % job)
        if not same:
            fix += " The tools sit in different workspaces, so standardise in a shared package first."
        where = {p: sorted(ps) for t in tools.values() for p, ps in t.items()}
        f = finding("same-job", pkgs, paths, roast, fix, SAME_JOB[job]["effort"], ecosystem=eco, job=job,
                    tools=sorted(tools), same_manifest=same, where=where)
        if not same:
            f["severity"] = 2
        out.append(f)
    return out


def find_deprecated(manifests):
    by = defaultdict(set)
    for m in manifests:
        for name in m["deps"]:
            if (m["eco"], name) in DEPRECATED:
                by[(m["eco"], name)].add(m["path"])
    out = []
    for (eco, name), paths in sorted(by.items()):
        why, instead, effort = DEPRECATED[(eco, name)]
        out.append(finding("deprecated", [name], paths, ROASTS["deprecated"].format(pkgs=name, why=why),
                           "Replace %s with %s. Source: references/sources.md." % (name, instead), effort,
                           ecosystem=eco))
    return out


def find_manifest_level(manifests, locks):
    out = []
    for m in manifests:
        n = len(m["deps"])
        if n > KITCHEN_SINK:
            out.append(finding("kitchen-sink", [], [m["path"]], ROASTS["kitchen-sink"].format(n=n),
                               "Heuristic, not a rule: over %d direct dependencies in one manifest. Check which are "
                               "still imported (the dependency-doctor skill finds unused ones), and split tooling "
                               "into workspaces if this is several apps in one." % KITCHEN_SINK, "medium",
                               ecosystem=m["eco"], count=n, heuristic=True))
        types = sorted(x for x, k in m["deps"].items() if k == "prod" and x.startswith("@types/"))
        if m["eco"] == "npm" and types:
            out.append(finding("types-in-deps", types, [m["path"]],
                               ROASTS["types-in-deps"].format(pkgs=", ".join(types[:3]) + (" ..." if len(types) > 3
                                                                                           else "")),
                               "Move them to devDependencies (`npm i -D`, `pnpm add -D`, `yarn add -D`). Exception: a "
                               "published library whose own .d.ts files import these types keeps them.", "low",
                               ecosystem="npm"))
    for d, found in sorted(locks.items()):
        out.append(finding("both-lockfiles", found, [os.path.normpath(os.path.join(d, f)) for f in found],
                           ROASTS["both-lockfiles"].format(pkgs=" + ".join(found)),
                           "Keep the lockfile of the package manager CI uses, delete the others, set "
                           "\"packageManager\" in package.json (Corepack) and use one install command everywhere.",
                           "low", ecosystem="npm"))
    return out


def penalty_key(f):
    return "same-job-split" if f["kind"] == "same-job" and not f["same_manifest"] else f["kind"]


def verdict(score):
    return next(v for floor, v in VERDICTS if score >= floor)


def roast(root):
    manifests, notes, locks = collect(root)
    if tomllib is None:
        notes.append("TOML read with the built-in subset reader (Python < 3.11)")
    findings = find_same_job(manifests) + find_deprecated(manifests) + find_manifest_level(manifests, locks)
    findings.sort(key=lambda f: (-f["severity"], f["kind"], f["packages"]))
    counts = {k: sum(penalty_key(f) == k for f in findings) for k in PENALTY}
    score = max(0, 100 - sum(PENALTY[k] * c for k, c in counts.items()))
    ecos = defaultdict(int)
    for m in manifests:
        ecos[m["eco"]] += 1
    return {"manifests": [dict({"path": m["path"], "ecosystem": m["eco"], "direct": len(m["deps"])},
                               **({"workspaces": m["meta"]["workspaces"]} if m["meta"].get("workspaces") else {}))
                          for m in manifests],
            "ecosystems": dict(sorted(ecos.items())),
            "direct_dependencies": sum(len(m["deps"]) for m in manifests),
            "score": score, "verdict": verdict(score), "counts": counts,
            "score_formula": "score = max(0, 100 - " + " - ".join("%d x %s" % (p, k) for k, p in PENALTY.items()) + ")",
            "findings": findings, "notes": notes}


# ---------------------------------------------------------------- output
def report(data):
    out = ["STACK ROAST: %d manifest(s) (%s), %d direct dependencies"
           % (len(data["manifests"]), ", ".join("%s %d" % kv for kv in data["ecosystems"].items()),
              data["direct_dependencies"]),
           "SCORE: %d/100  %s" % (data["score"], data["verdict"]),
           "  " + data["score_formula"],
           "  counts: " + ", ".join("%s %d" % kv for kv in data["counts"].items()), ""]
    if not data["findings"]:
        out.append("No findings. Nothing in the table to roast.")
    for f in data["findings"]:
        tag = f["kind"] + (" (heuristic)" if f.get("heuristic") else "")
        out.append("[%s] %s" % (tag, f["roast"]))
        if f["packages"]:
            out.append("  packages: " + ", ".join(f["packages"]))
        if f.get("where") and not f["same_manifest"]:
            out.append("  where:    " + "; ".join("%s in %s" % (p, ", ".join(ps)) for p, ps in sorted(f["where"].items())))
        else:
            out.append("  where:    " + ", ".join(f["manifests"]))
        out.append("  fix:      " + f["fix"])
        out.append("  effort:   " + f["effort"])
        out.append("")
    for n in data["notes"]:
        out.append("Note: " + n)
    return "\n".join(out).rstrip() + "\n"


CREDIT = "made with github.com/milad-ahmd/agent-skills"
THEMES = {"dark": dict(bg="#111318", panel="#1c1f27", fg="#f4f4f5", muted="#a1a1aa", accent="#ff5a36"),
          "light": dict(bg="#ffffff", panel="#f4f4f5", fg="#18181b", muted="#52525b", accent="#e0401f")}


def wrap(text, width, lines):
    words, rows, cur = text.split(), [], ""
    for w in words:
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


def svg_card(data, theme="dark", show_paths=False, credit=True):
    t = THEMES[theme]
    el = ['<rect width="1200" height="630" fill="%s"/>' % t["bg"],
          '<rect x="0" y="0" width="12" height="630" fill="%s"/>' % t["accent"]]

    def text(x, y, body, size, color, weight="400", anchor="start"):
        el.append('<text x="%d" y="%d" font-size="%d" font-weight="%s" fill="%s" text-anchor="%s">%s</text>'
                  % (x, y, size, weight, color, anchor, escape(body)))

    text(60, 72, "STACK ROAST", 24, t["accent"], "700")
    text(60, 170, "%d/100" % data["score"], 104, t["fg"], "800")
    text(60, 222, data["verdict"][:70], 28, t["accent"], "700")
    top = data["findings"][:3]
    if not top:
        text(60, 320, "Nothing to roast. Annoyingly clean.", 30, t["fg"], "700")
    y = 270
    for i, f in enumerate(top):
        el.append('<rect x="60" y="%d" width="1080" height="96" rx="10" fill="%s"/>' % (y, t["panel"]))
        text(84, y + 38, "%d" % (i + 1), 30, t["accent"], "800")
        line = f["roast"]
        if show_paths:
            line += "  (" + ", ".join(f["manifests"][:2]) + ")"
        for j, row in enumerate(wrap(line, 72, 2)):
            text(130, y + 38 + j * 32, row, 24, t["fg"])
        y += 108
    foot = ["%d manifest(s)" % len(data["manifests"]), "%d direct dependencies" % data["direct_dependencies"],
            "%d finding(s)" % len(data["findings"])]
    text(60, 610, "  ·  ".join(foot), 20, t["muted"])
    if credit:
        text(1160, 44, CREDIT, 16, t["muted"], anchor="end")
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="630" viewBox="0 0 1200 630" '
            'font-family="Inter, \'Helvetica Neue\', Arial, sans-serif">\n<title>%s</title>\n%s\n</svg>\n'
            % (escape("Stack roast: %d/100" % data["score"]), "\n".join(el)))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog="Exit codes: 0 roasted, 1 SVG could not be written, 2 no manifest found")
    p.add_argument("project", nargs="?", default=".")
    p.add_argument("--json", action="store_true")
    p.add_argument("--svg")
    p.add_argument("--theme", choices=sorted(THEMES), default="dark")
    p.add_argument("--no-credit", action="store_true", help="leave the \"made with agent-skills\" line off the card")
    p.add_argument("--show-paths", action="store_true", help="print manifest paths on the card")
    args = p.parse_args(argv)
    if not os.path.isdir(args.project):
        print("stack_roast: not a directory: %s" % args.project, file=sys.stderr)
        return 2
    data = roast(os.path.abspath(args.project))
    if not data["manifests"]:
        print("stack_roast: no package.json, requirements*.txt, pyproject.toml, go.mod, Cargo.toml, Gemfile, "
              "composer.json or pubspec.yaml under %s" % args.project, file=sys.stderr)
        for n in data["notes"]:
            print("Note: " + n, file=sys.stderr)
        return 2
    if args.svg:
        try:
            with open(args.svg, "w", encoding="utf-8") as fh:
                fh.write(svg_card(data, args.theme, args.show_paths, not args.no_credit))
        except OSError as e:
            print("could not write %s: %s" % (args.svg, e), file=sys.stderr)
            return 1
    if args.json:
        print(json.dumps(data, indent=2))
    else:
        sys.stdout.write(report(data))
        if args.svg:
            print("\ncard written to " + args.svg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
