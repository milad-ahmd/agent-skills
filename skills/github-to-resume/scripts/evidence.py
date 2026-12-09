#!/usr/bin/env python3
"""Resume evidence from your own git history and public GitHub data: facts only, each with its source.
Stdlib only, read-only.

Usage: python3 evidence.py [--repos PATH ...] [--email ADDR ...] [--since YYYY-MM-DD] [--exclude GLOB]
                           [--github USER] [--json | --md]
  --repos PATH   git repos, or folders searched for repos (default: current directory). Folders are
                 searched --depth levels deep (default 4); hidden dirs, node_modules, vendor, venvs
                 and build output are skipped.
  --email ADDR   your author email; repeat for each address you commit with. Default: the
                 `git config user.email` of each repo. Only commits by these emails are yours.
  --since DATE   only commits authored on or after this date (author date, in its own timezone)
  --exclude GLOB leave matching paths out of line counts, e.g. 'assets/*' (repeatable)
  --github USER  add public GitHub facts: stars and forks of your own repos, merged pull requests to
                 public repos you don't own (search API), releases of your top repos. GITHUB_TOKEN
                 is sent if set. Offline or rate limited leaves the section with an "error".
  --json         every fact as JSON
  --md           markdown report (the default)

Per repo, from your own non-merge commits: date range, commit count, share of all the repo's commits
in the same window, lines changed, languages by lines changed, top directories, conventional-commit
type mix, test files and CI config you created, notable feature commits, and frameworks or tools found
in the repo's manifests and config files, marked with whether your commits touched that file.

Lockfiles, vendored, minified, generated and binary files are left out of lines and languages. Moved
files (same name deleted and created in one commit) are left out of lines and "files added".
Emails never appear in the output. Repo names and commit subjects do: the report is for local use.

Exit codes: 0 report written
            1 git not found
            2 no repos found, or no commits by these emails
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
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict

GIT_ENV = dict(os.environ, LC_ALL="C", LANG="C", GIT_TERMINAL_PROMPT="0", GIT_PAGER="cat")
SKIP_DIRS = {"node_modules", "vendor", "venv", "env", "__pycache__", "dist", "build", "target",
             "Pods", "bower_components", "site-packages"}
# Exclusion lists and language map copied from dev-wrapped so this skill works installed alone.
EXCLUDED = ["package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb",
            "Cargo.lock", "poetry.lock", "Pipfile.lock", "uv.lock", "Gemfile.lock", "composer.lock",
            "go.sum", "mix.lock", "flake.lock", "Podfile.lock", "packages.lock.json", "*.min.js",
            "*.min.css", "*.map", "*.pb.go", "*_pb2.py", "*.generated.*", "*.snap", "*.svg", "*.ipynb"]
EXCLUDED_DIRS = {"node_modules", "vendor", "third_party", "dist", "build", "__generated__", "generated"}
LANGS = {
    ".py": "Python", ".go": "Go", ".java": "Java", ".kt": "Kotlin", ".kts": "Kotlin", ".scala": "Scala",
    ".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
    ".ts": "TypeScript", ".tsx": "TypeScript", ".rs": "Rust", ".rb": "Ruby", ".php": "PHP",
    ".c": "C", ".h": "C", ".cc": "C++", ".cpp": "C++", ".hpp": "C++", ".cs": "C#", ".swift": "Swift",
    ".m": "Objective-C", ".dart": "Dart", ".ex": "Elixir", ".exs": "Elixir", ".erl": "Erlang",
    ".hs": "Haskell", ".clj": "Clojure", ".lua": "Lua", ".r": "R", ".jl": "Julia", ".zig": "Zig",
    ".sh": "Shell", ".bash": "Shell", ".zsh": "Shell", ".ps1": "PowerShell", ".sql": "SQL",
    ".html": "HTML", ".css": "CSS", ".scss": "CSS", ".sass": "CSS", ".less": "CSS", ".vue": "Vue",
    ".svelte": "Svelte", ".tf": "HCL", ".hcl": "HCL", ".proto": "Protobuf", ".graphql": "GraphQL",
}
# Markdown and data formats count toward lines but are not skills to list.
NAMED = {"Dockerfile": "Dockerfile", "Makefile": "Makefile", "Jenkinsfile": "Groovy"}

# Dependency name -> skill label. Exact names, or a prefix ending in "/" or "*".
NPM = {"react": "React", "next": "Next.js", "vue": "Vue", "nuxt": "Nuxt", "svelte": "Svelte",
       "@sveltejs/kit": "SvelteKit", "@angular/core": "Angular", "express": "Express", "@nestjs/core": "NestJS",
       "fastify": "Fastify", "koa": "Koa", "jest": "Jest", "vitest": "Vitest", "mocha": "Mocha",
       "@playwright/test": "Playwright", "cypress": "Cypress", "tailwindcss": "Tailwind CSS",
       "prisma": "Prisma", "@prisma/client": "Prisma", "typeorm": "TypeORM", "sequelize": "Sequelize",
       "mongoose": "MongoDB (Mongoose)", "graphql": "GraphQL", "@apollo/server": "Apollo",
       "apollo-server": "Apollo", "@apollo/client": "Apollo", "redux": "Redux", "@reduxjs/toolkit": "Redux",
       "react-native": "React Native", "expo": "Expo", "electron": "Electron", "vite": "Vite",
       "webpack": "webpack", "socket.io": "Socket.IO", "pg": "PostgreSQL", "mysql2": "MySQL",
       "redis": "Redis", "ioredis": "Redis", "aws-sdk": "AWS SDK", "@aws-sdk/*": "AWS SDK",
       "stripe": "Stripe", "openai": "OpenAI API", "@anthropic-ai/sdk": "Anthropic API",
       "langchain": "LangChain", "@langchain/*": "LangChain", "three": "Three.js", "d3": "D3",
       "@storybook/*": "Storybook", "@tanstack/react-query": "TanStack Query", "zod": "Zod",
       "drizzle-orm": "Drizzle", "kafkajs": "Kafka", "bullmq": "BullMQ", "firebase": "Firebase",
       "@supabase/supabase-js": "Supabase", "typescript": "TypeScript"}
PY = {"django": "Django", "flask": "Flask", "fastapi": "FastAPI", "pytest": "pytest", "pandas": "pandas",
      "numpy": "NumPy", "scikit-learn": "scikit-learn", "torch": "PyTorch", "tensorflow": "TensorFlow",
      "sqlalchemy": "SQLAlchemy", "celery": "Celery", "pydantic": "Pydantic", "boto3": "AWS SDK",
      "apache-airflow": "Airflow", "streamlit": "Streamlit", "langchain": "LangChain", "openai": "OpenAI API",
      "anthropic": "Anthropic API", "scrapy": "Scrapy", "alembic": "Alembic", "psycopg2": "PostgreSQL",
      "psycopg": "PostgreSQL", "redis": "Redis", "pyspark": "Spark", "transformers": "Hugging Face Transformers",
      "djangorestframework": "Django REST Framework", "kafka-python": "Kafka", "confluent-kafka": "Kafka"}
GO = {"github.com/gin-gonic/gin": "Gin", "github.com/labstack/echo": "Echo", "github.com/gofiber/fiber": "Fiber",
      "gorm.io/gorm": "GORM", "google.golang.org/grpc": "gRPC", "github.com/spf13/cobra": "Cobra",
      "github.com/jackc/pgx": "PostgreSQL", "github.com/redis/go-redis": "Redis", "github.com/aws/aws-sdk-go": "AWS SDK"}
RUST = {"tokio": "Tokio", "actix-web": "Actix Web", "axum": "Axum", "serde": "Serde", "rocket": "Rocket",
        "sqlx": "SQLx", "diesel": "Diesel", "clap": "clap"}
RUBY = {"rails": "Ruby on Rails", "rspec": "RSpec", "sidekiq": "Sidekiq", "sinatra": "Sinatra"}
PHP = {"laravel/framework": "Laravel", "symfony/*": "Symfony", "phpunit/phpunit": "PHPUnit"}
# File path patterns (fnmatch on the full path or the file name) -> tool.
FILES = [("Dockerfile", "Docker"), ("*.Dockerfile", "Docker"), ("Dockerfile.*", "Docker"),
         ("docker-compose*.yml", "Docker Compose"), ("docker-compose*.yaml", "Docker Compose"),
         ("compose.yml", "Docker Compose"), ("compose.yaml", "Docker Compose"),
         (".github/workflows/*.yml", "GitHub Actions"), (".github/workflows/*.yaml", "GitHub Actions"),
         (".gitlab-ci.yml", "GitLab CI"), (".circleci/config.yml", "CircleCI"), ("Jenkinsfile", "Jenkins"),
         ("azure-pipelines.yml", "Azure Pipelines"), ("bitbucket-pipelines.yml", "Bitbucket Pipelines"),
         (".travis.yml", "Travis CI"), ("*.tf", "Terraform"), ("Chart.yaml", "Helm"),
         ("kustomization.yaml", "Kubernetes"), ("serverless.yml", "Serverless Framework"),
         ("vercel.json", "Vercel"), ("netlify.toml", "Netlify"), ("fly.toml", "Fly.io"),
         (".pre-commit-config.yaml", "pre-commit"), ("pubspec.yaml", "Flutter"), ("nginx.conf", "Nginx"),
         ("pom.xml", "Maven"), ("build.gradle", "Gradle"), ("build.gradle.kts", "Gradle"),
         ("ansible.cfg", "Ansible"), ("cdk.json", "AWS CDK"), ("Pulumi.yaml", "Pulumi")]
# Manifests in these folders describe sample projects, not the repo's own stack.
SAMPLE_DIRS = {"fixtures", "__fixtures__", "testdata", "test-data", "examples", "example", "samples"}
CI_FILES = {"GitHub Actions", "GitLab CI", "CircleCI", "Jenkins", "Azure Pipelines", "Bitbucket Pipelines",
            "Travis CI"}
K8S_KIND = re.compile(r"(?m)^kind:\s*(Deployment|Service|Ingress|StatefulSet|DaemonSet|CronJob|Job|ConfigMap|"
                      r"HorizontalPodAutoscaler)\s*$")
TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|specs?|e2e)/|(^|/)test_[^/]+\.py$|_test\.(py|go)$|"
                       r"\.(test|spec)\.[cm]?[jt]sx?$|(Test|Tests|IT)\.(java|kt|cs)$|_spec\.rb$|Tests?\.swift$")
CONVENTIONAL = {"feat", "fix", "refactor", "perf", "docs", "test", "build", "ci", "chore", "style", "revert"}
FIRST_WORD = {"add": "feat", "adds": "feat", "added": "feat", "implement": "feat", "implements": "feat",
              "implemented": "feat", "introduce": "feat", "introduced": "feat", "create": "feat", "created": "feat",
              "support": "feat", "feature": "feat", "fixed": "fix", "fixes": "fix", "bugfix": "fix", "hotfix": "fix",
              "refactored": "refactor", "refactoring": "refactor", "cleanup": "refactor", "clean": "refactor",
              "simplify": "refactor", "restructure": "refactor", "rename": "refactor", "optimize": "perf",
              "optimise": "perf", "optimized": "perf", "speed": "perf", "doc": "docs", "tests": "test",
              "bump": "chore", "update": "chore", "updated": "chore"}
NOTABLE = re.compile(r"\b(add(s|ed)?|implement\w*|migrat\w*|perf|optimi[sz]\w*|introduc\w*|rewr[io]te\w*|"
                     r"integrat\w*|support\w*|launch\w*|speed\w*|reduc\w*|build|built|creat\w*)\b", re.I)


# ---------------------------------------------------------------- git

def git(repo, *args):
    r = subprocess.run(["git", "-C", repo, *args], env=GIT_ENV, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return r.stdout if r.returncode == 0 else ""


def find_repos(paths, depth=4):
    found = []
    for root in paths:
        root = os.path.abspath(os.path.expanduser(root))
        base = root.rstrip(os.sep).count(os.sep)
        for cur, dirs, files in os.walk(root):
            if ".git" in dirs or ".git" in files:  # a .git file is a worktree or submodule
                found.append(cur)
                dirs[:] = []
                continue
            if cur.count(os.sep) - base >= depth:
                dirs[:] = []
                continue
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
    out, seen = [], set()
    for r in found:
        top = git(r, "rev-parse", "--show-toplevel").strip()
        key = os.path.realpath(top or r)
        if top and key not in seen:
            seen.add(key)
            out.append(key)
    return out


def excluded(path, extra=()):
    parts = path.split("/")
    if any(fnmatch.fnmatch(path, pat) for pat in extra):
        return True
    if any(p in EXCLUDED_DIRS for p in parts[:-1]):
        return True
    return any(fnmatch.fnmatch(parts[-1], pat) for pat in EXCLUDED)


def language(path):
    name = path.rsplit("/", 1)[-1]
    return NAMED.get(name) or LANGS.get(os.path.splitext(name)[1].lower())


def commit_type(subject):
    m = re.match(r"\s*([A-Za-z]+)(\([^)]*\))?!?:", subject)
    if m:
        t = m.group(1).lower()
        return (t, True) if t in CONVENTIONAL else ("other", False)
    w = re.match(r"\s*\W*([A-Za-z]+)", subject)
    w = w.group(1).lower() if w else ""
    return FIRST_WORD.get(w, w if w in CONVENTIONAL else "other"), False


def read_log(repo, since=None):
    """All non-merge commits (anyone's) on or after `since`, with files changed and files created."""
    fmt = "%x1e%H%x1f%ae%x1f%aI%x1f%s%x1d"
    extra = ["--since=%s" % (since - dt.timedelta(days=2)).isoformat()] if since else []  # cheap pre-filter
    raw = git(repo, "-c", "core.quotePath=false", "log", "--branches", "--tags", "--remotes", "--no-merges",
              "--no-renames", "--numstat", "--summary", *extra, "--format=" + fmt)
    commits = []
    for chunk in raw.split("\x1e")[1:]:
        head, _, stat = chunk.partition("\x1d")
        sha, email, date, subject = head.split("\x1f", 3)
        when = dt.datetime.fromisoformat(date.replace("Z", "+00:00"))
        if since and when.date() < since:
            continue
        nums, created, deleted = [], [], set()
        for line in stat.strip().splitlines():
            if line.startswith(" create mode "):
                created.append(line.split(" ", 4)[4].strip('"'))
            elif line.startswith(" delete mode "):
                deleted.add(line.split(" ", 4)[4].strip('"').rsplit("/", 1)[-1])
            else:
                parts = line.split("\t", 2)
                if len(parts) == 3:
                    nums.append((parts[2].strip('"'), parts[0], parts[1]))
        # shortcut: a "move" is a created file whose name was deleted in the same commit; misses renames.
        moved = {p for p in created if p.rsplit("/", 1)[-1] in deleted}
        moved |= {p for p, _, _ in nums if p.rsplit("/", 1)[-1] in deleted and p not in created
                  and any(c.rsplit("/", 1)[-1] == p.rsplit("/", 1)[-1] for c in created)}
        commits.append({"sha": sha, "email": email.lower(), "when": when, "subject": subject.strip(),
                        "nums": nums, "created": [p for p in created if p not in moved], "moved": moved})
    return commits


def remote_slug(repo):
    """owner/name of a github.com origin, never the URL itself (it can carry a token)."""
    url = git(repo, "remote", "get-url", "origin").strip()
    m = re.search(r"github\.com[:/]+([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", url)
    return "%s/%s" % (m.group(1), m.group(2)) if m else None


# ---------------------------------------------------------------- tools from manifests

def file_tools(path):
    name = path.rsplit("/", 1)[-1]
    return {tool for pat, tool in FILES if fnmatch.fnmatch(path, pat) or ("/" not in pat and fnmatch.fnmatch(name, pat))}


def deps_matching(names, table):
    hits = set()
    for n in names:
        n = n.strip().lower()
        for key, label in table.items():
            if n == key or (key.endswith(("/", "*")) and n.startswith(key.rstrip("*"))):
                hits.add(label)
    return hits


def read_text(repo, path, limit=300_000):
    try:
        full = os.path.join(repo, path)
        if os.path.getsize(full) > limit:
            return ""
        with open(full, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def detect_tools(repo, extra_excludes=()):
    """{tool: [paths]} from the files tracked at HEAD (read from the working tree)."""
    found = defaultdict(set)
    yaml_read = 0
    for path in git(repo, "-c", "core.quotePath=false", "ls-files").splitlines():
        if excluded(path, extra_excludes) or SAMPLE_DIRS & set(path.split("/")[:-1]):
            continue
        name = path.rsplit("/", 1)[-1]
        hits = file_tools(path)
        if name == "package.json":
            try:
                d = json.loads(read_text(repo, path) or "{}")
                names = list((d.get("dependencies") or {})) + list((d.get("devDependencies") or {}))
                hits = deps_matching(names, NPM)
            except (ValueError, AttributeError):
                pass
        elif name in ("pyproject.toml", "Pipfile", "setup.py", "setup.cfg") or re.match(r"requirements.*\.txt$", name):
            text = read_text(repo, path)
            if name.startswith("requirements"):
                words = re.findall(r"(?m)^\s*([A-Za-z0-9_.-]+)", text)
            else:  # a quoted requirement ("fastapi>=0.1") or a table key (django = "*"), not prose
                words = re.findall(r"[\"']\s*([A-Za-z0-9_.-]+)\s*(?:[<>=~!\[;,]|[\"'])", text)
                words += re.findall(r"(?m)^\s*([A-Za-z0-9_.-]+)\s*=\s*[\"'{]", text)
            hits = deps_matching(words, PY)
        elif name == "go.mod":
            hits = deps_matching(re.findall(r"(?m)^\s*(?:require\s+)?([\w./-]+)\s+v", read_text(repo, path)), GO)
            hits = hits | {l for k, l in GO.items() if k in read_text(repo, path)}
        elif name == "Cargo.toml":
            hits = deps_matching(re.findall(r"(?m)^([\w-]+)\s*=", read_text(repo, path)), RUST)
        elif name == "Gemfile":
            hits = deps_matching(re.findall(r"""(?m)^\s*gem\s+['"]([\w-]+)""", read_text(repo, path)), RUBY)
        elif name == "composer.json":
            try:
                d = json.loads(read_text(repo, path) or "{}")
                hits = deps_matching(list(d.get("require") or {}) + list(d.get("require-dev") or {}), PHP)
            except (ValueError, AttributeError):
                pass
        elif name in ("pom.xml", "build.gradle", "build.gradle.kts") and "spring-boot" in read_text(repo, path):
            hits = {"Spring Boot"}
        elif name.endswith((".yml", ".yaml")) and yaml_read < 200:
            yaml_read += 1
            text = read_text(repo, path, 200_000)
            if re.search(r"(?m)^apiVersion:", text) and K8S_KIND.search(text):
                hits = {"Kubernetes"}
        for h in hits:
            found[h].add(path)
    return found


# ---------------------------------------------------------------- evidence

def pct(part, whole):
    return round(100.0 * part / whole, 1) if whole else 0.0


def repo_evidence(repo, emails, since=None, extra_excludes=()):
    log = read_log(repo, since)
    own = [c for c in log if c["email"] in emails]
    if not own:
        return None
    own.sort(key=lambda c: c["when"])
    langs, dirs, types, touched, lang_commits = Counter(), Counter(), Counter(), Counter(), defaultdict(int)
    added = removed = conventional = 0
    tests = {"files_added": 0, "lines_added": 0, "commits": 0}
    ci, notable = [], []
    for c in own:
        size, commit_langs, test_hit = 0, set(), False
        for path, a, r in c["nums"]:
            touched[path] += 1
            if a == "-" or path in c["moved"] or excluded(path, extra_excludes):
                continue
            a, r = int(a), int(r)
            added, removed, size = added + a, removed + r, size + a + r
            dirs[path.split("/", 1)[0] if "/" in path else "(root)"] += a + r
            lang = language(path)
            if lang:
                langs[lang] += a + r
                commit_langs.add(lang)
            if TEST_PATH.search(path):
                tests["lines_added"] += a
                test_hit = True
        for lang in commit_langs:
            lang_commits[lang] += 1
        tests["commits"] += test_hit
        tests["files_added"] += sum(1 for p in c["created"] if TEST_PATH.search(p) and not excluded(p, extra_excludes))
        for p in c["created"]:
            for tool in file_tools(p) & CI_FILES:
                ci.append({"file": p, "tool": tool, "date": c["when"].date().isoformat(), "sha": c["sha"][:10]})
        t, conv = commit_type(c["subject"])
        types[t] += 1
        conventional += conv
        if size and (t in ("feat", "perf") or (t not in ("fix", "docs", "test", "chore", "style", "revert")
                                               and NOTABLE.search(c["subject"]))):
            notable.append({"sha": c["sha"][:10], "date": c["when"].date().isoformat(), "type": t,
                            "subject": c["subject"], "lines": size,
                            "files": sum(1 for p, a, _ in c["nums"] if a != "-" and p not in c["moved"]
                                         and not excluded(p, extra_excludes))})
    n, lang_total, dir_total = len(own), sum(langs.values()), sum(dirs.values())
    tools = []
    for tool, paths in sorted(detect_tools(repo, extra_excludes).items()):
        mine = sum(touched[p] for p in paths)
        tools.append({"tool": tool, "files": sorted(paths)[:5], "your_commits_touching": mine})
    tools.sort(key=lambda t: (-t["your_commits_touching"], t["tool"]))
    return {
        "repo": os.path.basename(repo), "path": repo, "github_remote": remote_slug(repo),
        "first_commit": own[0]["when"].date().isoformat(), "last_commit": own[-1]["when"].date().isoformat(),
        "commits": n, "repo_commits": len(log), "ownership_pct": pct(n, len(log)),
        "authors_in_window": len({c["email"] for c in log}),
        "active_days": len({c["when"].date() for c in own}),
        "lines_added": added, "lines_removed": removed,
        "languages": [{"language": k, "lines": v, "pct": pct(v, lang_total), "commits": lang_commits[k]}
                      for k, v in langs.most_common(8)],
        "top_dirs": [{"dir": k, "lines": v, "pct": pct(v, dir_total)} for k, v in dirs.most_common(5)],
        "commit_types": dict(types.most_common()), "conventional_pct": pct(conventional, n),
        "tests": tests, "ci_added": ci, "tools": tools,
        "notable_commits": sorted(notable, key=lambda x: -x["lines"])[:5],
    }


def rank_skills(repos):
    """Languages and tools, ranked by how many repos show your own work in them, then commits."""
    skills = {}
    for r in repos:
        for l in r["languages"]:
            s = skills.setdefault(l["language"], {"skill": l["language"], "kind": "language", "repos": [],
                                                  "commits": 0, "lines": 0})
            s["repos"].append(r["repo"])
            s["commits"] += l["commits"]
            s["lines"] += l["lines"]
        for t in r["tools"]:
            if t["tool"] in skills and skills[t["tool"]]["kind"] == "language":
                continue  # TypeScript from package.json is already counted as a language
            s = skills.setdefault(t["tool"], {"skill": t["tool"], "kind": "tool", "repos": [], "commits": 0,
                                              "in_repo_not_touched": []})
            if t["your_commits_touching"]:
                s["repos"].append(r["repo"])
                s["commits"] += t["your_commits_touching"]
            else:
                s["in_repo_not_touched"].append(r["repo"])
    out = sorted(skills.values(), key=lambda s: (-len(s["repos"]), -s["commits"], -s.get("lines", 0), s["skill"]))
    for s in out:
        s["evidence"] = ("%d lines changed in %d commits across %d repos" % (s["lines"], s["commits"], len(s["repos"]))
                         if s["kind"] == "language" else
                         "config/manifest touched in %d commits across %d repos" % (s["commits"], len(s["repos"]))
                         if s["repos"] else "present in %d repos, none of your commits touched its files"
                         % len(s["in_repo_not_touched"]))
    return out


# ---------------------------------------------------------------- GitHub (public, optional)

API = "https://api.github.com"


def http_get(url, token=True):
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "github-to-resume",
                                               "X-GitHub-Api-Version": "2022-11-28"})
    tok = token and (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"))
    if tok:
        req.add_header("Authorization", "Bearer " + tok)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 401 and tok:  # stale token in the env: public data needs none
            return http_get(url, token=False)
        raise


def http_error(e):
    if isinstance(e, urllib.error.HTTPError):
        return {404: "user not found", 403: "rate limited", 422: "search rejected", 429: "rate limited"}.get(
            e.code, "HTTP %d" % e.code)
    return "offline or unreachable (%s)" % getattr(e, "reason", e)


def github_evidence(user, release_repos=5):
    """Never raises: a failed section gets an "error" key and the rest still reports."""
    out = {"user": user}
    q = urllib.parse.quote
    try:
        repos = []
        for page in range(1, 4):
            batch = http_get("%s/users/%s/repos?type=owner&per_page=100&page=%d" % (API, q(user), page))
            repos += batch
            if len(batch) < 100:
                break
        own = [r for r in repos if not r.get("fork")]
        top = sorted(own, key=lambda r: (-r.get("stargazers_count", 0), r.get("name", "")))
        out["repos"] = {"source": "GET /users/%s/repos" % user, "public_repos": len(own),
                        "stars": sum(r.get("stargazers_count", 0) for r in own),
                        "forks": sum(r.get("forks_count", 0) for r in own),
                        "by_repo": {r["full_name"].lower(): {"stars": r.get("stargazers_count", 0),
                                                             "forks": r.get("forks_count", 0)} for r in own},
                        "top": [{"repo": r["name"], "stars": r.get("stargazers_count", 0),
                                 "forks": r.get("forks_count", 0), "language": r.get("language"),
                                 "description": r.get("description")} for r in top[:5]]}
    except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
        out["repos"] = {"error": http_error(e)}
    try:
        if "error" in out["repos"]:
            raise urllib.error.URLError(out["repos"]["error"])  # no repo list, so releases are unknown, not zero
        rel = []
        for r in top[:release_repos]:
            batch = http_get("%s/repos/%s/releases?per_page=100" % (API, r["full_name"]))
            published = [x for x in batch if not x.get("draft")]
            if published:
                rel.append({"repo": r["name"], "releases": len(published), "capped": len(batch) == 100,
                            "latest": max((x.get("published_at") or "")[:10] for x in published)})
        out["releases"] = {"source": "GET /repos/{owner}/{repo}/releases, top %d repos by stars" % release_repos,
                           "repos": rel}
    except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
        out["releases"] = {"error": out["repos"].get("error") or http_error(e)}
    query = "type:pr author:%s is:merged is:public -user:%s" % (user, user)
    try:
        res = http_get("%s/search/issues?q=%s&per_page=100&sort=updated" % (API, q(query)))
        by_repo = defaultdict(list)
        for it in res.get("items", []):
            name = (it.get("repository_url") or "").split("/repos/", 1)[-1]
            by_repo[name].append({"title": it.get("title"), "merged_at": ((it.get("pull_request") or {})
                                                                         .get("merged_at") or "")[:10]})
        out["merged_prs"] = {"source": "GET /search/issues q=%s" % query, "total": res.get("total_count", 0),
                             "listed": sum(len(v) for v in by_repo.values()),
                             "incomplete": bool(res.get("incomplete_results")),
                             "repos": [{"repo": k, "merged": len(v), "prs": v[:5]}
                                       for k, v in sorted(by_repo.items(), key=lambda kv: (-len(kv[1]), kv[0]))]}
    except (urllib.error.URLError, OSError, ValueError) as e:
        out["merged_prs"] = {"error": http_error(e)}
    return out


# ---------------------------------------------------------------- output

def markdown(rep):
    s = rep["scope"]
    out = ["# Resume evidence", "",
           "Facts only, from git history and public GitHub data. Business impact (users, revenue, latency) is "
           "not in git: ask for it, or write [ADD NUMBER].", "",
           "Scope: %d repos with your commits (of %d found), %s, since %s." % (
               len(rep["repos"]), s["repos_found"], "%d author emails" % s["emails"] if s["emails"]
               else "each repo's user.email", s["since"] or "first commit"), "",
           "## Totals", "",
           "- %d commits, +%d / -%d lines, %s to %s (source: git log, your non-merge commits)" % (
               rep["totals"]["commits"], rep["totals"]["lines_added"], rep["totals"]["lines_removed"],
               rep["totals"]["first_commit"], rep["totals"]["last_commit"]), "",
           "## Skills ranked by evidence", "", "| # | skill | kind | evidence | repos |", "|---:|---|---|---|---|"]
    for i, k in enumerate(rep["skills"], 1):
        out.append("| %d | %s | %s | %s | %s |" % (i, k["skill"], k["kind"], k["evidence"],
                                                  ", ".join(k["repos"] or k.get("in_repo_not_touched", []))))
    for r in rep["repos"]:
        src = "`%s` git log" % r["repo"]
        out += ["", "## %s%s" % (r["repo"], " (github.com/%s)" % r["github_remote"] if r["github_remote"] else ""), "",
                "| metric | value | source |", "|---|---|---|",
                "| your commits | %d of %d in the window (%.1f%% ownership, %d author emails) | %s |" % (
                    r["commits"], r["repo_commits"], r["ownership_pct"], r["authors_in_window"], src),
                "| date range | %s to %s, %d active days | %s |" % (r["first_commit"], r["last_commit"], r["active_days"], src),
                "| lines | +%d / -%d | %s --numstat, generated/vendored/moved left out |" % (
                    r["lines_added"], r["lines_removed"], src),
                "| languages | %s | %s, lines changed by extension |" % (
                    ", ".join("%s %.0f%%" % (l["language"], l["pct"]) for l in r["languages"]) or "none", src),
                "| top directories | %s | %s, lines changed |" % (
                    ", ".join("%s %.0f%%" % (d["dir"], d["pct"]) for d in r["top_dirs"]) or "none", src),
                "| commit types | %s (%.0f%% conventional) | %s, subject prefix or first word |" % (
                    ", ".join("%s %d" % kv for kv in r["commit_types"].items()), r["conventional_pct"], src),
                "| tests | %d test files created, +%d test lines in %d commits | %s, test path patterns |" % (
                    r["tests"]["files_added"], r["tests"]["lines_added"], r["tests"]["commits"], src),
                "| CI you added | %s | %s --summary, create mode |" % (
                    ", ".join("%s (%s, %s)" % (c["tool"], c["file"], c["date"]) for c in r["ci_added"]) or "none", src),
                "| tools in repo | %s | manifests/config at HEAD; (n) = your commits touching them |" % (
                    ", ".join("%s (%d)" % (t["tool"], t["your_commits_touching"]) for t in r["tools"]) or "none")]
        if r.get("github"):
            g = r["github"]
            out.append("| GitHub | %d stars, %d forks | GET /users/{user}/repos |" % (g["stars"], g["forks"]))
        if r["notable_commits"]:
            out += ["", "Notable commits (largest feature-like commits by lines changed; source: %s):" % src, ""]
            out += ["- %s %s, %d lines in %d files, %s: %s" % (c["date"], c["sha"], c["lines"], c["files"], c["type"],
                                                               c["subject"]) for c in r["notable_commits"]]
    g = rep.get("github")
    if g:
        out += ["", "## GitHub: %s (public data)" % g["user"], ""]
        gr = g.get("repos", {})
        if "error" in gr:
            out.append("- repos: %s" % gr["error"])
        elif gr:
            out.append("- %d public repos, %d stars, %d forks in total (source: %s)" % (
                gr["public_repos"], gr["stars"], gr["forks"], gr["source"]))
            out += ["  - %s: %d stars, %d forks%s" % (t["repo"], t["stars"], t["forks"],
                                                      ", " + t["language"] if t["language"] else "") for t in gr["top"]]
            for x in g.get("releases", {}).get("repos", []):
                out.append("- %s: %s%d releases, latest %s (source: %s)" % (
                    x["repo"], "at least " if x["capped"] else "", x["releases"], x["latest"], g["releases"]["source"]))
        if "error" in g.get("releases", {}):
            out.append("- releases: %s" % g["releases"]["error"])
        pr = g.get("merged_prs", {})
        if "error" in pr:
            out.append("- merged PRs: %s" % pr["error"])
        elif pr:
            out.append("- %d merged pull requests to public repos you don't own%s (source: %s)" % (
                pr["total"], ", %d listed" % pr["listed"] if pr["listed"] < pr["total"] else "", pr["source"]))
            out += ["  - %s: %d merged" % (x["repo"], x["merged"]) for x in pr["repos"]]
    return "\n".join(out)


# ---------------------------------------------------------------- main

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog="Exit codes: 0 report written, 1 git missing, 2 no repos or no commits found")
    p.add_argument("--repos", nargs="+", default=["."])
    p.add_argument("--email", action="append", default=[])
    p.add_argument("--since", type=dt.date.fromisoformat)
    p.add_argument("--depth", type=int, default=4)
    p.add_argument("--exclude", action="append", default=[])
    p.add_argument("--github")
    fmt = p.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true")
    fmt.add_argument("--md", action="store_true")
    args = p.parse_args(argv)

    try:
        subprocess.run(["git", "--version"], capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        print("git not found", file=sys.stderr)
        return 1
    found = find_repos(args.repos, args.depth)
    if not found:
        print("No git repositories found under: " + ", ".join(args.repos), file=sys.stderr)
        return 2
    given = {e.lower() for e in args.email}
    repos, seen_roots, skipped = [], {}, 0
    for repo in found:
        emails = given or {git(repo, "config", "user.email").strip().lower()} - {""}
        if not emails:
            print("skipped %s: no user.email set, pass --email" % repo, file=sys.stderr)
            continue
        roots = frozenset(git(repo, "rev-list", "--max-parents=0", "--all").split())
        if roots and roots in seen_roots:  # shortcut: same root commits = same project cloned twice; a fork too
            print("skipped %s: same root commits as %s (a second clone or a fork)" % (repo, seen_roots[roots]),
                  file=sys.stderr)
            skipped += 1
            continue
        ev = repo_evidence(repo, emails, args.since, args.exclude)
        if ev:
            repos.append(ev)
            if roots:
                seen_roots[roots] = repo
    if not repos:
        print("No commits by %s%s across %d repos." % (", ".join(sorted(given)) or "the configured user.email",
                                                      " since %s" % args.since if args.since else "", len(found)),
              file=sys.stderr)
        return 2
    repos.sort(key=lambda r: -r["commits"])
    report = {"scope": {"repos_found": len(found), "skipped_as_duplicate": skipped, "emails": len(given) or None,
                        "since": args.since.isoformat() if args.since else None},
              "totals": {"commits": sum(r["commits"] for r in repos),
                         "lines_added": sum(r["lines_added"] for r in repos),
                         "lines_removed": sum(r["lines_removed"] for r in repos),
                         "first_commit": min(r["first_commit"] for r in repos),
                         "last_commit": max(r["last_commit"] for r in repos)},
              "skills": rank_skills(repos), "repos": repos}
    if args.github:
        g = report["github"] = github_evidence(args.github)
        by_repo = g.get("repos", {}).get("by_repo")
        for r in repos:
            slug = (r["github_remote"] or "").lower()
            r["public_on_github"] = None if by_repo is None else slug in by_repo  # None: unknown (API failed)
            if by_repo and slug in by_repo:
                r["github"] = by_repo[slug]
    print(json.dumps(report, indent=2) if args.json else markdown(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
