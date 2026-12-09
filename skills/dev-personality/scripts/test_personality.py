#!/usr/bin/env python3
"""Tests for personality.py (stdlib unittest, no network).

Run: python3 -m unittest discover -s skills/dev-personality/scripts -p 'test_*.py'
Each test builds throwaway git repos with crafted files, dates and authors. Git runs with an empty
global config so the user's settings never leak in.
"""
import codecs
import io
import json
import os
import re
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
import personality as P  # noqa: E402

P.GIT_ENV.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")  # keep user config out

ME = "ada@example.com"
ENV = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", LC_ALL="C",
           GIT_AUTHOR_NAME="Ada Tester", GIT_COMMITTER_NAME="Ada Tester")
for k in ("GIT_DIR", "GIT_WORK_TREE"):
    ENV.pop(k, None)
DAY = "2026-03-%02dT10:00:00+00:00"
CLEAN_PY = "def add_one(value):\n    return value + 1\n\n\ndef add_two(value):\n    return value + 2\n"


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

    def commit(self, when=None, msg="add thing", email=ME, files=None, delete=()):
        self.n += 1
        when = when or DAY % self.n
        for name, text in (files or {"f%d.py" % self.n: "x = 1\n"}).items():
            full = os.path.join(self.path, name)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb" if isinstance(text, bytes) else "w") as fh:
                fh.write(text)
        for name in delete:
            os.remove(os.path.join(self.path, name))
        env = dict(ENV, GIT_AUTHOR_EMAIL=email, GIT_COMMITTER_EMAIL=email,
                   GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
        self.git("add", "-A", env=env)
        self.git("commit", "-q", "-m", msg, env=env)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def repo(self, name="secret-client-api", email=None):
        return Repo(os.path.join(self.tmp, name), email)

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, ENV, clear=True), redirect_stdout(out), redirect_stderr(err):
            code = P.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def stats(self, *args):
        code, out, err = self.run_main("--repos", self.tmp, "--email", ME, "--json", *args)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def letter(self, s, i):
        return s["axes"][i]["letter"]


def fake(n, night=0, tests=0, docs=0):
    """n commits for compute(): `night` at 23:00, `tests` touching a test file, `docs` touching README."""
    import datetime as dt
    out = []
    for i in range(n):
        files = [("src/app.py", 1, 0)]
        if i < tests:
            files.append(("tests/test_app.py", 1, 0))
        if i < docs:
            files.append(("README.md", 1, 0))
        hour = 23 if i < night else 12
        out.append({"sha": "%040d" % i, "repo": "r", "message": "add x",
                    "when": dt.datetime(2026, 1, 1, hour, tzinfo=dt.timezone.utc), "files": files})
    return out


class TestTidy(Base):
    def test_clean_code_is_tidy(self):
        r = self.repo()
        r.commit(files={"a.py": CLEAN_PY * 5})
        s = self.stats()
        self.assertEqual(self.letter(s, 0), "T")
        self.assertEqual(s["raw"]["trailing_ws_pct"], 0.0)
        self.assertEqual(s["raw"]["mixed_indent_pct"], 0.0)

    def test_mixed_indent_and_trailing_space_is_chaotic(self):
        r = self.repo()
        messy = "def f(x):   \n\treturn x  \n\ndef g(y):\n    return y \n"
        r.commit(files={"a.py": messy * 5})
        s = self.stats()
        self.assertEqual(self.letter(s, 0), "C")
        self.assertEqual(s["raw"]["mixed_indent_pct"], 100.0)
        self.assertGreater(s["raw"]["trailing_ws_pct"], 50)

    def test_naming_mix_is_per_language(self):
        snake_py = "def load_user():\n    pass\n"
        camel_js = "function loadUser() {}\nconst saveUser = 1\n"
        consistent = P.compute(fake(1), [(snake_py, "Python", "#"), (camel_js, "JavaScript", "//")])
        self.assertEqual(consistent["raw"]["naming_mix_pct"], 0.0)
        mixed = P.compute(fake(1), [(camel_js + "const save_user = 2\nconst find_user = 3\n", "JavaScript", "//")])
        self.assertEqual(mixed["raw"]["naming_mix_pct"], 50.0)

    def test_line_length_sd(self):
        even = P.file_metrics("abcd\nabcd\nabcd\n", "Python", "#")
        self.assertEqual(even["sd"], 0.0)
        spread = P.file_metrics("a\n" + "b" * 41 + "\n", "Python", "#")
        self.assertEqual(spread["sd"], 20.0)

    def test_tidy_cutoff_is_inclusive(self):
        clean, mixed = "x = 1\n    y = 2\n", "x = 1\n\ty = 2\n    z = 3\n"
        at = P.compute(fake(10), [(mixed, "Python", "#")] + [(clean, "Python", "#")] * 4)  # 20% mixed files
        self.assertEqual(at["axes"][0]["value"], 20.0)
        self.assertEqual((at["axes"][0]["letter"], at["axes"][0]["score"]), ("T", 50))
        over = P.compute(fake(10), [(mixed, "Python", "#")] + [(clean, "Python", "#")] * 3)  # 25%
        self.assertEqual(over["axes"][0]["letter"], "C")


