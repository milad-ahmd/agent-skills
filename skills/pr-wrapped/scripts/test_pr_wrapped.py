#!/usr/bin/env python3
"""Tests for pr_wrapped.py (stdlib unittest, no network).

Run: python3 -m unittest discover -s skills/pr-wrapped/scripts -p 'test_*.py'
Every PR is a synthetic fixture with fixed timestamps; `gh` is mocked.
"""
import datetime as dt
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pr_wrapped as w  # noqa: E402

SINCE = "2026-01-01"
NOW = dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc)


def at(s):
    return s if s.endswith("Z") or "+" in s[10:] else s + "Z"


def review(login, when, state="APPROVED", body="", comments=0, bot=False):
    return {"author": {"login": login, "__typename": "Bot" if bot else "User"}, "state": state,
            "submittedAt": at(when), "body": body, "comments": {"totalCount": comments}}


def pr(number, created, merged=None, author="alice", lines=10, reviews=(), comments=0, closed=None,
       bot=False, title=None):
    """GraphQL node shape, as fetch() and --save-json produce it."""
    return {"number": number, "title": title or "PR %d" % number, "url": "https://github.com/o/r/pull/%d" % number,
            "state": "MERGED" if merged else "CLOSED" if closed else "OPEN", "isDraft": False,
            "createdAt": at(created), "mergedAt": at(merged) if merged else None,
            "closedAt": at(merged or closed) if (merged or closed) else None,
            "additions": lines, "deletions": 0, "changedFiles": 1,
            "author": {"login": author, "__typename": "Bot" if bot else "User"},
            "comments": {"totalCount": comments},
            "reviews": {"totalCount": len(reviews), "nodes": list(reviews)}}


def stats(raw, **kw):
    kw.setdefault("now", NOW)
    return w.compute(w.normalise(raw), dt.date(2026, 1, 1), **kw)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def write(self, raw, name="prs.json"):
        path = os.path.join(self.tmp, name)
        with open(path, "w") as fh:
            json.dump(raw, fh)
        return path

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = w.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def json_main(self, raw, *args):
        code, out, err = self.run_main("--from-json", self.write(raw), "--since", SINCE, "--json", *args)
        self.assertEqual(code, 0, err)
        return json.loads(out)


def team():
    """Eight merged PRs with known numbers, plus an open and a closed one."""
    return [
        pr(1, "2026-03-02T09:00:00", "2026-03-02T10:00:00", lines=10, reviews=[review("bob", "2026-03-02T09:30:00")]),
        pr(2, "2026-03-03T09:00:00", "2026-03-03T11:00:00", lines=20, reviews=[review("bob", "2026-03-03T10:00:00")]),
        pr(3, "2026-03-04T09:00:00", "2026-03-04T12:00:00", author="bob", lines=30,
           reviews=[review("carol", "2026-03-04T11:00:00", "COMMENTED", "hm", 3), review("alice", "2026-03-04T11:30:00")]),
        pr(4, "2026-03-05T09:00:00", "2026-03-05T13:00:00", author="carol", lines=40,
           reviews=[review("bob", "2026-03-05T13:00:00")]),
        pr(5, "2026-03-06T09:00:00", "2026-03-06T14:00:00", lines=50, reviews=[review("bob", "2026-03-06T14:00:00")]),
        pr(6, "2026-03-09T09:00:00", "2026-03-09T15:00:00", author="bob", lines=60, comments=9,
           reviews=[review("alice", "2026-03-09T15:00:00")]),
        pr(7, "2026-03-10T09:00:00", "2026-03-10T16:00:00", lines=70, reviews=[review("bob", "2026-03-10T16:00:00")]),
        pr(8, "2026-03-11T09:00:00", "2026-03-11T17:00:00", author="carol", lines=900),  # self-merged, biggest
        pr(9, "2026-02-01T09:00:00", author="dave", lines=5),                            # still open
        pr(10, "2026-03-12T09:00:00", closed="2026-03-13T09:00:00", author="dave"),
    ]


