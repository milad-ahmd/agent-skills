#!/usr/bin/env python3
"""Tests for shell_wrapped.py (stdlib unittest, no network).

Run: python3 -m unittest discover -s skills/shell-wrapped/scripts -p 'test_*.py'
Every test writes a synthetic history to a temp dir and passes --file, so the real history of the
machine running the tests is never read. Time is pinned to UTC. Fake secrets are built by
concatenation so no token-shaped literal sits in the repo.
"""
import datetime as dt
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import shell_wrapped as sw  # noqa: E402

sw.TZ = dt.timezone.utc


def ts(iso):
    return int(dt.datetime.fromisoformat(iso + "+00:00").timestamp())


# One fake value per secret type: (label, line, the secret part that must vanish)
SECRETS = [
    ("aws", "aws s3 ls --profile x " + "AKIA" + "ABCDEFGHIJKLMNOP", "AKIA" + "ABCDEFGHIJKLMNOP"),
    ("ghp", "gh auth login --with " + "ghp_" + "a1" * 18, "ghp_" + "a1" * 18),
    ("github_pat", "echo " + "github_pat_" + "11AB" * 8, "github_pat_" + "11AB" * 8),
    ("sk", "curl api.example.com -d " + "sk-" + "proj" + "Xy9" * 8, "sk-" + "proj" + "Xy9" * 8),
    ("slack", "notify " + "xoxb-" + "1234-5678-" + "abcd" * 4, "xoxb-" + "1234-5678-" + "abcd" * 4),
    ("jwt", "http GET api " + "eyJ" + "hbGciOiJIUzI1NiJ9" + ".eyJzdWIiOiIxMjM0In0" + ".sig" + "nat" * 6,
     "hbGciOiJIUzI1NiJ9"),
    ("hex", "deploy --build " + "deadbeef" * 5, "deadbeef" * 5),
    ("base64", "decode " + "QmFzZTY0" * 4 + "9x==", "QmFzZTY0" * 4),
    ("env", "export OPENAI_API_KEY=" + "plainsecretvalue", "plainsecretvalue"),
    ("env-quoted", 'export DB_PASS="hunter2 with spaces"', "hunter2 with spaces"),
    ("prefix-env", "STRIPE_KEY=" + "verysecret42" + " node server.js", "verysecret42"),
    ("password-flag", "psql --password " + "Tr0ub4dor" + " -h db", "Tr0ub4dor"),
    ("token-eq", "vault login --token=" + "s.abcdefgh", "s.abcdefgh"),
    ("secret-flag", "app --secret " + "mysecretthing", "mysecretthing"),
    ("mysql-p", "mysql -u root -p" + "Sup3rS3cret" + " shop", "Sup3rS3cret"),
    ("url", "git clone https://alice:" + "pa55word" + "@git.example.com/r.git", "pa55word"),
    ("auth-header", "curl -H 'Authorization: Bearer " + "opaquetok3n" + "' https://api.example.com",
     "opaquetok3n"),
    ("private-key", "echo '" + "-----BEGIN " + "OPENSSH PRIVATE" + " KEY-----" + " b3BlbnNzaC1rZXktdjE'",
     "b3BlbnNzaC1rZXktdjE"),
    ("api-key-header", "curl -H 'X-Api-Key: " + "k3yvalue" + "' https://api.example.com", "k3yvalue"),
]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def write(self, body, name="zsh_history"):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as fh:
            fh.write(body if isinstance(body, bytes) else body.encode("utf-8"))
        return path

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = sw.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def stats(self, path, *args):
        code, out, err = self.run_main("--file", path, "--json", *args)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def names(self, s):
        return {c["command"]: c["count"] for c in s["top_commands"]}


def zext(*cmds, start="2026-03-01T10:00:00"):
    t = ts(start)
    return "".join(": %d:0;%s\n" % (t + i * 60, c) for i, c in enumerate(cmds))


