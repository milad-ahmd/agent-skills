import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_post as cp  # noqa: E402

FAQ_LD = """<script type="application/ld+json">
{"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
  {"@type": "Question", "name": "How often should I water a cactus?",
   "acceptedAnswer": {"@type": "Answer", "text": "Every two to four weeks."}}
]}
</script>"""

GOOD = """---
meta_title: How Often to Water a Cactus (Simple Guide)
meta_description: Water a cactus every two to four weeks in summer and less in winter. Learn the signs of thirst.
---
# How Often to Water a Cactus

Water a cactus every two to four weeks in summer. ![Cactus on a sunny windowsill](cactus.jpg)

## Signs of thirst

See the [care guide](https://www.rhs.org.uk/).

## FAQ

### How often should I water a cactus?

Every two to four weeks.

""" + FAQ_LD


def kinds(r):
    return sorted(f["kind"] for f in r["findings"])


class Parsing(unittest.TestCase):
    def test_front_matter_meta(self):
        p = cp.parse(GOOD)
        self.assertEqual(p["title"], "How Often to Water a Cactus (Simple Guide)")
        self.assertTrue(p["description"].startswith("Water a cactus"))

    def test_labelled_lines_and_code_fences(self):
        text = "**Meta title:** Short title\nMeta description: A summary.\n# H1\n```\n# not a heading\n```\n"
        p = cp.parse(text)
        self.assertEqual((p["title"], p["description"]), ("Short title", "A summary."))
        self.assertEqual([h[1] for h in p["headings"]], ["H1"])

    def test_word_count_and_reading_time(self):
        r = cp.analyse("# T\n\n" + "word " * 475)
        self.assertEqual((r["words"], r["reading_minutes"]), (476, 2))


class Findings(unittest.TestCase):
    def test_clean_post_has_no_findings(self):
        self.assertEqual(cp.analyse(GOOD, keyword="water a cactus")["findings"], [])

    def test_h1_count(self):
        self.assertIn("h1-count", kinds(cp.analyse("## Only H2\ntext")))
        self.assertIn("h1-count", kinds(cp.analyse("# One\n# Two\n")))

    def test_heading_skip(self):
        r = cp.analyse("# T\n## A\n#### B\n## C\n### D\n")
        self.assertEqual([f["text"] for f in r["findings"] if f["kind"] == "heading-skip"], ["H2 to H4: B"])

    def test_meta_missing_and_long(self):
        self.assertEqual(kinds(cp.analyse("# T\ntext")), ["meta-description-missing", "meta-title-missing"])
        text = "Meta title: %s\nMeta description: %s\n# T\n" % ("x" * 61, "y" * 156)
        r = cp.analyse(text)
        self.assertEqual(kinds(r), ["meta-description-long", "meta-title-long"])
        self.assertEqual([f["chars"] for f in r["findings"]], [61, 156])

    def test_keyword_missing_reports_where(self):
        text = "Meta title: Cactus care\nMeta description: How to water a cactus.\n# Cactus care\nSome intro.\n"
        r = cp.analyse(text, keyword="Water a Cactus")
        self.assertEqual([f["where"] for f in r["findings"] if f["kind"] == "keyword-missing"],
                         [["meta title", "H1", "first 100 words"]])

    def test_keyword_must_be_in_first_100_words(self):
        late = "# Water a cactus\n" + "filler " * 100 + "water a cactus"
        r = cp.analyse(late, keyword="water a cactus")
        self.assertIn("first 100 words", r["findings"][-1]["where"])

    def test_images_without_alt(self):
        r = cp.analyse('# T\n![](a.png) ![ok](b.png) <img src="c.png"> <img src="d.png" alt="dog">\n')
        self.assertEqual([f["text"] for f in r["findings"] if f["kind"] == "image-no-alt"], ["a.png", '<img src="c.png">'])

    def test_placeholder_links(self):
        text = "# T\n[a](#) [b]() [](https://x.org) [c](https://example.com/x) [d](#section) [e](https://x.org)\n"
        r = cp.analyse(text)
        self.assertEqual(len([f for f in r["findings"] if f["kind"] == "placeholder-link"]), 4)


class Schema(unittest.TestCase):
    def test_invalid_json(self):
        r = cp.analyse('# T\n```json-ld\n{"@context": "https://schema.org",}\n```\n')
        self.assertIn("schema-invalid-json", kinds(r))

    def test_missing_context_and_type(self):
        r = cp.analyse('# T\n```json\n{"@type": "Article"}\n```\n```json\n{"@context": "https://schema.org"}\n```\n')
        self.assertIn("schema-context", kinds(r))
        self.assertIn("schema-type", kinds(r))

    def test_plain_json_fence_is_not_schema(self):
        self.assertNotIn("schema-invalid-json", kinds(cp.analyse('# T\n```json\n{"a": 1,}\n```\n')))

    def test_faq_structure(self):
        bad = '# T\n```json-ld\n{"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [{"@type": "Question", "name": "Q?"}]}\n```\n'
        self.assertIn("schema-faq", kinds(cp.analyse(bad)))

    def test_faq_mismatch_both_ways(self):
        text = GOOD.replace("### How often should I water a cactus?", "### Can a cactus get too much sun?")
        texts = [f["text"] for f in cp.analyse(text)["findings"] if f["kind"] == "faq-mismatch"]
        self.assertEqual(texts, ["in schema, not on the page: How often should I water a cactus?",
                                 "on the page, not in schema: Can a cactus get too much sun?"])

    def test_faq_match_ignores_case_punctuation_and_bold_q_lines(self):
        text = GOOD.replace("### How often should I water a cactus?", "**Q: how often should I water a cactus**")
        self.assertNotIn("faq-mismatch", kinds(cp.analyse(text)))


class Cli(unittest.TestCase):
    def run_cli(self, text, *args):
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as f:
            f.write(text)
        out, err = io.StringIO(), io.StringIO()
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = cp.main([f.name, *args])
        finally:
            os.unlink(f.name)
        return code, out.getvalue(), err.getvalue()

    def test_text_output(self):
        code, out, _ = self.run_cli("# T\n![](a.png)\n")
        self.assertEqual(code, 0)
        self.assertIn("Meta title: missing", out)
        self.assertIn('- image-no-alt: line 2: "a.png"', out)

    def test_json_output_with_keyword(self):
        code, out, _ = self.run_cli(GOOD, "--json", "--keyword", "cactus soil")
        self.assertEqual((code, kinds(json.loads(out))), (0, ["keyword-missing"]))

    def test_empty_input_exits_2(self):
        code, _, err = self.run_cli("  \n")
        self.assertEqual(code, 2)
        self.assertIn("input is empty", err)


if __name__ == "__main__":
    unittest.main()
