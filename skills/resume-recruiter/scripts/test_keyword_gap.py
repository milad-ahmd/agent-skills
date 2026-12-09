import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import keyword_gap as kg  # noqa: E402

# Synthetic posting and resume.
JD = """Senior Backend Engineer
We are looking for an engineer with 5+ years of experience in Node.js, C++ or C#.
You will build REST APIs on AWS. Experience with Kubernetes and CI/CD pipelines required.
Own REST APIs end to end and keep distributed systems reliable.
"""
RESUME = """## Experience
- Built REST APIs in Node.js serving 2 million requests a day on AWS for 40 clients
## Skills
Kubernetes, PostgreSQL
"""


def status(r):
    return {x["term"]: x["status"] for x in r["terms"]}


class Tokens(unittest.TestCase):
    def test_keeps_technical_spellings(self):
        toks = kg.TOKEN.findall("Node.js, C++, C# and CI/CD on .NET with ASP.NET.")
        self.assertEqual(toks, ["Node.js", "C++", "C#", "and", "CI/CD", "on", ".NET", "with", "ASP.NET"])

    def test_sentence_period_is_not_part_of_a_token(self):
        self.assertEqual(kg.TOKEN.findall("We use Node.js."), ["We", "use", "Node.js"])

    def test_plural_folding(self):
        self.assertEqual((kg.norm("APIs"), kg.norm("API")), ("api", "api"))
        self.assertEqual((kg.norm("access"), kg.norm("status"), kg.norm("Node.js")), ("access", "status", "node.js"))

    def test_numbers_and_stopwords_are_dropped(self):
        c, _ = kg.terms("5 years of experience with the team")
        self.assertEqual(c, {})


    def test_slash_lists_are_split_but_ci_cd_is_kept(self):
        self.assertEqual(kg.chunks("Python/Go and CI/CD"), [["Python", "Go", "and", "CI/CD"]])
        s = status(kg.analyse("- Built data pipelines in Python for 3 product teams every week", "Python/Go"))
        self.assertEqual((s["Python"], s["Go"]), ("present", "missing"))


class Phrases(unittest.TestCase):
    def test_bigram_of_neighbouring_words(self):
        c, spell = kg.terms("distributed systems")
        self.assertEqual(c["distributed system"], 1)
        self.assertEqual(spell["distributed system"], "distributed systems")

    def test_no_bigram_across_punctuation(self):
        c, _ = kg.terms("design, build")
        self.assertNotIn("design build", c)

    def test_no_bigram_across_a_stopword(self):
        c, _ = kg.terms("design and build")
        self.assertNotIn("design build", c)
        self.assertEqual((c["design"], c["build"]), (1, 1))

    def test_no_bigram_across_lines_or_sentences(self):
        c, _ = kg.terms("Python.\nKafka and Go. Rust")
        self.assertNotIn("python kafka", c)
        self.assertNotIn("go rust", c)

    def test_most_common_spelling_is_shown(self):
        _, spell = kg.terms("Kubernetes kubernetes Kubernetes")
        self.assertEqual(spell["kubernete"], "Kubernetes")


class Gap(unittest.TestCase):
    def test_statuses(self):
        s = status(kg.analyse(RESUME, JD))
        self.assertEqual(s["REST APIs"], "present")
        self.assertEqual(s["Kubernetes"], "buried")
        self.assertEqual(s["CI/CD"], "missing")
        self.assertEqual(s["C++"], "missing")

    def test_no_substring_matches(self):
        s = status(kg.analyse("- Wrote JavaScript services for a payments platform at scale", "Java Java"))
        self.assertEqual(s["Java"], "missing")

    def test_ranked_by_posting_frequency(self):
        r = kg.analyse(RESUME, JD)
        counts = [x["postings_count"] for x in r["terms"]]
        self.assertEqual(counts, sorted(counts, reverse=True))
        self.assertEqual(r["terms"][0]["postings_count"], 2)

    def test_top_and_min_count(self):
        self.assertEqual(len(kg.analyse(RESUME, JD, top=5)["terms"]), 5)
        self.assertTrue(all(x["postings_count"] >= 2 for x in kg.analyse(RESUME, JD, min_count=2)["terms"]))

    def test_summary_counts_add_up(self):
        r = kg.analyse(RESUME, JD)
        self.assertEqual(r["missing"] + r["buried"] + r["present"], len(r["terms"]))

    def test_empty_input_is_an_error(self):
        self.assertIn("error", kg.analyse("", JD))
        self.assertIn("error", kg.analyse(RESUME, "the and of"))


class Cli(unittest.TestCase):
    def _file(self, text):
        f = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8")
        f.write(text)
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    def test_json_from_stdin(self):
        out = io.StringIO()
        sys.stdin = io.StringIO(JD)
        try:
            with redirect_stdout(out):
                self.assertEqual(kg.main([self._file(RESUME), "-", "--json"]), 0)
        finally:
            sys.stdin = sys.__stdin__
        self.assertIn("CI/CD", [x["term"] for x in json.loads(out.getvalue())["terms"]])

    def test_text_output_and_empty_exit_code(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(kg.main([self._file(RESUME), self._file(JD)]), 0)
        self.assertIn("Missing", out.getvalue())
        with redirect_stderr(err):
            self.assertEqual(kg.main([self._file(""), self._file(JD)]), 2)


if __name__ == "__main__":
    unittest.main()
