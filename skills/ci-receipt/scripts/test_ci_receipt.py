#!/usr/bin/env python3
"""Tests for ci_receipt.py (stdlib unittest, no network).

Run: python3 -m unittest discover -s skills/ci-receipt/scripts
Every run and job is a synthetic fixture with fixed timestamps; `gh` is mocked.
"""
import datetime as dt
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ci_receipt as c  # noqa: E402

T0 = dt.datetime(2026, 12, 1, 10, 0, tzinfo=dt.timezone.utc)
NOW = dt.datetime(2026, 12, 31, tzinfo=dt.timezone.utc)
_ids = iter(range(1000, 10 ** 6))


def iso(d):
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def job(name="test", secs=60, at=0, attempt=1, conclusion="success", labels=("ubuntu-latest",),
        queue=0, runner="GitHub Actions 1", steps=(), jid=None):
    """`at` = minutes after T0 the job started; `queue` = seconds it waited before that."""
    start = T0 + dt.timedelta(minutes=at)
    return {"id": jid or next(_ids), "name": name, "run_attempt": attempt, "status": "completed",
            "conclusion": conclusion, "created_at": iso(start - dt.timedelta(seconds=queue)),
            "started_at": iso(start), "completed_at": iso(start + dt.timedelta(seconds=secs)),
            "labels": list(labels), "runner_name": runner, "steps": list(steps)}


def step(name, at, secs):
    s = T0 + dt.timedelta(minutes=at)
    return {"name": name, "conclusion": "success", "started_at": iso(s), "completed_at": iso(s + dt.timedelta(seconds=secs))}


def run(jobs, event="push", sha="aaa", branch="feature", wf=1, path=".github/workflows/ci.yml", at=0, end=None,
        conclusion="success", attempt=None, title="fix thing", head_repo="o/r", name="CI", rid=None):
    created = T0 + dt.timedelta(minutes=at)
    end = end if end is not None else at + 10
    return {"id": rid or next(_ids), "name": name, "workflow_id": wf, "path": path, "event": event,
            "status": "completed", "conclusion": conclusion, "head_sha": sha, "head_branch": branch,
            "run_attempt": attempt or max([j["run_attempt"] for j in jobs] or [1]),
            "created_at": iso(created), "updated_at": iso(T0 + dt.timedelta(minutes=end)),
            "run_started_at": iso(created), "head_repo": head_repo, "commit_title": title, "jobs": jobs}


def doc(runs, private=True, **kw):
    d = {"repo": "o/r", "private": private, "default_branch": "main", "since": "2026-12-01",
         "fetched_at": iso(NOW), "runs": runs}
    d.update(kw)
    return d


def stats(runs, private=True, rates=None, **kw):
    return c.compute(json.loads(json.dumps(doc(runs, private, **kw))), rates)


