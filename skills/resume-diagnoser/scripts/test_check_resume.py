import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_resume as cr  # noqa: E402

# Synthetic resume: every name, address and number here is made up.
CLEAN = """# Alex Example
alex@example.com | +1 555 010 0199

## Summary
Backend engineer focused on payments APIs.

## Experience
Example Corp, Backend Engineer, Jan 2021 - Mar 2023
- Cut API latency 40% by adding a Redis cache
- Shipped 12 payment integrations used by 3,000 merchants
- Reduced on-call pages 50% by fixing the top 5 alert sources

## Education
BSc Computer Science, Jan 2016 - Jun 2020

## Skills
Python, Go, PostgreSQL, CI/CD
"""


def kinds(r):
    return sorted(f["kind"] for f in r["findings"])


def analyse(text, **kw):
    return cr.analyse(text, **kw)


class Clean(unittest.TestCase):
    def test_clean_resume_has_no_findings(self):
        self.assertEqual(analyse(CLEAN)["findings"], [])

    def test_counts(self):
        r = analyse(CLEAN)
        self.assertEqual((r["bullets"], r["bullets_with_numbers"]), (3, 1.0))
        self.assertEqual(r["contact"], {"email": True, "phone": True})

    def test_empty_text_is_an_error(self):
        self.assertEqual(analyse("  \n\n")["error"], "no text found")


class Sections(unittest.TestCase):
    def test_missing_skills_section(self):
        r = analyse(CLEAN.replace("## Skills", "## Toolbox"))
        self.assertIn({"kind": "missing-section", "section": "skills", "fix": 'add a heading named "Skills"'}, r["findings"])
        self.assertIn("nonstandard-heading", kinds(r))

    def test_caps_and_colon_headings_count(self):
        text = CLEAN.replace("## Experience", "WORK EXPERIENCE").replace("## Education", "Education:")
        self.assertNotIn("missing-section", kinds(analyse(text)))

    def test_first_heading_is_treated_as_the_name(self):
        self.assertNotIn("nonstandard-heading", kinds(analyse(CLEAN)))


class Contact(unittest.TestCase):
    def test_missing_email_and_phone(self):
        text = CLEAN.replace("alex@example.com | +1 555 010 0199", "Springfield")
        self.assertEqual([k for k in kinds(analyse(text)) if k.startswith("no-")], ["no-email", "no-phone"])

    def test_year_range_is_not_a_phone(self):
        text = CLEAN.replace(" | +1 555 010 0199", "").replace("Jan 2016 - Jun 2020", "2016 - 2020")
        self.assertIn("no-phone", kinds(analyse(text)))

    def test_contact_values_are_never_echoed(self):
        out = io.StringIO()
        with redirect_stdout(out):
            cr.main([self._file(CLEAN), "--json"])
        self.assertNotIn("alex@example.com", out.getvalue())
        self.assertNotIn("0199", out.getvalue())

    def _file(self, text):
        f = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8")
        f.write(text)
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name


class Dates(unittest.TestCase):
    def test_mixed_formats(self):
        r = analyse(CLEAN.replace("Jan 2021 - Mar 2023", "01/2021 - 03/2023"))
        f = [f for f in r["findings"] if f["kind"] == "mixed-date-formats"]
        self.assertEqual(f[0]["styles"], {"MM/YYYY": 2, "month-name": 2})

    def test_full_month_names_are_a_different_style(self):
        r = analyse(CLEAN.replace("Jan 2021 - Mar 2023", "January 2021 - March 2023"))
        self.assertIn("mixed-date-formats", kinds(r))

    def test_unclear_dates(self):
        r = analyse(CLEAN.replace("Jun 2020", "Summer 2020") + "\nIntern '19\n")
        self.assertEqual([f["text"] for f in r["findings"] if f["kind"] == "unclear-date"], ["Summer 2020", "'19"])

    def test_range_ending_before_start(self):
        self.assertIn("date-order", kinds(analyse(CLEAN.replace("Jan 2021 - Mar 2023", "Mar 2023 - Jan 2021"))))

    def test_present_and_same_year_ranges_are_fine(self):
        text = CLEAN.replace("Jan 2021 - Mar 2023", "Jan 2021 - Present").replace("Jan 2016 - Jun 2020", "2020 - Jun 2020")
        self.assertNotIn("date-order", kinds(analyse(text)))


