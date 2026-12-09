#!/usr/bin/env python3
"""Tests for stack_roast.py (stdlib unittest, no network).

Run: python3 -m unittest discover -s skills/stack-roast/scripts -p 'test_*.py'
Each test writes synthetic manifests into a temp dir: every manifest type, each finding, a monorepo, the CLI
exit codes and the SVG card.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import stack_roast as sr  # noqa: E402

SCRIPT = os.path.join(HERE, "stack_roast.py")


class Tmp(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def write(self, rel, data):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data) if isinstance(data, dict) else data)
        return path

    def read(self, path):
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def pkg(self, rel="package.json", deps=None, dev=None, **extra):
        self.write(rel, dict(name="x", dependencies=dict.fromkeys(deps or [], "1.0.0"),
                             devDependencies=dict.fromkeys(dev or [], "1.0.0"), **extra))

    def roast(self):
        return sr.roast(self.root)

    def kinds(self, data):
        return sorted(f["kind"] for f in data["findings"])

    def cli(self, *args):
        return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True, timeout=60)


class Manifests(Tmp):
    def deps(self):
        return {m["path"]: m for m in sr.collect(self.root)[0]}

    def test_package_json_deps_and_dev(self):
        self.pkg(deps=["React", "axios"], dev=["jest", "axios"])
        m = sr.collect(self.root)[0][0]
        self.assertEqual(m["eco"], "npm")
        self.assertEqual(m["deps"], {"react": "prod", "axios": "prod", "jest": "dev"})

    def test_package_json_workspaces_counted(self):
        self.pkg(workspaces={"packages": ["a", "b"]})
        self.assertEqual(sr.collect(self.root)[0][0]["meta"]["workspaces"], 2)

    def test_requirements_variants(self):
        self.write("requirements.txt", "Requests[socks]==2.0  # comment\n-r base.txt\n-e .\nhttpx>=0.27\n"
                                       "git+https://x/y.git\nflask ; python_version>'3'\n")
        self.write("requirements-dev.txt", "pytest\n")
        got = self.deps()
        self.assertEqual(set(got["requirements.txt"]["deps"]), {"requests", "httpx", "flask"})
        self.assertIn("pytest", got["requirements-dev.txt"]["deps"])

    def test_pyproject_pep621_and_poetry(self):
        self.write("pyproject.toml", '[project]\nname = "x"\ndependencies = ["Requests>=2", "httpx"]\n'
                                     '[project.optional-dependencies]\ntest = ["pytest"]\n'
                                     '[dependency-groups]\ndev = ["nose"]\n'
                                     '[tool.poetry.dependencies]\npython = "^3.11"\nAiohttp = "^3"\n'
                                     '[tool.poetry.group.dev.dependencies]\nunittest2 = "*"\n')
        d = self.deps()["pyproject.toml"]["deps"]
        self.assertEqual(d, {"requests": "prod", "httpx": "prod", "pytest": "dev", "nose": "dev",
                             "aiohttp": "prod", "unittest2": "dev"})

    def test_pyproject_without_tomllib(self):
        self.write("pyproject.toml", '[project]\nname = "x"\ndependencies = [\n  "requests",  # http\n  "httpx",\n]\n')
        saved = sr.tomllib
        sr.tomllib = None
        try:
            data = sr.roast(self.root)
        finally:
            sr.tomllib = saved
        self.assertEqual(self.kinds(data), ["same-job"])
        self.assertTrue(any("built-in" in n for n in data["notes"]))

    def test_go_mod_skips_indirect(self):
        self.write("go.mod", "module x\n\ngo 1.22\n\nrequire github.com/gin-gonic/gin v1.9.0\n"
                             "require (\n\tgo.uber.org/zap v1.27.0\n\tgithub.com/rs/zerolog v1.0.0 // indirect\n)\n")
        self.assertEqual(set(self.deps()["go.mod"]["deps"]), {"github.com/gin-gonic/gin", "go.uber.org/zap"})

    def test_go_major_suffix_matches_table(self):
        self.write("go.mod", "module x\n\nrequire (\n\tgithub.com/labstack/echo/v5 v5.0.0\n"
                             "\tgithub.com/go-chi/chi/v5 v5.0.0\n)\n")
        f = self.roast()["findings"][0]
        self.assertEqual((f["job"], f["tools"]), ("web framework", ["Echo", "chi"]))

    def test_cargo(self):
        self.write("Cargo.toml", '[package]\nname = "x"\n[dependencies]\ntokio = { version = "1" }\n'
                                 'async-std = "1"\n[dev-dependencies]\nproptest = "1"\n')
        data = self.roast()
        self.assertEqual(self.deps()["Cargo.toml"]["deps"]["proptest"], "dev")
        self.assertEqual(data["findings"][0]["job"], "async runtime")

    def test_gemfile(self):
        self.write("Gemfile", "source 'https://rubygems.org'\ngem 'rails', '~> 7'\n  gem \"rspec\"\ngem 'minitest'\n")
        self.assertEqual(set(self.deps()["Gemfile"]["deps"]), {"rails", "rspec", "minitest"})
        self.assertEqual(self.kinds(self.roast()), ["same-job"])

    def test_composer(self):
        self.write("composer.json", {"require": {"php": ">=8", "ext-json": "*", "guzzlehttp/guzzle": "^7"},
                                     "require-dev": {"symfony/http-client": "^7"}})
        d = self.deps()["composer.json"]["deps"]
        self.assertEqual(d, {"guzzlehttp/guzzle": "prod", "symfony/http-client": "dev"})

    def test_pubspec(self):
        self.write("pubspec.yaml", "name: app\ndependencies:\n  flutter:\n    sdk: flutter\n  provider: ^6.0.0\n"
                                   "  flutter_bloc: ^8.0.0\n  http:\n    version: ^1.0.0\n"
                                   "dev_dependencies:\n  flutter_test:\n    sdk: flutter\n  mockito: ^5.0.0\n"
                                   "flutter:\n  uses-material-design: true\n")
        d = self.deps()["pubspec.yaml"]["deps"]
        self.assertEqual(d, {"provider": "prod", "flutter_bloc": "prod", "http": "prod", "mockito": "dev"})
        self.assertEqual(self.roast()["findings"][0]["job"], "state management")

    def test_skips_node_modules_and_venvs(self):
        self.pkg("node_modules/a/package.json", deps=["moment", "dayjs"])
        self.write(".venv/lib/requirements.txt", "nose\n")
        self.pkg(deps=["react"])
        self.assertEqual([m["path"] for m in sr.collect(self.root)[0]], ["package.json"])

    def test_broken_manifest_is_a_note(self):
        self.write("package.json", "{not json")
        self.write("requirements.txt", "requests\n")
        data = self.roast()
        self.assertEqual(len(data["manifests"]), 1)
        self.assertTrue(any("package.json skipped" in n for n in data["notes"]))

    def test_frozen_requirements_note(self):
        self.write("requirements.txt", "".join("pkg%d==1.0\n" % i for i in range(12)))
        self.assertTrue(any("pip freeze" in n for n in self.roast()["notes"]))


class Findings(Tmp):
    def test_same_job_counts_one_tool_once(self):
        self.pkg(deps=["redux", "@reduxjs/toolkit", "react-redux", "prisma", "@prisma/client"])
        self.assertEqual(self.roast()["findings"], [])

    def test_same_job_dates(self):
        self.pkg(deps=["dayjs", "date-fns", "luxon"])
        f = self.roast()["findings"][0]
        self.assertEqual((f["kind"], f["job"], f["packages"]), ("same-job", "date", ["date-fns", "dayjs", "luxon"]))
        self.assertTrue(f["same_manifest"])
        self.assertIn("Pick a lane", f["roast"])

    def test_same_job_python_http_and_tests(self):
        self.write("requirements.txt", "requests\nhttpx\npytest\nnose2\n")
        jobs = sorted(f["job"] for f in self.roast()["findings"])
        self.assertEqual(jobs, ["HTTP client", "test runner"])

    def test_emotion_excused_as_mui_peer(self):
        self.pkg(deps=["@mui/material", "@emotion/react", "@emotion/styled", "tailwindcss"])
        self.assertEqual(self.roast()["findings"], [])
        self.pkg(deps=["styled-components", "@emotion/react"])
        self.assertEqual(self.kinds(self.roast()), ["same-job"])

    def test_pinia_and_vuex(self):
        self.pkg(deps=["vue", "pinia", "vuex"])
        self.assertEqual(self.roast()["findings"][0]["tools"], ["Pinia", "Vuex"])

    def test_deprecated(self):
        self.pkg(dev=["tslint", "node-sass"])
        self.write("requirements.txt", "nose\n")
        got = sorted((f["packages"][0], f["ecosystem"]) for f in self.roast()["findings"] if f["kind"] == "deprecated")
        self.assertEqual(got, [("node-sass", "npm"), ("nose", "python"), ("tslint", "npm")])

    def test_deprecated_needs_matching_ecosystem(self):
        self.write("requirements.txt", "request\n")  # a different PyPI project, not npm's request
        self.assertEqual(self.roast()["findings"], [])

    def test_kitchen_sink(self):
        self.pkg(deps=["p%d" % i for i in range(60)], dev=["d%d" % i for i in range(41)])
        f = self.roast()["findings"][0]
        self.assertEqual((f["kind"], f["count"], f["heuristic"]), ("kitchen-sink", 101, True))
        self.pkg(deps=["p%d" % i for i in range(100)])
        self.assertEqual(self.roast()["findings"], [])

    def test_both_lockfiles_two_of_three(self):
        self.pkg(deps=["react"])
        self.write("package-lock.json", "{}")
        self.write("pnpm-lock.yaml", "")
        f = self.roast()["findings"][0]
        self.assertEqual((f["kind"], f["packages"]), ("both-lockfiles", ["package-lock.json", "pnpm-lock.yaml"]))
        os.remove(os.path.join(self.root, "pnpm-lock.yaml"))
        self.assertEqual(self.roast()["findings"], [])

    def test_types_in_deps(self):
        self.pkg(deps=["@types/node", "@types/react"], dev=["@types/jest"])
        f = self.roast()["findings"][0]
        self.assertEqual((f["kind"], f["packages"]), ("types-in-deps", ["@types/node", "@types/react"]))

    def test_monorepo_split_is_cheaper(self):
        self.pkg(workspaces=["apps/*"], dev=["jest"])
        self.pkg("apps/web/package.json", dev=["vitest"])
        self.pkg("apps/api/package.json", dev=["jest"])
        data = self.roast()
        f = data["findings"][0]
        self.assertFalse(f["same_manifest"])
        self.assertEqual(f["manifests"], ["apps/api/package.json", "apps/web/package.json", "package.json"])
        self.assertEqual((data["counts"]["same-job-split"], data["score"]), (1, 95))
        self.assertEqual(f["where"], {"jest": ["apps/api/package.json", "package.json"],
                                      "vitest": ["apps/web/package.json"]})
        self.assertEqual(data["manifests"][0], {"path": "package.json", "ecosystem": "npm", "direct": 1,
                                                 "workspaces": 1})

    def test_score_matches_formula_and_clean_is_100(self):
        self.pkg(deps=["react"])
        self.assertEqual((self.roast()["score"], self.roast()["verdict"]), (100, sr.VERDICTS[0][1]))
        self.pkg(deps=["moment", "dayjs", "request", "@types/node"])
        self.write("yarn.lock", "")
        self.write("package-lock.json", "{}")
        data = self.roast()
        expect = 100 - sum(sr.PENALTY[k] * c for k, c in data["counts"].items())
        self.assertEqual(data["score"], expect)
        self.assertEqual(expect, 100 - 10 - 2 * 8 - 8 - 3)

    def test_score_floors_at_zero(self):
        self.pkg(deps=[p for tools in sr.SAME_JOB.values() for p in
                       [v[0] for v in list(tools.get("npm", {}).values())[:2]]] + ["request", "moment", "tslint"])
        self.assertEqual(self.roast()["score"], 0)


class Cli(Tmp):
    def test_no_manifest_exit_2(self):
        r = self.cli(self.root)
        self.assertEqual(r.returncode, 2)
        self.assertIn("no package.json", r.stderr)
        self.assertEqual(self.cli(os.path.join(self.root, "missing")).returncode, 2)

    def test_text_and_json(self):
        self.pkg(deps=["moment", "dayjs"])
        r = self.cli(self.root)
        self.assertEqual(r.returncode, 0)
        self.assertIn("SCORE: 82/100", r.stdout)
        self.assertIn("score = max(0, 100", r.stdout)
        data = json.loads(self.cli(self.root, "--json").stdout)
        self.assertEqual(data["score"], 82)

    def test_svg_card_privacy_themes_and_credit(self):
        self.pkg("apps/secret-client/package.json", deps=["moment", "dayjs", "<evil>&co"])
        self.pkg("apps/secret-client/sub/package.json", deps=["zustand", "jotai", "request", "@types/node"])
        out = os.path.join(self.root, "card.svg")
        self.assertEqual(self.cli(self.root, "--svg", out).returncode, 0)
        svg = self.read(out)
        ET.fromstring(svg)
        self.assertNotIn("secret-client", svg)
        self.assertNotIn(os.path.basename(self.root), svg)
        self.assertIn("agent-skills", svg)
        self.assertIn("#111318", svg)
        self.cli(self.root, "--svg", out, "--theme", "light", "--no-credit", "--show-paths")
        svg = self.read(out)
        ET.fromstring(svg)
        self.assertIn("secret-client", svg)
        self.assertNotIn("agent-skills", svg)
        self.assertIn("#ffffff", svg)

    def test_svg_escapes_and_wraps(self):
        data = {"score": 40, "verdict": "x", "manifests": [], "direct_dependencies": 0, "findings": [
            {"roast": "<script>&" + " word" * 60, "manifests": ["a"]}]}
        svg = sr.svg_card(data)
        ET.fromstring(svg)
        self.assertNotIn("<script>", svg)
        rows = sr.wrap("word " * 60, 72, 2)
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[-1].endswith("...") and all(len(r) <= 72 for r in rows))

    def test_svg_unwritable_exit_1(self):
        self.pkg(deps=["react"])
        self.assertEqual(self.cli(self.root, "--svg", os.path.join(self.root, "nope", "card.svg")).returncode, 1)


if __name__ == "__main__":
    unittest.main()
