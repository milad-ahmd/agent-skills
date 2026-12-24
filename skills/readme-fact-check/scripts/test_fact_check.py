#!/usr/bin/env python3
"""Tests for fact_check.py (stdlib unittest, no network).

Run: python3 -m unittest discover -s skills/readme-fact-check/scripts -p 'test_*.py'
Every repo is a small synthetic tree written to a temp dir.
"""
import builtins
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
import xml.etree.ElementTree as ET
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fact_check as fc  # noqa: E402

SCRIPT = os.path.join(HERE, "fact_check.py")
PKG = {"name": "demo", "scripts": {"dev": "vite", "build": "vite build", "test": "vitest", "lint": "eslint ."}}


class Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def write(self, files):
        for rel, body in files.items():
            p = os.path.join(self.root, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            if isinstance(body, (dict, list)):
                body = json.dumps(body)
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(textwrap.dedent(body))

    def run_check(self, files=None, readme=None, docs=False):
        if files:
            self.write(files)
        return fc.check(self.root, readme, docs)

    def found(self, data, check, conf=None):
        return [f for f in data["findings"] if f["check"] == check and (conf is None or f["confidence"] == conf)]

    def cli(self, *args):
        return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True,
                              env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))


def readme(body):
    return textwrap.dedent(body).lstrip()


class Scripts(Base):
    def test_missing_npm_run_script_is_high_with_close_match_fix(self):
        d = self.run_check({"package.json": PKG, "README.md": "```bash\nnpm run devv\nnpm run build\n```\n"})
        f = self.found(d, "scripts")
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["confidence"], "high")
        self.assertEqual(f[0]["line"], 2)
        self.assertIn("npm run dev", f[0]["fix"])
        self.assertEqual(f[0]["replace"], ("npm run devv", "npm run dev"))

    def test_existing_scripts_pass(self):
        d = self.run_check({"package.json": PKG,
                            "README.md": "```sh\n$ npm run dev\npnpm lint\nyarn test\nnpm test\nbun run build\n```\n"})
        self.assertEqual(self.found(d, "scripts"), [])
        self.assertEqual(d["claims_by_check"]["scripts"], 5)

    def test_pm_builtins_and_binaries_are_not_scripts(self):
        pkg = dict(PKG, devDependencies={"prisma": "5"})
        d = self.run_check({"package.json": pkg, "README.md": readme("""
            ```bash
            pnpm install
            pnpm add zod
            yarn dlx create-thing
            yarn prisma generate
            npm ci
            npx tsc --noEmit
            ```
            """)})
        self.assertEqual(self.found(d, "scripts"), [])

    def test_npm_test_without_script_is_a_lie_but_start_with_server_js_is_not(self):
        d = self.run_check({"package.json": {"name": "x", "scripts": {}}, "server.js": "",
                            "README.md": "```bash\nnpm start\nnpm test\n```\n"})
        f = self.found(d, "scripts")
        self.assertEqual([x["claim"] for x in f], ["npm test"])

    def test_implicit_yarn_script_is_medium(self):
        d = self.run_check({"package.json": PKG, "README.md": "```bash\nyarn storybook\n```\n"})
        self.assertEqual([x["confidence"] for x in self.found(d, "scripts")], ["medium"])

    def test_monorepo_workspace_script_is_found(self):
        d = self.run_check({"package.json": {"name": "root", "workspaces": ["packages/*"], "scripts": {}},
                            "packages/web/package.json": {"name": "web", "scripts": {"e2e": "playwright test"}},
                            "README.md": readme("""
                                ```bash
                                pnpm --filter web e2e
                                npm run e2e -w packages/web
                                yarn workspace web e2e
                                cd packages/web && npm run e2e
                                pnpm -r run typecheck
                                ```
                                """)})
        f = self.found(d, "scripts")
        self.assertEqual([x["claim"] for x in f], ["pnpm -r run typecheck"])
        self.assertEqual(f[0]["confidence"], "medium")

    def test_no_package_json_at_all(self):
        d = self.run_check({"README.md": "```bash\nnpm run build\n```\n"})
        self.assertEqual(self.found(d, "scripts", "high")[0]["evidence"], "no package.json anywhere in the repo")

    def test_prose_and_non_shell_fences_are_not_commands(self):
        d = self.run_check({"package.json": PKG, "README.md": readme("""
            We used to npm run deploy by hand.

            ```js
            // npm run deploy
            const x = "npm run deploy";
            ```

            Run `npm run deploy-old` only in the legacy branch.
            """)})
        f = self.found(d, "scripts")
        self.assertEqual([x["claim"] for x in f], ["npm run deploy-old"])  # inline code is a claim, prose is not

    def test_comments_and_continuations(self):
        d = self.run_check({"package.json": PKG, "README.md": readme("""
            ```bash
            # npm run nothing
            npm run dev   # starts on 5173
            npm run \\
              build
            ```
            """)})
        self.assertEqual(self.found(d, "scripts"), [])


