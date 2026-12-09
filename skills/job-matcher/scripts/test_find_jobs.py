#!/usr/bin/env python3
"""Tests for find_jobs.py (stdlib unittest, no network).

Run: python3 -m unittest discover -s skills/job-matcher/scripts -p 'test_*.py'
Payloads are synthetic, shaped like the documented (and live-checked) Greenhouse, Lever and Ashby
responses. HTTP is exercised by patching urllib's urlopen. CLI subprocess tests pre-seed the cache
and point HTTPS at a dead proxy, so a cache miss fails fast instead of reaching a real board.
"""
import csv
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import find_jobs as fj  # noqa: E402

SCRIPT = os.path.join(HERE, "find_jobs.py")
CLI_ENV = dict(os.environ, PYTHONIOENCODING="utf-8", HTTPS_PROXY="http://127.0.0.1:9", https_proxy="http://127.0.0.1:9")

GREENHOUSE = {"jobs": [
    {"id": 1, "title": "Senior Backend Engineer", "updated_at": "2026-11-02T10:00:00-05:00",
     "first_published": "2026-10-01T09:00:00-04:00", "company_name": "Acme",
     "location": {"name": "Berlin, Germany"}, "absolute_url": "https://boards.greenhouse.io/acme/jobs/1",
     "content": "&lt;p&gt;We use &lt;strong&gt;Python&lt;/strong&gt;, Kafka &amp;amp; Kubernetes.&lt;/p&gt;"
                "&lt;script&gt;var java=1&lt;/script&gt;&lt;ul&gt;&lt;li&gt;Rust a plus&lt;/li&gt;&lt;/ul&gt;"},
    {"id": 2, "title": "Legal Counsel", "updated_at": "2026-11-01T00:00:00Z", "location": {"name": "Berlin"},
     "absolute_url": "https://boards.greenhouse.io/acme/jobs/2", "content": "&lt;p&gt;Contracts.&lt;/p&gt;"},
], "meta": {"total": 2}}

LEVER = [
    {"id": "a1", "text": "Backend Engineer", "createdAt": 1767225600000, "workplaceType": "remote",
     "categories": {"location": "Remote - EU", "allLocations": ["Remote - EU"], "team": "Platform", "commitment": "Full-time"},
     "descriptionPlain": "Build services in Go and PostgreSQL.",
     "lists": [{"text": "Requirements", "content": "<li>Docker</li><li>AWS</li>"}],
     "additionalPlain": "", "hostedUrl": "https://jobs.lever.co/globex/a1",
     "salaryRange": {"currency": "EUR", "interval": "per-year-salary", "min": 70000, "max": 90000}},
    {"id": "a2", "text": "Frontend Engineer", "createdAt": 1767225600000, "workplaceType": "on-site",
     "categories": {"location": "Paris"}, "descriptionPlain": "React and TypeScript.", "lists": [],
     "hostedUrl": "https://jobs.lever.co/globex/a2"},
]

ASHBY = {"apiVersion": "1", "jobs": [
    {"title": "Staff Backend Engineer", "location": "New York", "secondaryLocations": [{"location": "Berlin"}],
     "isListed": True, "isRemote": False, "workplaceType": "Hybrid", "descriptionPlain": "Python, gRPC and Redis.",
     "descriptionHtml": "<p>ignored</p>", "publishedAt": "2026-09-30T12:00:00.000+00:00",
     "jobUrl": "https://jobs.ashbyhq.com/initech/x", "shouldDisplayCompensationOnJobPostings": True,
     "compensation": {"compensationTierSummary": "$200K – $250K • Equity", "scrapeableCompensationSalarySummary": "$200K - $250K"}},
    {"title": "Backend Engineer (hidden)", "location": "Berlin", "isListed": False, "descriptionPlain": "Python",
     "jobUrl": "https://jobs.ashbyhq.com/initech/y"},
    {"title": "Backend Engineer", "location": "Berlin", "isListed": True, "isRemote": True, "descriptionPlain": "",
     "descriptionHtml": "<p>Java &amp; Spring Boot</p>", "jobUrl": "https://jobs.ashbyhq.com/initech/z",
     "shouldDisplayCompensationOnJobPostings": False,
     "compensation": {"compensationTierSummary": "$1", "scrapeableCompensationSalarySummary": "$1"}},
]}

