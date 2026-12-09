#!/usr/bin/env python3
"""package-vetter: vet npm and PyPI packages BEFORE they are installed or added (supply-chain risk).
Stdlib only, Python 3.9+. Read-only: it never installs, downloads or runs a package.

Usage:
  python3 vet.py npm:lodahs pypi:reqeusts npm:@types/node   [--json] [--fail-on review|block|never]
  python3 vet.py --diff [--base REF] [-C DIR]                vet deps added to manifests since REF (default HEAD)
  python3 vet.py ... --offline                               bundled list only: typosquat check, no network
  options: --timeout S (per request, default 8) · --no-cache

Registries queried (official public APIs only, host allowlist enforced in fetch()):
  npm   https://registry.npmjs.org/<name>        full metadata document (scoped names as @scope%2Fname)
        https://api.npmjs.org/downloads/point/last-week/<name>
  PyPI  https://pypi.org/pypi/<PEP 503 name>/json
Responses (200 and 404 only) are cached for 1 hour in $PACKAGE_VETTER_CACHE or <tmp>/package-vetter-cache.
A timeout, network error, 429 or 5xx is never cached and never read as "not found": the package is marked
unverified and only the typosquat check counts for it.

Signals (severity; thresholds are heuristics, see references/sources.md):
  typosquat         high: one edit (swap, omission, addition, substitution), separator or homoglyph variant of a
                    top-1000 name; medium: two edits from a long name. low if the package itself is established
                    (npm 50k+ weekly downloads and 2+ years old; PyPI 2+ years old and 10+ releases).
  not-found         high: 404, unpublished, or replaced by an npm security holding package
  brand-new         medium: first published < 30 days ago
  new-version-burst medium: latest version < 7 days old AND published by a different npm user than the previous
                    version (npm only: PyPI's JSON API has no uploader)
  install-scripts   medium: npm preinstall/install/postinstall or binding.gyp; low: PyPI latest release has no wheel
  deprecated        medium: npm deprecation message on latest, or PyPI latest release yanked
  low-adoption      low: npm weekly downloads < 1000 (npm only)
  no-repo           low: no source repository URL
  repo-mismatch     info: repository name differs from the package name (normal in monorepos)
  single-maintainer info: one npm maintainer (npm only)
  license-missing   info: no license declared
Verdict: any high -> BLOCK · any medium -> REVIEW · otherwise OK. Only the latest version is inspected.

Exit codes: 0 nothing at or above --fail-on (default block) · 1 at least one package at or above it
            2 bad usage: unknown ecosystem, invalid name, --diff outside a git repo, bad --base
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(os.path.dirname(HERE), "data", "top-packages.json")
USER_AGENT = "package-vetter/1.0 (+https://github.com/milad-ahmd/agent-skills)"
ALLOWED_HOSTS = {"registry.npmjs.org", "api.npmjs.org", "pypi.org"}
ECOSYSTEMS = ("npm", "pypi")
CACHE_TTL = 3600
TIMEOUT = 8.0
SEVERITY = {"info": 0, "low": 1, "medium": 2, "high": 3}
VERDICT_RANK = {"OK": 0, "REVIEW": 1, "BLOCK": 2}
# heuristic thresholds (references/sources.md explains why each is a heuristic, not a standard)
NEW_PACKAGE_DAYS = 30
NEW_VERSION_DAYS = 7
LOW_DOWNLOADS = 1000
ESTABLISHED_DOWNLOADS = 50000   # npm weekly downloads (plus ESTABLISHED_YEARS of age) for a mere lookalike
ESTABLISHED_YEARS = 2           # npm: first publish this old; PyPI: first release this old, with 10+ releases
INSTALL_HOOKS = ("preinstall", "install", "postinstall")

NPM_NAME_RE = re.compile(r"^(?:@[a-z0-9~-][a-z0-9._~-]*/)?[a-z0-9~-][a-z0-9._~-]*$", re.I)  # no leading . or _
PYPI_NAME_RE = re.compile(r"^([A-Z0-9]|[A-Z0-9][A-Z0-9._-]*[A-Z0-9])$", re.I)  # PEP 508
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f​-‏‪-‮⁦-⁩]+")
HOMOGLYPHS = (("rn", "m"), ("vv", "w"), ("0", "o"), ("1", "l"), ("i", "l"))


# ---------- small helpers ----------

def normalize(eco, name):
    """PEP 503 for PyPI; npm names are compared lowercased (the registry stores new names in lowercase)."""
    return re.sub(r"[-_.]+", "-", name).lower() if eco == "pypi" else name.lower()


def valid_name(eco, name):
    if eco == "npm":
        return len(name) <= 214 and bool(NPM_NAME_RE.match(name))
    return bool(PYPI_NAME_RE.match(name))


def clean(text, limit=160):
    """Registry text is attacker-controlled: strip control/bidi characters, collapse whitespace, truncate."""
    text = " ".join(CONTROL_RE.sub(" ", str(text)).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def parse_time(s):
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def days_between(then, now):
    return (now - then).total_seconds() / 86400


def signal(sid, severity, message, **extra):
    return dict(id=sid, severity=severity, message=message, **extra)


# ---------- network (everything goes through _open so tests can mock it) ----------

def _open(req, timeout):
    return urlopen(req, timeout=timeout)


def cache_dir():
    return os.environ.get("PACKAGE_VETTER_CACHE") or os.path.join(tempfile.gettempdir(), "package-vetter-cache")


class Fetcher:
    def __init__(self, timeout=TIMEOUT, use_cache=True, now=None):
        self.timeout, self.use_cache = timeout, use_cache
        self.now = now if now is not None else time.time()
        self.network_down = False  # after one network error, skip further requests (fast degrade in the hook)
        self.requests = 0

    def _cache_path(self, url):
        return os.path.join(cache_dir(), hashlib.sha256(url.encode()).hexdigest() + ".json")

    def get(self, url):
        """Return (status, json body or None). status None = unreachable (network error/timeout)."""
        host = urlparse(url).hostname
        if urlparse(url).scheme != "https" or host not in ALLOWED_HOSTS:
            raise ValueError("refusing to fetch %s: host not in the allowlist" % url)
        path = self._cache_path(url)
        if self.use_cache:
            try:
                with open(path, encoding="utf-8") as fh:
                    entry = json.load(fh)
                if self.now - entry["t"] < CACHE_TTL:
                    return entry["status"], entry["body"]
            except (OSError, ValueError, KeyError, TypeError):
                pass
        if self.network_down:
            return None, None
        self.requests += 1
        req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        try:
            with _open(req, self.timeout) as resp:
                status, body = resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as e:
            status, body = e.code, None
            e.close()
        except (URLError, OSError, ValueError):  # timeouts are OSError; ValueError = bad JSON
            self.network_down = True
            return None, None
        if status in (200, 404) and self.use_cache:
            try:
                os.makedirs(cache_dir(), exist_ok=True)
                tmp = path + ".%d.tmp" % os.getpid()
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump({"t": self.now, "status": status, "body": body}, fh)
                os.replace(tmp, path)
            except OSError:
                pass
        return status, body


# ---------- typosquat ----------

def load_top(path=DATA_FILE):
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    out = {}
    for eco in ECOSYSTEMS:
        top = [normalize(eco, n) for n in data[eco]["top"]]
        out[eco] = {"top": top, "rank": {n: i + 1 for i, n in enumerate(top)},
                    "known": set(top) | {normalize(eco, n) for n in data[eco].get("known", [])}}
    return out


def osa_distance(a, b, cap=3):
    """Optimal string alignment distance (Damerau-Levenshtein without repeated edits), capped for speed."""
    if abs(len(a) - len(b)) >= cap:
        return cap
    prev2, prev = None, list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        if min(cur) >= cap:
            return cap
        prev2, prev = prev, cur
    return min(prev[-1], cap)


def _glyphs(s):
    for a, b in HOMOGLYPHS:
        s = s.replace(a, b)
    return s


def lookalike(name, target):
    """How `name` imitates `target`: (kind, severity) or None. Both already normalised."""
    if re.sub(r"[-_.]", "", name) == re.sub(r"[-_.]", "", target):
        return "separator", "high"
    if _glyphs(name) == _glyphs(target):
        return "homoglyph", "high"
    d = osa_distance(name, target)
    if d == 1 and len(target) >= 4:
        if len(name) < len(target):
            return "omission", "high"
        if len(name) > len(target):
            return "addition", "high"
        diff = [i for i in range(len(name)) if name[i] != target[i]]
        return ("swap" if len(diff) == 2 else "substitution"), "high"
    if d == 2 and len(target) >= 8:
        return "two edits", "medium"
    return None


def typosquat(eco, name, top):
    n = normalize(eco, name)
    lists = top[eco]
    if n in lists["known"]:
        return None
    best = None
    for target in lists["top"]:
        hit = lookalike(n, target)
        if hit and (best is None or SEVERITY[hit[1]] > SEVERITY[best[2]]):
            best = (target, hit[0], hit[1])
            if hit[1] == "high":
                break  # list is ordered by popularity: first high hit is the most likely intended name
    if not best:
        return None
    target, kind, sev = best
    return signal("typosquat", sev, "looks like '%s' (%s; #%d most downloaded on %s). Did you mean %s?"
                  % (target, kind, lists["rank"][target], "npm" if eco == "npm" else "PyPI", target),
                  intended=target, kind=kind)


# ---------- registry checks ----------

def repo_name(url):
    m = re.search(r"([^/:]+?)(?:\.git)?/*$", str(url or "").strip())
    return m.group(1).lower() if m else ""


def _same_project(pkg, repo):
    strip = lambda s: re.sub(r"^(node|py|python)[-_.]|[-_.](js|py|python|node)$|[-_.]", "", s.lower())
    a, b = strip(pkg), strip(repo)
    return bool(a and b) and (a in b or b in a)


def check_npm(name, fetch, now):
    url = "https://registry.npmjs.org/" + quote(name, safe="@")  # @scope/name -> @scope%2Fname
    status, doc = fetch.get(url)
    if status == 404:
        return [signal("not-found", "high", "no package '%s' on npm. A typo, or a name an AI made up; anyone can "
                       "register it later (dependency confusion / slopsquatting)." % name)], True
    if status != 200 or not isinstance(doc, dict):
        return [], False
    times = doc.get("time") or {}
    versions = doc.get("versions") or {}
    latest = (doc.get("dist-tags") or {}).get("latest")
    if times.get("unpublished") or not versions or latest not in versions:
        return [signal("not-found", "high", "'%s' was unpublished from npm: nothing to install, and the name "
                       "can be taken over" % name)], True
    v = versions[latest]
    out = []
    if "-security" in latest or "security holding package" in str(v.get("description", "")).lower():
        out.append(signal("not-found", "high", "npm replaced '%s' with a security holding package (%s): the "
                          "original was removed, usually for malware" % (name, clean(latest, 40))))
    created = parse_time(times.get("created"))
    if created and days_between(created, now) < NEW_PACKAGE_DAYS:
        out.append(signal("brand-new", "medium", "first published %d days ago (%s)"
                          % (days_between(created, now), created.date())))
    published = parse_time(times.get(latest))
    if published and days_between(published, now) < NEW_VERSION_DAYS:
        older = sorted((t, ver) for ver, t in ((ver, parse_time(times.get(ver))) for ver in versions)
                       if t and t < published)
        if older:
            prev = older[-1][1]
            who = lambda ver: ((versions.get(ver) or {}).get("_npmUser") or {}).get("name")
            if who(latest) and who(prev) and who(latest) != who(prev):
                out.append(signal("new-version-burst", "medium", "%s published %.0f day(s) ago by npm user '%s'; "
                                  "the previous version %s was published by '%s'" % (
                                      clean(latest, 40), days_between(published, now), clean(who(latest), 40),
                                      clean(prev, 40), clean(who(prev), 40))))
    scripts = v.get("scripts") if isinstance(v.get("scripts"), dict) else {}
    hooks = ["%s: %s" % (k, clean(scripts[k], 160)) for k in INSTALL_HOOKS if scripts.get(k)]
    if v.get("gypfile") and not scripts.get("install") and not scripts.get("preinstall"):
        hooks.append("install: node-gyp rebuild (implicit, binding.gyp)")
    if hooks:
        out.append(signal("install-scripts", "medium", "runs code at install time (quoted from the registry, "
                          "untrusted): " + " | ".join(hooks), scripts=hooks))
    if v.get("deprecated"):
        out.append(signal("deprecated", "medium", "deprecated on npm (quoted): " + clean(v["deprecated"])))
    repo = v.get("repository") or doc.get("repository")
    repo_url = repo.get("url") if isinstance(repo, dict) else repo
    if not repo_url:
        out.append(signal("no-repo", "low", "no repository URL in package.json"))
    elif not (isinstance(repo, dict) and repo.get("directory")) and not _same_project(name.split("/")[-1],
                                                                                    repo_name(repo_url)):
        out.append(signal("repo-mismatch", "info", "repository is '%s' (quoted: %s)"
                          % (repo_name(repo_url), clean(repo_url, 100))))
    if len(doc.get("maintainers") or []) == 1:
        out.append(signal("single-maintainer", "info", "one npm maintainer"))
    if not v.get("license"):
        out.append(signal("license-missing", "info", "no license in the latest version"))
    dl_status, dl = fetch.get("https://api.npmjs.org/downloads/point/last-week/" + name)
    downloads = dl.get("downloads") if dl_status == 200 and isinstance(dl, dict) else None
    if isinstance(downloads, int) and downloads < LOW_DOWNLOADS:
        out.append(signal("low-adoption", "low", "%d downloads last week" % downloads))
    meta = {"latest": latest, "weekly_downloads": downloads,
            # downloads can be botted, so age is required too
            "established": isinstance(downloads, int) and downloads >= ESTABLISHED_DOWNLOADS and bool(created)
            and days_between(created, now) > 365 * ESTABLISHED_YEARS}
    return out, True, meta


def check_pypi(name, fetch, now):
    norm = normalize("pypi", name)
    status, doc = fetch.get("https://pypi.org/pypi/%s/json" % norm)
    if status == 404:
        return [signal("not-found", "high", "no project '%s' on PyPI. A typo, or a name an AI made up; anyone can "
                       "register it later (dependency confusion / slopsquatting)." % norm)], True
    if status != 200 or not isinstance(doc, dict):
        return [], False
    info = doc.get("info") or {}
    releases = doc.get("releases") or {}
    uploads = [parse_time(f.get("upload_time_iso_8601") or f.get("upload_time"))
               for files in releases.values() for f in (files or [])]
    uploads = [u for u in uploads if u]
    out = []
    first = min(uploads) if uploads else None
    if first and days_between(first, now) < NEW_PACKAGE_DAYS:
        out.append(signal("brand-new", "medium", "first release uploaded %d days ago (%s)"
                          % (days_between(first, now), first.date())))
    files = doc.get("urls") or []
    if files and not any(f.get("packagetype") == "bdist_wheel" for f in files):
        out.append(signal("install-scripts", "low", "latest release has no wheel: pip builds the sdist, which "
                          "runs its build script (setup.py) at install time"))
    if info.get("yanked") or (files and all(f.get("yanked") for f in files)):
        out.append(signal("deprecated", "medium", "latest release %s is yanked (quoted reason: %s)"
                          % (clean(info.get("version"), 40), clean(info.get("yanked_reason") or "none given"))))
    urls = list((info.get("project_urls") or {}).values()) + [info.get("home_page") or ""]
    hosts = r"(?:github\.com|gitlab\.com|bitbucket\.org|codeberg\.org)/[^/]+/([^/#?]+)"
    repos = [(str(u), re.search(hosts, str(u)).group(1)) for u in urls if re.search(hosts, str(u))]
    if not repos:
        out.append(signal("no-repo", "low", "no GitHub/GitLab/Bitbucket/Codeberg link in the project URLs"))
    elif not any(_same_project(norm, repo_name(r)) for _, r in repos):
        out.append(signal("repo-mismatch", "info", "repository link is %s (quoted)" % clean(repos[0][0], 100)))
    has_license = info.get("license") or info.get("license_expression") or any(
        str(c).startswith("License ::") for c in info.get("classifiers") or [])
    if not has_license:
        out.append(signal("license-missing", "info", "no license, license expression or license classifier"))
    meta = {"latest": info.get("version"),
            "established": bool(first) and days_between(first, now) > 365 * ESTABLISHED_YEARS and len(releases) >= 10}
    return out, True, meta


def verdict_of(signals):
    worst = max((SEVERITY[s["severity"]] for s in signals), default=0)
    return "BLOCK" if worst >= 3 else "REVIEW" if worst == 2 else "OK"


def vet_one(eco, name, top, fetch=None, now=None):
    now = now or datetime.now(timezone.utc)
    signals, notes, checked, meta = [], [], False, {}
    squat = typosquat(eco, name, top)
    if fetch is not None:
        res = check_npm(name, fetch, now) if eco == "npm" else check_pypi(name, fetch, now)
        signals, checked = res[0], res[1]
        meta = res[2] if len(res) > 2 else {}
        if not checked:
            notes.append("registry unreachable (network error, timeout, rate limit or server error): "
                         "only the typosquat check ran")
        if eco == "pypi" and checked and not any(s["id"] == "not-found" for s in signals):
            notes.append("PyPI's JSON API lists no owners or uploaders: single-maintainer and maintainer-change "
                         "checks are npm-only")
    else:
        notes.append("offline: only the typosquat check ran")
    if squat:
        if meta.get("established"):
            squat["severity"] = "low"
            squat["message"] += " It is an established package itself, so this is probably just a similar name."
        signals.insert(0, squat)
    if any(s["id"] == "not-found" for s in signals) and squat:
        signals[0]["severity"] = "high"
    signals.sort(key=lambda s: -SEVERITY[s["severity"]])
    return {"ecosystem": eco, "name": name, "verdict": verdict_of(signals), "checked": checked,
            "latest": meta.get("latest"), "weekly_downloads": meta.get("weekly_downloads"),
            "signals": signals, "notes": notes}


def vet_all(specs, offline=False, timeout=TIMEOUT, use_cache=True, now=None, top=None):
    top = top or load_top()
    fetch = None if offline else Fetcher(timeout=timeout, use_cache=use_cache)
    return [vet_one(eco, name, top, fetch, now) for eco, name in specs]


# ---------- --diff: deps added to manifests since a git ref ----------

PEP508_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def pep508_name(req):
    req = req.split("#", 1)[0].strip()
    if not req or req.startswith(("-", ".", "/")) or "://" in req or re.search(r"\s@\s", req):
        return None
    m = PEP508_NAME.match(req)
    return normalize("pypi", m.group(1)) if m else None


def npm_dep_name(name, spec):
    spec = str(spec)
    if spec.startswith("npm:"):  # alias: "my-alias": "npm:real-name@^1"
        real = spec[4:]
        at = real.find("@", 1)
        return real[:at] if at > 0 else real
    if re.match(r"^(file|link|workspace|git|git\+\w+|https?|github|portal|patch):", spec) or (
            "/" in spec and not spec.startswith("@") and not re.match(r"^[\^~<>=*\d]", spec)):
        return None
    return name


def manifest_deps(path, text):
    base = os.path.basename(path)
    out = set()
    if not text:
        return out
    if base == "package.json":
        try:
            data = json.loads(text)
        except ValueError:
            return out
        for section in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
            for name, spec in (data.get(section) or {}).items():
                real = npm_dep_name(name, spec)
                if real:
                    out.add(("npm", real))
    elif base.startswith("requirements") and base.endswith(".txt"):
        for line in text.splitlines():
            name = pep508_name(line)
            if name:
                out.add(("pypi", name))
    elif base == "pyproject.toml":
        try:
            import tomllib
        except ImportError:  # shortcut: Python < 3.11 skips pyproject.toml, upgrade Python to vet it
            sys.stderr.write("package-vetter: Python < 3.11 has no tomllib; %s skipped\n" % path)
            return out
        try:
            data = tomllib.loads(text)
        except ValueError:
            return out
        project = data.get("project") or {}
        reqs = list(project.get("dependencies") or [])
        for group in (project.get("optional-dependencies") or {}).values():
            reqs += group
        for group in (data.get("dependency-groups") or {}).values():
            reqs += [r for r in group if isinstance(r, str)]
        for r in reqs:
            name = pep508_name(str(r))
            if name:
                out.add(("pypi", name))
        poetry = (data.get("tool") or {}).get("poetry") or {}
        tables = [poetry.get("dependencies"), poetry.get("dev-dependencies")] + [
            g.get("dependencies") for g in (poetry.get("group") or {}).values() if isinstance(g, dict)]
        for table in tables:
            for name, spec in (table or {}).items():
                if name.lower() != "python" and not (isinstance(spec, dict) and
                                                     ({"path", "git", "url"} & set(spec))):
                    out.add(("pypi", normalize("pypi", name)))
    return out


def is_manifest(path):
    b = os.path.basename(path)
    return b in ("package.json", "pyproject.toml") or (b.startswith("requirements") and b.endswith(".txt"))


def git(args, cwd):
    return subprocess.run(["git"] + args, cwd=cwd, capture_output=True, text=True)


def diff_new_deps(base, cwd):
    """[(eco, name)] declared in the working tree's manifests but not in the same files at `base`."""
    if base.startswith("-"):
        raise ValueError("--base must be a git ref, not an option: %r" % base)
    top = git(["rev-parse", "--show-toplevel"], cwd)
    if top.returncode:
        raise ValueError("not a git repository: %s" % cwd)
    root = top.stdout.strip()
    if git(["rev-parse", "--verify", "--quiet", base + "^{commit}"], root).returncode:
        raise ValueError("unknown git ref: %r" % base)
    changed = git(["diff", "--name-only", base, "--"], root).stdout.splitlines()
    changed += git(["ls-files", "--others", "--exclude-standard"], root).stdout.splitlines()
    found = []
    for path in sorted(set(p for p in changed if is_manifest(p) and "node_modules/" not in p)):
        full = os.path.join(root, path)
        if not os.path.isfile(full):
            continue  # deleted: nothing added
        with open(full, encoding="utf-8", errors="replace") as fh:
            new = manifest_deps(path, fh.read())
        old_text = git(["show", "%s:%s" % (base, path)], root)
        old = manifest_deps(path, old_text.stdout if old_text.returncode == 0 else "")
        for dep in sorted(new - old):
            if dep not in found:
                found.append(dep)
    return found