class TestMath(unittest.TestCase):
    def test_median_odd_even_empty(self):
        self.assertEqual(w.median([3, 1, 2]), 2)
        self.assertEqual(w.median([4, 1, 3, 2]), 2.5)
        self.assertIsNone(w.median([]))

    def test_p90_nearest_rank(self):
        self.assertEqual(w.p90(list(range(1, 11))), 9)
        self.assertEqual(w.p90(list(range(1, 101))), 90)
        self.assertEqual(w.p90([7]), 7)
        self.assertEqual(w.p90([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]), 10)
        self.assertIsNone(w.p90([]))

    def test_human_durations(self):
        self.assertEqual(w.human(0.25), "15m")
        self.assertEqual(w.human(3), "3h")
        self.assertEqual(w.human(7.15), "7.2h")
        self.assertEqual(w.human(72), "3d")
        self.assertEqual(w.human(None), "n/a")

    def test_num(self):
        self.assertEqual(w.num(22.0), "22")
        self.assertEqual(w.num(130.5), "130.5")
        self.assertEqual(w.num(None), "n/a")


class TestStats(unittest.TestCase):
    def test_counts_and_timings(self):
        s = stats(team())
        self.assertEqual((s["prs"], s["merged"], s["open"], s["closed_unmerged"], s["authors"]), (10, 8, 1, 1, 4))
        self.assertEqual(s["time_to_merge_h"], {"median": 4.5, "p90": 8.0})
        # first outside review: 0.5, 1, 2, 4, 5, 6, 7 hours
        self.assertEqual(s["time_to_first_review_h"], {"median": 4.0, "p90": 7.0, "prs_reviewed": 7})
        self.assertEqual(s["size_lines"]["median"], 45)
        self.assertEqual(s["merged_without_review_pct"], 12.5)

    def test_review_load_counts_each_reviewer_once_per_pr(self):
        raw = [pr(1, "2026-03-02T09:00:00", "2026-03-02T10:00:00",
                  reviews=[review("bob", "2026-03-02T09:10:00", "COMMENTED", "x"), review("bob", "2026-03-02T09:20:00"),
                           review("alice", "2026-03-02T09:30:00", "COMMENTED", "self")])]
        rl = stats(raw)["review_load"]
        self.assertEqual((rl["reviews"], rl["reviewers"]), (1, 1))  # the author's own review is not counted

    def test_review_load_share_and_half(self):
        rl = stats(team())["review_load"]
        self.assertEqual(rl["reviews"], 8)
        self.assertEqual(rl["top"][0], {"login": "bob", "reviews": 5, "share_pct": 62.5})
        self.assertEqual(rl["top_reviewer_share_pct"], 62.5)
        self.assertEqual(rl["reviewers_for_half"], 1)

    def test_highlights(self):
        s = stats(team())
        self.assertEqual((s["biggest"]["number"], s["biggest"]["lines"]), (8, 900))
        self.assertEqual(s["most_discussed"]["number"], 6)
        lo = s["longest_open"]
        self.assertEqual((lo["number"], lo["still_open"]), (9, True))
        self.assertEqual(lo["days"], round((NOW - dt.datetime(2026, 2, 1, 9, tzinfo=dt.timezone.utc)).total_seconds() / 86400, 1))

    def test_empty(self):
        s = stats([])
        self.assertEqual(s["prs"], 0)
        self.assertIsNone(s["biggest"])
        self.assertEqual(s["archetype"]["name"], "The Quiet Repo")


class TestRubberStamp(unittest.TestCase):
    def check(self, lines=500, minutes=3, body="", comments=0, earlier=None):
        created = dt.datetime(2026, 4, 1, 9, 0)
        revs = [review("bob", (created + dt.timedelta(minutes=minutes)).isoformat(), body=body, comments=comments)]
        if earlier:
            revs.insert(0, review("carol", (created + dt.timedelta(minutes=1)).isoformat(), "COMMENTED", earlier))
        p = w.normalise([pr(1, created.isoformat(), "2026-04-01T10:00:00", lines=lines, reviews=revs)])[0]
        return w.is_rubber_stamp(p, 200)

    def test_fast_silent_big_approval_is_a_stamp(self):
        self.assertTrue(self.check())

    def test_not_a_stamp(self):
        self.assertFalse(self.check(lines=150))           # small PR
        self.assertFalse(self.check(lines=200))           # exactly N lines is not over N
        self.assertFalse(self.check(minutes=5))           # 5 min is not under 5
        self.assertFalse(self.check(minutes=30))
        self.assertFalse(self.check(body="LGTM, checked the migration"))
        self.assertFalse(self.check(comments=2))           # inline comments
        self.assertFalse(self.check(earlier="what about X?"))  # someone looked first

    def test_rate_uses_big_approved_merged_prs(self):
        raw = [pr(1, "2026-04-01T09:00:00", "2026-04-01T10:00:00", lines=500, reviews=[review("bob", "2026-04-01T09:02:00")]),
               pr(2, "2026-04-02T09:00:00", "2026-04-02T10:00:00", lines=500, reviews=[review("bob", "2026-04-02T09:50:00")]),
               pr(3, "2026-04-03T09:00:00", "2026-04-03T10:00:00", lines=500),  # no approval: not eligible
               pr(4, "2026-04-04T09:00:00", "2026-04-04T10:00:00", lines=10, reviews=[review("bob", "2026-04-04T09:01:00")])]
        rs = stats(raw)["rubber_stamp"]
        self.assertEqual((rs["count"], rs["eligible"], rs["rate_pct"], rs["prs"]), (1, 2, 50.0, [1]))
        self.assertEqual(stats(raw, stamp_lines=600)["rubber_stamp"]["eligible"], 0)