RESUME = """Senior Backend Engineer, 7 years. Python, Go, PostgreSQL, Docker, Kubernetes on AWS.
Built FastAPI services and an internal tool called PayFlow. Mentoring juniors."""


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def http_error(code):
    return urllib.error.HTTPError("https://x", code, "err", {}, io.BytesIO(b"Not Found"))


class TempCache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = self.tmp.name

    def seed(self, ats, slug, data):
        with open(os.path.join(self.cache, f"{ats}-{slug}.json"), "w", encoding="utf-8") as f:
            json.dump(data, f)

    def write(self, name, text):
        p = os.path.join(self.tmp.name, name)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        return p


class Normalise(unittest.TestCase):
    def test_greenhouse_shape_and_html_stripped(self):
        j = fj.norm_greenhouse("acme", GREENHOUSE)[0]
        self.assertEqual((j["company"], j["title"], j["location"], j["posted"]), ("Acme", "Senior Backend Engineer", "Berlin, Germany", "2026-10-01"))
        self.assertIn("We use Python , Kafka & Kubernetes.", j["text"])
        self.assertNotIn("<", j["text"])
        self.assertNotIn("java", j["text"])  # script content dropped
        self.assertEqual(j["salary"], "")

    def test_lever_shape_lists_salary_and_date(self):
        j = fj.norm_lever("globex", LEVER)[0]
        self.assertTrue(j["remote"])
        self.assertIn("Requirements: Docker AWS", j["text"])
        self.assertEqual(j["salary"], "EUR 70,000-90,000 per-year-salary")
        self.assertEqual(j["posted"], "2026-01-01")
        self.assertEqual(j["url"], "https://jobs.lever.co/globex/a1")

    def test_lever_non_list_payload_is_empty(self):
        self.assertEqual(fj.norm_lever("x", {"ok": False}), [])

    def test_ashby_shape_unlisted_skipped_and_salary(self):
        jobs = fj.norm_ashby("initech", ASHBY)
        self.assertEqual([j["title"] for j in jobs], ["Staff Backend Engineer", "Backend Engineer"])
        self.assertEqual(jobs[0]["location"], "New York | Berlin")
        self.assertEqual(jobs[0]["salary"], "$200K - $250K")
        self.assertEqual(jobs[0]["posted"], "2026-09-30")

    def test_ashby_respects_hidden_compensation_and_html_fallback(self):
        j = fj.norm_ashby("initech", ASHBY)[1]
        self.assertEqual(j["salary"], "")
        self.assertTrue(j["remote"])
        self.assertEqual(j["text"], "Java & Spring Boot")


