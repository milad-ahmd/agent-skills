import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_script as cs  # noqa: E402

TABLE = """| Spoken (A-roll) | Visual / B-roll / on-screen text / SFX |
|---|---|
| "Hey guys, welcome back to the channel." | [Wave] |
| "Most people get this wrong." | [Zoom-in] Text: "Common mistake" |
"""


def kinds(r):
    return sorted(f["kind"] for f in r["findings"])


class Parsing(unittest.TestCase):
    def test_table_takes_spoken_column_and_skips_header(self):
        self.assertEqual(cs.spoken_lines(TABLE), ["Hey guys, welcome back to the channel.", "Most people get this wrong."])

    def test_plain_text_drops_cues_headings_and_section_markers(self):
        text = "# Title\n[0:00–0:30] HOOK\n[B-roll: city]\nThis is said [zoom] out loud.\n"
        self.assertEqual(cs.spoken_lines(text), ["This is said out loud."])

    def test_empty_script_is_an_error(self):
        self.assertEqual(cs.analyse("[B-roll only]\n")["error"], "no spoken text found")


class Runtime(unittest.TestCase):
    def test_default_pace_is_190(self):
        r = cs.analyse("word. " * 190)
        self.assertEqual((r["words"], r["seconds"], r["wpm"]), (190, 60, 190))

    def test_custom_pace(self):
        self.assertEqual(cs.analyse("word. " * 150, wpm=300)["seconds"], 30)

    def test_contractions_count_as_one_word(self):
        self.assertEqual(cs.analyse("Don't stop, it's fine.")["words"], 4)


class Findings(unittest.TestCase):
    def test_slow_open_in_table(self):
        found = [f["text"] for f in cs.analyse(TABLE)["findings"] if f["kind"] == "slow-open"]
        self.assertEqual(found, ["hey guys", "welcome back"])

    def test_slow_open_only_counts_in_first_30_seconds(self):
        late = "Here is the point. " * 40 + "Don't forget to subscribe."
        self.assertNotIn("slow-open", kinds(cs.analyse(late)))

    def test_clean_script_has_no_findings(self):
        self.assertEqual(cs.analyse("Most people get this wrong. Here is why. It costs you views.")["findings"], [])

    def test_long_sentence(self):
        r = cs.analyse(" ".join(["word"] * 30) + ".")
        self.assertEqual([(f["kind"], f["words"]) for f in r["findings"]], [("long-sentence", 30)])

    def test_filler_needs_three_uses_and_whole_words(self):
        self.assertNotIn("filler", kinds(cs.analyse("It is basically fine. Basically done. Justice matters.")))
        r = cs.analyse("Basically yes. Basically no. Basically maybe. I just know.")
        self.assertEqual([f["counts"] for f in r["findings"] if f["kind"] == "filler"], [{"basically": 3}])

    def test_verify_tags_counted_before_cues_removed(self):
        r = cs.analyse("Sales grew 40% last year [VERIFY]. And again [verify: source].")
        self.assertEqual([f["count"] for f in r["findings"] if f["kind"] == "unverified"], [2])

    def test_unpunctuated_transcript_skips_long_sentence(self):
        r = cs.analyse(" ".join(["word"] * 200))
        self.assertEqual(kinds(r), ["no-punctuation"])

    def test_filler_rate_ignores_normal_speech_in_long_scripts(self):
        text = "Basically yes. Basically no. Basically maybe. " + "Here is a clear point. " * 200
        self.assertNotIn("filler", kinds(cs.analyse(text)))

    def test_tutorial_about_promo_codes_is_not_a_sponsor_read(self):
        text = "I'll show you how to set up promo codes. A promo code gives 20% off at checkout."
        self.assertNotIn("undisclosed-sponsor", kinds(cs.analyse(text)))

    def test_promo_without_disclosure(self):
        self.assertIn("undisclosed-sponsor", kinds(cs.analyse("Use code MAX for 20% off.")))

    def test_promo_with_disclosure_anywhere(self):
        text = "This video is sponsored by Acme. Use code MAX for 20% off."
        self.assertNotIn("undisclosed-sponsor", kinds(cs.analyse(text)))
        cue_only = "| Spoken | Visual |\n|---|---|\n| Use code MAX. | [Paid promotion label] |\n"
        self.assertNotIn("undisclosed-sponsor", kinds(cs.analyse(cue_only)))


class Shorts(unittest.TestCase):
    def test_too_long_and_slow_hook(self):
        long_first = " ".join(["word"] * 15) + ". " + "Point here. " * 75
        r = cs.analyse(long_first, short=True)
        self.assertEqual(kinds(r), ["slow-hook", "too-long"])

    def test_long_form_ignores_short_rules(self):
        self.assertEqual(kinds(cs.analyse(" ".join(["word"] * 15) + ". " + "Point here. " * 75)), [])

    def test_good_short(self):
        self.assertEqual(cs.analyse("Stop doing this. " * 10, short=True)["findings"], [])


class Cli(unittest.TestCase):
    def run_cli(self, text, *args):
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as f:
            f.write(text)
        out, err = io.StringIO(), io.StringIO()
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = cs.main([f.name, *args])
        finally:
            os.unlink(f.name)
        return code, out.getvalue(), err.getvalue()

    def test_text_output(self):
        code, out, _ = self.run_cli(TABLE)
        self.assertEqual(code, 0)
        self.assertIn("estimated runtime 0:04 at 190 words per minute", out)
        self.assertIn('- slow-open: "hey guys"', out)

    def test_json_output(self):
        code, out, _ = self.run_cli("Use code MAX.", "--json")
        self.assertEqual((code, kinds(json.loads(out))), (0, ["undisclosed-sponsor"]))

    def test_no_spoken_text_exits_2(self):
        code, _, err = self.run_cli("[cue]\n")
        self.assertEqual(code, 2)
        self.assertIn("no spoken text", err)


if __name__ == "__main__":
    unittest.main()