class TestOffHours(unittest.TestCase):
    def merged_at(self, when, tz):
        raw = [pr(1, "2026-05-01T09:00:00Z", when)]
        return stats(raw, tz=w.zone(tz))["off_hours_merges"]

    def test_friday_utc_is_saturday_in_tehran(self):
        # 2026-05-01 is a Friday. 21:00 UTC is Saturday 00:30 at +03:30.
        utc = self.merged_at("2026-05-01T21:00:00Z", "UTC")
        teh = self.merged_at("2026-05-01T21:00:00Z", "+03:30")
        self.assertEqual((utc["weekend"], utc["late_night"]), (0, 0))
        self.assertEqual((teh["weekend"], teh["late_night"], teh["either"]), (1, 1, 1))
        self.assertEqual(teh["either_pct"], 100.0)

    def test_saturday_utc_is_friday_in_los_angeles(self):
        la = self.merged_at("2026-05-02T03:00:00Z", "America/Los_Angeles")   # Fri 20:00 PDT
        self.assertEqual((la["weekend"], la["late_night"]), (0, 0))
        self.assertEqual(self.merged_at("2026-05-02T03:00:00Z", "UTC")["weekend"], 1)

    def test_offset_in_timestamp_is_respected(self):
        s = self.merged_at("2026-05-04T23:30:00+00:00", "-05:00")  # Monday 18:30 in -05:00
        self.assertEqual((s["weekend"], s["late_night"]), (0, 0))

    def test_zone_parsing(self):
        self.assertEqual(w.zone("UTC"), dt.timezone.utc)
        self.assertEqual(w.zone("-0700").utcoffset(None), dt.timedelta(hours=-7))
        with self.assertRaises(ValueError):
            w.zone("Mars/Olympus")


class TestBots(unittest.TestCase):
    def test_bot_detection(self):
        for a in ({"login": "dependabot", "__typename": "Bot"}, {"login": "renovate[bot]"},
                  {"login": "my-app[bot]"}, {"login": "Renovate"}, {"login": "zigpy-review-bot"},
                  {"login": "x", "is_bot": True}):
            self.assertTrue(w.person(a)["bot"], a)
        for a in ({"login": "abbot"}, {"login": "robotics-fan"}, None):
            self.assertFalse(w.person(a)["bot"], a)

    def test_bots_excluded_by_default(self):
        raw = team() + [pr(20, "2026-03-20T09:00:00", "2026-03-20T09:05:00", author="dependabot", bot=True, lines=5000),
                        pr(21, "2026-03-21T09:00:00", "2026-03-21T09:05:00", author="renovate[bot]", lines=10)]
        raw[0]["reviews"]["nodes"].append(review("copilot-pull-request-reviewer", "2026-03-02T09:01:00", "COMMENTED", "ai", bot=True))
        s = stats(raw)
        self.assertEqual((s["prs"], s["bot_prs_excluded"]), (10, 2))
        self.assertEqual(s["biggest"]["number"], 8)
        self.assertEqual(s["time_to_first_review_h"]["median"], 4.0)  # bot review ignored
        s = stats(raw, include_bots=True)
        self.assertEqual((s["prs"], s["bot_prs_excluded"], s["biggest"]["number"]), (12, 0, 20))


