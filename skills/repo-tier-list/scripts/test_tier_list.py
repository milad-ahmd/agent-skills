#!/usr/bin/env python3
"""Tests for tier_list.py (stdlib unittest, no network).

Run: python3 -m unittest discover -s skills/repo-tier-list/scripts -p 'test_*.py'
The GitHub API is faked by patching urllib's urlopen with a router over URL paths; any path the
router doesn't know fails the test. The clock is passed in or patched. Local-mode tests build
throwaway git repos with an empty global config so the user's settings never leak in.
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
import xml.etree.ElementTree as ET
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import tier_list as tl  # noqa: E402

NOW = datetime(2026, 6, 1, tzinfo=timezone.utc)
FRESH, OLD = "2026-05-20T00:00:00Z", "2024-05-01T00:00:00Z"
NO_TOKEN = {k: v for k, v in os.environ.items() if k not in ("GITHUB_TOKEN", "GH_TOKEN")}
GIT_ENV = dict(NO_TOKEN, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="Ada",
               GIT_COMMITTER_NAME="Ada", GIT_AUTHOR_EMAIL="ada@example.com", GIT_COMMITTER_EMAIL="ada@example.com")


def repo(name, stars=0, pushed=FRESH, **kw):
    r = dict(name=name, full_name="ada/" + name, html_url="https://github.com/ada/" + name, fork=False,
             archived=False, private=False, description="does a thing", topics=["cli"], license={"key": "mit"},
             stargazers_count=stars, homepage="", has_pages=False, pushed_at=pushed, size=10, default_branch="main")
    r.update(kw)
    return r


class Resp(io.BytesIO):
    def __init__(self, body, headers):
        super().__init__(body)
        self.headers = headers

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


FULL_TREE = {"tree": [{"path": "README.md"}, {"path": ".github/workflows/ci.yml"}, {"path": "src/a.py"},
                      {"path": "tests/test_a.py"}], "truncated": False}


class FakeGitHub:
    """routes: path (without API prefix) -> body, or an int HTTP status for an error.
    Every call spends one request from `remaining`, reported in X-RateLimit-Remaining like GitHub does."""

    def __init__(self, routes, remaining=60):
        self.routes, self.calls, self.headers, self.remaining = routes, [], [], remaining

    def __call__(self, req, timeout=None):
        path = req.full_url[len(tl.API):]
        self.calls.append(path)
        self.headers.append(dict(req.header_items()))
        self.remaining -= 1
        if path in self.routes:
            body = self.routes[path]
        elif "/git/trees/" in path:
            body = FULL_TREE
        else:
            raise AssertionError("unexpected API call " + path)
        if isinstance(body, int):
            raise urllib.error.HTTPError(req.full_url, body, "err", {}, io.BytesIO(b"{}"))
        return Resp(json.dumps(body).encode(), {"X-RateLimit-Remaining": str(self.remaining)})


def listing(user="ada", page=1):
    return "/users/%s/repos?per_page=100&type=owner&page=%d" % (user, page)


class Base(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, NO_TOKEN, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def gh(self, repos, extra_routes=None, **kw):  # kw: remaining=N
        routes = {listing(): repos}
        routes.update(extra_routes or {})
        fake = FakeGitHub(routes, **kw)
        p = mock.patch.object(tl.urllib.request, "urlopen", fake)
        p.start()
        self.addCleanup(p.stop)
        return fake

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(tl, "now_utc", lambda: NOW), redirect_stdout(out), redirect_stderr(err):
            code = tl.main(list(args))
        return code, out.getvalue(), err.getvalue()


class Scoring(unittest.TestCase):
    FULL = dict(readme=True, tests=True, recent=True, description=True, license=True, ci=True,
                stars=100, homepage=True, topics=True)

    def test_weights_add_to_100(self):
        self.assertEqual(sum(tl.WEIGHTS.values()), 100)

    def test_everything_scores_100(self):
        self.assertEqual(tl.score(self.FULL), 100)

    def test_nothing_scores_0(self):
        self.assertEqual(tl.score({k: (0 if k == "stars" else False) for k in tl.WEIGHTS}), 0)

    def test_stars_are_log_scaled_and_capped(self):
        self.assertEqual(tl.value("stars", 100), 1.0)
        self.assertEqual(tl.value("stars", 50000), 1.0)
        self.assertAlmostEqual(tl.value("stars", 9), 0.5, places=1)
        no_stars = dict(self.FULL, stars=0)
        self.assertEqual(tl.score(no_stars), 90)  # a perfect zero-star repo is still S

    def test_unknown_signals_leave_the_denominator(self):
        sig = dict(self.FULL, readme=None, ci=None, tests=None)
        self.assertEqual(tl.score(sig), 100)
        sig["license"] = False
        self.assertEqual(tl.score(sig), round(100 * 45 / 55))

    def test_cutoffs_at_exact_boundaries(self):
        for t, cut in tl.TIERS:
            self.assertEqual(tl.tier(cut), t)
            if cut:
                self.assertNotEqual(tl.tier(cut - 1), t)
        self.assertEqual(tl.tier(0), "F")

    def test_reason_lists_heaviest_misses_and_age(self):
        sig = dict(self.FULL, readme=False, recent=False, license=False)
        self.assertEqual(tl.reason(sig, 800), "no README, last push 2 years ago, no license")
        self.assertEqual(tl.reason(dict(self.FULL, stars=1, ci=None), 3), "every checked box ticked, 1 star")
        self.assertEqual(tl.reason(self.FULL, 3), "every box ticked, 100 stars")

    def test_reason_never_blames_unknown_signals(self):
        sig = dict(self.FULL, readme=None, ci=None, tests=None, license=False)
        self.assertEqual(tl.reason(sig, 3), "no license")

    def test_next_tier_takes_cheapest_moves(self):
        sig = dict(self.FULL, topics=False, license=False, stars=0)
        self.assertEqual(tl.tier(tl.score(sig)), "A")
        nxt = tl.next_tier(sig)
        self.assertEqual(nxt["tier"], "S")
        self.assertEqual(nxt["moves"], ["license"])
        self.assertIsNone(tl.next_tier(self.FULL))


def tree(full):
    return "/repos/ada/%s/git/trees/main?recursive=1" % full


class GitHubMode(Base):
    def test_paginates_until_short_page(self):
        page1 = [repo("r%03d" % i) for i in range(100)]
        fake = self.gh(page1, {listing(page=2): [repo("last")]})
        d = tl.from_github("ada", now=NOW)
        self.assertEqual(len(d["repos"]), 101)
        self.assertIn(listing(page=2), fake.calls)
        self.assertNotIn(listing(page=3), fake.calls)

    def test_budget_comes_from_header_minus_margin(self):
        fake = self.gh([repo("r%03d" % i) for i in range(99)])  # 60 - 1 listing = 59 left, 54 to spend
        d = tl.from_github("ada", now=NOW)
        self.assertEqual(sum("/git/trees/" in c for c in fake.calls), 59 - tl.MARGIN)
        self.assertEqual(fake.remaining, tl.MARGIN)
        self.assertEqual(d["fully_checked"], 54)
        self.assertIn("checked for 54 of 99 repos (no GitHub token)", d["note"])

    def test_budget_goes_to_top_repos_by_stars_then_push(self):
        repos = [repo("low"), repo("star", stars=9), repo("fresh", pushed="2026-05-31T00:00:00Z"), repo("mid", stars=2)]
        fake = self.gh(repos, remaining=1 + tl.MARGIN + 3)
        d = tl.from_github("ada", now=NOW)
        self.assertEqual([c for c in fake.calls if "trees" in c], [tree("star"), tree("mid"), tree("fresh")])
        by = {r["name"]: r for r in d["repos"]}
        self.assertEqual(by["low"]["checked"], "partial")
        self.assertTrue(by["low"]["reason"].endswith("(partial)"))
        self.assertEqual(by["low"]["signals"]["readme"], 1.0)  # every checked repo had one
        self.assertEqual(by["star"]["checked"], "full")
        self.assertNotIn("partial", by["star"]["reason"])

    def test_no_budget_means_listing_only(self):
        fake = self.gh([repo("a"), repo("b")], remaining=3)
        d = tl.from_github("ada", now=NOW)
        self.assertEqual(fake.calls, [listing()])
        self.assertEqual(d["note"], "README, CI and tests not checked: no GitHub token")
        self.assertTrue(all(r["signals"]["readme"] is None for r in d["repos"]))  # nothing to impute from

    def test_unchecked_signals_scored_at_checked_rates(self):
        no_tests = {"tree": [{"path": "README.md"}, {"path": ".github/workflows/ci.yml"}, {"path": "a.py"}]}
        self.gh([repo("a", stars=2), repo("b", stars=1), repo("c")], {tree("b"): no_tests}, remaining=1 + tl.MARGIN + 2)
        d = tl.from_github("ada", now=NOW)
        by = {r["name"]: r for r in d["repos"]}
        c = by["c"]["signals"]
        self.assertEqual((c["readme"], c["ci"], c["tests"]), (1.0, 1.0, 0.5))
        self.assertEqual(by["c"]["score"], round(20 + 10 + 7.5 + 15 + 10 + 10 + 5))  # stars 0, no homepage
        self.assertLess(by["b"]["score"], by["c"]["score"])
        self.assertLess(by["c"]["score"], by["a"]["score"])
        self.assertIn("scored at the checked repos' README/CI/test rates", d["note"])
        self.assertNotIn("no tests", by["c"]["reason"])
        self.assertTrue(by["c"]["reason"].endswith("(partial)"))

    def test_imputed_value_counts_as_its_share(self):
        self.assertEqual(tl.value("tests", 0.25), 0.25)
        self.assertEqual(tl.reason(dict(Scoring.FULL, tests=0.5), 3), "every checked box ticked, 100 stars")

    def test_one_tree_call_gives_all_three(self):
        fake = self.gh([repo("good", stars=100, homepage="https://x.dev")])
        d = tl.from_github("ada", now=NOW)
        r = d["repos"][0]
        self.assertEqual((r["score"], r["tier"], r["checked"]), (100, "S", "full"))
        self.assertEqual(fake.calls, [listing(), tree("good")])
        self.assertIsNone(d["note"])
        self.assertEqual(d["skipped"], [])

    def test_readme_in_docs_or_github_dir_counts(self):
        self.gh([repo("a")], {tree("a"): {"tree": [{"path": "docs/README.rst"}]}})
        self.assertTrue(tl.from_github("ada", now=NOW)["repos"][0]["signals"]["readme"])

    def test_missing_paths_mean_missing(self):
        self.gh([repo("bare", pushed=OLD)], {tree("bare"): {"tree": [{"path": "a.py"}, {"path": "src/readme_tools.py"}]}})
        r = tl.from_github("ada", now=NOW)["repos"][0]
        self.assertEqual((r["signals"]["readme"], r["signals"]["ci"], r["signals"]["tests"]), (False, False, False))
        self.assertTrue(r["reason"].startswith("no README, no tests found, last push 2 years ago"))

    def test_empty_or_truncated_tree_is_unknown(self):
        self.gh([repo("a"), repo("b")], {tree("a"): 409,
                                         tree("b"): {"tree": [{"path": "README.md"}], "truncated": True}})
        by = {r["name"]: r for r in tl.from_github("ada", now=NOW)["repos"]}
        self.assertEqual(by["a"]["checked"], "partial")
        self.assertEqual((by["b"]["signals"]["readme"], by["b"]["signals"]["tests"]), (True, None))

    def test_empty_repo_makes_no_call(self):
        fake = self.gh([repo("void", size=0)])
        r = tl.from_github("ada", now=NOW)["repos"][0]
        self.assertEqual(fake.calls, [listing()])
        self.assertIsNone(r["signals"]["readme"])

    def test_rate_limit_midway_keeps_what_was_checked(self):
        fake = self.gh([repo("a", stars=5), repo("b")], {tree("b"): 403})
        d = tl.from_github("ada", now=NOW)
        by = {r["name"]: r for r in d["repos"]}
        self.assertEqual((by["a"]["checked"], by["b"]["checked"]), ("full", "partial"))
        self.assertEqual(fake.calls[-1], tree("b"))
        self.assertIn("rate limit hit", d["note"])
        self.assertNotIn("no README", by["b"]["reason"])

    def test_token_header_and_big_budget(self):
        fake = self.gh([repo("r%d" % i) for i in range(25)], remaining=4999)
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "t0k"}):
            d = tl.from_github("ada", now=NOW)
        self.assertEqual(fake.headers[0]["Authorization"], "Bearer t0k")
        self.assertEqual(len(fake.calls), 1 + 25)
        self.assertEqual(d["fully_checked"], 25)

    def test_no_auth_header_without_token(self):
        fake = self.gh([repo("a")])
        tl.from_github("ada", now=NOW)
        self.assertNotIn("Authorization", fake.headers[0])

    def test_cheapest_moves_prefer_cheap_then_stars(self):
        repos = [repo("star", stars=50, description=None, license=None, topics=[]),
                 repo("tiny", stars=0, license=None)]
        self.gh(repos)
        moves = tl.from_github("ada", now=NOW)["cheapest_moves"]
        self.assertLessEqual(len(moves), 3)
        self.assertEqual(moves[0]["repo"], "star")
        self.assertTrue(all(m["do"] for m in moves))


class Svg(Base):
    def test_svg_is_well_formed_and_escaped(self):
        d = tl.build([("a&b<c>", None, dict(Scoring.FULL), 1, True)] +
                     [("repo-%02d-with-a-long-name" % i, None, dict(Scoring.FULL, readme=False), 1, True) for i in range(30)],
                     "ada & co", "github", [])
        for theme in ("dark", "light"):
            root = ET.fromstring(tl.svg_card(d, theme))
            self.assertEqual((root.get("width"), root.get("height")), ("1200", "675"))
        svg = tl.svg_card(d)
        self.assertIn("a&amp;b&lt;c&gt;", svg)
        self.assertIn("more", svg)  # 30 chips overflow two lines
        self.assertIn(tl.CREDIT, svg)
        self.assertNotIn(tl.CREDIT, tl.svg_card(d, show_credit=False))


    def test_footer_says_what_was_not_checked(self):
        self.gh([repo("a"), repo("b", stars=3)], remaining=1 + tl.MARGIN + 1)
        d = tl.from_github("ada", now=NOW)
        svg = tl.svg_card(d)
        ET.fromstring(svg)
        self.assertIn("checked for 1 of 2 repos (no GitHub token)", svg)
        self.gh([repo("a")])
        self.assertNotIn("checked", tl.svg_card(tl.from_github("ada", now=NOW)))


class Cli(Base):
    def test_unknown_user_exits_2(self):
        self.gh([], {listing("ghost"): 404})
        code, _, err = self.run_main("ghost")
        self.assertEqual(code, 2)
        self.assertIn("not found", err)

    def test_rate_limited_listing_exits_1(self):
        self.gh([], {listing(): 403})
        self.assertEqual(self.run_main("ada")[0], 1)

    def test_no_repos_after_filters_exits_2(self):
        self.gh([repo("f", fork=True)])
        self.assertEqual(self.run_main("ada")[0], 2)

    def test_needs_user_or_local(self):
        self.assertEqual(self.run_main()[0], 2)

    def test_json_md_text_and_svg_file(self):
        self.gh([repo("good", stars=3), repo("meh", description=None, pushed=OLD)])
        code, out, _ = self.run_main("ada", "--json")
        d = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(set(d["tiers"]), {"S", "A", "B", "C", "D", "F"})
        self.assertEqual(d["weights"], tl.WEIGHTS)
        self.assertIn("| Tier | Score | Repo | Why |", self.run_main("ada", "--md")[1])
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "t.svg")
        code, out, _ = self.run_main("ada", "--svg", path, "--theme", "light", "--no-credit")
        self.assertEqual(code, 0)
        self.assertIn("good", out)
        ET.parse(path)

    def test_unwritable_svg_exits_1(self):
        self.gh([repo("a")])
        self.assertEqual(self.run_main("ada", "--svg", "/nonexistent-dir/x.svg")[0], 1)


class Local(Base):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def make(self, name, files, when="2026-05-30T12:00:00+00:00"):
        path = os.path.join(self.tmp, name)
        os.makedirs(path)
        for f, body in files.items():
            full = os.path.join(path, f)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w") as fh:
                fh.write(body)
        env = dict(GIT_ENV, GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
        for cmd in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "init"]):
            subprocess.run(["git", *cmd], cwd=path, env=env, check=True, capture_output=True)
        return path

    def test_local_signals(self):
        self.make("full", {"README.md": "x", "LICENSE": "x", ".github/workflows/ci.yml": "x", "tests/test_a.py": "x"})
        self.make("bare", {"main.py": "x"}, when="2024-01-01T00:00:00+00:00")
        os.makedirs(os.path.join(self.tmp, "not-a-repo"))
        with mock.patch.dict(os.environ, GIT_ENV):
            d = tl.from_local(self.tmp, now=NOW)
        by = {r["name"]: r for r in d["repos"]}
        self.assertEqual(set(by), {"full", "bare"})
        self.assertEqual((by["full"]["score"], by["full"]["tier"]), (100, "S"))
        self.assertEqual((by["bare"]["score"], by["bare"]["tier"]), (0, "F"))
        self.assertIsNone(by["full"]["signals"]["stars"])
        self.assertIn("last push 2 years ago", by["bare"]["reason"])

    def test_local_single_repo_and_cli(self):
        path = self.make("solo", {"README": "x", "src/foo.test.ts": "x"})
        with mock.patch.dict(os.environ, GIT_ENV):
            code, out, _ = self.run_main("--local", path, "--json")
        d = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(d["source"], "local")
        self.assertTrue(d["repos"][0]["signals"]["tests"])

    def test_local_without_repos_exits_2(self):
        self.assertEqual(self.run_main("--local", self.tmp)[0], 2)
        self.assertEqual(self.run_main("--local", os.path.join(self.tmp, "nope"))[0], 2)


if __name__ == "__main__":
    unittest.main()
