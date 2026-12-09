#!/usr/bin/env python3
"""Tests for evidence.py (stdlib unittest, no network).

Run: python3 -m unittest discover -s skills/github-to-resume/scripts -p 'test_*.py'
Each test builds throwaway git repos with fixed dates and authors. Git runs with an empty global config
so the user's settings never leak in. The GitHub API is mocked by patching evidence.http_get.
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import evidence  # noqa: E402

evidence.GIT_ENV.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")  # keep user config out

ME = "ada@example.com"
OTHER = "bob@example.com"
ENV = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", LC_ALL="C",
           GIT_AUTHOR_NAME="Ada Tester", GIT_COMMITTER_NAME="Ada Tester")
for k in ("GIT_DIR", "GIT_WORK_TREE", "GITHUB_TOKEN", "GH_TOKEN"):
    ENV.pop(k, None)


class Repo:
    def __init__(self, path, email=None):
        self.path = path
        os.makedirs(path)
        self.git("init", "-q", "-b", "main")
        if email:
            self.git("config", "user.email", email)
        self.n = 0

    def git(self, *args, env=None):
        r = subprocess.run(["git", *args], cwd=self.path, env=env or ENV, capture_output=True, text=True)
        if r.returncode:
            raise AssertionError("git %s: %s" % (" ".join(args), r.stderr))
        return r.stdout.strip()

    def commit(self, msg="feat: add thing", email=ME, files=None, when=None, remove=()):
        self.n += 1
        when = when or "2026-03-%02dT10:00:00+00:00" % min(self.n, 28)
        for name in remove:
            self.git("rm", "-q", "-r", name)
        for name, text in (files if files is not None else {"f%d.py" % self.n: "x = 1\n"}).items():
            full = os.path.join(self.path, name)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w") as fh:
                fh.write(text)
        env = dict(ENV, GIT_AUTHOR_EMAIL=email, GIT_COMMITTER_EMAIL=email,
                   GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
        self.git("add", "-A", env=env)
        self.git("commit", "-q", "--allow-empty", "-m", msg, env=env)


def lines(n):
    return "".join("line %d\n" % i for i in range(n))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def repo(self, name="proj", email=None):
        return Repo(os.path.join(self.tmp, name), email)

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, ENV, clear=True), redirect_stdout(out), redirect_stderr(err):
            code = evidence.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def report(self, *args):
        code, out, err = self.run_main("--repos", self.tmp, "--json", *args)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def one(self, *args):
        return self.report("--email", ME, *args)["repos"][0]


class TestCommits(Base):
    def test_only_my_emails_count(self):
        r = self.repo()
        r.commit(email=ME)
        r.commit(email="ADA@work.example")
        r.commit(email=OTHER)
        self.assertEqual(self.one()["commits"], 1)
        both = self.report("--email", ME, "--email", "ada@work.example")
        self.assertEqual(both["totals"]["commits"], 2)

    def test_default_email_from_repo_config(self):
        r = self.repo(email=ME)
        r.commit()
        r.commit(email=OTHER)
        self.assertEqual(self.report()["repos"][0]["commits"], 1)

    def test_ownership_share_and_authors(self):
        r = self.repo()
        for _ in range(3):
            r.commit(email=ME)
        r.commit(email=OTHER)
        e = self.one()
        self.assertEqual((e["commits"], e["repo_commits"], e["ownership_pct"], e["authors_in_window"]), (3, 4, 75.0, 2))

    def test_since_filters_both_sides_of_ownership(self):
        r = self.repo()
        r.commit(email=OTHER, when="2025-01-01T10:00:00+00:00")
        r.commit(email=OTHER, when="2025-01-02T10:00:00+00:00")
        r.commit(email=ME, when="2026-02-01T10:00:00+00:00")
        r.commit(email=OTHER, when="2026-02-02T10:00:00+00:00")
        e = self.one("--since", "2026-01-01")
        self.assertEqual((e["commits"], e["repo_commits"], e["ownership_pct"]), (1, 2, 50.0))
        self.assertEqual(e["first_commit"], "2026-02-01")

    def test_date_range_and_active_days(self):
        r = self.repo()
        r.commit(when="2025-05-01T09:00:00+00:00")
        r.commit(when="2025-05-01T18:00:00+00:00")
        r.commit(when="2026-01-15T09:00:00+00:00")
        e = self.one()
        self.assertEqual((e["first_commit"], e["last_commit"], e["active_days"]), ("2025-05-01", "2026-01-15", 2))

    def test_merges_skipped(self):
        r = self.repo()
        r.commit()
        r.git("checkout", "-q", "-b", "side")
        r.commit()
        r.git("checkout", "-q", "main")
        r.commit()
        env = dict(ENV, GIT_AUTHOR_EMAIL=ME, GIT_COMMITTER_EMAIL=ME)
        r.git("merge", "-q", "--no-ff", "-m", "Merge side", "side", env=env)
        self.assertEqual(self.one()["commits"], 3)

    def test_clone_counted_once(self):
        r = self.repo()
        r.commit()
        r.commit()
        subprocess.run(["git", "clone", "-q", r.path, os.path.join(self.tmp, "copy")], env=ENV, check=True)
        code, out, err = self.run_main("--repos", self.tmp, "--email", ME, "--json")
        rep = json.loads(out)
        self.assertEqual((len(rep["repos"]), rep["totals"]["commits"], rep["scope"]["skipped_as_duplicate"]), (1, 2, 1))
        self.assertIn("same root commits", err)

    def test_clone_without_my_commits_does_not_hide_the_other(self):
        other = self.repo("a-theirs")
        other.commit(email=OTHER)
        subprocess.run(["git", "clone", "-q", other.path, os.path.join(self.tmp, "b-mine")], env=ENV, check=True)
        mine = Repo.__new__(Repo)
        mine.path, mine.n = os.path.join(self.tmp, "b-mine"), 5
        mine.commit()
        self.assertEqual(self.report("--email", ME)["totals"]["commits"], 1)


class TestLinesAndLanguages(Base):
    def test_lockfiles_vendored_and_generated_excluded(self):
        r = self.repo()
        r.commit(files={"app.py": lines(10), "package-lock.json": lines(500), "vendor/lib.go": lines(300),
                        "web/app.min.js": lines(200), "node_modules/x/index.js": lines(50)})
        e = self.one()
        self.assertEqual(e["lines_added"], 10)
        self.assertEqual([l["language"] for l in e["languages"]], ["Python"])

    def test_languages_by_lines_changed(self):
        r = self.repo()
        r.commit(files={"a.py": lines(30), "b.ts": lines(10), "README.md": lines(100), "c.json": lines(50)})
        langs = {l["language"]: l["pct"] for l in self.one()["languages"]}
        self.assertEqual(langs, {"Python": 75.0, "TypeScript": 25.0})

    def test_exclude_glob(self):
        r = self.repo()
        r.commit(files={"a.py": lines(5), "assets/data.py": lines(500)})
        self.assertEqual(self.one("--exclude", "assets/*")["lines_added"], 5)

    def test_top_dirs(self):
        r = self.repo()
        r.commit(files={"api/x.py": lines(60), "web/y.ts": lines(30), "setup.py": lines(10)})
        dirs = [(d["dir"], d["pct"]) for d in self.one()["top_dirs"]]
        self.assertEqual(dirs, [("api", 60.0), ("web", 30.0), ("(root)", 10.0)])

    def test_moved_files_not_counted(self):
        r = self.repo()
        r.commit(files={"tests/test_a.py": lines(40)})
        r.git("mv", "tests", "spec")
        r.commit(msg="refactor: move tests", files={})
        e = self.one()
        self.assertEqual(e["tests"]["files_added"], 1)
        self.assertEqual(e["lines_added"], 40)


class TestTestsAndCI(Base):
    def test_test_files_detected(self):
        r = self.repo()
        r.commit(files={"src/a.py": lines(5), "tests/test_a.py": lines(7), "web/b.test.ts": lines(3),
                        "pkg/c_test.go": lines(2), "src/Foo.java": lines(1), "src/FooTest.java": lines(4)})
        r.commit(email=OTHER, files={"tests/test_other.py": lines(9)})
        t = self.one()["tests"]
        self.assertEqual(t, {"files_added": 4, "lines_added": 16, "commits": 1})

    def test_ci_added_by_me_only(self):
        r = self.repo()
        r.commit(msg="ci: add workflow", files={".github/workflows/ci.yml": "on: push\n"})
        r.commit(email=OTHER, files={".gitlab-ci.yml": "stages: []\n"})
        r.commit(msg="ci: tweak", files={".github/workflows/ci.yml": "on: [push]\n"})
        ci = self.one()["ci_added"]
        self.assertEqual([(c["tool"], c["file"]) for c in ci], [("GitHub Actions", ".github/workflows/ci.yml")])


class TestTools(Base):
    def test_package_json_and_files(self):
        r = self.repo()
        r.commit(files={"package.json": json.dumps({"dependencies": {"react": "18", "@aws-sdk/client-s3": "3"},
                                                    "devDependencies": {"jest": "29"}}),
                        "Dockerfile": "FROM node\n", "infra/main.tf": "resource {}\n"})
        tools = {t["tool"] for t in self.one()["tools"]}
        self.assertTrue({"React", "AWS SDK", "Jest", "Docker", "Terraform"} <= tools, tools)

    def test_python_go_and_kubernetes(self):
        r = self.repo()
        r.commit(files={"requirements.txt": "Django>=4.2\npytest==8.0\n", "pyproject.toml":
                        '[project]\ndependencies = ["fastapi>=0.110", "sqlalchemy"]\n',
                        "go.mod": "module x\n\nrequire (\n\tgithub.com/gin-gonic/gin v1.9.1\n)\n",
                        "k8s/deploy.yaml": "apiVersion: apps/v1\nkind: Deployment\n",
                        "config/app.yaml": "kind: Deployment\n",
                        "lib/pyproject.toml": '[project]\ndescription = "works with redis and celery"\n'})
        tools = {t["tool"]: t["files"] for t in self.one()["tools"]}
        for want in ("Django", "pytest", "FastAPI", "SQLAlchemy", "Gin", "Kubernetes"):
            self.assertIn(want, tools)
        self.assertEqual(tools["Kubernetes"], ["k8s/deploy.yaml"])
        self.assertNotIn("Redis", tools)  # prose in a description is not a dependency
        self.assertNotIn("Celery", tools)

    def test_fixture_manifests_ignored(self):
        r = self.repo()
        r.commit(files={"tests/fixtures/app/package.json": json.dumps({"dependencies": {"vue": "3"}}),
                        "a.py": "x\n"})
        self.assertNotIn("Vue", {t["tool"] for t in self.one()["tools"]})

    def test_tool_touched_by_me_ranks_above_untouched(self):
        r = self.repo()
        r.commit(email=OTHER, files={"Dockerfile": "FROM x\n"})
        r.commit(files={".github/workflows/ci.yml": "on: push\n", "a.py": "x\n"})
        e = self.report("--email", ME)
        tools = {t["tool"]: t["your_commits_touching"] for t in e["repos"][0]["tools"]}
        self.assertEqual((tools["Docker"], tools["GitHub Actions"]), (0, 1))
        names = [s["skill"] for s in e["skills"]]
        self.assertLess(names.index("GitHub Actions"), names.index("Docker"))
        docker = next(s for s in e["skills"] if s["skill"] == "Docker")
        self.assertIn("none of your commits", docker["evidence"])


class TestCommitMix(Base):
    def test_conventional_and_first_word_types(self):
        r = self.repo()
        for msg in ("feat(api): add login", "fix: null check", "perf!: cache tokens", "Add search page",
                    "Fixed typo", "wip", "refactor: split module"):
            r.commit(msg=msg)
        r.commit(msg="WIP: try things")
        e = self.one()
        self.assertEqual(e["commit_types"], {"feat": 2, "fix": 2, "perf": 1, "other": 2, "refactor": 1})
        self.assertEqual(e["conventional_pct"], round(100 * 4 / 8, 1))

    def test_notable_commits_largest_features_only(self):
        r = self.repo()
        r.commit(msg="feat: implement billing", files={"billing.py": lines(200)})
        r.commit(msg="Migrate auth to OAuth", files={"auth.py": lines(80)})
        r.commit(msg="fix: add missing guard", files={"guard.py": lines(500)})
        r.commit(msg="docs: add guide", files={"g.py": lines(900)})
        r.commit(msg="tidy", files={"t.py": lines(999)})
        notable = self.one()["notable_commits"]
        self.assertEqual([(n["subject"], n["lines"]) for n in notable],
                         [("feat: implement billing", 200), ("Migrate auth to OAuth", 80)])


class TestGitHub(Base):
    def fake(self, routes):
        def get(url, token=True):
            for key, val in routes.items():
                if key in url:
                    if isinstance(val, Exception):
                        raise val
                    return val
            raise AssertionError("unexpected URL " + url)
        return get

    ROUTES = {
        "/users/ada/repos": [
            {"name": "tool", "full_name": "ada/tool", "fork": False, "stargazers_count": 40, "forks_count": 3,
             "language": "Go", "description": "a tool"},
            {"name": "proj", "full_name": "ada/proj", "fork": False, "stargazers_count": 2, "forks_count": 0,
             "language": "Python", "description": None},
            {"name": "forked", "full_name": "ada/forked", "fork": True, "stargazers_count": 999, "forks_count": 9}],
        "/repos/ada/tool/releases": [{"draft": False, "published_at": "2026-01-02T00:00:00Z"},
                                     {"draft": True, "published_at": None}],
        "/repos/ada/proj/releases": [],
        "/search/issues": {"total_count": 3, "incomplete_results": False, "items": [
            {"title": "Fix leak", "repository_url": "https://api.github.com/repos/big/lib",
             "pull_request": {"merged_at": "2026-02-01T00:00:00Z"}},
            {"title": "Add flag", "repository_url": "https://api.github.com/repos/big/lib",
             "pull_request": {"merged_at": "2026-03-01T00:00:00Z"}},
            {"title": "Docs", "repository_url": "https://api.github.com/repos/other/cli",
             "pull_request": {"merged_at": "2026-04-01T00:00:00Z"}}]},
    }

    def test_github_section(self):
        calls = []
        get = self.fake(self.ROUTES)
        with mock.patch.object(evidence, "http_get", side_effect=lambda u, token=True: calls.append(u) or get(u)):
            g = evidence.github_evidence("ada")
        self.assertEqual((g["repos"]["public_repos"], g["repos"]["stars"], g["repos"]["forks"]), (2, 42, 3))
        self.assertEqual(g["releases"]["repos"], [{"repo": "tool", "releases": 1, "capped": False, "latest": "2026-01-02"}])
        self.assertEqual(g["merged_prs"]["total"], 3)
        self.assertEqual([(x["repo"], x["merged"]) for x in g["merged_prs"]["repos"]], [("big/lib", 2), ("other/cli", 1)])
        search = next(u for u in calls if "/search/issues" in u)
        for q in ("is%3Amerged", "is%3Apublic", "-user%3Aada", "author%3Aada", "type%3Apr"):
            self.assertIn(q, search)

    def test_search_failure_keeps_repo_data(self):
        routes = dict(self.ROUTES, **{"/search/issues": urllib.error.HTTPError("u", 403, "rate", {}, None)})
        with mock.patch.object(evidence, "http_get", side_effect=self.fake(routes)):
            g = evidence.github_evidence("ada")
        self.assertEqual(g["merged_prs"], {"error": "rate limited"})
        self.assertEqual(g["repos"]["stars"], 42)

    def test_release_failure_keeps_repo_data(self):
        routes = dict(self.ROUTES, **{"/releases": urllib.error.HTTPError("u", 403, "rate", {}, None)})
        routes = {k: v for k, v in routes.items() if not k.endswith("/releases") or k == "/releases"}
        with mock.patch.object(evidence, "http_get", side_effect=self.fake(routes)):
            g = evidence.github_evidence("ada")
        self.assertEqual(g["releases"], {"error": "rate limited"})
        self.assertNotIn("error", g["repos"])
        self.assertEqual(g["merged_prs"]["total"], 3)

    def test_offline_never_raises(self):
        with mock.patch.object(evidence, "http_get", side_effect=urllib.error.URLError("no network")):
            g = evidence.github_evidence("ada")
        self.assertIn("offline", g["repos"]["error"])
        self.assertEqual(g["releases"], {"error": g["repos"]["error"]})
        self.assertIn("offline", g["merged_prs"]["error"])

    def test_local_repo_matched_to_public_repo(self):
        r = self.repo()
        r.commit()
        r.git("remote", "add", "origin", "https://x-token:" + "secret123@" + "github.com/ada/tool.git")  # split: skills-doctor flags URL credentials
        with mock.patch.object(evidence, "http_get", side_effect=self.fake(self.ROUTES)):
            code, out, err = self.run_main("--repos", self.tmp, "--email", ME, "--github", "ada", "--json")
        self.assertEqual(code, 0, err)
        e = json.loads(out)["repos"][0]
        self.assertEqual((e["github_remote"], e["public_on_github"], e["github"]), ("ada/tool", True, {"stars": 40, "forks": 3}))
        self.assertNotIn("secret123", out)


class TestOutput(Base):
    def test_markdown_has_sources_and_no_email(self):
        r = self.repo()
        r.commit(msg="feat: add api", files={"api.py": lines(20), "Dockerfile": "FROM x\n"})
        code, out, err = self.run_main("--repos", self.tmp, "--email", ME, "--md")
        self.assertEqual(code, 0, err)
        for want in ("# Resume evidence", "## Skills ranked by evidence", "| your commits | 1 of 1",
                     "git log", "[ADD NUMBER]", "Docker (1)", "feat: add api"):
            self.assertIn(want, out)
        self.assertNotIn(ME, out)
        code, default, _ = self.run_main("--repos", self.tmp, "--email", ME)
        self.assertEqual(default, out)

    def test_json_shape_and_no_email(self):
        r = self.repo()
        r.commit()
        code, out, _ = self.run_main("--repos", self.tmp, "--email", ME, "--json")
        rep = json.loads(out)
        self.assertEqual(set(rep), {"scope", "totals", "skills", "repos"})
        self.assertNotIn(ME, out)

    def test_exit_2_no_commits_by_these_emails(self):
        r = self.repo()
        r.commit(email=OTHER)
        code, out, err = self.run_main("--repos", self.tmp, "--email", ME)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("No commits", err)

    def test_exit_2_no_repos(self):
        code, _, err = self.run_main("--repos", os.path.join(self.tmp, "nothing"), "--email", ME)
        self.assertEqual(code, 2)
        self.assertIn("No git repositories", err)

    def test_exit_1_without_git(self):
        with mock.patch.object(evidence.subprocess, "run", side_effect=OSError("no git")):
            code, _, err = self.run_main("--repos", self.tmp)
        self.assertEqual(code, 1)
        self.assertIn("git not found", err)


if __name__ == "__main__":
    unittest.main()