class TestArchetypeAndFixes(unittest.TestCase):
    def merged(self, n, hours=2, lines=30, reviewer="bob", author="alice", review_after=None):
        out = []
        for i in range(n):
            c = dt.datetime(2026, 6, 1 + i % 28, 10, 0)
            m = c + dt.timedelta(hours=hours)
            revs = [review(reviewer, (c + dt.timedelta(hours=review_after if review_after is not None else hours / 2)).isoformat())] if reviewer else []
            out.append(pr(100 + i, c.isoformat(), m.isoformat(), author=["alice", "carol", "dave"][i % 3] if author is None else author,
                          lines=lines, reviews=revs))
        return out

    def name(self, raw):
        return stats(raw)["archetype"]["name"]

    def test_archetypes_differ(self):
        self.assertEqual(self.name(self.merged(3)), "The Quiet Repo")
        self.assertEqual(self.name(self.merged(10, reviewer=None)), "The Self-Merge Society")
        self.assertEqual(self.name(self.merged(10, lines=500, review_after=0.02)), "The Rubber Stamp Factory")
        self.assertEqual(self.name(self.merged(12, author=None, hours=30)), "The One-Reviewer Band")
        self.assertEqual(self.name(self.merged(10, lines=600, hours=30, review_after=5)), "The Mega-PR Club")
        self.assertEqual(self.name(self.merged(10, hours=24 * 9, author="alice")), "The Slow Cookers")
        self.assertEqual(self.name(self.merged(10, hours=2, lines=30)), "The Speed Mergers")
        self.assertEqual(self.name(self.merged(10, hours=6, lines=30)), "The Small-Batch Pros")
        self.assertEqual(self.name(self.merged(10, hours=30, lines=120)), "The Steady Shippers")

    def test_night_shift(self):
        raw = [pr(i, "2026-06-0%dT20:00:00" % (i + 1), "2026-06-0%dT23:30:00" % (i + 1), lines=100,
                  reviews=[review("bob", "2026-06-0%dT21:00:00" % (i + 1))]) for i in range(6)]
        self.assertEqual(self.name(raw), "The Night Shift")

    def test_fixes_tied_to_numbers(self):
        raw = self.merged(10, reviewer=None, lines=900, hours=24 * 20)
        fx = {f["fix"]: f["why"] for f in stats(raw)["fixes"]}
        self.assertIn("PR size limit", fx)
        self.assertIn("900", fx["PR size limit"])
        self.assertIn("Required reviews", fx)
        self.assertIn("Stale PR sweep", fx)
        self.assertNotIn("Review rotation", fx)
        rot = {f["fix"] for f in stats(self.merged(12, author=None))["fixes"]}
        self.assertIn("Review rotation", rot)
        self.assertEqual(stats(self.merged(3, hours=2))["fixes"], [])  # Mon-Wed, under 10 reviews


class TestInputShapes(Base):
    def test_gh_pr_list_shape(self):
        raw = [{"number": 5, "title": "x", "url": "u", "state": "MERGED", "createdAt": "2026-03-01T10:00:00Z",
                "mergedAt": "2026-03-01T12:00:00Z", "closedAt": "2026-03-01T12:00:00Z", "additions": 300, "deletions": 50,
                "author": {"login": "alice", "is_bot": False}, "comments": [{"body": "a"}, {"body": "b"}],
                "reviews": [{"author": {"login": "bob"}, "state": "APPROVED", "submittedAt": "2026-03-01T10:01:00Z", "body": ""}]},
               {"number": 6, "title": "deps", "state": "MERGED", "createdAt": "2026-03-02T10:00:00Z",
                "mergedAt": "2026-03-02T10:01:00Z", "additions": 1, "deletions": 1,
                "author": {"login": "app/dependabot", "is_bot": True}, "comments": [], "reviews": []}]
        s = self.json_main(raw)
        self.assertEqual((s["prs"], s["bot_prs_excluded"]), (1, 1))
        self.assertEqual(s["most_discussed"]["comments"], 2)
        self.assertEqual(s["biggest"]["lines"], 350)
        self.assertEqual(s["rubber_stamp"]["count"], 1)

    def test_wrapped_object_and_since_filter(self):
        s = self.json_main({"prs": team() + [pr(99, "2025-12-31T23:00:00", "2026-01-01T01:00:00")]})
        self.assertEqual(s["prs"], 10)

    def test_bad_input_exit_1(self):
        bad = os.path.join(self.tmp, "bad.json")
        with open(bad, "w") as fh:
            fh.write("{not json")
        self.assertEqual(self.run_main("--from-json", bad)[0], 1)
        self.assertEqual(self.run_main("--from-json", self.write([{"title": "no number"}]))[0], 1)
        self.assertEqual(self.run_main("--from-json", os.path.join(self.tmp, "missing.json"))[0], 1)
        self.assertEqual(self.run_main("--from-json", self.write([]), "--since", "yesterday")[0], 1)
        self.assertEqual(self.run_main("--from-json", self.write([]), "--tz", "Nowhere/Land")[0], 1)

    def test_no_prs_exit_2(self):
        code, _, err = self.run_main("--from-json", self.write([pr(1, "2025-06-01T10:00:00")]), "--since", SINCE)
        self.assertEqual(code, 2)
        self.assertIn("no PRs", err)