class Billing(unittest.TestCase):
    def test_minutes_round_up_per_job(self):
        self.assertEqual(c.billable_minutes(job(secs=60)), 1)
        self.assertEqual(c.billable_minutes(job(secs=61)), 2)
        self.assertEqual(c.billable_minutes(job(secs=1)), 1)
        self.assertEqual(c.billable_minutes(job(secs=599)), 10)

    def test_rounding_is_per_job_not_per_run(self):
        s = stats([run([job("a", 61), job("b", 61)])])
        self.assertEqual(s["billable_minutes"], 4)  # 2 + 2, not ceil(122s) = 3

    def test_zero_minute_jobs(self):
        self.assertEqual(c.billable_minutes(job(conclusion="skipped")), 0)
        self.assertEqual(c.billable_minutes(job(runner=None)), 0)
        j = job()
        j["completed_at"] = None
        self.assertEqual(c.billable_minutes(j), 0)
        self.assertEqual(c.billable_minutes(job(secs=0)), 0)

    def test_sku_from_labels(self):
        cases = {("ubuntu-latest",): "linux", ("ubuntu-24.04",): "linux", ("ubuntu-24.04-arm",): "linux_arm",
                 ("ubuntu-slim",): "linux_slim", ("windows-latest",): "windows", ("windows-2025",): "windows",
                 ("windows-11-arm",): "windows_arm", ("macos-latest",): "macos", ("macos-15",): "macos",
                 ("macos-13",): "macos", ("macos-15-intel",): "macos", ("macos-14-large",): "macos_l",
                 ("macos-latest-xlarge",): "macos_xl", ("ubuntu-latest-8-cores",): "linux_8_core",
                 ("windows-16-core",): "windows_16_core", ("self-hosted", "linux", "x64"): "self_hosted",
                 ("my-fancy-runner",): "unknown", (): "unknown"}
        for labels, want in cases.items():
            self.assertEqual(c.sku(labels), want, labels)

    def test_os_rates_and_multipliers(self):
        s = stats([run([job("l", 600, labels=["ubuntu-latest"]), job("w", 600, labels=["windows-latest"]),
                        job("m", 600, labels=["macos-latest"])])])
        by = {r["sku"]: r for r in s["by_runner"]}
        self.assertAlmostEqual(by["linux"]["usd"], 0.06)
        self.assertAlmostEqual(by["windows"]["usd"], 0.10)
        self.assertAlmostEqual(by["macos"]["usd"], 0.62)
        self.assertEqual(by["linux"]["multiplier"], 1.0)
        self.assertAlmostEqual(by["windows"]["multiplier"], 1.67)
        self.assertAlmostEqual(by["macos"]["multiplier"], 10.33)
        self.assertEqual(s["by_runner"][0]["sku"], "macos")  # most expensive first
        self.assertAlmostEqual(s["list_usd"], 0.78)

    def test_rate_override_and_unknown(self):
        runs = [run([job("x", 600, labels=["gpu-box"])])]
        s = stats(runs)
        self.assertEqual(s["list_usd"], 0.0)
        self.assertEqual(s["unknown_labels"], ["gpu-box"])
        s = stats(runs, rates={"unknown": 0.01})
        self.assertAlmostEqual(s["list_usd"], 0.10)
        self.assertEqual(c.parse_rates(["macos=0.08", "linux = 0.004"]), {"macos": 0.08, "linux": 0.004})
        for bad in ("macos", "macos=abc", "macos=-1"):
            with self.assertRaises(ValueError):
                c.parse_rates([bad])

    def test_self_hosted_free(self):
        s = stats([run([job("x", 6000, labels=["self-hosted", "linux"])])])
        self.assertEqual(s["billable_minutes"], 100)
        self.assertEqual(s["list_usd"], 0.0)

    def test_public_repo_pays_zero_on_standard(self):
        s = stats([run([job("x", 600, labels=["macos-latest"])])], private=False)
        self.assertAlmostEqual(s["list_usd"], 0.62)
        self.assertEqual(s["amount_due_usd"], 0.0)
        self.assertIn("public repos pay $0 on standard runners", s["amount_due_note"])
        text = "\n".join(c.receipt(s))
        self.assertIn("public repos pay $0", text)

    def test_public_repo_still_pays_larger_runners(self):
        s = stats([run([job("x", 600, labels=["ubuntu-latest-8-cores"]), job("y", 600)])], private=False)
        self.assertAlmostEqual(s["amount_due_usd"], 0.22)
        self.assertIn("larger runners", s["amount_due_note"])

    def test_private_repo_pays_list(self):
        s = stats([run([job("x", 600)])])
        self.assertEqual(s["amount_due_usd"], s["list_usd"])
        self.assertIsNone(s["amount_due_note"])

    def test_incomplete_runs_ignored(self):
        r = run([job("x", 600)])
        r["status"] = "in_progress"
        self.assertEqual(stats([r])["runs"], 0)