class TestFormats(Base):
    def test_zsh_extended(self):
        fmt, got = sw.read_history(self.write(zext("git status", "ls -la")))
        self.assertEqual(fmt, "zsh")
        self.assertEqual([c for _, c, _ in got], ["git status", "ls -la"])
        self.assertEqual(got[0][0], ts("2026-03-01T10:00:00"))

    def test_zsh_extended_multiline(self):
        body = ": %d:0;docker run \\\n  -it \\\n  alpine\n: %d:0;ls\n" % (ts("2026-03-01T10:00:00"), ts("2026-03-01T10:01:00"))
        _, got = sw.read_history(self.write(body))
        self.assertEqual(len(got), 2)
        self.assertEqual(got[0][1], "docker run \n  -it \n  alpine")

    def test_zsh_plain_multiline(self):
        _, got = sw.read_history(self.write("echo one \\\n two\nls\n", name=".zsh_history"))
        self.assertEqual([c for _, c, _ in got], ["echo one \n two", "ls"])
        self.assertIsNone(got[0][0])

    def test_bash_with_and_without_timestamps(self):
        body = "#%d\ngit push\nls\n#%d\nmake\n" % (ts("2026-01-02T03:00:00"), ts("2026-01-02T04:00:00"))
        fmt, got = sw.read_history(self.write(body, ".bash_history"))
        self.assertEqual(fmt, "bash")
        self.assertEqual([(t is not None, c) for t, c, _ in got], [(True, "git push\nls"), (True, "make")])
        _, plain = sw.read_history(self.write("ls\n#not a timestamp\ncd ..\n#%d\npwd\n" % ts("2026-01-03T00:00:00"), ".bash_history"))
        self.assertEqual([t is None for t, _, _ in plain], [True, True, True, False])

    def test_fish(self):
        body = ("- cmd: git commit -m hi\n  when: %d\n  paths:\n    - foo.txt\n"
                "- cmd: echo a\\nb \\\\ c\n  when: %d\n" % (ts("2026-05-05T22:00:00"), ts("2026-05-05T23:00:00")))
        fmt, got = sw.read_history(self.write(body, "fish_history"))
        self.assertEqual(fmt, "fish")
        self.assertEqual([c for _, c, _ in got], ["git commit -m hi", "echo a\nb \\ c"])
        self.assertEqual(got[1][0], ts("2026-05-05T23:00:00"))

    def test_zsh_metafied_bytes(self):
        dash = "—".encode()  # e2 80 94: 0x94 is metafied
        meta = bytes(b for x in dash for b in ((0x83, x ^ 0x20) if 0x83 <= x <= 0xa2 else (x,)))
        _, got = sw.read_history(self.write(b": 1767261600:0;echo " + meta + b"\n: 1767261601:0;ls \x83\n"))
        self.assertEqual(got[0][1], "echo —")
        self.assertEqual(len(got), 2)  # a dangling meta byte does not crash

    def test_default_files_prefers_shell(self):
        home = self.tmp
        for n in (".zsh_history", ".bash_history"):
            self.write("ls\n", n)
        env = {"HOME": home, "SHELL": "/bin/bash"}
        self.assertEqual(sw.default_files(env), [os.path.join(home, ".bash_history")])
        self.assertEqual(len(sw.default_files({"HOME": home, "SHELL": "/bin/tcsh"})), 2)
        self.assertEqual(sw.default_files({"HOME": home, "HISTFILE": "~/h"}), [os.path.expanduser("~/h")])


