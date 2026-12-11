#!/usr/bin/env python3
"""Tests for scope_meter.py (stdlib unittest, no network).

Run: python3 -m unittest discover -s skills/surgical-coder/scripts -p 'test_*.py'
Each test builds a small temp git repo with an empty global config and a fixed identity.
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import scope_meter as sm  # noqa: E402

SCRIPT = os.path.join(HERE, "scope_meter.py")
ENV = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", LC_ALL="C",
           GIT_AUTHOR_NAME="Ada Tester", GIT_AUTHOR_EMAIL="ada@example.com",
           GIT_COMMITTER_NAME="Ada Tester", GIT_COMMITTER_EMAIL="ada@example.com")
os.environ.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

APP = "def total(items):\n    s = 0\n    for i in items:\n        s += i\n    return s\n\n\ndef label(x):\n    return str(x)\n"


class Repo(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.d = os.path.realpath(self._tmp.name)
        self.git("init", "-q")
        self.write("app.py", APP)
        self.write("package.json", json.dumps({"name": "x", "dependencies": {"left-pad": "1.0.0"}}, indent=2) + "\n")
        self.write("README.md", "# demo\n")
        self.commit("init")

    def tearDown(self):
        self._tmp.cleanup()

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.d, env=ENV, check=True, capture_output=True, text=True).stdout

    def write(self, rel, text):
        p = os.path.join(self.d, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)

    def commit(self, msg):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)

    def scan(self, **kw):
        return sm.analyse(self.d, **kw)

    def cli(self, *args, stdin=""):
        r = subprocess.run([sys.executable, SCRIPT, "--dir", self.d, *args] if "--hook" not in args
                           else [sys.executable, SCRIPT, *args], cwd=self.d, env=ENV, input=stdin,
                           capture_output=True, text=True)
        return r.returncode, r.stdout, r.stderr


class Signals(Repo):
    def test_clean_tree_scores_zero(self):
        s = self.scan()
        self.assertEqual((s["score"], s["verdict"], s["files"]), (0, "surgical", []))

    def test_one_line_fix_is_surgical(self):
        self.write("app.py", APP.replace("s = 0", "s = 0.0"))
        s = self.scan()
        self.assertEqual(s["files"], ["app.py"])
        self.assertEqual((s["lines_added"], s["lines_removed"]), (1, 1))
        self.assertEqual(s["verdict"], "surgical")

    def test_untracked_files_count_as_new(self):
        self.write("helpers/util.py", "def helper():\n    return 1\n")
        s = self.scan()
        self.assertIn("helpers/util.py", s["new_files"])
        self.assertEqual(s["lines_added"], 2)

    def test_deleted_file(self):
        os.remove(os.path.join(self.d, "README.md"))
        s = self.scan()
        self.assertEqual(s["deleted_files"], ["README.md"])
        self.assertEqual(s["points"]["deleted_files"], 5)

    def test_formatting_only_file_detected(self):
        self.write("app.py", APP.replace("    ", "  "))
        s = self.scan()
        self.assertEqual(s["formatting_files"], ["app.py"])
        self.assertGreater(s["formatting_lines"], 3)
        self.assertGreater(s["points"]["formatting_lines"], 0)

    def test_real_change_is_not_formatting(self):
        self.write("app.py", APP.replace("return s", "return s * 2"))
        s = self.scan()
        self.assertEqual((s["formatting_files"], s["formatting_lines"]), ([], 0))

    def test_renamed_definition(self):
        self.write("app.py", APP.replace("def label(x)", "def to_label(x)"))
        s = self.scan()
        self.assertEqual(s["renamed_symbols"], ["app.py: label -> to_label"])

    def test_new_abstraction_class_and_factory(self):
        self.write("app.py", APP + "\n\nclass BaseTotaler:\n    pass\n\n\ndef make_totaler_factory():\n    return BaseTotaler\n")
        s = self.scan()
        self.assertEqual(s["new_abstractions"], ["app.py: BaseTotaler", "app.py: make_totaler_factory"])

    def test_existing_class_edit_is_not_new_abstraction(self):
        self.write("app.py", APP + "\nclass Cart:\n    x = 1\n")
        self.commit("cart")
        self.write("app.py", APP + "\nclass Cart:\n    x = 2\n")
        self.assertEqual(self.scan()["new_abstractions"], [])

    def test_comment_only_churn(self):
        self.write("app.py", "\n".join("# note %d" % i for i in range(8)) + "\n" + APP)
        s = self.scan()
        self.assertEqual(s["comment_lines"], 8)
        self.assertEqual(s["points"]["comment_churn"], 3)

    def test_markdown_headings_are_not_comments(self):
        self.write("README.md", "# demo\n## one\n## two\n## three\n## four\n## five\n## six\n")
        self.assertEqual(self.scan()["comment_lines"], 0)

    def test_new_config_file(self):
        self.write("config/feature_flags.yaml", "beta: true\n")
        s = self.scan()
        self.assertEqual(s["new_config_files"], ["config/feature_flags.yaml"])

    def test_tests_touched_and_excluded_from_size(self):
        self.write("tests/test_app.py", "\n".join("x%d = 1" % i for i in range(200)) + "\n")
        s = self.scan()
        self.assertEqual(s["tests_touched"], ["tests/test_app.py"])
        self.assertEqual((s["lines_added"], s["new_files"]), (0, []))
        self.assertTrue(s["tests_note"].startswith("tests touched"))

    def test_removed_lines_that_look_like_headers_are_counted(self):
        self.write("schema.sql", "-- old note\nSELECT 1;\n")
        self.write("README.md", "# demo\n--- \n")
        self.commit("sql")
        self.write("schema.sql", "SELECT 1;\n")
        self.write("README.md", "# demo\n")
        s = self.scan()
        self.assertEqual((s["lines_added"], s["lines_removed"]), (0, 2))
        self.assertEqual(s["comment_lines"], 1)

    def test_task_waiver_matches_word_starts_only(self):
        self.write("app.py", APP.replace("    ", "  "))
        self.assertNotIn("formatting_lines", self.scan(task="show more information")["waived"])
        self.assertIn("formatting_lines", self.scan(task="reformat app.py")["waived"])

    def test_no_test_touched_note(self):
        self.write("app.py", APP + "\nX = 1\n")
        self.assertEqual(self.scan()["tests_note"], "no test file touched")


class Dependencies(Repo):
    def test_package_json(self):
        self.write("package.json", json.dumps({"name": "x", "dependencies": {"left-pad": "1.0.0", "lodash": "4"},
                                               "devDependencies": {"jest": "29"}}) + "\n")
        self.assertEqual(self.scan()["new_deps"], ["package.json: jest", "package.json: lodash"])

    def test_version_bump_is_not_new_dep(self):
        self.write("package.json", json.dumps({"name": "x", "dependencies": {"left-pad": "2.0.0"}}) + "\n")
        self.assertEqual(self.scan()["new_deps"], [])

    def test_requirements_go_cargo_csproj_pyproject(self):
        self.write("requirements.txt", "requests==2.0\n")
        self.write("go.mod", "module x\n\ngo 1.22\n")
        self.write("Cargo.toml", "[package]\nname = \"x\"\n\n[dependencies]\n")
        self.write("App.csproj", "<Project><ItemGroup></ItemGroup></Project>\n")
        self.write("pyproject.toml", "[project]\nname = \"x\"\ndependencies = []\n")
        self.commit("manifests")
        self.write("requirements.txt", "requests==2.0\nrich>=13  # pretty\n")
        self.write("go.mod", "module x\n\ngo 1.22\n\nrequire (\n\tgithub.com/spf13/cobra v1.8.0\n)\n")
        self.write("Cargo.toml", "[package]\nname = \"x\"\n\n[dependencies]\nserde = \"1\"\n")
        self.write("App.csproj", '<Project><ItemGroup><PackageReference Include="Newtonsoft.Json" Version="13" />'
                                 "</ItemGroup></Project>\n")
        self.write("pyproject.toml", "[project]\nname = \"x\"\ndependencies = [\"httpx>=0.27\"]\n")
        deps = self.scan()["new_deps"]
        expected = ["App.csproj: Newtonsoft.Json", "go.mod: github.com/spf13/cobra", "requirements.txt: rich"]
        if sm.tomllib:
            expected += ["Cargo.toml: serde", "pyproject.toml: httpx"]
        self.assertEqual(sorted(deps), sorted(expected))


class Modes(Repo):
    def test_allow_globs(self):
        self.write("app.py", APP + "\nX = 1\n")
        self.write("README.md", "# demo\nmore\n")
        s = self.scan(allow=["app.py,src/*"])
        self.assertEqual(s["outside_allow"], ["README.md"])
        self.assertEqual(s["points"]["outside_allow"], 12)
        self.assertEqual(self.scan(allow=["*.py", "./README.md"])["outside_allow"], [])

    def test_allow_folder_prefix(self):
        self.write("src/a/b.py", "x = 1\n")
        self.assertEqual(self.scan(allow=["src"])["outside_allow"], [])

    def test_staged_ignores_unstaged(self):
        self.write("app.py", APP + "\nX = 1\n")
        self.git("add", "app.py")
        self.write("README.md", "# changed\n")
        self.assertEqual(self.scan(staged=True)["files"], ["app.py"])

    def test_base_ref(self):
        self.write("app.py", APP + "\nX = 1\n")
        self.commit("two")
        self.assertEqual(self.scan()["files"], [])
        self.assertEqual(self.scan(base="HEAD~1")["files"], ["app.py"])

    def test_range_ignores_working_tree(self):
        self.write("app.py", APP + "\nX = 1\n")
        self.commit("two")
        self.write("README.md", "# dirty\n")
        self.assertEqual(self.scan(rng="HEAD~1..HEAD")["files"], ["app.py"])
        self.assertEqual(self.scan(rng="HEAD~1...HEAD")["files"], ["app.py"])

    def test_task_waives_matching_signal(self):
        self.write("app.py", APP.replace("def label(x)", "def to_label(x)"))
        self.assertEqual(self.scan()["points"]["renamed_symbols"], 6)
        s = self.scan(task="Rename label to to_label")
        self.assertEqual((s["points"]["renamed_symbols"], s["waived"]), (0, ["renamed_symbols"]))
        self.assertEqual(s["renamed_symbols"], ["app.py: label -> to_label"])


class Formula(unittest.TestCase):
    def base(self, **over):
        s = {"files": [], "outside_allow": [], "new_files": [], "deleted_files": [], "formatting_files": [],
             "renamed_symbols": [], "new_deps": [], "new_config_files": [], "new_abstractions": [],
             "tests_touched": [], "lock_files": [], "lines_added": 0, "lines_removed": 0,
             "formatting_lines": 0, "comment_lines": 0}
        s.update(over)
        return s

    def test_points_follow_weights_dict(self):
        per, free, cap = sm.WEIGHTS["new_deps"]
        s = sm.score(self.base(new_deps=["a", "b"]))
        self.assertEqual(s["points"]["new_deps"], min(cap, per * (2 - free)))
        per, free, cap = sm.WEIGHTS["lines_changed"]
        s = sm.score(self.base(files=["a.py"], lines_added=free + 3 * sm.LINE_UNIT))
        self.assertEqual(s["points"]["lines_changed"], min(cap, per * 3))

    def test_caps_and_bounds(self):
        huge = ["f%d.py" % i for i in range(200)]
        s = sm.score(self.base(files=huge, outside_allow=huge, new_files=huge, deleted_files=huge, formatting_files=huge,
                               renamed_symbols=huge, new_deps=huge, new_config_files=huge, new_abstractions=huge,
                               lines_added=10 ** 6, formatting_lines=10 ** 6, comment_lines=10 ** 6))
        for key, (_, _, cap) in sm.WEIGHTS.items():
            self.assertLessEqual(s["points"][key], cap)
        self.assertEqual(s["score"], 100)
        self.assertEqual(s["verdict"], "scope creep")
        self.assertGreaterEqual(sm.score(self.base())["score"], 0)

    def test_verdict_thresholds(self):
        (s_lim, _), (w_lim, _), _ = sm.VERDICTS
        cases = ((0, "surgical"), (s_lim, "surgical"), (s_lim + 1, "a bit wide"), (w_lim, "a bit wide"),
                 (w_lim + 1, "scope creep"), (100, "scope creep"))
        for n, verdict in cases:
            self.assertEqual(sm.verdict_for(n), verdict, n)
        s = sm.score(self.base(new_deps=["a", "b"]))  # 20 points
        self.assertEqual((s["score"], s["verdict"]), (20, sm.verdict_for(20)))


class Output(Repo):
    def setUp(self):
        super().setUp()
        self.write("app.py", APP + "\n\nclass Helper:\n    pass\n")
        self.write("README.md", "# demo & <more>\n")

    def test_text_and_receipt(self):
        code, out, _ = self.cli()
        self.assertEqual(code, 0)
        self.assertIn("Scope creep score:", out)
        code, out, _ = self.cli("--receipt")
        lines = out.strip().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("Changed: 2 file(s)") and lines[1].startswith("Scope: "))

    def test_json(self):
        code, out, _ = self.cli("--json", "--task", "add helper")
        data = json.loads(out)
        self.assertEqual(data["task"], "add helper")
        self.assertIn("score", data)
        self.assertEqual(sorted(data["points"]), sorted(sm.WEIGHTS))

    def test_markdown(self):
        _, out, _ = self.cli("--md")
        self.assertTrue(out.startswith("### Scope: "))
        self.assertIn("| new classes/interfaces/factories | 1 | 6 |", out)

    def test_svg_is_valid_xml_and_escaped(self):
        path = os.path.join(self.d, "..", os.path.basename(self.d) + "-badge.svg")
        try:
            code, _, _ = self.cli("--svg", path, "--task", 'fix <b>"&" bug')
            self.assertEqual(code, 0)
            root = ET.parse(path).getroot()
            self.assertEqual((root.get("width"), root.get("height")), ("600", "200"))
            self.assertIn('fix <b>"&" bug', root.find("{http://www.w3.org/2000/svg}title").text)
        finally:
            if os.path.exists(path):
                os.remove(path)

    def test_fail_above(self):
        score = self.scan()["score"]
        self.assertEqual(self.cli("--fail-above", str(score))[0], 0)
        self.assertEqual(self.cli("--fail-above", str(score - 1))[0], 1)

    def test_not_a_repo_exits_2_but_hook_exits_0(self):
        with tempfile.TemporaryDirectory() as empty:
            r = subprocess.run([sys.executable, SCRIPT, "--dir", empty], env=ENV, capture_output=True, text=True)
            self.assertEqual(r.returncode, 2)
            r = subprocess.run([sys.executable, SCRIPT, "--hook"], env=ENV, capture_output=True, text=True,
                               input=json.dumps({"cwd": empty, "stop_hook_active": False}))
            self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_hook_swallows_bad_flags(self):
        r = subprocess.run([sys.executable, SCRIPT, "--hook", "--no-such-flag"], env=ENV, capture_output=True,
                           text=True, input="{}")
        self.assertEqual(r.returncode, 0)

    def test_bad_ref_exits_2(self):
        self.assertEqual(self.cli("--base", "no-such-ref")[0], 2)
        self.assertEqual(self.cli("--range", "HEAD..nope")[0], 2)

    def test_hook_prints_system_message(self):
        code, out, _ = self.cli("--hook", stdin=json.dumps({"cwd": self.d, "stop_hook_active": False}))
        self.assertEqual(code, 0)
        msg = json.loads(out)["systemMessage"]
        self.assertTrue(msg.startswith("Changed: 2 file(s)"))

    def test_read_only(self):
        before = self.git("status", "--porcelain")
        with redirect_stdout(io.StringIO()):
            sm.main(["--dir", self.d, "--json"])
        self.assertEqual(self.git("status", "--porcelain"), before)


if __name__ == "__main__":
    unittest.main()
