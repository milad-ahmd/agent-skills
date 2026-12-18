#!/usr/bin/env python3
"""Tests for confessions.py (stdlib unittest, no network).

Run: python3 -m unittest discover -s skills/code-confessions/scripts -p 'test_*.py'
Every sample is a small synthetic file written to a temp dir. Git tests build a throwaway repo with
backdated commits and are skipped when git is missing.
"""
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import confessions as cf  # noqa: E402

SCRIPT = os.path.join(HERE, "confessions.py")
NOW = dt.datetime(2026, 6, 1, tzinfo=dt.timezone.utc)


def cats(comment):
    """Categories the judge finds in one comment text (already extracted)."""
    j = cf.judge(cf.clean(comment))
    return sorted(j[1]) if j else []


def blocks(src, name):
    return [" ".join(t for _, t in run) for run in cf.comment_blocks(src, name)]


class TempDir(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def write(self, rel, text):
        full = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(text)

    def scan(self, **kw):
        return cf.find(self.root, now=NOW, **kw)

    def cli(self, *args):
        return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True,
                              env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))


class Patterns(unittest.TestCase):
    def test_each_category_has_a_hit(self):
        self.assertEqual(cats("Sorry about this function"), ["apology"])
        self.assertEqual(cats("I have no idea why this works"), ["bewildered"])
        self.assertEqual(cats("Do not touch this. Seriously."), ["warning"])
        self.assertEqual(cats("Here be dragons"), ["warning"])
        self.assertEqual(cats("please work please work"), ["prayer"])
        self.assertEqual(cats("WTF is this API doing"), ["despair"])
        self.assertEqual(cats("this shit is fragile"), ["profanity"])
        self.assertEqual(cats("ugly hack around the parser"), ["despair", "hack"])
        self.assertEqual(cats("I'll clean this up later, I promise"), ["temporary"])

    def test_more_phrasings(self):
        for text in ("why does this even work", "nobody knows what this flag does", "black magic below",
                     "fingers crossed", "dear god", "send help", "abandon all hope", "you have been warned",
                     "forgive me", "not proud of this one", "quick and dirty", "I know this is wrong",
                     "nobody will ever notice", "I don't know why the retry helps", "hours wasted here: 9"):
            self.assertTrue(cats(text), text)

    def test_innocent_words_do_not_count(self):
        for text in ("magic number for the PNG header", "use MagicMock for the client", "ImageMagick resize",
                     "handle touch events on mobile", "don't touch the DOM in render", "write a temporary file",
                     "create a temporary directory", "shell out to the scraper", "the class asserts input",
                     "hackathon demo mode", "Hello world", "prayer times API client", "shitake mushroom list",
                     "magic link login", "we don't know how many retries the caller wants", "the dark mode toggle",
                     "a hacker news client", "romaji: shita, ue", "some magic to bind the method",
                     "folded hands, prayer beads emoji", "better safe than sorry"):
            self.assertEqual(cats(text), [], text)

    def test_bare_markers_are_out_of_scope(self):
        for text in ("TODO: handle retries", "FIXME", "HACK: pin version", "XXX check this", "TODO(v2) refactor"):
            self.assertEqual(cats(text), [], text)
        self.assertEqual(cats("TODO: sorry, this is awful"), ["apology", "despair"])

    def test_weak_phrases_alone_stay_below_the_line(self):
        for text in ("this is fine.", "this is temporary", "ugly", "hacky", "callback hell"):
            j = cf.judge(cf.clean(text))
            self.assertLess(j[0], cf.MIN_SCORE, text)

    def test_quotes_urls_and_code_spans_are_scrubbed(self):
        self.assertEqual(cats('shows "Sorry, something went wrong" to the user'), [])
        self.assertEqual(cats("renders `sorry` as the fallback copy"), [])
        self.assertEqual(cats("see https://example.com/sorry-page"), [])
        self.assertEqual(cats("“Sorry!” banner text"), [])

    def test_every_pattern_compiles_into_a_known_category(self):
        for c, w, rx in cf.PATTERNS:
            self.assertIn(c, cf.CATEGORIES)
            self.assertGreater(w, 0)


class Comments(unittest.TestCase):
    def test_strings_are_not_comments(self):
        self.assertEqual(blocks('msg = "sorry, no idea why"\n', "a.py"), [])
        self.assertEqual(blocks("const m = 'sorry // not a comment';\n", "a.js"), [])
        self.assertEqual(blocks('print("# sorry")\n', "a.py"), [])

    def test_comment_syntaxes(self):
        self.assertEqual(blocks("x = 1  # sorry\n", "a.py"), ["sorry"])
        self.assertEqual(blocks("int x; // sorry\n", "a.c"), ["sorry"])
        self.assertEqual(blocks("/* here be\n * dragons */\nint x;\n", "a.java"), ["here be dragons"])
        self.assertEqual(blocks("SELECT 1; -- forgive me\n", "q.sql"), ["forgive me"])
        self.assertEqual(blocks("<p>hi</p><!-- don't touch this -->\n", "a.html"), ["don't touch this"])
        self.assertEqual(blocks("FROM alpine\n# fingers crossed\n", "Dockerfile"), ["fingers crossed"])

    def test_consecutive_lines_merge_and_code_splits(self):
        src = "// I have no idea\n// why this works\nlet a = 1;\n// sorry\n"
        self.assertEqual(blocks(src, "a.ts"), ["I have no idea why this works", "sorry"])

    def test_lint_directives_are_ignored(self):
        self.assertEqual(blocks("// eslint-disable-next-line no-shadow\n", "a.js"), [])
        self.assertEqual(blocks("x = 1  # noqa: E501\n", "a.py"), [])

    def test_shout_survives_comment_stripping(self):
        self.assertEqual(blocks("# why does this work?!\n", "a.py"), ["why does this work?!"])


