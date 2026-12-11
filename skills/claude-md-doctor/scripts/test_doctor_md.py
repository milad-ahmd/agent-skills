#!/usr/bin/env python3
"""Tests for doctor_md.py (stdlib unittest, synthetic repos in temp dirs).

Run: python3 -m unittest discover -s skills/claude-md-doctor/scripts -p 'test_*.py'
Fake secrets are assembled at runtime so no key-shaped literal sits in this file.
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import doctor_md as dm  # noqa: E402

SCRIPT = os.path.join(HERE, "doctor_md.py")


class Repo:
    def __init__(self, files):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        for rel, body in files.items():
            p = os.path.join(self.root, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write(body if isinstance(body, str) else json.dumps(body))

    def run(self, **kw):
        return dm.analyse([self.root], **kw)

    def kinds(self, **kw):
        return [f["kind"] for f in self.run(**kw)["findings"]]

    def close(self):
        self.tmp.cleanup()


def scan(files, **kw):
    r = Repo(files)
    try:
        return r.run(**kw)
    finally:
        r.close()


def kinds(files, kind=None):
    ks = [f["kind"] for f in scan(files)["findings"]]
    return ks.count(kind) if kind else ks


class Discovery(unittest.TestCase):
    def test_all_tool_files_found_and_node_modules_skipped(self):
        res = scan({"CLAUDE.md": "- Run `make test` first please\n", "AGENTS.md": "- Keep commits small and focused\n",
                    "GEMINI.md": "- Answer in English always here\n", ".cursorrules": "- Prefer functional React components\n",
                    ".windsurfrules": "- Prefer small pure functions here\n",
                    ".github/copilot-instructions.md": "- Use the shared logger module\n",
                    ".cursor/rules/a.mdc": "---\nalwaysApply: true\n---\n- Keep files under 300 lines\n",
                    ".claude/rules/t.md": "- Tests live next to the source file\n",
                    "node_modules/x/CLAUDE.md": "- should not be read at all\n"})
        self.assertEqual(sorted(r["tool"] for r in res["files"]),
                         ["agents", "claude", "claude", "copilot", "cursor", "cursor", "gemini", "windsurf"])

    def test_load_modes(self):
        res = scan({"CLAUDE.md": "- root rule for the project\n", "api/CLAUDE.md": "- nested rule for the api\n",
                    ".cursor/rules/a.mdc": "---\nglobs: src/**\n---\n- only for src files here\n",
                    ".claude/rules/p.md": "---\npaths: src/**\n---\n- scoped rule for src\n"})
        modes = {os.path.relpath(r["file"], res["roots"][0]): r["load"] for r in res["files"]}
        self.assertEqual(modes["CLAUDE.md"], "every turn")
        self.assertEqual(modes[os.path.join("api", "CLAUDE.md")], "on demand")
        self.assertEqual(modes[os.path.join(".cursor", "rules", "a.mdc")], "on demand")
        self.assertEqual(modes[os.path.join(".claude", "rules", "p.md")], "on demand")

    def test_tokens_are_chars_over_4_and_comments_free(self):
        res = scan({"CLAUDE.md": "<!-- maintainer note, stripped -->\n" + "x" * 400})
        self.assertEqual(res["files"][0]["tokens"], 100)

    def test_nothing_found_exit_2(self):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(dm.main([d]), 2)


class Imports(unittest.TestCase):
    def test_import_resolved_relative_and_counted(self):
        res = scan({"CLAUDE.md": "See @docs/style.md for style.\n", "docs/style.md": "y" * 800})
        f = res["files"][0]
        self.assertEqual(f["imported_tokens"], 200)
        self.assertEqual(res["every_turn_tokens"]["claude"], f["tokens"] + 200)

    def test_import_in_code_span_or_fence_ignored(self):
        res = scan({"CLAUDE.md": "Literal `@docs/x.md` here.\n```\n@docs/y.md\n```\n"})
        self.assertEqual(res["files"][0]["imports"], [])
        self.assertNotIn("dead-path", [f["kind"] for f in res["findings"] if "@docs" in f["msg"]])

    def test_missing_import_is_dead(self):
        self.assertEqual(kinds({"CLAUDE.md": "Load @missing.md now.\n"}, "dead-path"), 1)

    def test_cycle_detected(self):
        res = scan({"CLAUDE.md": "@a.md\n", "a.md": "@b.md\n", "b.md": "@a.md\n"})
        self.assertIn("import-cycle", [f["kind"] for f in res["findings"]])

    def test_depth_limit(self):
        files = {"CLAUDE.md": "@d1.md\n"}
        for i in range(1, 7):
            files[f"d{i}.md"] = f"@d{i + 1}.md\n"
        files["d7.md"] = "end"
        msgs = [f["msg"] for f in scan(files)["findings"]]
        self.assertTrue(any("hops deep" in m for m in msgs))

    def test_external_import_not_read_without_user(self):
        res = scan({"CLAUDE.md": "@~/somewhere/private.md\n"})
        self.assertEqual(res["files"][0]["imports"], [])
        self.assertTrue(any(f.get("external") for f in res["findings"]))

    def test_email_and_scoped_package_are_not_imports(self):
        self.assertEqual(dm.imports_in("mail me@example.com, install @types/node\n"), [])


class DeadPaths(unittest.TestCase):
    def test_backticked_path(self):
        self.assertEqual(kinds({"CLAUDE.md": "- Handlers live in `src/routes/index.ts`\n"}, "dead-path"), 1)
        self.assertEqual(kinds({"CLAUDE.md": "- Handlers live in `src/routes/index.ts`\n", "src/routes/index.ts": ""}, "dead-path"), 0)

    def test_placeholders_and_create_lines_skipped(self):
        self.assertEqual(kinds({"CLAUDE.md": "- Put it in `path/to/file.ts`\n- Use `src/*.ts` globs\n"
                                             "- Create `out/report.md` when done\n- See `https://x.dev/a.md`\n"}, "dead-path"), 0)

    def test_alternatives_and_git_refs_skipped(self):
        self.assertEqual(kinds({"CLAUDE.md": "- Set it in `pages/_document.tsx` or `app/layout.tsx`\n- Push to `origin/develop` only\n",
                                "app/layout.tsx": ""}, "dead-path"), 0)
        self.assertEqual(kinds({"CLAUDE.md": "- Edit `app/missing.tsx` and `app/layout.tsx`\n", "app/layout.tsx": ""}, "dead-path"), 1)

    def test_path_relative_to_src_resolves(self):
        self.assertEqual(kinds({"CLAUDE.md": "- Modules live in `modules/billing`\n", "src/modules/billing/x.ts": ""}, "dead-path"), 0)

    def test_package_json_scripts(self):
        base = {"package.json": {"scripts": {"test": "vitest", "lint": "eslint ."}}}
        self.assertEqual(kinds(dict(base, **{"CLAUDE.md": "- Run `npm run build` before pushing\n"}), "dead-path"), 1)
        self.assertEqual(kinds(dict(base, **{"CLAUDE.md": "- Run `pnpm lint` and `npm test`, `pnpm install` first\n"}), "dead-path"), 0)

    def test_no_package_json_no_flag(self):
        self.assertEqual(kinds({"CLAUDE.md": "- Run `npm run build` first\n"}, "dead-path"), 0)

    def test_make_targets(self):
        mk = {"Makefile": "test:\n\tpytest\nlint: fmt\n\truff .\n"}
        self.assertEqual(kinds(dict(mk, **{"CLAUDE.md": "- Run `make deploy` to ship\n"}), "dead-path"), 1)
        self.assertEqual(kinds(dict(mk, **{"CLAUDE.md": "- Run `make test` and `make lint`\n"}), "dead-path"), 0)


class RuleChecks(unittest.TestCase):
    def test_duplicate_both_sides(self):
        self.assertEqual(kinds({"CLAUDE.md": "- Run the unit tests before every commit you make\n## X\n"
                                             "- Run the unit tests before every commit\n"}, "duplicate"), 1)
        self.assertEqual(kinds({"CLAUDE.md": "- Run the unit tests before every commit\n- Deploy only from the main branch\n"},
                               "duplicate"), 0)

    def test_cross_tool_duplicate_is_low_confidence(self):
        res = scan({"CLAUDE.md": "- Run the unit tests before every commit\n", "AGENTS.md": "- Run the unit tests before every commit\n"})
        d = [f for f in res["findings"] if f["kind"] == "duplicate"]
        self.assertEqual([f["confidence"] for f in d], ["low"])

    def test_contradiction_package_manager(self):
        self.assertEqual(kinds({"CLAUDE.md": "- Use npm for installing packages\n- Always use pnpm for dependencies\n"}, "contradiction"), 1)
        self.assertEqual(kinds({"CLAUDE.md": "- Use pnpm for installing packages\n- Never use npm or yarn here\n"}, "contradiction"), 0)

    def test_contradiction_polarity_and_indent(self):
        self.assertEqual(kinds({"CLAUDE.md": "- Always add type hints to functions\n- Never add type hints to functions\n"}, "contradiction"), 1)
        self.assertEqual(kinds({"CLAUDE.md": "- Indent with tabs in Go code\n- Use 4-space indentation everywhere\n"}, "contradiction"), 1)
        self.assertEqual(kinds({"CLAUDE.md": "- Indent with 2 spaces, no tabs\n- Always add type hints\n"}, "contradiction"), 0)

    def test_vague_both_sides(self):
        self.assertEqual(kinds({"CLAUDE.md": "- Write clean code\n- Follow best practices always\n"}, "vague"), 2)
        self.assertEqual(kinds({"CLAUDE.md": "- Follow best practices in `docs/style.md`\n", "docs/style.md": ""}, "vague"), 0)

    def test_default_behaviour(self):
        self.assertEqual(kinds({"CLAUDE.md": "- You are an expert senior engineer\n- Think step by step\n"}, "default-behaviour"), 2)
        self.assertEqual(kinds({"CLAUDE.md": "- Think about migrations in `db/` first\n", "db/x": ""}, "default-behaviour"), 0)

    def test_shouting(self):
        loud = "".join(f"- IMPORTANT: rule number {i} MUST hold\n" for i in range(6))
        self.assertEqual(kinds({"CLAUDE.md": loud}, "shouting"), 1)
        self.assertEqual(kinds({"CLAUDE.md": "- IMPORTANT: never push to main\n- Use the API client\n"}, "shouting"), 0)

    def test_stale_version(self):
        pj = {"package.json": {"dependencies": {"react": "^19.0.0", "next": "15.1.0"}}}
        self.assertEqual(kinds(dict(pj, **{"CLAUDE.md": "- This is a React 17 app\n"}), "stale-version"), 1)
        self.assertEqual(kinds(dict(pj, **{"CLAUDE.md": "- React 19 and Next.js 15 app; migrated from React 17\n"}), "stale-version"), 0)
        self.assertEqual(kinds({"CLAUDE.md": "- This is a React 17 app\n"}, "stale-version"), 0)  # no manifest, no claim

    def test_too_long(self):
        self.assertEqual(kinds({"CLAUDE.md": "- rule line that is fine\n" * 201}, "too-long"), 1)
        self.assertEqual(kinds({"CLAUDE.md": "- rule line that is fine\n" * 50}, "too-long"), 0)

    def test_orphan_mdc(self):
        self.assertEqual(kinds({".cursor/rules/x.mdc": "---\nalwaysApply: false\n---\n- some rule that never loads\n"}, "orphan-file"), 1)
        self.assertEqual(kinds({".cursor/rules/x.mdc": "---\ndescription: API rules\n---\n- some rule for the API\n"}, "orphan-file"), 0)


class Secrets(unittest.TestCase):
    def test_secret_masked_in_text_and_json(self):
        key = "AKIA" + "QX7Z" * 4
        token = "gh" + "p_" + "a1B2" * 9
        r = Repo({"CLAUDE.md": f"- deploy key {key}\n- GITHUB_TOKEN={token}\n"})
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                dm.main([r.root])
            jbuf = io.StringIO()
            with contextlib.redirect_stdout(jbuf):
                dm.main([r.root, "--json"])
        finally:
            r.close()
        for out in (buf.getvalue(), jbuf.getvalue()):
            self.assertIn("secret", out)
            self.assertNotIn(key, out)
            self.assertNotIn(token, out)
            self.assertIn("AKIA****", out)

    def test_secret_never_echoed_by_other_findings(self):
        key = "sk-" + "Zq9" * 10
        r = Repo({"CLAUDE.md": f"- Write clean code `config/{key}/x.json`\n- Always use the key {key} for calls\n"
                               f"- Never use the key {key} for calls\n- See `API_KEY={key}/v1`\n"})
        try:
            outs = []
            for extra in ([], ["--json"]):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    dm.main([r.root] + extra)
                outs.append(buf.getvalue())
        finally:
            r.close()
        for out in outs:
            self.assertNotIn(key, out)
            self.assertNotIn(key[:12], out)

    def test_placeholders_not_secrets(self):
        self.assertEqual(dm.find_secrets("API_KEY=${API_KEY}\nTOKEN=<your-token>\npostgres://user:password@localhost/db\n"), [])


class ScoreCompareCli(unittest.TestCase):
    def test_score_bounds(self):
        self.assertEqual(dm.score([], 0), 100)
        many = [dm.F(k, "x", 1, "m", "high") for k in dm.WEIGHT for _ in range(20)]
        self.assertEqual(dm.score(many, 10 ** 6), 0)
        self.assertLess(dm.score([dm.F("vague", "x", 1, "m", "medium")], 0), 100)

    def test_compare_and_svg(self):
        old = Repo({"CLAUDE.md": "- Write clean code\n" + "- a real rule about `make test` usage\n" * 60})
        new = Repo({"CLAUDE.md": "- a real rule about make test usage\n"})
        svg = os.path.join(new.root, "card.svg")
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
                rc = dm.main([new.root, "--compare", old.root, "--json", "--svg", svg])
            data = json.loads(buf.getvalue())
            root = ET.parse(svg).getroot()
            self.assertEqual(rc, 0)
            self.assertLess(data["compare"]["after_tokens"], data["compare"]["before_tokens"])
            self.assertLess(data["compare"]["saved_pct"], 0)
            self.assertTrue(root.tag.endswith("svg"))
            self.assertIn("agent-skills", dm.read(svg))
        finally:
            old.close()
            new.close()

    def test_compare_backup_beside_original_matches_plain_run(self):
        r = Repo({"CLAUDE.md": "- See `src/app.ts` first\n@docs/x.md\n", "src/app.ts": "", "docs/x.md": "z" * 400})
        try:
            before = r.run()
            import shutil
            shutil.copy(os.path.join(r.root, "CLAUDE.md"), os.path.join(r.root, "CLAUDE.md.orig"))
            old = dm.analyse([os.path.join(r.root, "CLAUDE.md.orig")])
            self.assertEqual(len(r.run()["files"]), 1)  # the backup is not picked up by a folder scan
        finally:
            r.close()
        self.assertEqual(old["heaviest_every_turn"], before["heaviest_every_turn"])
        self.assertEqual(old["score"], before["score"])

    def test_svg_no_credit_light(self):
        r = Repo({"CLAUDE.md": "- one rule <with> & odd chars\n"})
        svg = os.path.join(r.root, "c.svg")
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                dm.main([r.root, "--svg", svg, "--no-credit", "--theme", "light"])
            ET.parse(svg)
            self.assertNotIn("agent-skills", dm.read(svg))
        finally:
            r.close()

    def test_cli_exit_codes(self):
        r = Repo({"CLAUDE.md": "- Write clean code\n- Be careful\n"})
        try:
            run = lambda *a: subprocess.run([sys.executable, SCRIPT, *a], capture_output=True, text=True)
            self.assertEqual(run(r.root).returncode, 0)
            self.assertEqual(run(r.root, "--fail-below", "100").returncode, 1)
            self.assertEqual(run(r.root, "--fail-below", "10").returncode, 0)
            with tempfile.TemporaryDirectory() as empty:
                self.assertEqual(run(empty).returncode, 2)
        finally:
            r.close()

    def test_user_flag_reads_only_fake_home(self):
        with tempfile.TemporaryDirectory() as home:
            os.makedirs(os.path.join(home, ".claude", "rules"))
            with open(os.path.join(home, ".claude", "CLAUDE.md"), "w") as f:
                f.write("- personal rule about commits\n")
            with open(os.path.join(home, ".claude", "rules", "x.md"), "w") as f:
                f.write("- personal scoped rule\n")
            r = Repo({"CLAUDE.md": "- project rule about tests\n"})
            old = os.environ.get("HOME")
            os.environ["HOME"] = home
            try:
                without = len(dm.analyse([r.root])["files"])
                with_user = dm.analyse([r.root], use_user=True)
            finally:
                os.environ["HOME"] = old
                r.close()
            self.assertEqual(without, 1)
            self.assertEqual(len(with_user["files"]), 3)
            self.assertTrue(all(f["load"] == "every turn" for f in with_user["files"]))

    def test_separate_git_projects_not_compared(self):
        rule = "- Run the unit tests before every commit\n"
        r = Repo({"a/.git/HEAD": "", "a/CLAUDE.md": rule, "b/.git/HEAD": "", "b/CLAUDE.md": rule, "c/CLAUDE.md": rule, "c/AGENTS.md": rule})
        try:
            res = r.run()
        finally:
            r.close()
        self.assertEqual([f["kind"] for f in res["findings"]].count("duplicate"), 1)  # only inside c/ (no .git: same scan root)
        self.assertEqual({f["load"] for f in res["files"] if "/a/" in f["file"] or "/b/" in f["file"]}, {"every turn"})

    def test_symlinked_agents_counted_once(self):
        r = Repo({"AGENTS.md": "- shared rule for every tool\n"})
        try:
            os.symlink("AGENTS.md", os.path.join(r.root, "CLAUDE.md"))
            self.assertEqual(len(r.run()["files"]), 1)
        finally:
            r.close()


if __name__ == "__main__":
    unittest.main()