# ---------- output ----------

def render_text(results):
    lines = []
    for r in results:
        head = "%s:%s  %s" % (r["ecosystem"], r["name"], r["verdict"])
        if r.get("latest"):
            head += "  (latest %s)" % clean(r["latest"], 40)
        if not r["checked"]:
            head += "  [typosquat check only]"
        lines.append(head)
        for s in r["signals"]:
            lines.append("  %-6s %-18s %s" % (s["severity"], s["id"], s["message"]))
        for n in r["notes"]:
            lines.append("  note   " + n)
    counts = {v: sum(r["verdict"] == v for r in results) for v in VERDICT_RANK}
    unchecked = sum(not r["checked"] for r in results)
    lines.append("")
    lines.append("%d package(s): %d OK, %d REVIEW, %d BLOCK%s" % (
        len(results), counts["OK"], counts["REVIEW"], counts["BLOCK"],
        ", %d not checked against the registry" % unchecked if unchecked else ""))
    return "\n".join(lines)


def parse_spec(spec):
    if ":" not in spec:
        raise ValueError("%r: prefix the ecosystem, e.g. npm:%s or pypi:%s" % (spec, spec, spec))
    eco, name = spec.split(":", 1)
    eco = eco.lower()
    if eco not in ECOSYSTEMS:
        raise ValueError("%r: unknown ecosystem %r (npm or pypi)" % (spec, eco))
    if not valid_name(eco, name):
        raise ValueError("%r: not a valid %s package name" % (spec, eco))
    return eco, name