class Bullets(unittest.TestCase):
    def test_few_numbers(self):
        text = CLEAN.replace("40%", "a lot").replace("12 payment integrations used by 3,000", "payment integrations used by many").replace("50% by fixing the top 5", "by fixing")
        f = [f for f in analyse(text)["findings"] if f["kind"] == "few-numbers"][0]
        self.assertEqual(f["share"], 0.0)

    def test_long_bullet_and_custom_limit(self):
        text = CLEAN + "- " + " ".join(["word"] * 31) + " 1\n"
        self.assertIn("long-bullet", kinds(analyse(text)))
        self.assertIn("long-bullet", kinds(analyse(CLEAN, max_bullet_words=6)))

    def test_first_person_ignores_ci(self):
        self.assertNotIn("first-person", kinds(analyse(CLEAN)))
        r = analyse(CLEAN.replace("Backend engineer focused", "I am a backend engineer, my focus is"))
        self.assertEqual([f["count"] for f in r["findings"] if f["kind"] == "first-person"], [2])


class Layout(unittest.TestCase):
    def test_markdown_table(self):
        self.assertIn("table", kinds(analyse(CLEAN + "| Skill | Level |\n|---|---|\n| Go | 5 |\n")))

    def test_columns(self):
        cols = "Python        Go\nRedis         Kafka\nAWS           GCP\n"
        self.assertIn("columns", kinds(analyse(CLEAN + cols)))

    def test_image_and_symbols(self):
        r = analyse(CLEAN + "![photo](me.png)\n📞 555\n")
        self.assertTrue({"image", "symbols"} <= set(kinds(r)))

    def test_too_long_and_page_limit(self):
        long_text = CLEAN + ("filler " * 1100)
        self.assertIn("too-long", kinds(analyse(long_text)))
        self.assertIn("too-long", kinds(analyse(CLEAN + "word " * 500, max_pages=1)))


class FalsePositives(unittest.TestCase):
    def test_full_month_names_with_may_june_july(self):
        text = CLEAN.replace("Jan 2021 - Mar 2023", "January 2021 - June 2023").replace("Jan 2016 - Jun 2020", "May 2016 - July 2020")
        self.assertNotIn("mixed-date-formats", kinds(analyse(text)))

    def test_job_lines_and_caps_skill_lists_are_not_headings(self):
        text = CLEAN.replace("Example Corp, Backend Engineer", "### Example Corp, Backend Engineer") + "SQL, AWS, GCP\n"
        self.assertNotIn("nonstandard-heading", kinds(analyse(text)))

    def test_other_bullet_marks_are_bullets_not_icons(self):
        text = CLEAN.replace("- ", "● ").replace("Python, Go", "Python®, Go")
        r = analyse(text)
        self.assertEqual(r["bullets"], 3)
        self.assertNotIn("symbols", kinds(r))

    def test_tab_after_bullet_is_not_a_column(self):
        text = CLEAN.replace("- ", "•\t")
        self.assertNotIn("columns", kinds(analyse(text)))

    def test_ie_and_state_codes_are_not_pronouns(self):
        text = CLEAN.replace("payments APIs.", "payments APIs, i.e. checkout. Based in Portland, ME.")
        self.assertNotIn("first-person", kinds(analyse(text)))


class Cli(unittest.TestCase):
    def test_json_output_and_exit_codes(self):
        out, err = io.StringIO(), io.StringIO()
        sys.stdin = io.StringIO(CLEAN)
        try:
            with redirect_stdout(out):
                self.assertEqual(cr.main(["-", "--json"]), 0)
            sys.stdin = io.StringIO("")
            with redirect_stderr(err):
                self.assertEqual(cr.main(["-"]), 2)
        finally:
            sys.stdin = sys.__stdin__
        self.assertEqual(json.loads(out.getvalue())["findings"], [])
        self.assertIn("no text found", err.getvalue())


if __name__ == "__main__":
    unittest.main()