class Fetch(TempCache):
    def test_fetch_parses_and_caches(self):
        with mock.patch.object(fj.urllib.request, "urlopen", return_value=FakeResp(json.dumps(GREENHOUSE).encode())) as m:
            self.assertEqual(fj.fetch_board("greenhouse", "acme", self.cache), GREENHOUSE)
            self.assertEqual(fj.fetch_board("greenhouse", "acme", self.cache), GREENHOUSE)
        self.assertEqual(m.call_count, 1)
        req = m.call_args[0][0]
        self.assertEqual(req.full_url, "https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true")
        self.assertIn("job-matcher", req.get_header("User-agent"))
        self.assertEqual(m.call_args[1]["timeout"], fj.TIMEOUT)

    def test_fetch_all_three_shapes_end_to_end(self):
        for ats, slug, payload, n in (("greenhouse", "acme", GREENHOUSE, 2), ("lever", "globex", LEVER, 2), ("ashby", "initech", ASHBY, 2)):
            with self.subTest(ats=ats), mock.patch.object(fj.urllib.request, "urlopen", return_value=FakeResp(json.dumps(payload).encode())) as m:
                jobs = fj.NORM[ats](slug, fj.fetch_board(ats, slug, self.cache))
                self.assertEqual(m.call_args[0][0].full_url, fj.URLS[ats].format(slug))
                self.assertEqual(len(jobs), n)
                self.assertTrue(all(j["title"] and j["url"] for j in jobs))

    def test_unwritable_cache_still_returns_data(self):
        bad = os.path.join(self.cache, "a-file")
        open(bad, "w").close()
        with mock.patch.object(fj.urllib.request, "urlopen", return_value=FakeResp(b"[]")), mock.patch("sys.stderr", io.StringIO()) as err:
            self.assertEqual(fj.fetch_board("lever", "x", bad), [])
        self.assertIn("cache not written", err.getvalue())

    def test_urls_for_lever_and_ashby(self):
        self.assertEqual(fj.URLS["lever"].format("globex"), "https://api.lever.co/v0/postings/globex?mode=json")
        self.assertEqual(fj.URLS["ashby"].format("initech"), "https://api.ashbyhq.com/posting-api/job-board/initech?includeCompensation=true")

    def test_stale_cache_refetches(self):
        self.seed("lever", "globex", [])
        p = os.path.join(self.cache, "lever-globex.json")
        old = time.time() - fj.CACHE_TTL - 10
        os.utime(p, (old, old))
        with mock.patch.object(fj.urllib.request, "urlopen", return_value=FakeResp(json.dumps(LEVER).encode())) as m:
            self.assertEqual(fj.fetch_board("lever", "globex", self.cache), LEVER)
        self.assertEqual(m.call_count, 1)

    def test_404_returns_none_warns_and_is_not_cached(self):
        err = io.StringIO()
        with mock.patch.object(fj.urllib.request, "urlopen", side_effect=http_error(404)), mock.patch("sys.stderr", err):
            self.assertIsNone(fj.fetch_board("ashby", "nope", self.cache))
        self.assertIn("not found (404)", err.getvalue())
        self.assertFalse(os.path.exists(os.path.join(self.cache, "ashby-nope.json")))

    def test_429_and_network_errors_return_none(self):
        for exc in (http_error(429), http_error(500), urllib.error.URLError("down")):
            with mock.patch.object(fj.urllib.request, "urlopen", side_effect=exc), mock.patch("sys.stderr", io.StringIO()):
                self.assertIsNone(fj.fetch_board("lever", "x", self.cache))

    def test_non_json_body_returns_none(self):
        with mock.patch.object(fj.urllib.request, "urlopen", return_value=FakeResp(b"<html>")), mock.patch("sys.stderr", io.StringIO()):
            self.assertIsNone(fj.fetch_board("lever", "x", self.cache))