class TestStats(Base):
    def test_sudo_pipelines_and_prefixes(self):
        s = self.stats(self.write(zext("sudo apt update", "cat a | grep x | sort", "ls 2>&1 | less",
                                       "echo 'a|b' && make", "FOO=1 BAR=2 npm test", "time sudo -E make")))
        n = self.names(s)
        self.assertEqual(s["sudo"], 2)
        self.assertEqual(n["make"], 2)
        for c in ("apt", "cat", "grep", "sort", "ls", "less", "echo", "npm"):
            self.assertEqual(n[c], 1, c)
        self.assertNotIn("1", n)
        self.assertNotIn("b'", n)
        self.assertNotIn("sudo", n)
        self.assertEqual(s["pipeline_stages"], 10)

    def test_git_subcommands(self):
        s = self.stats(self.write(zext("git status", "git -C repo status", "git -c a.b=c commit -m x",
                                       "git --no-pager log", "/usr/bin/git push")))
        self.assertEqual(s["git_subcommands"][0], {"subcommand": "status", "count": 2})
        self.assertEqual({g["subcommand"] for g in s["git_subcommands"]}, {"status", "commit", "log", "push"})
        self.assertEqual(self.names(s)["git"], 5)

    def test_rm_rf_variants(self):
        s = self.stats(self.write(zext("rm -rf build", "rm -fr x", "rm -r -f y", "sudo rm -Rf /tmp/z",
                                       "rm --recursive --force w", "rm -r keep", "rm -f one")))
        self.assertEqual(s["rm_rf"], 5)

    def test_typos_known_and_heuristic(self):
        cmds = ["git status"] * 10 + ["docker ps"] * 10 + ["gti status", "sl", "cd..", "dockr ps", "dc"]
        s = self.stats(self.write(zext(*cmds)))
        typed = {t["typed"]: t for t in s["typos"]}
        self.assertEqual(typed["gti"]["meant"], "git")
        self.assertEqual(typed["cd.."]["why"], "known typo")
        self.assertEqual(typed["dockr"]["meant"], "docker")
        self.assertIn("heuristic", typed["dockr"]["why"])
        self.assertNotIn("dc", typed)  # a real command, not a typo
        self.assertEqual(s["typo_count"], 4)

    def test_time_stats(self):
        body = zext("ls", start="2026-03-02T01:00:00") + zext("ls", "pwd", start="2026-03-03T14:00:00")
        s = self.stats(self.write(body))  # 2026-03-02 is a Monday
        self.assertEqual(s["after_midnight_pct"], 33.3)
        self.assertEqual(s["busiest_hour"], 14)
        self.assertEqual(s["busiest_weekday"], "Tue")
        self.assertEqual(s["hours"][1], 1)
        self.assertEqual(s["notes"], [])

    def test_no_timestamps_hides_time_and_year(self):
        path = self.write("ls\ngit status\n", ".bash_history")
        s = self.stats(path, "--year", "2026")
        self.assertNotIn("hours", s)
        self.assertIsNone(s["year"])
        self.assertTrue(any("--year 2026 cannot be applied" in n for n in s["notes"]))
        self.assertTrue(any("time-of-day stats are hidden" in n for n in s["notes"]))
        code, out, _ = self.run_main("--file", path)
        self.assertIn("time-of-day stats are hidden", out)

    def test_year_filter(self):
        body = zext("ls", start="2025-12-31T23:00:00") + zext("pwd", "make", start="2026-01-01T00:30:00")
        s = self.stats(self.write(body), "--year", "2026")
        self.assertEqual(s["commands"], 2)
        self.assertEqual(s["year"], 2026)
        code, _, err = self.run_main("--file", self.write(body), "--year", "2024")
        self.assertEqual(code, 2)

    def test_favourite_flag_and_longest(self):
        s = self.stats(self.write(zext("ls -la", "ls -la /tmp", "git log --oneline", "mysql -pS3cr3t",
                                       "git log --format=%H")))
        self.assertEqual(s["favourite_flag"], {"flag": "-la", "count": 2})
        self.assertEqual(s["longest_command_chars"], len("git log --format=%H"))

    def test_pasted_token_and_paths_never_names(self):
        tok = "Ab3" * 8
        s = self.stats(self.write(zext(tok, "/Users/someone/client-x/run.sh", "./deploy.sh")))
        n = self.names(s)
        self.assertNotIn(tok, json.dumps(s))
        self.assertIn("run.sh", n)
        self.assertNotIn("client-x", json.dumps(s))
        self.assertEqual(sw.safe_name("ghp_" + "x1" * 18), "(other)")


class TestArchetype(unittest.TestCase):
    def arch(self, names, **over):
        s = {"pipeline_stages": sum(names.values()), "commands": 100, "vim_quits_in_shell": 0, "sudo": 0,
             "typo_count": 0}
        s.update(over)
        return sw.archetype(s, Counter(names))["name"]

    def test_rules(self):
        self.assertEqual(self.arch({"ls": 100}, vim_quits_in_shell=2), "The Vim Prisoner")
        self.assertEqual(self.arch({"ls": 5}, commands=5), "The Fresh Shell")
        self.assertEqual(self.arch({"git": 30, "vim": 70}), "The Git Goblin")
        self.assertEqual(self.arch({"docker": 20, "vim": 80}), "The Container Captain")
        self.assertEqual(self.arch({"vim": 100}, after_midnight_pct=25.0), "The Midnight Hacker")
        self.assertEqual(self.arch({"vim": 100}, sudo=15), "The Root Wrangler")
        self.assertEqual(self.arch({"npm": 30, "vim": 70}), "The Package Juggler")
        self.assertEqual(self.arch({"cd": 40, "vim": 60}), "The Wanderer")
        self.assertEqual(self.arch({"vim": 100}, typo_count=5), "The Speed Typist")
        self.assertEqual(self.arch({"vim": 100}), "The Steady Operator")

    def test_vim_quit_detected_from_history(self):
        s = sw.compute([(None, ":wq", 3), (None, "ls", 2)])
        self.assertEqual(s["vim_quits_in_shell"], 1)
        self.assertIn(":wq", s["archetype"]["rule"])