class Censor(unittest.TestCase):
    def test_censor(self):
        self.assertEqual(cf.censor("this shit again"), "this s**t again")
        self.assertEqual(cf.censor("Fucking parser"), "F**king parser")
        self.assertEqual(cf.censor("damn it"), "d**n it")
        self.assertEqual(cf.censor("crappy code"), "c**ppy code")
        self.assertEqual(cf.censor("shitake and class"), "shitake and class")

    def test_mask_people(self):
        self.assertEqual(cf.mask_people("ask @zed or zed@example.com"), "ask @someone or <email>")
        self.assertEqual(cf.mask_people("@param x and @returns stay"), "@param x and @returns stay")


class Scoring(TempDir):
    def test_breakdown_adds_up(self):
        self.write("a.py", "# SORRY!! no idea why this works\nx = 1\n")
        it = self.scan()["confessions"][0]
        self.assertEqual(it["breakdown"], {"phrases": 3 + 4, "variety": 1, "shout": 1, "age": 0})
        self.assertEqual(it["score"], 9)
        self.assertEqual(it["categories"], ["bewildered", "apology"])
        self.assertTrue(it["risk"])
        self.assertTrue(it["actions"])

    def test_strongest_phrase_per_category_only(self):
        self.write("a.py", "# sorry sorry sorry, forgive me\n")
        it = self.scan()["confessions"][0]
        self.assertEqual(it["breakdown"]["phrases"], 4)

    def test_age_points_are_capped(self):
        item = {"weights": {"apology": 3}, "shout": False, "age_days": 365 * 30}
        self.assertEqual(cf.score_of(item), (3 + cf.AGE_CAP, {"phrases": 3, "variety": 0, "shout": 0,
                                                              "age": cf.AGE_CAP}))

    def test_ranking_and_threshold(self):
        self.write("a.py", "# sorry\nx = 1\n# here be dragons, abandon all hope, wtf\ny = 2\n# this is fine\n")
        data = self.scan()
        self.assertEqual([c["line"] for c in data["confessions"]], [3, 1])
        self.assertFalse(data["confessions"][1]["risk"])

    def test_duplicates_collapse(self):
        self.write("a.js", "// I know this is a hack\nf();\n")
        self.write("b.js", "// I know this is a hack\ng();\n")
        data = self.scan()
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["confessions"][0]["copies"], 2)


class Output(TempDir):
    def test_skip_vendored_generated_and_lockfiles(self):
        for rel in ("node_modules/x/a.js", "vendor/a.go", "dist/a.js", "build/a.py", "a.min.js",
                    "package-lock.json", ".git/hooks/a.sh", "gen.py"):
            self.write(rel, "// sorry\n# sorry\n" if rel != "gen.py" else "# @generated\n# sorry\n")
        self.write("real.py", "# sorry\n")
        data = self.scan()
        self.assertEqual([c["file"] for c in data["confessions"]], ["real.py"])

    def test_json_shape_and_privacy(self):
        self.write("a.py", "# sorry, ask zed@example.com about this shit\n")
        r = self.cli(self.root, "--json")
        self.assertEqual(r.returncode, 0)
        data = json.loads(r.stdout)
        for k in ("git", "files_scanned", "total", "verdict", "by_category", "risky", "formula", "confessions"):
            self.assertIn(k, data)
        it = data["confessions"][0]
        for k in ("file", "line", "text", "categories", "phrases", "score", "breakdown", "risk", "age_days",
                  "date", "copies", "actions"):
            self.assertIn(k, it)
        self.assertNotIn("author", it)
        self.assertNotIn("shit", r.stdout)
        self.assertNotIn("zed@example.com", r.stdout)
        self.assertFalse(data["git"])
        self.assertIsNone(it["age_days"])
        raw = json.loads(self.cli(self.root, "--json", "--uncensored", "--show-names").stdout)
        self.assertIn("shit", raw["confessions"][0]["text"])

    def test_svg_is_valid_censored_and_private(self):
        self.write("secret_billing.py", '# sorry <b> & "x" \x0b damn it\n# no idea why this works\nx = 1\n')
        out = os.path.join(self.root, "card.svg")
        self.assertEqual(self.cli(self.root, "--svg", out).returncode, 0)
        with open(out, encoding="utf-8") as fh:
            svg = fh.read()
        root = ET.fromstring(svg)
        self.assertEqual((root.get("width"), root.get("height")), ("1200", "630"))
        self.assertNotIn("damn", svg)
        self.assertNotIn("secret_billing", svg)
        self.assertIn("agent-skills", svg)
        self.cli(self.root, "--svg", out, "--square", "--theme", "light", "--no-credit", "--show-names")
        with open(out, encoding="utf-8") as fh:
            svg = fh.read()
        root = ET.fromstring(svg)
        self.assertEqual((root.get("width"), root.get("height")), ("1080", "1080"))
        self.assertIn("secret_billing", svg)
        self.assertNotIn("agent-skills", svg)

    def test_empty_booth_exits_zero_with_valid_card(self):
        self.write("a.py", "# adds two numbers\nx = 1\n")
        out = os.path.join(self.root, "card.svg")
        r = self.cli(self.root, "--svg", out)
        self.assertEqual(r.returncode, 0)
        self.assertIn("booth is empty", r.stdout)
        with open(out, encoding="utf-8") as fh:
            ET.fromstring(fh.read())

    def test_text_and_markdown(self):
        self.write("a.py", "# here be dragons\n")
        r = self.cli(self.root)
        self.assertIn("CODE CONFESSIONS BOOTH", r.stdout)
        self.assertIn("a.py:1", r.stdout)
        self.assertIn("not a git repository", r.stdout)
        self.assertTrue(self.cli(self.root, "--md").stdout.startswith("# Code confessions"))

    def test_exit_codes(self):
        self.assertEqual(self.cli(os.path.join(self.root, "missing")).returncode, 2)
        self.write("notes.txt", "sorry")
        self.assertEqual(self.cli(self.root).returncode, 2)
        self.write("a.py", "# sorry\n")
        self.assertEqual(self.cli(self.root, "--svg", os.path.join(self.root, "no", "dir", "c.svg")).returncode, 1)

    def test_exclude(self):
        self.write("docs/a.py", "# sorry\n")
        self.write("src/b.py", "# sorry, forgive me\n")
        self.assertEqual([c["file"] for c in self.scan(excludes=["docs/*"])["confessions"]], ["src/b.py"])


