import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_tiktok as ct  # noqa: E402

TABLE = """TITLE · Length 15–45s · Format: talking head + B-roll
| Time  | Visual / shot           | On-screen text       | Voice / dialogue |
|---|---|---|---|
| 0–2s  | close-up, fast movement | "Stop doing this ❌" | "Stop posting at 9am." |
| 2–8s  | screen recording [zoom] | "30 days of data"    | "I tested every hour for a month (beat)." |
| last  | point at caption / loop | "Part 2?"            | "Comment your time." |
Sound: original · Captions: auto + edited
Caption: When do you post? #tiktoktips #creator #smallbusiness
"""


def kinds(r):
    return sorted(f["kind"] for f in r["findings"])


def row(time, screen, voice):
    return "| Time | Visual | On-screen text | Voice |\n|---|---|---|---|\n| %s | shot | %s | %s |\n" % (time, screen, voice)


class Parsing(unittest.TestCase):
    def test_table_columns_found_by_header(self):
        shots = ct.parse(TABLE)
        self.assertEqual([s["spoken"] for s in shots],
                         ["Stop posting at 9am.", "I tested every hour for a month .", "Comment your time."])
        self.assertEqual([s["seconds"] for s in shots], [2, 6, None])
        self.assertEqual(shots[1]["onscreen"], "30 days of data")

    def test_time_formats(self):
        self.assertEqual([ct.duration(t) for t in ["0-2s", "0:05–0:09", "3s", "2 to 5", "last", ""]],
                         [2, 4, 3, 3, None, None])

    def test_plain_text_skips_labels_headings_and_cues(self):
        text = "# Idea\nTITLE · Length 30s\n[B-roll: desk]\nStop posting at 9am.\nCaption: hi #a\nSound: trending\n"
        self.assertEqual([s["spoken"] for s in ct.parse(text)], ["Stop posting at 9am."])

    def test_no_spoken_text_is_an_error(self):
        self.assertEqual(ct.analyse("[B-roll only]\n")["error"], "no spoken text found")


class Timing(unittest.TestCase):
    def test_clean_script_has_no_findings(self):
        r = ct.analyse(TABLE)
        self.assertEqual((r["findings"], r["target_seconds"], r["words"]), ([], 45, 14))

    def test_runtime_at_custom_pace(self):
        self.assertEqual(ct.analyse("word " * 150 + ".", wpm=300)["seconds"], 30)

    def test_slow_hook(self):
        r = ct.analyse("This cheap little five dollar tool replaced my software. It is great.")
        self.assertEqual([(f["kind"], f["words"]) for f in r["findings"]], [("slow-hook", 9)])

    def test_skill_example_hook_passes_at_default_pace(self):
        self.assertNotIn("slow-hook", kinds(ct.analyse("This $5 tool replaced my $500 software.")))

    def test_faster_pace_allows_longer_hook(self):
        hook = "Stop posting your videos at nine am now."
        self.assertNotIn("slow-hook", kinds(ct.analyse(hook, wpm=240)))
        self.assertIn("slow-hook", kinds(ct.analyse(hook, wpm=150)))

    def test_shot_overrun(self):
        r = ct.analyse(row("0–2s", "Stop", "Stop posting at nine in the morning."))
        f = [f for f in r["findings"] if f["kind"] == "shot-overrun"][0]
        self.assertEqual((f["time"], f["words"], f["needs"], f["has"]), ("0–2s", 7, 2.2, 2))

    def test_too_long_against_stated_length_and_flag(self):
        text = "Length 15s\nStop now. " + "Point here. " * 30
        self.assertIn("too-long", kinds(ct.analyse(text)))
        self.assertNotIn("too-long", kinds(ct.analyse(text, target=60)))
        self.assertNotIn("too-long", kinds(ct.analyse("Stop now. " + "Point here. " * 30)))


class Findings(unittest.TestCase):
    def test_slow_open_only_in_first_10_seconds(self):
        self.assertIn("slow-open", kinds(ct.analyse("Stop. Hey, guys! Welcome back.")))
        late = "Stop now. " + "Point here. " * 20 + "Follow for more."
        self.assertNotIn("slow-open", kinds(ct.analyse(late)))

    def test_text_too_long_for_shot(self):
        r = ct.analyse(row("0-2s", "one two three four five six seven", "Stop now."))
        self.assertEqual([(f["kind"], f["words"]) for f in r["findings"]], [("text-too-long", 7)])

    def test_caption_too_long(self):
        text = "Stop now.\nCaption: " + "x" * 142 + " #a #b #c\n"
        self.assertEqual(kinds(ct.analyse(text)), ["caption-too-long"])

    def test_hashtag_count_from_caption_and_hashtag_line(self):
        self.assertIn("hashtag-count", kinds(ct.analyse("Stop now.\nCaption: hi #a #b\n")))
        ok = "Stop now.\nCaption: hi #a #b\nHashtags: #c #d\n"
        self.assertNotIn("hashtag-count", kinds(ct.analyse(ok)))
        many = "Stop now.\nHashtags: #a #b #c #d #e #f\n"
        self.assertIn("hashtag-count", kinds(ct.analyse(many)))

    def test_no_caption_no_hashtag_check(self):
        self.assertEqual(ct.analyse("Stop now.")["findings"], [])


class Cli(unittest.TestCase):
    def run_cli(self, text, *args):
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as f:
            f.write(text)
        out, err = io.StringIO(), io.StringIO()
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = ct.main([f.name, *args])
        finally:
            os.unlink(f.name)
        return code, out.getvalue(), err.getvalue()

    def test_text_output(self):
        code, out, _ = self.run_cli(row("0–2s", "x", "Hey guys, stop posting at nine in the morning."))
        self.assertEqual(code, 0)
        self.assertIn("estimated runtime 3s at 190 words per minute", out)
        self.assertIn("- shot-overrun: shot 0–2s: words 9", out)
        self.assertIn('- slow-open: "hey guys"', out)

    def test_json_output_and_seconds_flag(self):
        code, out, _ = self.run_cli(TABLE, "--json", "--seconds", "3")
        r = json.loads(out)
        self.assertEqual((code, r["target_seconds"], kinds(r)), (0, 3, ["too-long"]))

    def test_no_spoken_text_exits_2(self):
        code, _, err = self.run_cli("[cue]\n")
        self.assertEqual(code, 2)
        self.assertIn("no spoken text", err)


if __name__ == "__main__":
    unittest.main()
