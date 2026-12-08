import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_calendar as cc  # noqa: E402

HEADER = "date,time,platform,format,pillar,topic,hook,caption_draft,cta,hashtags,asset_needed,owner,status\n"


def row(date="2026-11-03", time="18:00", platform="instagram", caption="Caption one", pillar="educate", cta="Save this"):
    return '%s,%s,%s,reel,%s,"Topic","Hook","%s","%s","#a #b","15s talking head",Sara,idea\n' % (
        date, time, platform, pillar, caption, cta)


GOOD = HEADER + row() + row("2026-11-05", "12:00", "linkedin", "Caption two") + row("2026-11-12", "", "tiktok", "Three")


def kinds(r):
    return sorted(f["kind"] for f in r["findings"])


class Parsing(unittest.TestCase):
    def test_clean_calendar_has_no_findings(self):
        r = cc.analyse(GOOD)
        self.assertEqual((r["rows"], r["month"], r["findings"]), (3, "2026-11", []))

    def test_bom_and_quoted_comma_and_newline_are_fine(self):
        text = "\ufeff" + HEADER + row(caption="Hello, world\nline two")
        self.assertEqual(cc.analyse(text)["findings"], [])

    def test_summary_counts_per_platform_per_iso_week(self):
        self.assertEqual(cc.analyse(GOOD)["per_week"],
                         {"2026-W45": {"instagram": 1, "linkedin": 1}, "2026-W46": {"tiktok": 1}})

    def test_header_only_is_an_error(self):
        self.assertEqual(cc.analyse(HEADER)["error"], "no header and data rows found")


class Findings(unittest.TestCase):
    def test_missing_and_misnamed_columns(self):
        text = HEADER.replace("date,", "Date,").replace(",status", "") + row().rsplit(",", 1)[0] + "\n"
        f = [(x["column"], x["fix"]) for x in cc.analyse(text)["findings"] if x["kind"] == "missing-column"]
        self.assertEqual(f, [("date", "rename 'Date' to 'date'"), ("status", "add the 'status' column")])

    def test_malformed_row_reports_row_number(self):
        text = HEADER + row() + row().replace('"Topic"', "Topic, extra")
        f = [x for x in cc.analyse(text)["findings"] if x["kind"] == "malformed-row"]
        self.assertEqual([(x["row"], x["cells"]) for x in f], [(2, 14)])

    def test_bad_date(self):
        self.assertEqual(kinds(cc.analyse(HEADER + row("03/11/2026"))), ["bad-date"])

    def test_off_month_inferred_from_majority(self):
        r = cc.analyse(GOOD + row("2026-12-01", caption="Four"))
        self.assertEqual([(f["kind"], f["row"]) for f in r["findings"]], [("off-month", 4)])

    def test_off_month_with_explicit_month(self):
        self.assertEqual(len(cc.analyse(GOOD, month="2026-12")["findings"]), 3)

    def test_bad_time_but_empty_time_allowed(self):
        r = cc.analyse(HEADER + row(time="6pm") + row("2026-11-04", "", caption="Two"))
        self.assertEqual([(f["kind"], f["text"]) for f in r["findings"]], [("bad-time", "6pm")])

    def test_unknown_or_capitalised_platform(self):
        r = cc.analyse(HEADER + row(platform="Instagram") + row("2026-11-04", platform="myspace", caption="Two"))
        self.assertEqual(kinds(r), ["unknown-platform", "unknown-platform"])

    def test_duplicate_slot_and_copy(self):
        r = cc.analyse(HEADER + row() + row(caption="Other") + row("2026-11-09", platform="linkedin"))
        self.assertEqual([(f["kind"], f["row"], f["same_as"]) for f in r["findings"]],
                         [("duplicate-slot", 2, 1), ("duplicate-copy", 3, 1)])

    def test_empty_caption_pillar_cta(self):
        r = cc.analyse(HEADER + row(caption="", pillar="", cta=""))
        self.assertEqual(sorted(f["column"] for f in r["findings"]), ["caption_draft", "cta", "pillar"])

    def test_capacity_only_when_given(self):
        self.assertEqual(kinds(cc.analyse(GOOD)), [])
        r = cc.analyse(GOOD, capacity=1)
        self.assertEqual([(f["kind"], f["week"], f["posts"]) for f in r["findings"]], [("over-capacity", "2026-W45", 2)])


class Cli(unittest.TestCase):
    def run_cli(self, text, *args):
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8", newline="") as f:
            f.write(text)
        out, err = io.StringIO(), io.StringIO()
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = cc.main([f.name, *args])
        finally:
            os.unlink(f.name)
        return code, out.getvalue(), err.getvalue()

    def test_text_output(self):
        code, out, _ = self.run_cli(GOOD + row(time="6pm", caption="Four"))
        self.assertEqual(code, 0)
        self.assertIn("Posts: 4 · month 2026-11", out)
        self.assertIn("  2026-W45: 3 (instagram 2, linkedin 1)", out)
        self.assertIn("- bad-time: row 4, text 6pm.", out)

    def test_json_output(self):
        code, out, _ = self.run_cli(HEADER + row("2026-13-01"), "--json")
        self.assertEqual((code, kinds(json.loads(out))), (0, ["bad-date"]))

    def test_unterminated_quote_exits_2(self):
        code, _, err = self.run_cli(HEADER + '2026-11-03,18:00,instagram,"reel\n')
        self.assertEqual(code, 2)
        self.assertIn("not a readable CSV", err)

    def test_binary_file_exits_2(self):
        with tempfile.NamedTemporaryFile("wb", suffix=".csv", delete=False) as f:
            f.write(b"\xff\xfe\x00\x81bad")
        err = io.StringIO()
        try:
            with redirect_stderr(err), redirect_stdout(io.StringIO()):
                code = cc.main([f.name])
        finally:
            os.unlink(f.name)
        self.assertEqual(code, 2)

    def test_bad_month_option(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cc.main(["-", "--month", "2026-13"])


if __name__ == "__main__":
    unittest.main()