class Make(Base):
    MK = "build: deps\n\tgo build\n\ntest:\n\tgo test ./...\n\n.PHONY: build test\nfmt lint:\n\techo\n"

    def test_missing_target(self):
        d = self.run_check({"Makefile": self.MK, "README.md": "```bash\nmake tests\nmake build test lint\n```\n"})
        f = self.found(d, "make")
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["confidence"], "high")
        self.assertIn("make test", f[0]["fix"])

    def test_vars_and_flags_ignored(self):
        d = self.run_check({"Makefile": self.MK, "README.md": "```bash\nmake -j4 build VERBOSE=1\n```\n"})
        self.assertEqual(self.found(d, "make"), [])

    def test_include_downgrades_to_medium(self):
        d = self.run_check({"Makefile": "include tools.mk\nbuild:\n\techo\n",
                            "README.md": "```bash\nmake release\n```\n"})
        self.assertEqual([x["confidence"] for x in self.found(d, "make")], ["medium"])

    def test_no_makefile(self):
        d = self.run_check({"README.md": "```bash\nmake\n```\n"})
        self.assertEqual(len(self.found(d, "make", "high")), 1)

    def test_cmake_generates_the_makefile(self):
        d = self.run_check({"CMakeLists.txt": "", "README.md": "```bash\nmake install\n```\n"})
        self.assertEqual(self.found(d, "make"), [])

    def test_make_dash_c(self):
        d = self.run_check({"sub/Makefile": "run:\n\techo\n", "README.md": "```bash\nmake -C sub run\n```\n"})
        self.assertEqual(self.found(d, "make"), [])


class Commands(Base):
    def test_python_module_missing_and_present(self):
        d = self.run_check({"src/app/__init__.py": "", "src/app/cli.py": "", "README.md": readme("""
            ```bash
            python -m app.cli
            python3 -m app.server
            python -m http.server 8000
            python -m pytest
            python -m nothere
            ```
            """)})
        f = {x["claim"]: x["confidence"] for x in self.found(d, "commands")}
        self.assertEqual(f, {"python3 -m app.server": "medium", "python -m nothere": "high"})

    def test_python_dependency_module_is_fine(self):
        d = self.run_check({"requirements.txt": "Some-Tool==1.0\n", "README.md": "```bash\npython -m some_tool\n```\n"})
        self.assertEqual(self.found(d, "commands"), [])

    def test_script_file(self):
        d = self.run_check({"tools/seed.py": "", "README.md": readme("""
            ```bash
            python tools/seed.py --all
            python tools/migrate.py
            uv run tools/seed.py
            ```
            """)})
        f = self.found(d, "commands")
        self.assertEqual([x["claim"] for x in f], ["python tools/migrate.py"])
        self.assertEqual(f[0]["confidence"], "high")

    def test_moved_file_is_medium_with_fix(self):
        d = self.run_check({"bin/setup.sh": "", "README.md": "```bash\nbash setup.sh\n```\n"})
        f = self.found(d, "commands")[0]
        self.assertEqual(f["confidence"], "medium")
        self.assertIn("bin/setup.sh", f["fix"])

    def test_cd_in_block_sets_cwd(self):
        d = self.run_check({"web/scripts/gen.mjs": "", "README.md": readme("""
            ```bash
            cd web
            node scripts/gen.mjs
            ```
            Or `cd web && node scripts/gen.mjs`.
            """)})
        self.assertEqual(self.found(d, "commands"), [])

    def test_build_output_and_absolute_paths_skipped(self):
        d = self.run_check({"README.md": readme("""
            ```bash
            node dist/index.js
            ./build/app
            python3 /opt/app/run.py
            ```
            """)})
        self.assertEqual(self.found(d, "commands"), [])

    def test_cp_env_example(self):
        d = self.run_check({"README.md": "```bash\ncp .env.example .env\n```\n"})
        self.assertEqual(len(self.found(d, "commands")), 1)
        self.write({".env.example": "A=\n"})
        self.assertEqual(self.found(fc.check(self.root), "commands"), [])

    def test_docker_commands_skipped(self):
        d = self.run_check({"README.md": "```bash\ndocker compose exec api python manage.py migrate\n```\n"})
        self.assertEqual(self.found(d, "commands"), [])