class TestOutputs(Base):
    def test_json_shape(self):
        s = self.json_main(team())
        for k in ("since", "timezone", "prs", "merged", "window", "time_to_first_review_h", "time_to_merge_h",
                  "size_lines", "merged_without_review_pct", "rubber_stamp", "off_hours_merges", "review_load",
                  "longest_open", "biggest", "most_discussed", "archetype", "fixes", "repo", "fetch"):
            self.assertIn(k, s)
        self.assertEqual(set(s["archetype"]), {"name", "rule"})
        self.assertEqual(s["window"], {"first_created": "2026-02-01", "last_created": "2026-03-12"})

    def svg(self, *args):
        path = os.path.join(self.tmp, "card.svg")
        code, out, err = self.run_main("--from-json", self.write(team()), "--since", SINCE, "--repo", "o/r",
                                       "--svg", path, *args)
        self.assertEqual(code, 0, err)
        with open(path) as fh:
            body = fh.read()
        return ET.fromstring(body), body, out

    def test_svg_valid_both_sizes_and_themes(self):
        root, body, out = self.svg()
        self.assertEqual((root.get("width"), root.get("height")), ("1200", "630"))
        self.assertIn("card written to", out)
        self.assertIn("agent-skills", body)
        root, body, _ = self.svg("--square", "--theme", "light", "--no-credit")
        self.assertEqual((root.get("width"), root.get("height")), ("1080", "1080"))
        self.assertNotIn("agent-skills", body)
        self.assertIn(w.THEMES["light"]["bg"], body)

    def test_svg_escapes_repo(self):
        path = os.path.join(self.tmp, "c.svg")
        self.run_main("--from-json", self.write(team()), "--since", SINCE, "--repo", "a&b/<x>", "--svg", path)
        with open(path) as fh:
            ET.fromstring(fh.read())

    def test_logins_hidden_by_default(self):
        _, body, _ = self.svg()
        code, md, _ = self.run_main("--from-json", self.write(team()), "--since", SINCE, "--md")
        self.assertEqual(code, 0)
        for login in ("alice", "bob", "carol", "dave"):
            self.assertNotIn(login, body)
            self.assertNotIn(login, md)
        self.assertIn("One reviewer did 62%", md)
        for title in ("PR 8", "PR 9"):
            self.assertNotIn(title, body)
        _, body, _ = self.svg("--show-names")
        self.assertIn("@bob did 62%", body)
        code, md, _ = self.run_main("--from-json", self.write(team()), "--since", SINCE, "--md", "--show-names")
        self.assertIn("@bob", md)

    def test_text_report(self):
        code, out, _ = self.run_main("--from-json", self.write(team()), "--since", SINCE)
        self.assertEqual(code, 0)
        self.assertIn("time to merge    median 4.5h, p90 8h", out)
        self.assertIn("1 person did half", out)
        self.assertNotIn("Process fixes:", out)
        code, out, _ = self.run_main("--from-json", self.write(team() * 2), "--since", SINCE)
        self.assertIn("Process fixes:\n- Review rotation: one reviewer did 62%", out)

    def test_unwritable_svg_exit_1(self):
        code, _, err = self.run_main("--from-json", self.write(team()), "--since", SINCE,
                                     "--svg", os.path.join(self.tmp, "nope", "card.svg"))
        self.assertEqual(code, 1)
        self.assertIn("could not write", err)


def page(nodes, has_next=False, cursor="c1", remaining=4000, total=None):
    return json.dumps({"data": {"rateLimit": {"cost": 1, "remaining": remaining, "resetAt": "2026-12-01T00:00:00Z"},
                                "search": {"issueCount": total if total is not None else len(nodes),
                                           "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
                                           "nodes": nodes}}})


