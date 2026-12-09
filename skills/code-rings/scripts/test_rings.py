#!/usr/bin/env python3
"""Tests for rings.py (stdlib unittest, no network).

Run: python3 -m unittest discover -s skills/code-rings/scripts -p 'test_*.py'
Each test builds a throwaway git repo with commits at fixed dates across several years. Git runs
with an empty global config so the user's settings never leak in.
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rings  # noqa: E402

rings.GIT_ENV.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")  # keep user config out

ENV = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", LC_ALL="C",
           GIT_AUTHOR_NAME="Ada Tester", GIT_COMMITTER_NAME="Ada Tester",
           GIT_AUTHOR_EMAIL="ada@example.com", GIT_COMMITTER_EMAIL="ada@example.com")
for k in ("GIT_DIR", "GIT_WORK_TREE"):
    ENV.pop(k, None)
NOW = "2026-12-01"
SVG_NS = "{http://www.w3.org/2000/svg}"


def lines(n, tag="x"):
    return "".join("%s_%d = %d\n" % (tag, i, i) for i in range(n))


class Repo:
    def __init__(self, path):
        self.path = path
        os.makedirs(path)
        self.git("init", "-q", "-b", "main")

    def git(self, *args, env=None):
        r = subprocess.run(["git", *args], cwd=self.path, env=env or ENV, capture_output=True, text=True)
        if r.returncode:
            raise AssertionError("git %s: %s" % (" ".join(args), r.stderr))
        return r.stdout.strip()

    def write(self, files):
        for name, text in files.items():
            full = os.path.join(self.path, name)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb" if isinstance(text, bytes) else "w") as fh:
                fh.write(text)

    def commit(self, when, files, msg="change"):
        """when: ISO 8601 with offset, e.g. 2019-03-01T12:00:00+00:00"""
        self.write(files)
        env = dict(ENV, GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
        self.git("add", "-A", env=env)
        self.git("commit", "-q", "-m", msg, env=env)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.r = Repo(os.path.join(self.tmp, "proj"))

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, ENV, clear=True), redirect_stdout(out), redirect_stderr(err):
            code = rings.main(["-C", self.r.path, "--now", NOW, *args])
        return code, out.getvalue(), err.getvalue()

    def stats(self, *args):
        code, out, err = self.run_main("--json", *args)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def svg(self, *args):
        path = os.path.join(self.tmp, "card.svg")
        code, out, err = self.run_main("--svg", path, *args)
        self.assertEqual(code, 0, err)
        with open(path, encoding="utf-8") as fh:
            body = fh.read()
        return body, ET.fromstring(body)

    def three_eras(self):
        """2019: 60 lines, 2021: 30 lines, 2024: 10 lines, all surviving."""
        self.r.commit("2019-03-01T12:00:00+00:00", {"core/old.py": lines(60, "old")})
        self.r.commit("2021-06-01T12:00:00+00:00", {"app/mid.py": lines(30, "mid")})
        self.r.commit("2024-09-01T12:00:00+00:00", {"app/new.py": lines(10, "new")})


class Periods(Base):
    def test_year_rings_include_empty_years(self):
        self.three_eras()
        s = self.stats()
        self.assertEqual(s["period"], "year")
        self.assertEqual([r["period"] for r in s["rings"]], [str(y) for y in range(2019, 2025)])
        self.assertEqual([r["lines"] for r in s["rings"]], [60, 0, 30, 0, 0, 10])

    def test_quarters_for_a_young_repo(self):
        self.r.commit("2025-01-15T12:00:00+00:00", {"a.py": lines(10)})
        self.r.commit("2025-08-15T12:00:00+00:00", {"b.py": lines(10)})
        s = self.stats()
        self.assertEqual(s["period"], "quarter")
        self.assertEqual([r["period"] for r in s["rings"]], ["2025 Q1", "2025 Q2", "2025 Q3"])

    def test_months_for_a_very_young_repo(self):
        self.r.commit("2026-10-02T12:00:00+00:00", {"a.py": lines(10)})
        self.r.commit("2026-11-20T12:00:00+00:00", {"b.py": lines(10)})
        s = self.stats()
        self.assertEqual(s["period"], "month")
        self.assertEqual([r["period"] for r in s["rings"]], ["2026-10", "2026-11"])

    def test_period_flag_overrides_auto(self):
        self.three_eras()
        s = self.stats("--period", "quarter")
        self.assertEqual(s["rings"][0]["period"], "2019 Q1")
        self.assertEqual(s["rings"][-1]["period"], "2024 Q3")

    def test_year_uses_the_authors_own_timezone(self):
        self.r.commit("2020-12-31T23:30:00-05:00", {"a.py": lines(5)})  # already 2021 in UTC
        self.r.commit("2024-06-01T12:00:00+00:00", {"b.py": lines(5)})
        s = self.stats()
        self.assertEqual(s["rings"][0]["period"], "2020")
        self.assertEqual(s["rings"][0]["lines"], 5)


class Shares(Base):
    def test_ring_shares_sum_to_100(self):
        self.r.commit("2019-01-01T12:00:00+00:00", {"a.py": lines(7)})
        self.r.commit("2021-01-01T12:00:00+00:00", {"b.py": lines(11)})
        self.r.commit("2023-01-01T12:00:00+00:00", {"c.py": lines(13)})
        s = self.stats()
        self.assertAlmostEqual(sum(r["pct"] for r in s["rings"]), 100.0, places=6)
        for r in s["rings"]:
            if r["lines"]:
                self.assertAlmostEqual(sum(l["pct"] for l in r["languages"]), 100.0, places=6)

    def test_largest_remainder(self):
        self.assertEqual(rings.shares([1, 1, 1]), [33.4, 33.3, 33.3])
        self.assertEqual(sum(rings.shares([3, 5, 7, 11, 13])), 100.0)
        self.assertEqual(rings.shares([0, 0]), [0.0, 0.0])

    def test_rewritten_lines_move_to_the_newer_ring(self):
        self.r.commit("2019-01-01T12:00:00+00:00", {"a.py": lines(4)})
        self.r.commit("2023-01-01T12:00:00+00:00", {"a.py": "x_0 = 0\nx_1 = 1\nchanged = 2\nchanged = 3\n"})
        s = self.stats()
        self.assertEqual((s["rings"][0]["lines"], s["rings"][-1]["lines"]), (2, 2))
        self.assertEqual((s["rings"][0]["pct"], s["rings"][-1]["pct"]), (50.0, 50.0))

    def test_whitespace_only_change_keeps_the_old_age(self):
        self.r.commit("2019-01-01T12:00:00+00:00", {"a.py": "def f():\n  return 1\n"})
        self.r.commit("2024-01-01T12:00:00+00:00", {"a.py": "def f():\n    return 1\n"})
        s = self.stats()
        self.assertEqual(s["lines"], 2)
        self.assertEqual(s["rings"][0]["lines"], 2)


class AgeStats(Base):
    def test_oldest_line_and_thresholds(self):
        self.three_eras()
        s = self.stats()
        self.assertEqual(s["oldest_line"]["date"], "2019-03-01")
        self.assertNotIn("path", s["oldest_line"])
        # as of 2026-12-01: 2019 lines are >5y, 2021 lines >5y too (5.5y), 2024 lines >1y but <3y
        self.assertEqual(s["older_than"], {"1y": 100.0, "3y": 90.0, "5y": 90.0})

    def test_median_newest_and_thickest(self):
        self.three_eras()
        s = self.stats()
        self.assertGreater(s["median_age_days"], 7 * 365)  # 60 of 100 lines are from 2019
        self.assertEqual(s["thickest_ring"], {"period": "2019", "pct": 60.0})
        self.assertEqual(s["newest_growth"], {"period": "2024", "pct": 10.0})

    def test_copy_only_restates_computed_numbers(self):
        self.three_eras()
        s = self.stats()
        self.assertEqual(s["copy"][0], "90% of these lines were last touched over 5 years ago.")
        self.assertEqual(s["copy"][1], "2019 is the thickest ring (60%), 2024 the newest (10%).")

    def test_weighted_median(self):
        from collections import Counter
        self.assertEqual(rings.weighted_median(Counter({10.0: 1, 20.0: 1, 30.0: 5})), 30.0)
        self.assertEqual(rings.weighted_median(Counter({10.0: 3, 99.0: 1})), 10.0)


class Exclusions(Base):
    def test_lockfiles_vendored_minified_generated_binary_skipped(self):
        self.r.commit("2020-01-01T12:00:00+00:00", {
            "src/app.py": lines(5),
            "package-lock.json": lines(500),
            "vendor/lib.py": lines(500),
            "web/app.min.js": "var a=1;" * 100 + "\n",
            "web/bundle.js": ("x" * 400 + "\n") * 3,
            "api/models_gen.go": "// Code generated by protoc. DO NOT EDIT.\n" + lines(500),
            "logo.png": b"\x89PNG\r\n\x1a\n\0\0\0binary",
        })
        self.r.commit("2023-01-01T12:00:00+00:00", {"src/b.py": lines(5)})
        s = self.stats()
        self.assertEqual(s["lines"], 10)
        self.assertEqual(s["files"], 2)
        for reason in ("lockfile", "vendored", "generated", "binary", "generated or minified"):
            self.assertIn(reason, s["skipped"])

    def test_exclude_glob(self):
        self.three_eras()
        s = self.stats("--exclude", "core/*")
        self.assertEqual(s["lines"], 40)
        self.assertEqual(s["rings"][0]["period"], "2021")

    def test_prose_with_long_lines_is_not_minified(self):
        self.r.commit("2020-01-01T12:00:00+00:00", {"README.md": ("word " * 100 + "\n") * 3})
        self.r.commit("2023-01-01T12:00:00+00:00", {"a.py": lines(2)})
        self.assertEqual(self.stats()["lines"], 5)

    def test_uncommitted_edits_do_not_count(self):
        self.three_eras()
        self.r.write({"app/new.py": "rewritten\n" * 50, "scratch.py": lines(99)})
        s = self.stats()
        self.assertEqual(s["lines"], 100)
        self.assertEqual(s["rings"][-1]["period"], "2024")

    def test_max_files_samples_evenly_and_says_so(self):
        files = {"f%02d.py" % i: lines(2, "f%d" % i) for i in range(10)}
        self.r.commit("2019-01-01T12:00:00+00:00", files)
        self.r.commit("2022-01-01T12:00:00+00:00", {"z.py": lines(2)})
        s = self.stats("--max-files", "4")
        self.assertEqual(s["sampled"], {"blamed": 4, "of": 11})
        self.assertEqual(rings.sample(list("abcdefghij"), 5), list("acegi"))
        body, _ = self.svg("--max-files", "4")
        self.assertIn("sampled 4 of 11 files", body)


class GitEdges(Base):
    def test_blame_ignore_revs_file_is_honoured(self):
        self.r.commit("2019-01-01T12:00:00+00:00", {"a.py": 'a = "x"\nb = "y"\n'})
        self.r.commit("2024-01-01T12:00:00+00:00", {"a.py": "a = 'x'\nb = 'y'\n"}, msg="style: quotes")
        self.assertEqual(self.stats()["rings"][-1]["lines"], 2)  # the reformat owns both lines
        sha = self.r.git("rev-parse", "HEAD")
        self.r.commit("2024-02-01T12:00:00+00:00", {".git-blame-ignore-revs": sha + "\n"})
        s = self.stats("--exclude", ".git-blame-ignore-revs")
        self.assertEqual(s["oldest_line"]["date"], "2019-01-01")
        self.assertEqual([r["lines"] for r in s["rings"]], [2])  # all back in the 2019 ring

    def test_shallow_clone_warns_and_marks_the_card(self):
        self.three_eras()
        clone = os.path.join(self.tmp, "shallow")
        self.r.git("clone", "-q", "--depth", "1", "file://" + self.r.path, clone)
        self.r = Repo.__new__(Repo)
        self.r.path = clone
        code, out, err = self.run_main("--json")
        self.assertEqual(code, 0)
        self.assertIn("shallow clone", err)
        self.assertTrue(json.loads(out)["shallow"])
        body, _ = self.svg()
        self.assertIn("shallow clone: ages capped", body)


class Privacy(Base):
    SENTINEL_DIR = "acme-secret-client"
    SENTINEL_LINE = "motto = 'zebra-sentinel'"

    def setUp(self):
        super().setUp()
        self.r.commit("2018-05-01T12:00:00+00:00", {"%s/R&D.py" % self.SENTINEL_DIR: self.SENTINEL_LINE + "\n"})
        self.r.commit("2023-05-01T12:00:00+00:00", {"app/main.py": lines(20)})

    def test_default_outputs_hold_no_paths_or_line_text(self):
        body, _ = self.svg()
        code, text, _ = self.run_main()
        js = json.dumps(self.stats())
        for out in (body, text, js):
            self.assertNotIn(self.SENTINEL_DIR, out)
            self.assertNotIn("zebra-sentinel", out)
        self.assertNotIn("directories", js)

    def test_show_paths_allows_paths_but_never_line_text(self):
        s = self.stats("--show-paths")
        self.assertEqual(s["oldest_line"]["path"], "%s/R&D.py" % self.SENTINEL_DIR)
        self.assertEqual(s["directories"][0]["dir"], self.SENTINEL_DIR)
        body, _ = self.svg("--show-paths", "--show-lines")
        self.assertNotIn("zebra-sentinel", body)
        self.assertNotIn("zebra-sentinel", json.dumps(self.stats("--show-paths", "--show-lines")))

    def test_show_lines_only_in_local_text(self):
        code, text, _ = self.run_main("--show-lines")
        self.assertEqual(code, 0)
        self.assertIn("zebra-sentinel", text)
        self.assertNotIn(self.SENTINEL_DIR, text)


class Card(Base):
    def setUp(self):
        super().setUp()
        self.three_eras()

    def test_landscape_card_parses(self):
        body, root = self.svg()
        self.assertEqual((root.get("width"), root.get("height")), ("1200", "630"))
        circles = root.findall(SVG_NS + "circle")
        self.assertGreaterEqual(len(circles), 6)  # bark + one per ring
        self.assertIn("7 years at the core", body)
        self.assertIn("made with github.com/milad-ahmd/agent-skills", body)

    def test_square_card(self):
        body, root = self.svg("--square")
        self.assertEqual((root.get("width"), root.get("height")), ("1080", "1080"))
        credit = [t for t in root.iter(SVG_NS + "text") if "agent-skills" in (t.text or "")]
        self.assertTrue(credit and int(credit[0].get("x")) <= 1080 and int(credit[0].get("y")) <= 1080)

    def test_no_credit_and_light_theme(self):
        body, root = self.svg("--no-credit", "--theme", "light")
        self.assertNotIn("agent-skills", body)
        self.assertEqual(root.find(SVG_NS + "rect").get("fill"), rings.THEMES["light"]["bg"])

    def test_by_language_segments(self):
        self.r.commit("2025-01-01T12:00:00+00:00", {"web/app.ts": lines(10)})
        body, root = self.svg("--by-language")
        self.assertIn("stroke-dasharray", body)
        self.assertIn("Python", body)
        self.assertIn("TypeScript", body)

    def test_title_is_escaped(self):
        body, root = self.svg("--title", "R&D <core>")
        self.assertIn("R&amp;D &lt;CORE&gt;", body)


class Cli(Base):
    def test_text_report_and_subdirectory(self):
        self.three_eras()
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, ENV, clear=True), redirect_stdout(out), redirect_stderr(err):
            code = rings.main(["-C", os.path.join(self.r.path, "app"), "--now", NOW])
        self.assertEqual(code, 0)
        self.assertIn("rings, oldest first:", out.getvalue())
        self.assertIn("100 surviving lines in 3 files", out.getvalue())
        self.assertIn("blamed 3 files", err.getvalue())

    def test_exit_2_not_a_repo(self):
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        with mock.patch.dict(os.environ, ENV, clear=True), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(rings.main(["-C", plain]), 2)

    def test_exit_2_no_commits(self):
        self.assertEqual(self.run_main()[0], 2)

    def test_exit_2_no_blamable_lines(self):
        self.r.commit("2020-01-01T12:00:00+00:00", {"img.png": b"\0\1\2\3", "yarn.lock": lines(9)})
        code, _, err = self.run_main()
        self.assertEqual(code, 2)
        self.assertIn("no blamable lines", err)

    def test_exit_1_unwritable_svg(self):
        self.three_eras()
        code, _, err = self.run_main("--svg", os.path.join(self.tmp, "missing", "dir", "card.svg"))
        self.assertEqual(code, 1)
        self.assertIn("could not write", err)

    def test_repo_is_not_modified(self):
        self.three_eras()
        before = self.r.git("status", "--porcelain=v1", "--ignored")
        self.run_main("--json")
        self.assertEqual(self.r.git("status", "--porcelain=v1", "--ignored"), before)


if __name__ == "__main__":
    unittest.main()