class Paths(Base):
    def test_inline_paths(self):
        d = self.run_check({"src/index.ts": "", "config/app.yaml": "", "README.md": readme("""
            Edit `src/index.ts` and `config/app.yaml`.
            The router lives in `src/router.ts`.
            """)})
        f = self.found(d, "paths")
        self.assertEqual([x["claim"] for x in f], ["`src/router.ts`"])
        self.assertEqual(f[0]["confidence"], "high")

    def test_moved_path_gets_fix(self):
        d = self.run_check({"lib/router.ts": "", "src/a.ts": "", "README.md": "See `src/router.ts`.\n"})
        f = self.found(d, "paths")[0]
        self.assertEqual(f["confidence"], "medium")
        self.assertEqual(f["replace"], ("`src/router.ts`", "`lib/router.ts`"))

    def test_not_paths(self):
        d = self.run_check({"src/a.ts": "", ".gitignore": "out-dir/\n", "README.md": readme("""
            Call `/api/v1/users` or the `/deploy` slash command. Use `@scope/pkg` and `owner/repo`.
            Files go to `out-dir/report.json`, `dist/app.js` and `release/x.zip`. Write `path/to/file.ts`.
            Visit `example.com`, `v1.2.3`, `.mts`, `pub/` and `https://x.dev/a/b.md`.
            Name it `report-YYYY-MM.csv` or `<name>.json`.
            [`src/gone.ts`](src/gone.ts) is a link, which readme-glow-up checks.
            """)})
        self.assertEqual(self.found(d, "paths"), [])

    def test_paths_in_code_fences_are_not_checked(self):
        d = self.run_check({"README.md": "```text\nsrc/\n  missing.ts\n```\n"})
        self.assertEqual(self.found(d, "paths"), [])

    def test_case_sensitive(self):
        d = self.run_check({"docs/Guide.md": "", "README.md": "Read `docs/guide.md`.\n"})
        self.assertEqual(len(self.found(d, "paths")), 1)

    def test_bare_missing_filename_is_low(self):
        d = self.run_check({"README.md": "Read `SECURITY.md` first.\n"})
        self.assertEqual([x["confidence"] for x in self.found(d, "paths")], ["low"])
        self.assertEqual(d["lies"], 0)