class TestRedaction(Base):
    def test_redact_each_type(self):
        for label, line, secret in SECRETS:
            with self.subTest(label):
                out = sw.redact(line)
                self.assertNotIn(secret, out)
                self.assertIn("[REDACTED]", out)
        self.assertEqual(sw.redact("git status"), "git status")
        self.assertEqual(sw.redact("ls /Users/someone/Documents/Projects/agent"), "ls /Users/someone/Documents/Projects/agent")

    def test_no_secret_in_any_output(self):
        path = self.write(zext(*[l for _, l, _ in SECRETS]))
        svg = os.path.join(self.tmp, "card.svg")
        outputs = []
        for args in (["--show-lines"], ["--json", "--show-lines"], ["--md"], ["--svg", svg]):
            code, out, err = self.run_main("--file", path, *args)
            self.assertEqual(code, 0, err)
            outputs.append(out)
        with open(svg, encoding="utf-8") as fh:
            outputs.append(fh.read())
        for label, _, secret in SECRETS:
            for out in outputs:
                self.assertNotIn(secret, out, label)
        self.assertIn("[REDACTED]", outputs[0])  # lines shown, redacted

    def test_card_and_md_have_names_not_lines(self):
        path = self.write(zext("git commit -m 'fix billing for acme corp'", "ls /srv/acme"))
        svg = os.path.join(self.tmp, "c.svg")
        _, md, _ = self.run_main("--file", path, "--md", "--svg", svg)
        _, js, _ = self.run_main("--file", path, "--json")
        with open(svg, encoding="utf-8") as fh:
            card = fh.read()
        for out in (md, card, js):
            self.assertNotIn("acme", out)
        self.assertNotIn("lines", json.loads(js))

    def test_no_network_imports(self):
        with open(os.path.join(HERE, "shell_wrapped.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIsNone(re.search(r"^\s*(import|from)\s+(urllib|socket|http|requests|ssl)\b", src, re.M))


class TestCli(Base):
    def test_svg_themes_and_credit(self):
        path = self.write(zext("git status", "ls"))
        svg = os.path.join(self.tmp, "card.svg")
        for theme, bg in (("dark", "#0d1117"), ("light", "#f6f8fa")):
            code, out, _ = self.run_main("--file", path, "--svg", svg, "--theme", theme)
            self.assertEqual(code, 0)
            with open(svg, encoding="utf-8") as fh:
                card = fh.read()
            root = ET.fromstring(card)
            self.assertEqual((root.get("width"), root.get("height")), ("1200", "630"))
            self.assertIn(bg, card)
            self.assertIn("milad-ahmd/agent-skills", card)
        self.run_main("--file", path, "--svg", svg, "--no-credit")
        with open(svg, encoding="utf-8") as fh:
            self.assertNotIn("milad-ahmd/agent-skills", fh.read())

    def test_svg_escapes_and_untimed_card(self):
        path = self.write("a&b\nls\n", ".bash_history")
        svg = os.path.join(self.tmp, "card.svg")
        code, _, _ = self.run_main("--file", path, "--svg", svg)
        self.assertEqual(code, 0)
        with open(svg, encoding="utf-8") as fh:
            card = fh.read()
        ET.fromstring(card)
        self.assertIn("WHOLE HISTORY", card)
        self.assertIn("no timestamps", card)

    def test_exit_codes(self):
        self.assertEqual(self.run_main("--file", self.write("\n\n", ".bash_history"))[0], 2)
        self.assertEqual(self.run_main("--file", os.path.join(self.tmp, "missing"))[0], 1)
        path = self.write("ls\n", ".bash_history")
        self.assertEqual(self.run_main("--file", path, "--svg", os.path.join(self.tmp, "no", "dir", "c.svg"))[0], 1)
        old = dict(os.environ)
        try:
            os.environ.pop("HISTFILE", None)
            os.environ.update(HOME=os.path.join(self.tmp, "emptyhome"), SHELL="/bin/zsh")
            os.environ.pop("XDG_DATA_HOME", None)
            code, _, err = self.run_main()
        finally:
            os.environ.clear()
            os.environ.update(old)
        self.assertEqual(code, 2)
        self.assertIn("--file", err)

    def test_text_report_lists_source(self):
        path = self.write(zext("git push", "git push", "ls"))
        code, out, _ = self.run_main("--file", path)
        self.assertEqual(code, 0)
        self.assertIn("(zsh, 3 commands)", out)
        self.assertIn("git            push 2", out)


if __name__ == "__main__":
    unittest.main()