class Matching(unittest.TestCase):
    def test_vocab_handles_symbols_and_word_edges(self):
        s = fj.vocab_skills("C++ and C# on .NET, Node.js, plus Java")
        self.assertTrue({"C++", "C#", ".NET", "Node.js", "Java"} <= s)
        self.assertNotIn("JavaScript", s)  # "js" inside Node.js does not count
        self.assertNotIn("Java", fj.vocab_skills("JavaScript only"))

    def test_go_needs_capital_and_rest_needs_api(self):
        self.assertNotIn("Go", fj.vocab_skills("we go fast and rest well"))
        self.assertNotIn("REST", fj.vocab_skills("the rest of the team"))
        self.assertTrue({"Go", "REST"} <= fj.vocab_skills("Go services behind a REST API"))

    def test_go_to_market_and_resume_header_noise(self):
        self.assertNotIn("Go", fj.vocab_skills("Own our Go-To-Market motion"))
        prof = fj.resume_profile("Jane Doe, Austin, TX, BS Computer Science. CV. Python")
        self.assertEqual(prof["tools"], set())

    def test_resume_tools_are_matches_never_gaps(self):
        prof = fj.resume_profile(RESUME)
        self.assertIn("PayFlow", prof["tools"])
        self.assertNotIn("AWS", prof["tools"])  # already a vocab skill
        job = fj._job("c", "lever", "Backend Engineer", "Berlin", False, "Python and PayFlow and Terraform", "u", "", "")
        r = fj.score_job(job, prof, "backend engineer", None, False, None)
        self.assertIn("PayFlow", r["matched"])
        self.assertEqual(r["missing"], ["Terraform"])

    def test_score_formula(self):
        prof = fj.resume_profile("Python and Docker")
        job = fj._job("c", "ashby", "Senior Backend Engineer", "Berlin", False, "Python, Docker, Kafka, Rust", "u", "", "")
        r = fj.score_job(job, prof, "backend engineer", "berlin", False, 3)
        self.assertEqual(r["parts"], {"title": 1.0, "skills": 0.5, "location": 1.0, "seniority": 1.0})
        self.assertEqual(r["score"], round(100 * (0.30 + 0.45 * 0.5 + 0.15 + 0.10)))
        self.assertEqual(r["missing"], ["Kafka", "Rust"])
        self.assertNotIn("text", r)

    def test_job_without_skills_is_neutral_not_full(self):
        job = fj._job("c", "x", "Backend Engineer", "", False, "Join us!", "u", "", "")
        r = fj.score_job(job, fj.resume_profile(RESUME), "backend engineer", None, False, None)
        self.assertEqual(r["parts"]["skills"], fj.NO_SKILLS_IN_JOB)

    def test_seniority_levels(self):
        self.assertEqual(fj.level_of("Staff Engineer"), 4)
        self.assertEqual(fj.level_of("Software Engineer"), None)
        self.assertEqual(fj.level_from_years("8+ years of Python"), 4)
        prof = fj.resume_profile("Python")
        job = fj._job("c", "x", "Principal Backend Engineer", "", False, "Python", "u", "", "")
        self.assertEqual(fj.score_job(job, prof, "backend engineer", None, False, 3)["parts"]["seniority"], 0.0)

    def test_title_normalises_back_end(self):
        self.assertEqual(fj.title_words("Senior Back-End Engineer"), ["backend", "engineer"])


class Filters(unittest.TestCase):
    def jobs(self):
        return fj.norm_greenhouse("acme", GREENHOUSE) + fj.norm_lever("globex", LEVER) + fj.norm_ashby("initech", ASHBY)

    def test_title_filter_drops_unrelated_roles(self):
        titles = [r["title"] for r in fj.rank(self.jobs(), RESUME, "backend engineer")]
        self.assertNotIn("Legal Counsel", titles)
        self.assertIn("Senior Backend Engineer", titles)

    def test_location_filter_and_remote_half_credit(self):
        rows = fj.rank(self.jobs(), RESUME, "backend engineer", location="Berlin")
        by_title = {(r["company"], r["title"]): r for r in rows}
        self.assertNotIn(("globex", "Frontend Engineer"), by_title)  # Paris
        self.assertEqual(by_title[("globex", "Backend Engineer")]["parts"]["location"], 0.5)  # remote, user gave a city
        self.assertEqual(by_title[("initech", "Staff Backend Engineer")]["parts"]["location"], 1.0)  # secondary location

    def test_location_is_whole_word_and_comma_list(self):
        job = fj._job("c", "x", "Engineer", "Austin, TX", False, "", "u", "", "")
        self.assertEqual(fj.location_fit(job, "US", False), 0.0)  # not a substring of Austin
        self.assertEqual(fj.location_fit(job, "Berlin, Austin", False), 1.0)
        self.assertEqual(fj.location_fit(job, "austin", False), 1.0)

    def test_remote_only(self):
        rows = fj.rank(self.jobs(), RESUME, "backend engineer", remote=True)
        self.assertTrue(rows)
        self.assertTrue(all(r["remote"] for r in rows))

    def test_sorted_by_score(self):
        scores = [r["score"] for r in fj.rank(self.jobs(), RESUME, "backend engineer")]
        self.assertEqual(scores, sorted(scores, reverse=True))