class Env(Base):
    def test_undocumented_reads_are_one_medium_finding(self):
        d = self.run_check({"src/a.ts": "const k = process.env.API_TOKEN; const u = process.env['DB_URL'];\n"
                                         "if (process.env.NODE_ENV) {}\n",
                            "app.py": "import os\nos.environ.get('REDIS_HOST')\nos.getenv(\"SMTP_HOST\")\n",
                            "README.md": "Set `DB_URL`.\n"})
        f = self.found(d, "env")
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["confidence"], "medium")
        for n in ("API_TOKEN", "REDIS_HOST", "SMTP_HOST"):
            self.assertIn(n, f[0]["evidence"])
        self.assertNotIn("DB_URL", f[0]["evidence"])
        self.assertNotIn("NODE_ENV", f[0]["evidence"])
        self.assertIn("API_TOKEN=", f[0]["fix"])

    def test_env_example_and_compose_count_as_docs(self):
        d = self.run_check({"main.go": 'os.Getenv("A_KEY")\nos.LookupEnv("B_KEY")\n',
                            "app.rb": "ENV['C_KEY']\nENV.fetch('D_KEY')\n",
                            ".env.example": "A_KEY=\nB_KEY=\n", "docker-compose.yml": "environment:\n  - C_KEY\n",
                            "docs/config.md": "D_KEY\n", "README.md": "# x\n"})
        self.assertEqual(self.found(d, "env"), [])

    def test_test_files_do_not_count_as_reads(self):
        d = self.run_check({"tests/test_a.py": "os.environ['ONLY_IN_TESTS']\n", "README.md": "# x\n"})
        self.assertEqual(self.found(d, "env"), [])

    def test_documented_var_nobody_reads(self):
        d = self.run_check({"app.py": "os.getenv('REAL_VAR')\n", "README.md": readme("""
            ```bash
            export REAL_VAR=1
            GHOST_VAR=1
            ```
            Also `OTHER_GHOST`.
            """)})
        f = {x["claim"]: x["confidence"] for x in self.found(d, "env")}
        self.assertEqual(f, {"GHOST_VAR": "medium", "OTHER_GHOST": "low"})

    def test_settings_class_and_prefix_count_as_reads(self):
        d = self.run_check({"settings.py": readme("""
            class Settings(BaseSettings):
                model_config = SettingsConfigDict(env_prefix="APP_")
                database_url: str
                log_level: str = "info"
            """), ".env.example": "DATABASE_URL=\nAPP_LOG_LEVEL=\nUNUSED_THING=\n", "README.md": "# x\n"})
        f = self.found(d, "env")
        self.assertEqual([x["claim"] for x in f], ["UNUSED_THING"])
        self.assertEqual(f[0]["confidence"], "low")

    def test_shell_variable_used_by_the_doc_is_skipped(self):
        d = self.run_check({"README.md": "```bash\nTOOL_VER=1.2\ncurl -L x/$TOOL_VER.tgz\n```\n"})
        self.assertEqual(self.found(d, "env"), [])


class Flags(Base):
    def test_flag_missing_from_cli_source(self):
        d = self.run_check({"package.json": {"name": "tool", "bin": {"tool": "cli.js"}},
                            "cli.js": "program.option('--out <dir>').option('--dry-run');\n",
                            "README.md": "```bash\ntool --out x --dry-run --watch\nnpx tool --force\n```\n"})
        f = self.found(d, "flags")
        self.assertEqual(sorted(x["evidence"].split("`")[1] for x in f), ["--force", "--watch"])
        self.assertTrue(all(x["confidence"] == "medium" for x in f))

    def test_flag_defined_without_dashes(self):
        d = self.run_check({"pyproject.toml": '[project]\nname = "tool"\n[project.scripts]\ntool = "tool:main"\n',
                            "tool.py": "p.add_argument('--x')\nflag(dry_run=True)\nmaxItems = 1\n",
                            "README.md": "```bash\ntool --dry-run --max-items 3\n```\n"})
        self.assertEqual(self.found(d, "flags"), [])

    def test_other_tools_flags_not_checked(self):
        d = self.run_check({"cli.js": "", "README.md": "```bash\ngit commit --amend\ndocker run --rm x\n```\n"})
        self.assertEqual(self.found(d, "flags"), [])


class Versions(Base):
    def test_node_below_engines_is_high(self):
        d = self.run_check({"package.json": {"name": "x", "engines": {"node": ">=20"}},
                            "README.md": "Requires Node.js 18+.\n"})
        f = self.found(d, "versions")
        self.assertEqual(f[0]["confidence"], "high")
        self.assertIn("20", f[0]["fix"])
        self.assertEqual(f[0]["replace"], ("Node.js 18+", "Node.js 20+"))

    def test_node_satisfied(self):
        d = self.run_check({"package.json": {"name": "x", "engines": {"node": "^20.10 || >=22"}}, ".nvmrc": "22\n",
                            "README.md": "Requires Node 20 or later.\n"})
        self.assertEqual(self.found(d, "versions"), [])
        self.assertEqual(d["claims_by_check"]["versions"], 1)

    def test_nvmrc_pin_disagrees(self):
        d = self.run_check({".nvmrc": "v20.11.0\n", "README.md": "Use Node 18.\n"})
        self.assertEqual([x["confidence"] for x in self.found(d, "versions")], ["medium"])

    def test_python_requires(self):
        d = self.run_check({"pyproject.toml": '[project]\nname="x"\nrequires-python = ">=3.11"\n',
                            "README.md": "You need Python 3.9+.\n\nPython 3.12 is tested.\n"})
        f = self.found(d, "versions")
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["line"], 1)

    def test_python_version_file_and_poetry(self):
        d = self.run_check({"pyproject.toml": '[tool.poetry]\nname="x"\n[tool.poetry.dependencies]\npython = "^3.10"\n',
                            ".python-version": "3.12\n", "README.md": "Requires Python 3.10+.\n"})
        self.assertEqual(self.found(d, "versions"), [])

    def test_no_version_facts_no_claim(self):
        d = self.run_check({"README.md": "Requires Node 18+ and Python 3.10+.\n"})
        self.assertEqual(d["claims_by_check"]["versions"], 0)

    def test_min_from_spec(self):
        self.assertEqual(fc.min_from_spec(">=18.0.0", "node"), (18,))
        self.assertEqual(fc.min_from_spec("^16 || ^18", "node"), (16,))
        self.assertEqual(fc.min_from_spec(">=3.9,<4", "python"), (3, 9))
        self.assertEqual(fc.min_from_spec("~=3.11", "python"), (3, 11))
        self.assertIsNone(fc.min_from_spec("*", "node"))