class TestDocumenter(Base):
    def test_docstrings_and_comments_make_a_documenter(self):
        r = self.repo()
        doc = 'def f(x):\n    """Return x."""\n    # why: callers pass None\n    return x\n'
        r.commit(files={"a.py": doc * 5, "README.md": "# hi\n"})
        s = self.stats()
        self.assertEqual(self.letter(s, 1), "D")
        self.assertEqual(s["raw"]["documented_defs_pct"], 100.0)
        self.assertEqual(s["raw"]["docstring_lines"], 5)
        self.assertEqual(s["raw"]["doc_commits_pct"], 100.0)

    def test_bare_code_is_silent(self):
        r = self.repo()
        r.commit(files={"a.py": CLEAN_PY * 5})
        self.assertEqual(self.letter(self.stats(), 1), "S")

    def test_python_strings_are_not_docstrings(self):
        m = P.file_metrics('q = """\nselect 1\n"""\nx = 1\ny = 2\n', "Python", "#")
        self.assertEqual((m["comment"], m["docstring_lines"]), (0, 0))
        m = P.file_metrics('def f():\n    """Doc\n    more.\n    """\n    return 1\n', "Python", "#")
        self.assertEqual((m["comment"], m["docstring_lines"], m["documented"]), (3, 3, 1))

    def test_jsdoc_and_block_comments(self):
        js = "/**\n * Adds.\n */\nfunction add(a, b) {\n  return a + b\n}\nfunction sub(a, b) {\n  return a - b\n}\n"
        m = P.file_metrics(js, "JavaScript", "//")
        self.assertEqual((m["comment"], m["defs"], m["documented"]), (3, 2, 1))

    def test_documenter_cutoff(self):
        one_in_five = "# note\nx = 1\ny = 2\nz = 3\nw = 4\n"   # 20% comment lines, no definitions
        one_in_six = "# note\nx = 1\ny = 2\nz = 3\nw = 4\nv = 5\n"
        self.assertEqual(P.compute(fake(10), [(one_in_five, "Python", "#")])["axes"][1]["letter"], "D")
        self.assertEqual(P.compute(fake(10), [(one_in_six, "Python", "#")])["axes"][1]["letter"], "S")


class TestGuarded(Base):
    def test_tests_touched_make_guarded(self):
        r = self.repo()
        for i in range(10):
            r.commit(files={"src/app.py": "x = %d\n" % i, "tests/test_app.py": "y = %d\n" % i})
        s = self.stats()
        self.assertEqual(self.letter(s, 2), "G")
        self.assertEqual((s["raw"]["test_files_pct"], s["raw"]["test_commits_pct"]), (50.0, 100.0))

    def test_no_tests_is_wild(self):
        r = self.repo()
        for i in range(10):
            r.commit(files={"src/app.py": "x = %d\n" % i})
        self.assertEqual(self.letter(self.stats(), 2), "W")

    def test_test_file_patterns(self):
        for p in ("tests/x.py", "test_x.py", "pkg/x_test.go", "src/a.test.ts", "web/a.spec.js",
                  "src/FooTest.java", "__tests__/a.js", "spec/a_spec.rb"):
            self.assertTrue(P.is_test(p), p)
        for p in ("src/app.py", "latest.py", "contest/x.go", "attestation.ts"):
            self.assertFalse(P.is_test(p), p)

    def test_guarded_cutoff(self):
        # 2 of 10 commits touch a test: files 2/12 = 16.7%, commits 20% -> 18.3, Wild
        self.assertEqual(P.compute(fake(10, tests=2), [])["axes"][2]["letter"], "W")
        # 3 of 10: files 3/13 = 23.1%, commits 30% -> 26.5, Guarded
        self.assertEqual(P.compute(fake(10, tests=3), [])["axes"][2]["letter"], "G")


