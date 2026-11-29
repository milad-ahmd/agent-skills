import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import copy_limits as cl  # noqa: E402


def run(text, duration=None):
    return cl.check(text, duration)


def statuses(result):
    return [i["status"] for i in result["items"]]


GOOD_ADS = "[google-ads.headline]\nOne\nTwo\nThree\n[google-ads.description]\nFirst line.\nSecond line.\n"


class Counting(unittest.TestCase):
    def test_exactly_at_the_limit_is_ok_and_one_over_is_over(self):
        r = run("[google-play.title]\n%s\n%s\n" % ("a" * 30, "a" * 31))
        self.assertEqual(statuses(r), ["OK", "OVER"])
        self.assertFalse(r["ok"])

    def test_double_width_counts_two_for_google_ads_only(self):
        ja = "\u65e5\u672c\u8a9e" * 5  # 15 kanji
        self.assertEqual(run("[google-ads.path]\n%s\n" % ja)["items"][0]["count"], 30)
        self.assertEqual(run("[google-play.title]\n%s\n" % ja)["items"][0]["count"], 15)

    def test_accents_count_once_even_when_decomposed(self):
        self.assertEqual(run("[youtube.title]\nCafe\u0301\n")["items"][0]["count"], 4)

    def test_emoji_is_check_not_ok(self):
        r = run("[youtube.title]\nShip it \U0001F680\n")
        self.assertEqual(statuses(r), ["CHECK"])
        self.assertTrue(r["ok"])

    def test_zwj_inside_indic_words_is_not_emoji(self):
        self.assertEqual(statuses(run("[youtube.title]\n\u0d06\u0d28\u0d4d\u200d\u0d21\n")), ["OK"])

    def test_plain_symbols_are_not_emoji_but_default_emoji_are(self):
        self.assertEqual(statuses(run("[youtube.title]\n\u2605 5 stars \u2192 more\n")), ["OK"])
        self.assertEqual(statuses(run("[youtube.title]\nDone \u2705\n")), ["CHECK"])
        self.assertEqual(statuses(run("[youtube.title]\nLove \u2764\ufe0f\n")), ["CHECK"])

    def test_recommended_length_is_a_warning_not_a_failure(self):
        r = run("[linkedin.headline]\n%s\n" % ("x" * 71))
        self.assertEqual(statuses(r), ["LONG"])
        self.assertTrue(r["ok"])

    def test_more_than_ten_emoji_in_linkedin_intro_is_over(self):
        r = run("[linkedin.intro]\n%s\n" % ("\U0001F680 " * 11))
        self.assertEqual(statuses(r), ["OVER"])


class Parsing(unittest.TestCase):
    def test_line_fields_split_and_block_fields_keep_blank_lines(self):
        r = run("[youtube.title]\nA\n\nB\n[youtube.description]\nPara one.\n\nPara two.\n")
        self.assertEqual([i["text"] for i in r["items"]], ["A", "B", "Para one.\n\nPara two."])

    def test_repeated_headers_add_items(self):
        r = run("[youtube.title]\nA\n[youtube.title]\nB\n")
        self.assertEqual(len(r["items"]), 2)

    def test_unknown_field_and_stray_text_are_errors(self):
        r = run("stray\n[meta.headline]\nHi\n")
        self.assertFalse(r["ok"])
        self.assertEqual(len(r["errors"]), 2)


class GoogleAdsCounts(unittest.TestCase):
    def test_three_headlines_and_two_descriptions_pass(self):
        self.assertTrue(run(GOOD_ADS)["ok"])

    def test_too_few_headlines_and_too_many_descriptions(self):
        r = run("[google-ads.headline]\nOne\n[google-ads.description]\n" + "d\n" * 5)
        self.assertEqual(len(r["errors"]), 2)


class Chapters(unittest.TestCase):
    def desc(self, *stamps):
        return "[youtube.description]\nIntro text.\n" + "".join("%s Part\n" % s for s in stamps)

    def test_valid_chapters(self):
        self.assertEqual(run(self.desc("0:00", "0:45", "2:10"))["errors"], [])

    def test_must_start_at_zero(self):
        self.assertIn("0:00", run(self.desc("0:05", "0:45", "2:10"))["errors"][0])

    def test_needs_three(self):
        self.assertTrue(any("at least 3" in e for e in run(self.desc("0:00", "1:00"))["errors"]))

    def test_short_and_backwards_chapters(self):
        errs = run(self.desc("0:00", "0:05", "0:03"))["errors"]
        self.assertTrue(any("minimum is 10s" in e for e in errs))
        self.assertTrue(any("must go up" in e for e in errs))

    def test_last_chapter_checked_only_with_duration(self):
        d = self.desc("0:00", "1:00", "2:00")
        self.assertEqual(run(d)["errors"], [])
        self.assertTrue(run(d, duration=125)["errors"])

    def test_hour_timestamps(self):
        self.assertEqual(run(self.desc("00:00", "30:00", "1:02:03"))["errors"], [])

    def test_no_timestamps_no_chapter_rules(self):
        self.assertEqual(run("[youtube.description]\nJust text.\n")["errors"], [])


class Cli(unittest.TestCase):
    def call(self, *args):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cl.main(list(args))
        return code, buf.getvalue()

    def test_json_and_exit_code(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
            path = f.name
            f.write("[google-play.short-description]\n%s\n" % ("a" * 81))
        try:
            code, out = self.call(path, "--json")
        finally:
            os.remove(path)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["items"][0]["count"], 81)

    def test_list_names_every_field(self):
        code, out = self.call("--list")
        self.assertEqual(code, 0)
        for name in cl.FIELDS:
            self.assertIn("[%s]" % name, out)


if __name__ == "__main__":
    unittest.main()