class Install(Base):
    def test_npm_install_with_pnpm_lock_is_high(self):
        d = self.run_check({"package.json": PKG, "pnpm-lock.yaml": "",
                            "README.md": "```bash\nnpm install\nnpm run dev\n```\n"})
        f = self.found(d, "install")
        self.assertEqual(f[0]["confidence"], "high")
        self.assertEqual(f[0]["replace"], ("npm install", "pnpm install"))

    def test_package_manager_field(self):
        d = self.run_check({"package.json": dict(PKG, packageManager="yarn@4.1.0"),
                            "README.md": "```bash\nnpm ci\n```\n"})
        self.assertEqual(len(self.found(d, "install")), 1)

    def test_matching_and_consumer_installs_pass(self):
        d = self.run_check({"package.json": PKG, "yarn.lock": "", "README.md": readme("""
            ```bash
            npm install demo        # consumers install the published package
            npm install -g demo
            yarn
            ```
            """)})
        self.assertEqual(self.found(d, "install"), [])

    def test_two_lockfiles_or_mixed_docs_are_ambiguous(self):
        d = self.run_check({"package.json": PKG, "yarn.lock": "", "package-lock.json": "{}",
                            "README.md": "```bash\npnpm install\n```\n"})
        self.assertEqual(self.found(d, "install"), [])

    def test_python_installers(self):
        d = self.run_check({"README.md": readme("""
            ```bash
            poetry install
            pip install -r requirements-dev.txt
            pip install -e .
            cd api && pip install -e .
            ```
            """), "api/pyproject.toml": "[project]\nname='a'\n"})
        claims = sorted(x["claim"] for x in self.found(d, "install"))
        self.assertEqual(claims, ["pip install -e .", "pip install -r requirements-dev.txt", "poetry install"])


    def test_cd_into_the_cloned_repo_means_the_repo_root(self):
        d = self.run_check({"README.md": readme("""
            ```bash
            git clone https://github.com/acme/widget && cd widget
            pip install -e .
            ```
            """), "pyproject.toml": "[project]\nname='widget'\n"})
        self.assertEqual(self.found(d, "install"), [])

class Badges(Base):
    def setUp(self):
        super().setUp()
        self.write({".git/config": '[remote "origin"]\n\turl = git@github.com:acme/widget.git\n',
                    ".github/workflows/ci.yml": "name: CI\n"})

    def test_missing_workflow(self):
        d = self.run_check({"README.md": readme("""
            ![CI](https://github.com/acme/widget/actions/workflows/ci.yml/badge.svg)
            ![Tests](https://github.com/acme/widget/actions/workflows/test.yml/badge.svg)
            ![shields](https://img.shields.io/github/actions/workflow/status/acme/widget/release.yml)
            ![other](https://github.com/someone/else/actions/workflows/nope.yml/badge.svg)
            """)})
        f = self.found(d, "badges")
        self.assertEqual(sorted(x["claim"] for x in f), ["release.yml", "test.yml"])
        self.assertTrue(all(x["confidence"] == "high" for x in f))

    def test_travis_badge_without_config(self):
        d = self.run_check({"README.md": "![b](https://travis-ci.com/acme/widget.svg)\n"})
        self.assertEqual([x["confidence"] for x in self.found(d, "badges")], ["medium"])