class TestNight(Base):
    def test_hours_use_commit_offset(self):
        r = self.repo()
        r.commit("2026-04-01T23:30:00+03:30")  # 20:00 UTC, but 23:30 where it was written
        r.commit("2026-04-02T04:59:00+00:00")
        r.commit("2026-04-03T05:00:00+00:00")
        r.commit("2026-04-04T21:59:00-08:00")
        self.assertEqual(self.stats()["raw"]["night_pct"], 50.0)

    def test_night_cutoff(self):
        self.assertEqual(P.compute(fake(3, night=1), [])["axes"][3]["letter"], "N")   # 33%
        self.assertEqual(P.compute(fake(4, night=1), [])["axes"][3]["letter"], "E")   # 25%, the cut-off
        self.assertEqual(P.compute(fake(10, night=0), [])["axes"][3]["score"], 100)

    def test_rounding_never_crosses_cut_off(self):
        a = P.compute(fake(1000, night=251), [])["axes"][3]   # 25.1%: Night, raw score 49.8
        self.assertEqual((a["letter"], a["score"]), ("N", 49))


class TestCommits(Base):
    def test_email_filter_exact_and_case_insensitive(self):
        r = self.repo()
        r.commit(email=ME)
        r.commit(email="ADA@Example.com")
        r.commit(email="not-" + ME)
        r.commit(email="someone@else.example")
        self.assertEqual(self.stats()["raw"]["commits"], 2)

    def test_default_email_from_repo_config(self):
        r = self.repo(email=ME)
        r.commit()
        r.commit(email="other@example.com")
        code, out, err = self.run_main("--repos", self.tmp, "--json")
        self.assertEqual(json.loads(out)["raw"]["commits"], 1)

    def test_since_uses_author_date(self):
        r = self.repo()
        r.commit("2025-06-01T10:00:00+00:00")
        r.commit("2026-06-01T10:00:00+00:00")
        cwd = os.getcwd()
        os.chdir(self.tmp)  # not a repo: --since must still parse
        self.addCleanup(os.chdir, cwd)
        self.assertEqual(self.stats("--since", "2026-01-01")["raw"]["commits"], 1)

    def test_files_gone_at_head_and_binaries_skipped(self):
        r = self.repo()
        r.commit(files={"old.py": "\tx = 1\n    y = 2\n", "logo.py": b"\x00\x01binary"})
        r.commit(files={"new.py": CLEAN_PY}, delete=["old.py"])
        s = self.stats()
        self.assertEqual(s["raw"]["code_files"], 1)
        self.assertEqual(s["raw"]["mixed_indent_pct"], 0.0)

    def test_flavour_stats(self):
        r = self.repo()
        r.commit(msg="fix: crash")
        r.commit(msg="Fixed it again ✨")
        r.commit(msg="refactor: split module", files={"big.py": "x = 1\n" * 40})
        f = self.stats()["flavour"]
        self.assertEqual(f["favourite_verb"], "fix")
        self.assertEqual(f["emoji_pct"], 33.3)
        self.assertEqual(f["biggest_refactor"]["lines"], 40)
        self.assertAlmostEqual(f["avg_message_chars"], round((10 + 16 + 22) / 3, 1))

    def test_low_data_is_flagged(self):
        r = self.repo()
        r.commit()
        s = self.stats()
        self.assertFalse(any(a["enough_data"] for a in s["axes"]))
        code, out, _ = self.run_main("--repos", self.tmp, "--email", ME)
        self.assertIn("treat as a guess", out)