def main(argv=None):
    p = argparse.ArgumentParser(description="Vet npm/PyPI packages before installing them.")
    p.add_argument("packages", nargs="*", help="ecosystem:name, e.g. npm:lodash pypi:requests npm:@types/node")
    p.add_argument("--diff", action="store_true", help="vet deps added to manifests since --base")
    p.add_argument("--base", default="HEAD", help="git ref for --diff (default HEAD; in CI e.g. origin/main)")
    p.add_argument("-C", dest="cwd", default=".", help="repository folder for --diff")
    p.add_argument("--json", action="store_true")
    p.add_argument("--fail-on", choices=["review", "block", "never"], default="block")
    p.add_argument("--offline", action="store_true", help="no network: typosquat check only")
    p.add_argument("--timeout", type=float, default=TIMEOUT)
    p.add_argument("--no-cache", action="store_true")
    a = p.parse_args(argv)
    try:
        specs = [parse_spec(s) for s in a.packages]
        if a.diff:
            specs += [d for d in diff_new_deps(a.base, a.cwd) if d not in specs]
    except ValueError as e:
        sys.stderr.write("package-vetter: %s\n" % e)
        return 2
    if not specs:
        if a.diff:
            print(json.dumps({"packages": []}) if a.json else "No new dependencies since %s." % a.base)
            return 0
        p.print_usage(sys.stderr)
        return 2
    results = vet_all(specs, offline=a.offline, timeout=a.timeout, use_cache=not a.no_cache)
    print(json.dumps({"packages": results}, indent=2) if a.json else render_text(results))
    if a.fail_on == "never":
        return 0
    limit = VERDICT_RANK["REVIEW" if a.fail_on == "review" else "BLOCK"]
    return 1 if any(VERDICT_RANK[r["verdict"]] >= limit for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