class Ports(Base):
    def test_port_mismatch_with_code_default(self):
        d = self.run_check({"server.js": "app.listen(process.env.PORT || 4100)\n",
                            "README.md": "Open http://localhost:4000\n"})
        f = self.found(d, "ports")
        self.assertEqual(f[0]["confidence"], "medium")
        self.assertEqual(f[0]["replace"], ("localhost:4000", "localhost:4100"))

    def test_port_found_or_framework_default(self):
        d = self.run_check({"server.js": "app.listen(4100)\n", "package.json": {"name": "x", "dependencies":
                                                                             {"vite": "5"}},
                            "README.md": "Open localhost:4100 or the dev server on localhost:5173. "
                                         "Postgres is on localhost:5432.\n"})
        self.assertEqual(self.found(d, "ports"), [])

    def test_no_code_default_means_no_claim_of_lie(self):
        d = self.run_check({"README.md": "Open http://localhost:4000\n"})
        self.assertEqual(self.found(d, "ports"), [])


class ScoreAndOutput(Base):
    LIAR = {"package.json": PKG, "pnpm-lock.yaml": "", "src/a.ts": "",
            "README.md": readme("""
                # Demo
                ```bash
                npm install
                npm run start:dev
                make up
                ```
                Edit `src/a.ts` and `src/b.ts`.
                """)}

    def test_score_counts_and_ranking(self):
        d = self.run_check(self.LIAR)
        self.assertEqual(d["lies"], 4)
        self.assertEqual(d["confidence"]["high"], 4)
        self.assertLess(d["score"], 70)
        ranks = [f["check"] for f in d["findings"]]
        self.assertEqual(ranks[0], "install")
        self.assertEqual([f["rank"] for f in d["findings"]], list(range(1, 5)))

    def test_honest_readme(self):
        d = self.run_check({"package.json": PKG, "package-lock.json": "{}", "src/a.ts": "",
                            "README.md": "```bash\nnpm ci\nnpm run dev\n```\nEdit `src/a.ts`.\n"})
        self.assertEqual(d["score"], 100)
        self.assertEqual(d["lies"], 0)

    def test_nothing_checkable(self):
        d = self.run_check({"README.md": "# Hello\n\nJust prose.\n"})
        self.assertIsNone(d["score"])
        self.assertIn("Nothing checkable", d["verdict"])

    def test_json_shape_and_exit_codes(self):
        self.write(self.LIAR)
        r = self.cli(self.root, "--json")
        self.assertEqual(r.returncode, 1)
        d = json.loads(r.stdout)
        for k in ("readme", "docs", "score", "lies", "confidence", "claims_checked", "claims_by_check",
                  "lies_by_check", "findings", "verdict", "score_rule", "not_checked"):
            self.assertIn(k, d)
        for f in d["findings"]:
            self.assertEqual(set(f), {"rank", "check", "confidence", "doc", "line", "claim", "evidence", "fix",
                                      "replace"})
            self.assertIn(f["confidence"], ("high", "medium", "low"))
        self.write({"README.md": "# fine\n"})
        self.assertEqual(self.cli(self.root).returncode, 0)

    def test_no_readme_and_bad_path(self):
        self.assertEqual(self.cli(self.root).returncode, 2)
        self.assertEqual(self.cli(os.path.join(self.root, "nope")).returncode, 2)
        self.write({"README.md": "# x\n"})
        self.assertEqual(self.cli(self.root, "--readme", "MISSING.md").returncode, 2)

    def test_readme_choice_and_docs(self):
        self.write({"package.json": PKG, ".github/README.md": "```bash\nnpm run a1\n```\n",
                    "README.md": "```bash\nnpm run a2\n```\n", "CONTRIBUTING.md": "```bash\nnpm run a3\n```\n",
                    "docs/setup.md": "```bash\nnpm run a4\n```\n"})
        self.assertEqual(fc.check(self.root)["readme"], ".github/README.md")
        d = fc.check(self.root, "README.md", docs=True)
        self.assertEqual(sorted(f["claim"] for f in d["findings"]), ["npm run a2", "npm run a3", "npm run a4"])

    def test_text_and_markdown_reports(self):
        self.write(self.LIAR)
        out = self.cli(self.root).stdout
        self.assertIn("Truth score", out)
        self.assertIn("evidence:", out)
        md = self.cli(self.root, "--md").stdout
        self.assertIn("| # | Confidence |", md)

    def test_fix_suggestions_is_an_applicable_diff(self):
        self.write(self.LIAR)
        out = self.cli(self.root, "--fix-suggestions").stdout
        self.assertIn("--- a/README.md", out)
        self.assertIn("-npm install", out)
        self.assertIn("+pnpm install", out)
        self.assertIn("# README.md:", out)  # manual fixes are comments
        if shutil.which("git"):
            patch = os.path.join(self.root, "fix.patch")
            with open(patch, "w") as fh:
                fh.write(out)
            r = subprocess.run(["git", "apply", "--check", "fix.patch"], cwd=self.root, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_skips_vendor_dirs(self):
        d = self.run_check({"node_modules/x/index.js": "process.env.FROM_DEPS\n",
                            "vendor/y.py": "os.getenv('FROM_VENDOR')\n", "README.md": "# x\n"})
        self.assertEqual(self.found(d, "env"), [])


class Card(Base):
    def test_svg_valid_and_private(self):
        self.write(ScoreAndOutput.LIAR)
        out = os.path.join(self.root, "card.svg")
        self.assertEqual(self.cli(self.root, "--svg", out).returncode, 1)
        svg = open(out, encoding="utf-8").read()
        root = ET.fromstring(svg)
        self.assertEqual(root.get("width"), "1200")
        self.assertIn("README TRUTH SCORE", svg)
        self.assertIn("4 lies", svg)
        self.assertIn("agent-skills", svg)
        for secret in ("start:dev", "src/b.ts", "README.md", "pnpm"):
            self.assertNotIn(secret, svg)
        self.cli(self.root, "--svg", out, "--square", "--theme", "light", "--no-credit")
        svg = open(out, encoding="utf-8").read()
        root = ET.fromstring(svg)
        self.assertEqual(root.get("height"), "1080")
        self.assertNotIn("agent-skills", svg)

    def test_svg_unwritable(self):
        self.write({"README.md": "# x\n"})
        r = self.cli(self.root, "--svg", os.path.join(self.root, "no", "dir", "c.svg"))
        self.assertEqual(r.returncode, 2)

    def test_svg_nothing_checkable(self):
        svg = fc.svg_card(fc.check(self.root) or {"score": None, "lies": 0, "verdict": "x", "lies_by_check": {},
                                                  "confidence": {"high": 0, "medium": 0, "low": 0},
                                                  "claims_checked": 0})
        self.assertIn("n/a", svg)
        ET.fromstring(svg)


class TomlFallback(Base):
    def test_without_tomllib(self):
        real_import = builtins.__import__

        def no_tomllib(name, *a, **k):
            if name == "tomllib":
                raise ImportError
            return real_import(name, *a, **k)

        with mock.patch.object(builtins, "__import__", no_tomllib):
            mod = importlib.reload(fc)
            self.assertIsNone(mod.tomllib)
            self.write({"pyproject.toml": textwrap.dedent("""
                [project]
                name = "tool"
                requires-python = ">=3.11"
                dependencies = [
                  "Requests>=2",
                ]
                [project.scripts]
                tool = "tool:main"
                """), "README.md": "Requires Python 3.9+.\n```bash\npython -m requests\ntool --nope\n```\n",
                "tool.py": "p.add_argument('--yes')\n"})
            d = mod.check(self.root)
        importlib.reload(fc)
        self.assertEqual([f["check"] for f in d["findings"] if f["confidence"] != "low"], ["versions", "flags"])

    def test_mini_toml(self):
        t = fc.mini_toml('[tool.poetry.dependencies]\npython = "^3.10"\nx = { version = "1" }\n'
                         '[project]\ndeps = ["a", \'b\']\n')
        self.assertEqual(t["tool"]["poetry"]["dependencies"]["python"], "^3.10")
        self.assertEqual(t["project"]["deps"], ["a", "b"])


if __name__ == "__main__":
    unittest.main()