class Waste(unittest.TestCase):
    def test_rerun_and_flaky(self):
        r = run([job("test", 120, attempt=1, conclusion="failure"), job("test", 180, at=30, attempt=2),
                 job("lint", 60, attempt=1)])
        s = stats([r])
        self.assertEqual(s["waste"]["rerun"]["minutes"], 2)
        self.assertEqual(s["flaky"], [{"job": "CI / test", "runs": 1, "rerun_minutes": 2}])
        self.assertEqual(s["billable_minutes"], 6)

    def test_failed_twice_then_passed_counts_both_attempts(self):
        r = run([job("t", 60, attempt=1, conclusion="failure"), job("t", 60, at=5, attempt=2, conclusion="failure"),
                 job("t", 60, at=9, attempt=3)])
        s = stats([r])
        self.assertEqual(s["waste"]["rerun"]["minutes"], 2)
        self.assertEqual(s["flaky"][0]["rerun_minutes"], 2)

    def test_failed_and_still_failing_is_not_flaky(self):
        r = run([job("t", 60, attempt=1, conclusion="failure"), job("t", 60, at=5, attempt=2, conclusion="failure")])
        s = stats([r])
        self.assertEqual(s["flaky"], [])
        self.assertEqual(s["waste"]["rerun"]["minutes"], 1)

    def test_rerun_all_jobs_counts_successful_first_attempt(self):
        r = run([job("t", 60, attempt=1), job("t", 60, at=5, attempt=2)])
        s = stats([r])
        self.assertEqual(s["waste"]["rerun"]["minutes"], 1)
        self.assertEqual(s["flaky"], [])

    def test_carried_over_jobs_billed_once(self):
        # "re-run failed jobs": the passing job reappears in attempt 2 with a new id and the same timestamps
        a = job("build", 300, attempt=1)
        b = dict(a, id=next(_ids), run_attempt=2)
        r = run([a, job("test", 60, attempt=1, conclusion="failure"), b, job("test", 60, at=20, attempt=2)])
        s = stats([r])
        self.assertEqual(s["billable_minutes"], 7)
        self.assertEqual(s["waste"]["rerun"]["minutes"], 1)

    def test_same_job_id_listed_twice(self):
        a = job("x", 60, jid=42)
        self.assertEqual(stats([run([a, dict(a)])])["billable_minutes"], 1)

    def test_cancelled(self):
        s = stats([run([job("x", 300, conclusion="cancelled")], conclusion="cancelled")])
        self.assertEqual(s["waste"]["cancelled"]["minutes"], 5)

    def test_duplicate_push_and_pr(self):
        push = run([job("t", 300)], event="push", sha="s1")
        pr = run([job("t", 240)], event="pull_request", sha="s1")
        other_wf = run([job("t", 60)], event="pull_request", sha="s2", wf=2)
        s = stats([push, pr, other_wf])
        self.assertEqual(s["waste"]["duplicate"]["minutes"], 4)  # the cheaper twin
        self.assertEqual(s["waste"]["duplicate"]["jobs"], 1)

    def test_duplicate_needs_same_workflow(self):
        s = stats([run([job()], event="push", sha="s1", wf=1), run([job()], event="pull_request", sha="s1", wf=2)])
        self.assertEqual(s["waste"]["duplicate"]["minutes"], 0)

    def test_superseded(self):
        old = run([job("t", 600, at=0)], sha="s1", at=0, end=10)
        new = run([job("t", 600, at=3)], sha="s2", at=3, end=13)
        s = stats([old, new])
        self.assertEqual(s["waste"]["superseded"]["minutes"], 10)
        fix = [f for f in s["fixes"] if f["fix"] == "Cancel superseded runs"][0]
        self.assertEqual(fix["minutes_saved"], 10)
        self.assertIn("cancel-in-progress: true", fix["how"])
        self.assertIn("ci.yml", fix["how"])

    def test_not_superseded(self):
        cases = {
            "finished before": [run([job("t", 120)], sha="s1", at=0, end=2), run([job("t", 120, at=5)], sha="s2", at=5)],
            "default branch": [run([job("t", 600)], sha="s1", branch="main"),
                               run([job("t", 600, at=3)], sha="s2", at=3, branch="main")],
            "fork same branch name": [run([job("t", 600)], sha="s1", head_repo="o/r"),
                                      run([job("t", 600, at=3)], sha="s2", at=3, head_repo="fork/r")],
            "different event": [run([job("t", 600)], sha="s1", event="push"),
                                run([job("t", 600, at=3)], sha="s2", at=3, event="workflow_dispatch")],
        }
        for label, runs in cases.items():
            self.assertEqual(stats(runs)["waste"]["superseded"]["minutes"], 0, label)

    def test_each_minute_in_one_bucket(self):
        # cancelled AND part of a push+PR pair AND superseded: counted once, as cancelled
        push = run([job("t", 600, conclusion="cancelled")], event="push", sha="s1", conclusion="cancelled")
        pr = run([job("t", 900)], event="pull_request", sha="s1")
        newer = run([job("t", 900, at=3)], event="push", sha="s2", at=3)
        s = stats([push, pr, newer])
        w = s["waste"]
        self.assertEqual(w["cancelled"]["minutes"], 10)
        self.assertEqual(w["duplicate"]["minutes"], 0)  # the cheaper twin is the cancelled push run
        self.assertEqual(w["superseded"]["minutes"], 0)
        self.assertEqual(w["total_minutes"], 10)
        self.assertLessEqual(w["total_minutes"], s["billable_minutes"])

    def test_waste_never_exceeds_billable(self):
        runs = [run([job("t", 120 + i * 7, at=i, attempt=1, conclusion="failure"), job("t", 60, at=i + 1, attempt=2)],
                    sha="s%d" % (i // 2), event="push" if i % 2 else "pull_request", at=i, end=i + 20)
                for i in range(12)]
        s = stats(runs)
        self.assertLessEqual(s["waste"]["total_minutes"], s["billable_minutes"])
        self.assertLessEqual(sum(f["minutes_saved"] for f in s["fixes"]), s["billable_minutes"])


class Durations(unittest.TestCase):
    def test_percentiles_nearest_rank(self):
        xs = list(range(1, 11))
        self.assertEqual(c.pctile(xs, 50), 5)
        self.assertEqual(c.pctile(xs, 90), 9)
        self.assertEqual(c.pctile([7], 90), 7)
        self.assertEqual(c.pctile([3, 1, 2], 50), 2)
        self.assertIsNone(c.pctile([], 50))

    def test_slowest_uses_successful_jobs(self):
        runs = [run([job("slow", 60 * m)]) for m in (1, 2, 3, 4, 10)] + [run([job("slow", 6000, conclusion="failure")])]
        runs += [run([job("fast", 30)])]
        s = stats(runs)
        top = s["slowest"][0]
        self.assertEqual(top["job"], "CI / slow")
        self.assertEqual((top["runs"], top["p50_min"], top["p90_min"]), (5, 3.0, 10.0))

    def test_queue_clamped(self):
        j = job("x", 60, queue=-30)
        s = stats([run([job("a", 60, queue=30), job("b", 60, queue=90), j])])
        self.assertEqual(s["queue_min"]["p50"], 0.5)
        self.assertEqual(s["queue_min"]["p90"], 1.5)
        self.assertEqual(s["queue_min"]["total"], 2.0)


class Fixes(unittest.TestCase):
    def test_macos_fix_when_mac_dominates(self):
        s = stats([run([job("t (macos-latest)", 6000, labels=["macos-latest"]), job("t (ubuntu-latest)", 600)])])
        f = [x for x in s["fixes"] if "macOS" in x["fix"]][0]
        self.assertTrue(f["basis"].startswith("heuristic"))
        self.assertEqual(f["minutes_saved"], 0)
        self.assertAlmostEqual(f["usd_saved"], 5.6)  # 100 min x (0.062 - 0.006)
        self.assertEqual(s["fixes"][0], f)  # ranked by dollars

    def test_no_macos_fix_for_mac_only_jobs(self):
        s = stats([run([job("x86_64-apple-darwin", 6000, labels=["macos-latest"]), job("lint", 600)])])
        self.assertFalse([x for x in s["fixes"] if "macOS" in x["fix"]])

    def test_no_macos_fix_when_small(self):
        s = stats([run([job("m", 60, labels=["macos-latest"]), job("l", 60000)])])
        self.assertFalse([x for x in s["fixes"] if "macOS" in x["fix"]])

    def test_cache_fix_from_install_steps(self):
        slow = job("t", 1500, steps=[step("Run npm ci", 0, 1200), step("Run actions/setup-node@v4", 0, 600)])
        cached = job("t2", 1500, steps=[step("Run actions/cache@v4", 0, 5), step("Run npm ci", 0, 1200)])
        s = stats([run([slow, cached])])
        f = [x for x in s["fixes"] if x["fix"] == "Cache dependencies"][0]
        self.assertEqual(f["minutes_saved"], 10)  # half of 20 install minutes; cached job and setup step ignored
        self.assertTrue(f["basis"].startswith("heuristic"))

    def test_docs_only_fix(self):
        s = stats([run([job("t", 600)], title="docs: fix typo in README"), run([job("t", 600)], title="feat: x")])
        f = [x for x in s["fixes"] if x["fix"] == "Skip CI for docs-only changes"][0]
        self.assertEqual(f["minutes_saved"], 10)
        self.assertIn("paths-ignore", f["how"])

    def test_matrix_trim_on_prs(self):
        jobs = [job("test (py3.%d, os%d)" % (v, o), 120) for v in range(8, 11) for o in range(2)]
        s = stats([run(jobs, event="pull_request")])
        f = [x for x in s["fixes"] if x["fix"].startswith("Trim the test matrix")][0]
        self.assertEqual(f["minutes_saved"], 8)  # 12 PR minutes x (1 - 2/6)

    def test_small_matrix_no_trim(self):
        jobs = [job("test (py3.%d)" % v, 600) for v in range(3)]
        self.assertFalse([x for x in stats([run(jobs, event="pull_request")])["fixes"] if "matrix" in x["fix"]])

    def test_duplicate_fix_names_default_branch(self):
        s = stats([run([job("t", 600)], event="push", sha="z"), run([job("t", 600)], event="pull_request", sha="z")])
        f = [x for x in s["fixes"] if x["fix"].startswith("Stop double runs")][0]
        self.assertIn("branches: [main]", f["how"])

    def test_tiny_savings_dropped(self):
        s = stats([run([job("t", 60)], title="docs: x")])
        self.assertEqual(s["fixes"], [])


class Window(unittest.TestCase):
    def test_full_window_uses_since_and_fetch_time(self):
        s = stats([run([job()])])
        self.assertEqual((s["window"]["from"], s["window"]["to"], s["window"]["partial"]), ("2026-12-01", "2026-12-31", False))
        self.assertEqual(s["window"]["days"], 30.0)
        self.assertTrue(s["projected_30d"]["reliable"])

    def test_partial_window_uses_fetched_runs(self):
        runs = [run([job("t", 600)], at=0), run([job("t", 600)], at=60 * 12)]
        s = stats(runs, fetch={"stopped": "fetched the newest 2 of 900 runs"})
        self.assertTrue(s["window"]["partial"])
        self.assertEqual(s["window"]["days"], 0.5)
        self.assertFalse(s["projected_30d"]["reliable"])
        text = "\n".join(c.receipt(s))
        self.assertIn("sample: fetched the newest 2 of 900", text)
        self.assertNotIn("projected", text)


def fake_api(pages, remaining=4000):
    """pages: dict of path prefix -> list of bodies served in order."""
    calls = []

    def api(path):
        calls.append(path)
        for prefix, bodies in pages.items():
            if prefix in path:
                body = bodies.pop(0) if len(bodies) > 1 else bodies[0]
                if isinstance(body, Exception):
                    raise body
                return body, (remaining(len(calls)) if callable(remaining) else remaining)
        raise AssertionError("unexpected path " + path)
    return api, calls


def raw_run(i, sha="s"):
    return {"id": i, "name": "CI", "workflow_id": 1, "path": ".github/workflows/ci.yml", "event": "push",
            "status": "completed", "conclusion": "success", "head_sha": sha, "head_branch": "main", "run_attempt": 1,
            "created_at": iso(T0), "updated_at": iso(T0), "run_started_at": iso(T0),
            "actor": {"login": "someone"}, "head_commit": {"message": "fix: x\n\nbody", "author": {"email": "a@b.c"}},
            "head_repository": {"id": 7, "full_name": "forkowner/r"}}


class Fetch(unittest.TestCase):
    def test_paginates_runs_and_jobs_and_slims(self):
        page1 = {"total_count": 105, "workflow_runs": [raw_run(i) for i in range(100)]}
        page2 = {"total_count": 105, "workflow_runs": [raw_run(i) for i in range(100, 105)]}
        api, calls = fake_api({"repos/o/r/actions/runs?": [page1, page2],
                               "/jobs?": [{"jobs": [dict(job(), extra="drop")]}],
                               "repos/o/r": [{"private": False, "default_branch": "main"}]})
        with mock.patch.object(c, "api", api):
            d = c.fetch("o/r", dt.date(2026, 12, 1), 500, log=io.StringIO())
        self.assertEqual(len(d["runs"]), 105)
        self.assertIsNone(d["fetch"]["stopped"])
        self.assertIn("created=%3E%3D2026-12-01", calls[1])
        self.assertIn("filter=all", calls[3])
        r = d["runs"][0]
        self.assertNotIn("actor", r)
        self.assertNotIn("head_commit", r)
        self.assertEqual(r["commit_title"], "fix: x")
        self.assertNotIn("extra", r["jobs"][0])
        self.assertNotIn("a@b.c", json.dumps(d))
        self.assertNotIn("forkowner", json.dumps(d))
        self.assertEqual(r["head_repo"], 7)
        self.assertFalse(d["private"])

    def test_limit_marks_sample(self):
        api, _ = fake_api({"actions/runs?": [{"total_count": 900, "workflow_runs": [raw_run(i) for i in range(100)]}],
                           "/jobs?": [{"jobs": [job()]}], "repos/o/r": [{"private": True}]})
        with mock.patch.object(c, "api", api):
            d = c.fetch("o/r", dt.date(2026, 12, 1), 10, log=io.StringIO())
        self.assertEqual(len(d["runs"]), 10)
        self.assertEqual(d["fetch"]["stopped"], "fetched the newest 10 of 900 runs")

    def test_rate_limit_stops_and_keeps_runs(self):
        api, calls = fake_api({"actions/runs?": [{"total_count": 50, "workflow_runs": [raw_run(i) for i in range(50)]}],
                               "/jobs?": [{"jobs": [job()]}], "repos/o/r": [{"private": True}]},
                              remaining=lambda n: 1000 - 200 * n)  # 800, 600, 400, 200, 0 ...
        log = io.StringIO()
        with mock.patch.object(c, "api", api):
            d = c.fetch("o/r", dt.date(2026, 12, 1), 500, log=log)
        self.assertEqual(len(d["runs"]), 3)
        self.assertIn("rate limit", d["fetch"]["stopped"])
        self.assertIn("stopping early", log.getvalue())
        self.assertEqual(len(calls), 5)

    def test_progress_line_every_25_runs(self):
        api, _ = fake_api({"actions/runs?": [{"total_count": 30, "workflow_runs": [raw_run(i) for i in range(30)]}],
                           "/jobs?": [{"jobs": [job()]}], "repos/o/r": [{"private": True}]})
        log = io.StringIO()
        with mock.patch.object(c, "api", api):
            c.fetch("o/r", dt.date(2026, 12, 1), 500, log=log)
        self.assertEqual(log.getvalue(), "ci_receipt: 25/30 runs fetched\n")

    def test_failure_after_first_run_keeps_partial(self):
        api, _ = fake_api({"actions/runs?": [{"total_count": 2, "workflow_runs": [raw_run(1), raw_run(2)]}],
                           "/jobs?": [{"jobs": [job()]}, c.GhError("HTTP 502")], "repos/o/r": [{"private": True}]})
        with mock.patch.object(c, "api", api):
            d = c.fetch("o/r", dt.date(2026, 12, 1), 500, log=io.StringIO())
        self.assertEqual(len(d["runs"]), 1)
        self.assertIn("fetch failed after 1 runs", d["fetch"]["stopped"])

    def test_failure_on_first_call_raises(self):
        api, _ = fake_api({"repos/o/r": [c.GhError("HTTP 404: Not Found")]})
        with mock.patch.object(c, "api", api), self.assertRaises(c.GhError):
            c.fetch("o/r", dt.date(2026, 12, 1), 500, log=io.StringIO())

    def test_api_parses_rate_limit_header(self):
        out = "HTTP/2.0 200 OK\r\nContent-Type: application/json\r\nX-Ratelimit-Remaining: 42\r\n\r\n{\"a\": 1}"
        with mock.patch.object(c, "gh", return_value=out):
            self.assertEqual(c.api("x"), ({"a": 1}, 42))
        with mock.patch.object(c, "gh", return_value="HTTP/2.0 200 OK\n\nnot json"):
            with self.assertRaises(c.GhError):
                c.api("x")

    def test_gh_missing_and_failing(self):
        with mock.patch.object(c.subprocess, "run", side_effect=OSError):
            with self.assertRaisesRegex(c.GhError, "gh not found"):
                c.gh("api", "x")
        res = mock.Mock(returncode=1, stderr="gh: Not Found (HTTP 404)\n", stdout="")
        with mock.patch.object(c.subprocess, "run", return_value=res):
            with self.assertRaisesRegex(c.GhError, "HTTP 404"):
                c.gh("api", "x")


class Main(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def write(self, data, name="runs.json"):
        p = os.path.join(self.tmp, name)
        with open(p, "w") as fh:
            fh.write(data if isinstance(data, str) else json.dumps(data))
        return p

    def main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = c.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def sample(self):
        return doc([run([job("t", 600, labels=["macos-latest"]), job("l", 61)], sha="s1"),
                    run([job("t", 600, at=3, labels=["macos-latest"])], sha="s2", at=3, end=13),
                    run([job("t", 120, conclusion="failure"), job("t", 120, at=20, attempt=2)], sha="s3", at=30, end=60)],
                   private=False)

    def test_text_receipt(self):
        code, out, err = self.main("--from-json", self.write(self.sample()))
        self.assertEqual(code, 0, err)
        self.assertIn("GITHUB ACTIONS RECEIPT", out)
        self.assertIn("CHEAPEST FIXES", out)
        receipt = out.split("\n\nCHEAPEST FIXES (")[0]
        for line in receipt.splitlines():
            self.assertLessEqual(len(line), c.WIDTH, line)

    def test_json_shape(self):
        code, out, _ = self.main("--from-json", self.write(self.sample()), "--json")
        s = json.loads(out)
        for key in ("repo", "window", "runs", "jobs", "billable_minutes", "list_usd", "amount_due_usd",
                    "amount_due_note", "projected_30d", "by_runner", "by_workflow", "waste", "flaky", "slowest",
                    "queue_min", "fixes", "rates_as_of"):
            self.assertIn(key, s)
        for k in c.WASTE_ORDER:
            self.assertEqual(set(s["waste"][k]), {"minutes", "usd", "jobs"})
        for f in s["fixes"]:
            self.assertEqual(set(f), {"fix", "minutes_saved", "usd_saved", "how", "basis"})
        self.assertEqual(s["amount_due_usd"], 0.0)

    def test_markdown(self):
        code, out, _ = self.main("--from-json", self.write(self.sample()), "--md", "--repo", "x/y")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("## CI receipt: x/y"))
        self.assertIn("public repos pay $0", out)

    def test_svg_valid(self):
        for extra in ([], ["--square", "--theme", "dark"], ["--no-credit"]):
            path = os.path.join(self.tmp, "card.svg")
            code, out, err = self.main("--from-json", self.write(self.sample()), "--svg", path, *extra)
            self.assertEqual(code, 0, err)
            root = ET.parse(path).getroot()
            self.assertTrue(root.tag.endswith("svg"))
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            self.assertEqual("agent-skills" in text, "--no-credit" not in extra)
            if "--square" in extra:
                self.assertEqual(root.get("width"), root.get("height"))
                self.assertIn(c.THEMES["dark"]["paper"], text)

    def test_square_svg_stays_square_when_tall(self):
        s = stats([run([job("j%d" % i, 60, labels=["ubuntu-latest-%d-cores" % n])]) for i, n in enumerate((4, 8, 16, 32, 64, 96))])
        root = ET.fromstring(c.svg(c.receipt(s) * 3, square=True).split("\n", 1)[1])
        self.assertEqual(root.get("width"), root.get("height"))
        self.assertGreater(int(root.get("height")), 1080)

    def test_svg_escapes(self):
        s = stats([run([job("<b>&", 60)], name="A&B <x>")])
        ET.fromstring(c.svg(c.receipt(s, card=True)).split("\n", 1)[1])

    def test_rate_flag(self):
        code, out, _ = self.main("--from-json", self.write(self.sample()), "--json", "--rate", "macos=0")
        self.assertEqual(json.loads(out)["list_usd"], 0.04)  # 6 Linux minutes left
        code, _, err = self.main("--from-json", self.write(self.sample()), "--rate", "macos")
        self.assertEqual(code, 1)
        self.assertIn("bad --rate", err)

    def test_bad_inputs(self):
        self.assertEqual(self.main("--from-json", os.path.join(self.tmp, "missing.json"))[0], 1)
        self.assertEqual(self.main("--from-json", self.write("not json"))[0], 1)
        self.assertEqual(self.main("--from-json", self.write([1, 2]))[0], 1)
        self.assertEqual(self.main("--from-json", self.write({"runs": [{"status": "completed"}]}))[0], 1)

    def test_no_runs_exit_2(self):
        code, _, err = self.main("--from-json", self.write(doc([])))
        self.assertEqual(code, 2)
        self.assertIn("no completed workflow runs", err)

    def test_gh_failure_exit_1(self):
        with mock.patch.object(c, "gh", side_effect=c.GhError("gh api failed: HTTP 404")):
            code, _, err = self.main("--repo", "o/missing")
        self.assertEqual(code, 1)
        self.assertIn("HTTP 404", err)

    def test_save_json_round_trip(self):
        d = self.sample()
        path = os.path.join(self.tmp, "saved.json")
        with mock.patch.object(c, "fetch", return_value=d):
            code, live, _ = self.main("--repo", "o/r", "--save-json", path, "--json")
        self.assertEqual(code, 0)
        code, offline, _ = self.main("--from-json", path, "--json")
        self.assertEqual(json.loads(live), json.loads(offline))


if __name__ == "__main__":
    unittest.main()