@unittest.skipUnless(shutil.which("git"), "git not installed")
class Git(TempDir):
    def git(self, *args, date=None, author="Zed Example"):
        env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull,
                   GIT_AUTHOR_NAME=author, GIT_AUTHOR_EMAIL="zed@example.com",
                   GIT_COMMITTER_NAME=author, GIT_COMMITTER_EMAIL="zed@example.com")
        if date:
            env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
        subprocess.run(["git", "-C", self.root, "-c", "commit.gpgsign=false", *args], env=env, check=True,
                       capture_output=True)

    def setUp(self):
        super().setUp()
        self.git("init", "-q")
        self.write("old.py", "# temporary, I promise\nx = 1\n")
        self.write("weak_old.py", "# this is temporary\n")
        self.write("ignored/skip.py", "# sorry\n")
        self.write(".gitignore", "ignored/\n")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "old", date="2022-05-01T12:00:00Z")
        self.write("new.py", "# sorry\ny = 2\n")
        self.write("weak_new.py", "# it's only temporary\n")
        self.git("add", "new.py", "weak_new.py")
        self.git("commit", "-q", "-m", "new", date="2026-05-01T12:00:00Z")
        self.write("draft.py", "# forgive me\n")   # untracked, never committed
        self.write("old.py", "# temporary, I promise\nx = 1\n# here be dragons\n")   # uncommitted edit

    def test_blame_ages_each_line(self):
        data = self.scan()
        self.assertTrue(data["git"])
        by = {}
        for c in data["confessions"]:   # highest score per file
            by.setdefault(c["file"], c)
        self.assertEqual(by["old.py"]["date"], "2022-05-01")
        self.assertEqual(by["old.py"]["breakdown"]["age"], 4)
        self.assertEqual(by["old.py"]["score"], 3 + 4)   # one category: max(promise 3, temporary 1)
        self.assertEqual(by["new.py"]["age_days"], 30)
        self.assertIsNone(by["draft.py"]["date"])
        dragons = [c for c in data["confessions"] if "dragons" in c["text"]][0]
        self.assertIsNone(dragons["date"])   # blame gives the all-zeros commit: undated, not a crash
        self.assertNotIn("ignored/skip.py", by)
        self.assertEqual(by["weak_old.py"]["score"], 2 + 4)   # weak phrase, listed because it is old
        self.assertNotIn("weak_new.py", by)
        self.assertEqual(data["confessions"][0]["file"], "old.py")
        self.assertEqual(data["oldest_days"], by["old.py"]["age_days"])

    def test_ignored_folder_is_walked_when_scanned_directly(self):
        data = cf.find(os.path.join(self.root, "ignored"), now=NOW)
        self.assertEqual(data["files_scanned"], 1)
        self.assertEqual(data["total"], 1)

    def test_names_only_on_request(self):
        r = self.cli(self.root, "--json")
        self.assertNotIn("Zed", r.stdout)
        data = self.scan(show_names=True)
        self.assertEqual({c.get("author") for c in data["confessions"] if c["date"]}, {"Zed Example"})


if __name__ == "__main__":
    unittest.main()