class Inputs(TempCache):
    def test_companies_from_list_and_file(self):
        self.assertEqual(fj.parse_companies("greenhouse:acme, Lever:globex"), [("greenhouse", "acme"), ("lever", "globex")])
        p = self.write("c.txt", "# targets\nashby:initech\ngreenhouse:acme  # dream job\n\n")
        self.assertEqual(fj.parse_companies(p), [("ashby", "initech"), ("greenhouse", "acme")])

    def test_bad_company_entries_rejected(self):
        for bad in ("workday:acme", "greenhouse:", "acme", "lever:../etc", "greenhouse:a b"):
            with self.assertRaises(ValueError, msg=bad):
                fj.parse_companies(bad)

    def test_resume_must_be_text(self):
        with self.assertRaises(ValueError):
            fj.read_resume(self.write("cv.pdf", "%PDF-1.4"))
        with self.assertRaises(ValueError):
            fj.read_resume(self.write("cv.txt", "  "))


class Output(unittest.TestCase):
    def rows(self):
        return fj.rank(fj.norm_lever("globex", LEVER) + fj.norm_ashby("initech", ASHBY), RESUME, "backend engineer")

    def test_csv_has_tracker_columns_and_blocks_formulas(self):
        rows = self.rows()
        rows[0]["title"] = "=HYPERLINK(\"x\")"
        got = list(csv.reader(io.StringIO(fj.to_csv(rows))))
        self.assertEqual(got[0], fj.COLS + fj.TRACKER)
        self.assertEqual(len(got), len(rows) + 1)
        self.assertTrue(got[1][3].startswith("'="))

    def test_markdown_escapes_pipes(self):
        rows = self.rows()
        md = fj.to_md(rows)
        self.assertIn("New York \\| Berlin", md)
        self.assertEqual(len(md.splitlines()), len(rows) + 2)


class CLI(TempCache):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True, env=CLI_ENV, timeout=60)

    def setUp(self):
        super().setUp()
        self.seed("greenhouse", "acme", GREENHOUSE)
        self.seed("lever", "globex", LEVER)
        self.seed("ashby", "initech", ASHBY)
        self.resume = self.write("resume.md", RESUME)
        self.base = ["--resume", self.resume, "--role", "backend engineer", "--cache", self.cache]

    def test_json_output_and_top(self):
        r = self.run_cli(*self.base, "--companies", "greenhouse:acme,lever:globex,ashby:initech", "--json", "--top", "2")
        self.assertEqual(r.returncode, 0, r.stderr)
        d = json.loads(r.stdout)
        self.assertEqual((d["fetched"], d["boards_ok"], len(d["jobs"])), (6, 3, 2))  # 2 + 2 + 2 listed Ashby jobs
        self.assertEqual(d["weights"], fj.WEIGHTS)
        self.assertEqual(d["passed_filters"], 5)  # 6 fetched minus Legal Counsel (no role word)

    def test_text_output_with_one_dead_board_exits_0(self):
        r = self.run_cli(*self.base, "--companies", "lever:globex,greenhouse:uncached-board")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("gaps:", r.stdout)
        self.assertIn("uncached-board", r.stderr)

    def test_csv_output(self):
        r = self.run_cli(*self.base, "--companies", "ashby:initech", "--csv")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith("rank,score,company"))

    def test_exit_2_when_nothing_fetched(self):
        r = self.run_cli(*self.base, "--companies", "greenhouse:uncached-board")
        self.assertEqual(r.returncode, 2)
        self.assertIn("no jobs fetched", r.stderr)

    def test_exit_2_on_bad_input(self):
        self.assertEqual(self.run_cli(*self.base, "--companies", "indeed:acme").returncode, 2)
        self.assertEqual(self.run_cli(*self.base, "--companies", "lever:globex", "--top", "0").returncode, 2)
        bad = ["--resume", os.path.join(self.cache, "missing.txt"), "--role", "x", "--companies", "lever:globex", "--cache", self.cache]
        self.assertEqual(self.run_cli(*bad).returncode, 2)


if __name__ == "__main__":
    unittest.main()
