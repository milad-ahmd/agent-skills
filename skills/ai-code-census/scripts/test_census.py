#!/usr/bin/env python3
"""Tests for census.py (stdlib unittest, no network).

Run: python3 -m unittest discover -s skills/ai-code-census/scripts -p 'test_*.py'
Each test builds a throwaway git repo where commits carry known authors, committers and trailers, then
checks classification, the three shares, blame, exclusions, the month trend, privacy and the CLI.
Git runs with an empty global config so the user's settings never leak in.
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

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import census  # noqa: E402

census.GIT_ENV.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")  # keep user config out
ENV = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", LC_ALL="C",
           GIT_AUTHOR_NAME="Ada Tester", GIT_AUTHOR_EMAIL="ada@example.com",
           GIT_COMMITTER_NAME="Ada Tester", GIT_COMMITTER_EMAIL="ada@example.com")
for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
    ENV.pop(k, None)

ADA = ("Ada Tester", "ada@example.com")
CLAUDE = "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"


def lines(n, tag):
    return "".join("%s %d\n" % (tag, i) for i in range(n))


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def cls(message, author=ADA, committer=None):
    return census.classify(author, committer or author, message)


class Repo:
    def __init__(self, root):
        self.path = os.path.join(root, "repo")
        os.makedirs(self.path)
        self.git("init", "-q", "-b", "main")
        self.n = 0

    def git(self, *args, env=None):
        r = subprocess.run(["git", *args], cwd=self.path, env=env or ENV, capture_output=True, text=True)
        if r.returncode:
            raise AssertionError("git %s: %s" % (" ".join(args), r.stderr))
        return r.stdout.strip()

    def commit(self, files, msg="change", author=ADA, committer=None, when=None):
        self.n += 1
        when = when or "2026-03-%02dT12:00:00+00:00" % min(self.n, 28)
        committer = committer or author
        for name, text in files.items():
            full = os.path.join(self.path, name)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb" if isinstance(text, bytes) else "w") as fh:
                fh.write(text)
        env = dict(ENV, GIT_AUTHOR_NAME=author[0], GIT_AUTHOR_EMAIL=author[1], GIT_COMMITTER_NAME=committer[0],
                   GIT_COMMITTER_EMAIL=committer[1], GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
        self.git("add", "-A", env=env)
        self.git("commit", "-q", "-m", msg, env=env)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = Repo(self.tmp)

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = census.main([self.repo.path, *args])
        return code, out.getvalue(), err.getvalue()

    def stats(self, *args):
        code, out, _ = self.run_main("--json", *args)
        self.assertEqual(code, 0)
        return json.loads(out)


class Signals(unittest.TestCase):
    def tools(self, *a, **kw):
        kind, sig = cls(*a, **kw)
        return kind, sorted({(s["signal"], s["tool"]) for s in sig})

    def test_claude_trailer(self):
        self.assertEqual(self.tools("fix\n\n" + CLAUDE), ("ai", [("trailer", "Claude")]))

    def test_codex_cursor_aider_trailers(self):
        msg = ("x\n\nCo-authored-by: Codex <noreply@openai.com>\nCo-authored-by: Cursor <cursoragent@cursor.com>\n"
               "Co-authored-by: aider (gpt-5) <aider@aider.chat>")
        self.assertEqual(self.tools(msg)[1], [("trailer", "Aider"), ("trailer", "Codex"), ("trailer", "Cursor")])

    def test_bot_noreply_trailers(self):
        msg = ("x\n\nCo-Authored-By: Devin AI <158243242+devin-ai-integration[bot]@users.noreply.github.com>\n"
               "Co-authored-by: Copilot <175728472+Copilot@users.noreply.github.com>")
        self.assertEqual(self.tools(msg)[1], [("trailer", "Copilot"), ("trailer", "Devin")])

    def test_product_name_trailers(self):
        msg = "x\n\nCo-authored-by: Gemini <gemini@example.dev>\nCo-authored-by: Amazon Q <q@example.dev>"
        self.assertEqual(self.tools(msg)[1], [("trailer", "Amazon Q"), ("trailer", "Gemini")])

    def test_bot_author_without_trailer(self):
        bot = ("Copilot", "198982749+copilot-swe-agent[bot]@users.noreply.github.com")
        self.assertEqual(self.tools("Add tests\n\nCo-authored-by: Ada <ada@example.com>", author=bot),
                         ("ai", [("bot-account", "Copilot")]))
        jules = ("google-labs-jules[bot]", "161369871+google-labs-jules[bot]@users.noreply.github.com")
        self.assertEqual(self.tools("x", committer=jules)[1], [("bot-account", "Jules")])

    def test_tool_address_as_author(self):
        self.assertEqual(self.tools("x", author=("Cursor Agent", "cursoragent@cursor.com"))[1],
                         [("bot-account", "Cursor")])

    def test_aider_name_and_prefix(self):
        self.assertEqual(self.tools("x", author=("Ada Tester (aider)", "ada@example.com"))[1], [("aider-name", "Aider")])
        self.assertEqual(self.tools("aider: fix the parser")[1], [("message-marker", "Aider")])

    def test_message_markers(self):
        self.assertEqual(self.tools("x\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code)")[1],
                         [("message-marker", "Claude")])
        self.assertEqual(self.tools("x\n\nGenerated with Claude Code")[1], [("message-marker", "Claude")])
        self.assertEqual(self.tools("x\n\nAgent-Logs-Url: https://github.com/o/r/agents/1")[1],
                         [("message-marker", "Copilot")])

    def test_human_namesakes_and_vendor_staff_are_not_ai(self):
        for msg in ("x\n\nCo-authored-by: Claude Dupont <claude@example.fr>",
                    "x\n\nCo-authored-by: Jules Verne <jules@example.fr>",
                    "x\n\nCo-authored-by: Devin Smith <devin@example.com>",
                    "x\n\nCo-authored-by: Sam Researcher <sam@openai.com>",
                    "x\n\nCo-authored-by: Pat <pat@anthropic.com>",
                    "We generated with care. Claude reviewed the plan."):
            self.assertEqual(cls(msg), ("none", []), msg)
        self.assertEqual(cls("x", author=("Claude", "claude@example.com"))[0], "none")

    def test_automation_bots_are_not_ai(self):
        for who in (("dependabot[bot]", "49699333+dependabot[bot]@users.noreply.github.com"),
                    ("renovate[bot]", "29139614+renovate[bot]@users.noreply.github.com"),
                    ("github-actions[bot]", "41898282+github-actions[bot]@users.noreply.github.com")):
            self.assertEqual(cls("bump x", author=who), ("automation", []))

    def test_ai_wins_over_automation(self):
        bot = ("github-actions[bot]", "41898282+github-actions[bot]@users.noreply.github.com")
        self.assertEqual(cls("x\n\n" + CLAUDE, author=bot)[0], "ai")

    def test_signals_hold_no_names_or_emails(self):
        _, sig = cls("x\n\n" + CLAUDE, author=("Ada Tester (aider)", "ada@example.com"))
        self.assertNotIn("ada", json.dumps(sig).lower())


class Shares(Base):
    def build(self):
        r = self.repo
        r.commit({"a.py": lines(10, "human")}, when="2026-01-05T10:00:00+00:00")
        r.commit({"b.py": lines(30, "ai")}, msg="add b\n\n" + CLAUDE, when="2026-02-05T10:00:00+00:00")
        r.commit({"package-lock.json": lines(500, "lock"), "vendor/lib.js": lines(200, "v")},
                 msg="deps\n\n" + CLAUDE, when="2026-02-06T10:00:00+00:00")
        r.commit({"c.py": lines(10, "bot")}, msg="bump",
                 author=("dependabot[bot]", "49699333+dependabot[bot]@users.noreply.github.com"),
                 when="2026-04-05T10:00:00+00:00")

    def test_three_shares(self):
        self.build()
        s = self.stats()
        self.assertEqual((s["commits"]["total"], s["commits"]["ai"], s["commits"]["automation"]), (4, 2, 1))
        self.assertEqual(s["commits"]["ai_pct"], 50.0)
        self.assertEqual((s["lines_added"]["ai"], s["lines_added"]["total"]), (30, 50))
        self.assertEqual(s["headline"]["current_lines"], 50)
        self.assertEqual(s["headline"]["current_lines_ai_pct"], 60.0)
        self.assertEqual(s["current_lines"]["automation"], 10)

    def test_generated_and_vendored_files_are_excluded(self):
        self.build()
        s = self.stats()
        self.assertEqual(s["files_skipped"], 2)
        self.assertEqual(s["headline"]["files_blamed"], 3)

    def test_exclude_glob(self):
        self.build()
        self.assertEqual(self.stats("--exclude", "b.py")["headline"]["current_lines"], 20)

    def test_blame_follows_last_touch_and_ignores_whitespace(self):
        r = self.repo
        r.commit({"a.py": lines(10, "human")})
        r.commit({"a.py": lines(5, "human") + lines(5, "rewritten")}, msg="x\n\n" + CLAUDE)
        r.commit({"a.py": "".join("  " + ln + "\n" for ln in (lines(5, "human") + lines(5, "rewritten")).splitlines())})
        s = self.stats()
        self.assertEqual((s["headline"]["current_lines_ai"], s["headline"]["current_lines"]), (5, 10))

    def test_merge_commits_are_skipped_in_commit_share(self):
        r = self.repo
        r.commit({"a.py": lines(3, "a")})
        r.git("checkout", "-q", "-b", "feat")
        r.commit({"b.py": lines(3, "b")}, msg="b\n\n" + CLAUDE)
        r.git("checkout", "-q", "main")
        r.commit({"c.py": lines(3, "c")})
        r.git("merge", "-q", "--no-ff", "feat", "-m", "merge feat")
        s = self.stats()
        self.assertEqual((s["commits"]["total"], s["commits"]["merges_skipped"]), (3, 1))
        self.assertEqual(s["headline"]["current_lines_ai"], 3)

    def test_month_trend_and_first_ai_commit(self):
        self.build()
        s = self.stats()
        self.assertEqual(s["first_ai_commit"], "2026-02-05")
        self.assertEqual([(m["month"], m["ai"], m["commits"]) for m in s["months"]],
                         [("2026-01", 0, 1), ("2026-02", 2, 2), ("2026-03", 0, 0), ("2026-04", 0, 1)])

    def test_per_tool_breakdown(self):
        r = self.repo
        r.commit({"a.py": lines(10, "a")}, msg="a\n\n" + CLAUDE)
        r.commit({"b.py": lines(30, "b")}, msg="b\n\nCo-authored-by: Cursor <cursoragent@cursor.com>")
        tools = {t["tool"]: (t["commits"], t["current_lines"]) for t in self.stats()["tools"]}
        self.assertEqual(tools, {"Claude": (1, 10), "Cursor": (1, 30)})
        self.assertEqual(self.stats()["tools"][0]["tool"], "Cursor")

    def test_agent_accounts_are_not_counted_as_people(self):
        bot = ("Copilot", "198982749+copilot-swe-agent[bot]@users.noreply.github.com")
        self.repo.commit({"a.py": lines(3, "a")}, author=bot)
        self.repo.commit({"b.py": lines(3, "b")}, msg="b\n\n" + CLAUDE)
        s = self.stats()
        self.assertEqual((s["commits"]["ai"], s["people_with_ai_commits"]), (2, 1))

    def test_max_files_caps_and_says_so(self):
        self.build()
        s = self.stats("--max-files", "1")
        self.assertTrue(s["headline"]["capped"])
        self.assertEqual(s["headline"]["files_blamed"], 1)
        _, out, err = self.run_main("--max-files", "1")
        self.assertIn("of the 1 largest files scanned", out)
        self.assertIn("Capped:", out)
        self.assertIn("blaming 1 files", err)


class Privacy(Base):
    def setUp(self):
        super().setUp()
        self.repo.commit({"secret_client/billing.py": lines(10, "ai")},
                         msg="x\n\n" + CLAUDE, author=("Grace Hopper", "grace@navy.example"))

    def test_caveat_everywhere(self):
        svg = os.path.join(self.tmp, "card.svg")
        _, text, _ = self.run_main("--svg", svg)
        _, md, _ = self.run_main("--md")
        s = self.stats()
        for out in (text, md, read(svg), s["caveat"]):
            self.assertIn(census.CAVEAT, out)

    def test_no_names_emails_or_paths_by_default(self):
        svg = os.path.join(self.tmp, "card.svg")
        outs = [self.run_main(*a)[1] for a in (("--svg", svg), ("--md",), ("--json",))]
        outs.append(read(svg))
        for out in outs:
            for needle in ("Grace", "grace@", "navy", "secret_client", "billing"):
                self.assertNotIn(needle, out)
        self.assertEqual(self.stats()["people_with_ai_commits"], 1)

    def test_opt_in_flags(self):
        s = self.stats("--show-paths", "--show-authors")
        self.assertEqual(s["top_files"][0]["path"], "secret_client/billing.py")
        self.assertEqual(s["authors"], [{"name": "Grace Hopper", "ai_commits": 1}])
        self.assertNotIn("grace@", json.dumps(s))


class Cli(Base):
    def test_svg_parses_in_both_themes_and_credit_toggle(self):
        self.repo.commit({"a.py": lines(4, "a")}, msg="a\n\n" + CLAUDE)
        for theme in ("dark", "light"):
            svg = os.path.join(self.tmp, theme + ".svg")
            self.assertEqual(self.run_main("--svg", svg, "--theme", theme)[0], 0)
            root = ET.parse(svg).getroot()
            self.assertEqual((root.get("width"), root.get("height")), ("1200", "630"))
            self.assertIn(census.CREDIT, read(svg))
        bare = os.path.join(self.tmp, "bare.svg")
        self.run_main("--svg", bare, "--no-credit")
        self.assertNotIn(census.CREDIT, read(bare))

    def test_no_ai_repo_reports_zero(self):
        self.repo.commit({"a.py": lines(4, "a")})
        code, out, _ = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn("0% of the current lines", out)
        self.assertIn("no disclosed AI commits found", census.svg_card(self.stats()))

    def test_exit_2_not_a_repo_or_no_commits(self):
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        with redirect_stderr(io.StringIO()):
            self.assertEqual(census.main([plain]), 2)
        self.assertEqual(self.run_main()[0], 2)  # repo with no commits

    def test_exit_1_unwritable_svg(self):
        self.repo.commit({"a.py": "x\n"})
        self.assertEqual(self.run_main("--svg", os.path.join(self.tmp, "nope", "card.svg"))[0], 1)

    def test_script_runs_as_cli(self):
        self.repo.commit({"a.py": "x\n"}, msg="a\n\n" + CLAUDE)
        r = subprocess.run([sys.executable, os.path.join(HERE, "census.py"), self.repo.path, "--md"],
                           env=ENV, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("100% of the current lines", r.stdout)


if __name__ == "__main__":
    unittest.main()