class TestTypes(unittest.TestCase):
    def test_all_16_types_unique_and_fill(self):
        import itertools
        codes = {"".join(c) for c in itertools.product("TC", "DS", "GW", "EN")}
        self.assertEqual(set(P.TYPES), codes)
        self.assertEqual(len({v[0] for v in P.TYPES.values()}), 16)
        fill = dict(test_files_pct=1, test_commits_pct=2, comment_pct=3, night_pct=4, mess=5, guard=6)
        for name, line, strength, tip in P.TYPES.values():
            self.assertTrue(name.startswith("The ") and line)
            strength.format(**fill), tip.format(**fill)

    def test_no_commercial_personality_test_names(self):
        # rot13 so this public file does not spell out the trademark or its 16 type names
        banned = codecs.decode("zogv zlref oevttf 16crefbanyvgvrf nepuvgrpg ybtvpvna pbzznaqre qrongre nqibpngr zrqvngbe cebgntbavfg pnzcnvtare ybtvfgvpvna qrsraqre rkrphgvir pbafhy iveghbfb nqiraghere ragercerarhe ragregnvare", "rot13").split()
        skill = os.path.dirname(HERE)
        paths = [os.path.join(d, f) for d, _, fs in os.walk(skill) for f in fs if f.endswith((".md", ".py"))]
        paths.append(os.path.join(skill, "..", "..", "evals", "dev-personality.json"))
        for path in paths:
            if path.endswith("test_personality.py") or not os.path.exists(path):
                continue
            with open(path, encoding="utf-8") as fh:
                text = fh.read().lower()
            for word in banned:
                self.assertIsNone(re.search(r"\b%s\b" % word, text), "%s in %s" % (word, path))

    def test_letter_matches_score(self):
        for n, night in ((10, 0), (10, 3), (4, 1)):
            for a in P.compute(fake(n, night=night, tests=night), [])["axes"]:
                self.assertTrue(0 <= a["score"] <= 100)
                self.assertEqual(a["letter"] == a["axis"][0], a["score"] >= 50, a)


class TestOutput(Base):
    def setUp(self):
        super().setUp()
        r = self.repo()
        r.commit(msg="add billing for ACME Corp", files={"internal/acme_billing.py": CLEAN_PY})

    def test_svg_parses_both_sizes_and_themes(self):
        for square, theme in ((False, "dark"), (True, "light")):
            path = os.path.join(self.tmp, "card.svg")
            args = ["--repos", self.tmp, "--email", ME, "--svg", path, "--theme", theme]
            code, _, err = self.run_main(*(args + ["--square"] if square else args))
            self.assertEqual(code, 0, err)
            root = ET.parse(path).getroot()
            self.assertEqual((root.get("width"), root.get("height")), ("1080", "1080") if square else ("1200", "630"))
            self.assertIn("agent-skills", ET.tostring(root, encoding="unicode"))
        self.run_main("--repos", self.tmp, "--email", ME, "--svg", path, "--no-credit")
        with open(path, encoding="utf-8") as fh:
            self.assertNotIn("agent-skills", fh.read())

    def test_card_and_md_private_by_default(self):
        path = os.path.join(self.tmp, "card.svg")
        code, md, _ = self.run_main("--repos", self.tmp, "--email", ME, "--md", "--svg", path)
        with open(path, encoding="utf-8") as fh:
            card = fh.read()
        for text in (card, md):
            for secret in ("secret-client-api", "acme", "ACME", ME, "internal/"):
                self.assertNotIn(secret, text)
            self.assertIn("not a psychometric test", text)
        self.run_main("--repos", self.tmp, "--email", ME, "--svg", path, "--show-repos")
        with open(path, encoding="utf-8") as fh:
            self.assertIn("secret-client-api", fh.read())

    def test_exit_codes(self):
        self.assertEqual(self.run_main("--repos", self.tmp, "--email", "nobody@example.com")[0], 2)
        self.assertEqual(self.run_main("--repos", os.path.join(self.tmp, "missing"), "--email", ME)[0], 2)
        bad = os.path.join(self.tmp, "no-such-dir", "card.svg")
        self.assertEqual(self.run_main("--repos", self.tmp, "--email", ME, "--svg", bad)[0], 1)
        code, out, _ = self.run_main("--repos", self.tmp, "--email", ME)
        self.assertEqual(code, 0)
        self.assertIn("at most 20 is Tidy", out)


if __name__ == "__main__":
    unittest.main()