def done(stdout="", code=0, stderr=""):
    return subprocess.CompletedProcess([], code, stdout, stderr)


class TestGh(Base):
    def gh_main(self, responses, *args):
        with mock.patch.object(w.subprocess, "run", side_effect=responses) as run:
            code, out, err = self.run_main("--repo", "o/r", "--since", SINCE, *args)
        return code, out, err, run

    def test_gh_missing(self):
        code, _, err, _ = self.gh_main(OSError("no gh"))
        self.assertEqual(code, 1)
        self.assertIn("gh not found", err)

    def test_gh_fails(self):
        code, _, err, _ = self.gh_main([done(code=1, stderr="HTTP 401\ngh: To get started, run: gh auth login")])
        self.assertEqual(code, 1)
        self.assertIn("failed: gh: To get started", err)
        self.assertNotIn("['", err)

    def test_not_json_and_graphql_errors(self):
        self.assertEqual(self.gh_main([done("<html>")])[0], 1)
        code, _, err, _ = self.gh_main([done(json.dumps({"errors": [{"message": "Could not resolve to a Repository"}]}))])
        self.assertEqual(code, 1)
        self.assertIn("Could not resolve", err)

    def test_pagination_limit_and_query(self):
        first = [pr(i, "2026-03-%02dT10:00:00" % i, "2026-03-%02dT11:00:00" % i) for i in range(1, 4)]
        second = [pr(i, "2026-02-%02dT10:00:00" % i, "2026-02-%02dT11:00:00" % i) for i in range(4, 6)]
        save = os.path.join(self.tmp, "saved.json")
        code, out, err, run = self.gh_main([done(page(first + [{}], True, total=9)), done(page(second, True, total=9))],
                                           "--limit", "5", "--json", "--save-json", save)
        self.assertEqual(code, 0, err)
        s = json.loads(out)
        self.assertEqual(s["prs"], 5)
        self.assertEqual(run.call_count, 2)
        args = run.call_args_list[1][0][0]
        self.assertIn("after=c1", args)
        self.assertIn("n=2", args)  # only the 2 PRs still needed for --limit 5
        self.assertIn("q=repo:o/r is:pr created:>=2026-01-01 sort:created-desc", run.call_args_list[0][0][0])
        self.assertIn("fetched the newest 5 of 9", s["fetch"]["stopped"])
        self.assertEqual(s["since"], "2026-02-04")  # truncated: label the window actually fetched
        with open(save) as fh:
            saved = json.load(fh)
        self.assertEqual(len(saved), 5)
        self.assertEqual(self.json_main(saved)["prs"], 5)

    def test_page_size_respects_limit(self):
        _, _, _, run = self.gh_main([done(page([pr(1, "2026-03-01T10:00:00", "2026-03-01T11:00:00")]))], "--limit", "7")
        self.assertIn("n=7", run.call_args_list[0][0][0])

    def test_stops_on_low_rate_limit(self):
        nodes = [pr(1, "2026-03-01T10:00:00", "2026-03-01T11:00:00")]
        code, out, err, run = self.gh_main([done(page(nodes, True, remaining=20, total=400))], "--json")
        self.assertEqual(code, 0)
        self.assertEqual(run.call_count, 1)
        self.assertIn("rate limit", json.loads(out)["fetch"]["stopped"])
        self.assertIn("stopping early", err)

    def test_mid_pagination_failure_keeps_pages(self):
        nodes = [pr(1, "2026-03-01T10:00:00", "2026-03-01T11:00:00")]
        code, out, err, _ = self.gh_main([done(page(nodes, True, total=100)), done(code=1, stderr="HTTP 502")], "--json")
        self.assertEqual(code, 0, err)
        s = json.loads(out)
        self.assertEqual(s["prs"], 1)
        self.assertIn("fetch failed after 1 PRs", s["fetch"]["stopped"])

    def test_default_repo_from_gh(self):
        nodes = [pr(1, "2026-03-01T10:00:00", "2026-03-01T11:00:00")]
        with mock.patch.object(w.subprocess, "run", side_effect=[done("me/proj\n"), done(page(nodes))]) as run:
            code, out, _ = self.run_main("--since", SINCE, "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["repo"], "me/proj")
        self.assertEqual(run.call_args_list[0][0][0][:3], ["gh", "repo", "view"])


if __name__ == "__main__":
    unittest.main()
