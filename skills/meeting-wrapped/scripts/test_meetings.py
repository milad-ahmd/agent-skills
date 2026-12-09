#!/usr/bin/env python3
"""Tests for meetings.py (stdlib unittest, no network).

Run: python3 -m unittest discover -s skills/meeting-wrapped/scripts -p 'test_*.py'
Every test writes a synthetic .ics to a temp dir, so no real calendar is ever read. The report zone is
pinned to UTC and "today" to 2026-12-10; every test passes --year.
"""
import datetime as dt
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import meetings as mt  # noqa: E402

mt.TZ = dt.timezone.utc
mt.TODAY = dt.date(2026, 12, 10)


def ev(*lines, uid=None, start=None, end=None):
    body = ["BEGIN:VEVENT"]
    if uid:
        body.append("UID:" + uid)
    if start:
        body.append("DTSTART:" + start)
    if end:
        body.append("DTEND:" + end)
    return "\r\n".join(body + list(lines) + ["END:VEVENT"]) + "\r\n"


def cal(*events):
    return "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n" + "".join(events) + "END:VCALENDAR\r\n"


def people(*names, declined=()):
    out = ["ORGANIZER;CN=Org:mailto:%s@example.test" % names[0]]
    for n in names:
        out.append("ATTENDEE;PARTSTAT=%s:mailto:%s@example.test" % ("DECLINED" if n in declined else "ACCEPTED", n))
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def write(self, body, name="cal.ics"):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as fh:
            fh.write(body if isinstance(body, bytes) else body.encode("utf-8"))
        return path

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = mt.main([str(a) for a in args])
        return code, out.getvalue(), err.getvalue()

    def stats(self, path, *args):
        code, out, err = self.run_main(path, "--year", 2025, "--json", *args)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def starts(self, body, me=()):
        """UTC start times of every occurrence, and the warnings."""
        warn = mt.Warnings()
        events, _, _ = mt.load([self.write(body)], set(me), warn)
        occ = mt.occurrences(events, dt.datetime(2027, 1, 2, tzinfo=dt.timezone.utc), warn)
        return sorted(o["start"].astimezone(dt.timezone.utc).strftime("%Y-%m-%d %H:%M") for o in occ), warn.lines()


class TestParsing(Base):
    def test_folded_lines_even_inside_utf8(self):
        title = "Café sync — planning"
        raw = ("SUMMARY:" + title).encode()
        cut = raw.index("é".encode()) + 1  # fold in the middle of a two-byte character
        folded = raw[:cut] + b"\r\n " + raw[cut:]
        body = cal(ev(uid="a", start="20250106T090000Z", end="20250106T100000Z")).encode()
        body = body.replace(b"END:VEVENT", folded + b"\r\nEND:VEVENT")
        warn = mt.Warnings()
        events, _, _ = mt.load([self.write(b"\xef\xbb\xbf" + body)], set(), warn)
        self.assertEqual(events[0]["title"], title)

    def test_quoted_params_with_colons_and_commas(self):
        name, params, value = mt.content_line('ATTENDEE;CN="Doe, Jane: PM";PARTSTAT=DECLINED:MAILTO:Jane@Example.test')
        self.assertEqual((name, params["CN"], params["PARTSTAT"]), ("ATTENDEE", "Doe, Jane: PM", "DECLINED"))
        self.assertEqual(mt.mail(value), "jane@example.test")

    def test_valarm_and_vtimezone_do_not_leak(self):
        body = cal("BEGIN:VTIMEZONE\r\nTZID:X\r\nBEGIN:STANDARD\r\nDTSTART:19701025T030000\r\n"
                   "RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU\r\nEND:STANDARD\r\nEND:VTIMEZONE\r\n",
                   ev("BEGIN:VALARM", "ACTION:EMAIL", "DURATION:PT5H", "ATTENDEE:mailto:x@example.test",
                      "SUMMARY:alarm", "TRIGGER:-PT10M", "END:VALARM", "SUMMARY:Real",
                      uid="a", start="20250106T090000Z", end="20250106T093000Z"))
        warn = mt.Warnings()
        events, _, _ = mt.load([self.write(body)], set(), warn)
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0]["title"], events[0]["people"]), ("Real", None))
        self.assertEqual(events[0]["length"], dt.timedelta(minutes=30))
        self.assertEqual(warn.lines(), [])

    def test_tzid_iana_windows_mozilla_and_unknown(self):
        body = cal(ev("DTSTART;TZID=America/New_York:20250106T090000", "DURATION:PT1H", uid="ny"),
                   ev('DTSTART;TZID="W. Europe Standard Time":20250107T090000', "DURATION:PT1H", uid="win"),
                   ev("DTSTART;TZID=/mozilla.org/20050126_1/Asia/Tokyo:20250108T090000", "DURATION:PT1H", uid="moz"),
                   ev("DTSTART;TZID=Mars/Olympus:20250109T090000", "DURATION:PT1H", uid="odd"))
        got, warns = self.starts(body)
        self.assertEqual(got, ["2025-01-06 14:00", "2025-01-07 08:00", "2025-01-08 00:00", "2025-01-09 09:00"])
        self.assertTrue(any("Mars/Olympus" in w for w in warns))
        for name in mt.WINDOWS.values():  # every mapped Windows zone resolves on this machine
            mt.ZoneInfo(name)

    def test_utc_floating_and_duration(self):
        body = cal(ev("DURATION:PT1H30M", uid="a", start="20250106T090000"),
                   ev(uid="b", start="20250107T090000Z", end="20250107T093000Z"))
        s = self.stats(self.write(body))
        self.assertEqual(s["listed_hours"], 2.0)  # 1.5 h + 0.5 h
        self.assertEqual(s["longest_meeting"]["minutes"], 90)

    def test_all_day_and_zero_length_left_out(self):
        body = cal(ev("DTSTART;VALUE=DATE:20250106", "DTEND;VALUE=DATE:20250107", uid="h"),
                   ev(uid="d", start="20250107", end="20250108"),
                   ev(uid="z", start="20250108T090000Z"),
                   ev(uid="m", start="20250109T090000Z", end="20250109T100000Z"))
        s = self.stats(self.write(body))
        self.assertEqual(s["meetings"], 1)
        self.assertEqual(s["skipped"], {"all-day": 2, "zero-length": 1})


class TestRecurrence(Base):
    def test_weekly_byday_list_until(self):
        body = cal(ev("RRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR;UNTIL=20250117T235959Z", uid="a",
                      start="20250106T090000Z", end="20250106T091500Z"))
        got, _ = self.starts(body)
        self.assertEqual([g[:10] for g in got], ["2025-01-06", "2025-01-08", "2025-01-10",
                                                 "2025-01-13", "2025-01-15", "2025-01-17"])

    def test_count_interval_and_daily(self):
        got, _ = self.starts(cal(ev("RRULE:FREQ=WEEKLY;INTERVAL=2;COUNT=3;WKST=SU", uid="a",
                                    start="20250107T100000Z", end="20250107T103000Z")))
        self.assertEqual([g[:10] for g in got], ["2025-01-07", "2025-01-21", "2025-02-04"])
        got, warns = self.starts(cal(ev("RRULE:FREQ=DAILY;INTERVAL=3;COUNT=4", uid="b",
                                        start="20250101T100000Z", end="20250101T103000Z")))
        self.assertEqual([g[:10] for g in got], ["2025-01-01", "2025-01-04", "2025-01-07", "2025-01-10"])
        self.assertEqual(warns, [])

    def test_monthly_byday_ordinals_and_bymonthday(self):
        got, _ = self.starts(cal(ev("RRULE:FREQ=MONTHLY;BYDAY=-1FR;COUNT=3", uid="a",
                                    start="20250131T150000Z", end="20250131T160000Z")))
        self.assertEqual([g[:10] for g in got], ["2025-01-31", "2025-02-28", "2025-03-28"])
        got, _ = self.starts(cal(ev("RRULE:FREQ=MONTHLY;BYDAY=2TU;COUNT=2", uid="b",
                                    start="20250114T150000Z", end="20250114T160000Z")))
        self.assertEqual([g[:10] for g in got], ["2025-01-14", "2025-02-11"])
        got, _ = self.starts(cal(ev("RRULE:FREQ=MONTHLY;BYMONTHDAY=31;COUNT=3", uid="c",
                                    start="20250131T150000Z", end="20250131T160000Z")))
        self.assertEqual([g[:10] for g in got], ["2025-01-31", "2025-03-31", "2025-05-31"])  # short months skipped

    def test_yearly_leap_day(self):
        got, _ = self.starts(cal(ev("RRULE:FREQ=YEARLY;COUNT=2", uid="a", start="20240229T100000Z",
                                    end="20240229T110000Z")))
        self.assertEqual([g[:10] for g in got], ["2024-02-29"])  # 2025-2027 have no Feb 29, 2028 is past the horizon

    def test_exdate_after_count(self):
        body = cal(ev("DTSTART;TZID=Europe/Berlin:20250106T100000", "DTEND;TZID=Europe/Berlin:20250106T103000",
                      "RRULE:FREQ=DAILY;COUNT=5", "EXDATE;TZID=Europe/Berlin:20250107T100000,20250109T100000",
                      uid="a"))
        got, _ = self.starts(body)
        self.assertEqual([g[:10] for g in got], ["2025-01-06", "2025-01-08", "2025-01-10"])

    def test_recurrence_id_moves_and_cancels(self):
        body = cal(ev("RRULE:FREQ=WEEKLY;COUNT=3", "SUMMARY:Sync", uid="s", start="20250106T090000Z",
                      end="20250106T100000Z"),
                   ev("RECURRENCE-ID:20250113T090000Z", "SUMMARY:Sync moved", uid="s",
                      start="20250114T150000Z", end="20250114T170000Z"),
                   ev("RECURRENCE-ID:20250120T090000Z", "STATUS:CANCELLED", uid="s",
                      start="20250120T090000Z", end="20250120T100000Z"))
        s = self.stats(self.write(body))
        self.assertEqual(s["meetings"], 2)
        self.assertEqual(s["listed_hours"], 3.0)
        self.assertEqual(s["skipped"], {"cancelled": 1})
        self.assertEqual(s["recurring"][0]["occurrences"], 2)

    def test_unsupported_rule_counts_first_only(self):
        got, warns = self.starts(cal(ev("RRULE:FREQ=MONTHLY;BYDAY=MO;BYSETPOS=1", uid="a",
                                        start="20250106T090000Z", end="20250106T100000Z")))
        self.assertEqual(len(got), 1)
        self.assertTrue(any("BYSETPOS" in w and "first occurrence" in w for w in warns))

    def test_until_as_date_is_inclusive(self):
        got, _ = self.starts(cal(ev("RRULE:FREQ=DAILY;UNTIL=20250108", uid="a", start="20250106T090000Z",
                                    end="20250106T100000Z")))
        self.assertEqual(len(got), 3)

    def test_wall_time_kept_across_dst(self):
        got, _ = self.starts(cal(ev("DTSTART;TZID=America/New_York:20250303T090000", "DURATION:PT30M",
                                    "RRULE:FREQ=WEEKLY;COUNT=2", uid="a")))
        self.assertEqual(got, ["2025-03-03 14:00", "2025-03-10 13:00"])  # US DST starts 2025-03-09


class TestFilters(Base):
    def test_cancelled_and_declined(self):
        body = cal(ev("STATUS:CANCELLED", uid="c", start="20250106T090000Z", end="20250106T100000Z"),
                   ev(*people("me", "bo", declined=("me",)), uid="d", start="20250107T090000Z", end="20250107T100000Z"),
                   ev(*people("me", "bo"), uid="k", start="20250108T090000Z", end="20250108T100000Z"))
        path = self.write(body.replace("mailto:me@", "MAILTO:Me@"))
        s = self.stats(path, "--me", "ME@example.test")
        self.assertEqual(s["meetings"], 1)
        self.assertEqual(s["skipped"], {"cancelled": 1, "declined": 1})
        apple = self.write(cal(ev("ATTENDEE;EMAIL=me@example.test;PARTSTAT=DECLINED:urn:uuid:1234",
                                  uid="x", start="20250109T090000Z", end="20250109T100000Z"),
                               ev(uid="y", start="20250110T090000Z", end="20250110T100000Z")), "apple.ics")
        self.assertEqual(self.stats(apple, "--me", "me@example.test")["skipped"], {"declined": 1})
        s = self.stats(path)
        self.assertEqual(s["meetings"], 2)
        self.assertTrue(any("no --me" in n for n in s["notes"]))

    def test_duplicates_across_files_zip_and_folder(self):
        body = cal(ev(uid="same", start="20250106T090000Z", end="20250106T100000Z"))
        folder = os.path.join(self.tmp, "export")
        os.mkdir(folder)
        for n in ("work.ics", "copy.ics"):
            with open(os.path.join(folder, n), "w") as fh:
                fh.write(body)
        zpath = os.path.join(self.tmp, "export.zip")
        with zipfile.ZipFile(zpath, "w") as z:
            z.writestr("someone@example.test.ics", body)
        self.assertEqual(self.stats(folder)["meetings"], 1)
        code, out, _ = self.run_main(zpath, folder, "--year", 2025, "--json")
        self.assertEqual((code, json.loads(out)["meetings"], json.loads(out)["calendars"]), (0, 1, 3))

    def test_skip_solo(self):
        body = cal(ev(uid="solo", start="20250106T090000Z", end="20250106T100000Z"),
                   ev(*people("me", "bo"), uid="pair", start="20250107T090000Z", end="20250107T100000Z"))
        self.assertEqual(self.stats(self.write(body))["solo_events"], 1)
        s = self.stats(self.write(body), "--skip-solo")
        self.assertEqual((s["meetings"], s["skipped"]), (1, {"solo": 1}))


class TestStats(Base):
    def test_hours_overlap_and_share(self):
        # Mon 2025-01-06: 10-12 and 11-13 overlap -> 3 h busy, 4 h listed
        body = cal(ev(uid="a", start="20250106T100000Z", end="20250106T120000Z"),
                   ev(uid="b", start="20250106T110000Z", end="20250106T130000Z"))
        s = self.stats(self.write(body), "--work-hours", "9-17")
        self.assertEqual((s["hours"], s["listed_hours"], s["double_booked"]), (3.0, 4.0, 2))
        self.assertEqual(s["work_days"], 261)
        self.assertEqual(s["work_week_share_pct"], round(100 * 180 / (261 * 480), 1))
        # that Monday keeps no 2 h block (9-10 and 13-17 -> one block of 4 h); 260 other days keep one each
        self.assertEqual(s["focus_blocks"], 261)

    def test_streak_and_back_to_back(self):
        events = [ev(uid="b%d" % i, start="20250107T%02d0000Z" % (9 + i), end="20250107T%02d5800Z" % (9 + i))
                  for i in range(4)]  # 4 in a row, 2 minutes apart
        events.append(ev(uid="dbl", start="20250107T093000Z", end="20250107T100000Z"))  # overlaps: not counted
        events.append(ev(uid="gap", start="20250107T150000Z", end="20250107T153000Z"))  # 1 h gap: new chain
        events.append(ev(uid="late", start="20251229T090000Z", end="20251229T100000Z"))
        s = self.stats(self.write(cal(*events)))
        self.assertEqual(s["back_to_back_record"], {"meetings": 4, "date": "2025-01-07", "hours": 4.0})
        # Wed 2025-01-08 to Fri 2025-12-26: every work day in between is free
        streak = s["meeting_free_streak"]
        self.assertEqual((streak["from"], streak["to"]), ("2025-01-08", "2025-12-26"))
        self.assertEqual(streak["work_days"], 253)

    def test_attendees_rooms_and_one_on_ones(self):
        room = 'ATTENDEE;CUTYPE=ROOM;CN="Room 4":mailto:room4@resource.example.test'
        body = cal(ev(*people("me", "bo"), room, uid="a", start="20250106T090000Z", end="20250106T100000Z"),
                   ev(*people("me", "bo", "cy", "dee", declined=("dee",)), uid="b", start="20250107T090000Z",
                      end="20250107T100000Z"),
                   ev(*people("me", "ana"), uid="c", start="20250108T090000Z", end="20250108T100000Z"),
                   ev(uid="d", start="20250109T090000Z", end="20250109T100000Z"))
        s = self.stats(self.write(body))
        self.assertEqual((s["median_attendees"], s["one_on_one_pct"], s["without_attendee_list"]), (2, 66.7, 1))

    def test_recurring_ranked_and_cost(self):
        body = cal(ev("RRULE:FREQ=WEEKLY;COUNT=10", *people("me", "a", "b", "c"), uid="big",
                      start="20250106T090000Z", end="20250106T100000Z"),
                   ev("RRULE:FREQ=WEEKLY;INTERVAL=2;COUNT=4", *people("me", "a"), uid="small",
                      start="20250107T090000Z", end="20250107T093000Z"),
                   ev(uid="once", start="20250108T090000Z", end="20250108T110000Z"))
        s = self.stats(self.write(body), "--rate", 50)
        r = s["recurring"]
        self.assertEqual([(x["hours"], x["cadence"], x["people"]) for x in r],
                         [(10.0, "weekly", 4), (2.0, "every 2 weeks", 2)])
        self.assertEqual(r[0]["cost_estimate"], 10 * 4 * 50)
        self.assertEqual(s["cost_estimate"]["total"], 2000 + 2 * 2 * 50 + 2 * 1 * 50)
        self.assertIn("estimate", s["cost_estimate"]["label"])
        self.assertNotIn("cost_estimate", self.stats(self.write(body)))

    def test_heatmap_and_busiest(self):
        body = cal(ev(uid="a", start="20250108T133000Z", end="20250108T150000Z"))  # a Wednesday
        s = self.stats(self.write(body))
        self.assertEqual((s["heatmap_minutes"][2][13], s["heatmap_minutes"][2][14]), (30, 60))
        self.assertEqual((s["busiest_weekday"], s["busiest_hour"]), ("Wed", 14))

    def test_year_filter_and_today_cutoff(self):
        body = cal(ev(uid="a", start="20241231T090000Z", end="20241231T100000Z"),
                   ev(uid="b", start="20260601T090000Z", end="20260601T100000Z"),
                   ev(uid="c", start="20261215T090000Z", end="20261215T100000Z"))
        path = self.write(body)
        self.assertEqual(self.run_main(path, "--year", 2025)[0], 2)
        code, out, _ = self.run_main(path, "--json")  # default year is "today"'s year, up to today
        s = json.loads(out)
        self.assertEqual((code, s["year"], s["meetings"], s["last_day"]), (0, 2026, 1, "2026-12-10"))
        self.assertTrue(any("not over" in n for n in s["notes"]))

    def test_work_days_and_hours_parsing(self):
        self.assertEqual(mt.parse_days("Sun-Thu"), (0, 1, 2, 3, 6))
        self.assertEqual(mt.parse_days("mon,wed"), (0, 2))
        self.assertEqual(mt.parse_hours("8:30-17:30"), (510, 1050))
        path = self.write(cal(ev(uid="a", start="20250106T090000Z", end="20250106T100000Z")))
        for bad in (["--work-hours", "17-9"], ["--work-days", "Funday"], ["--rate", "0"]):
            with redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as cm:
                    mt.main([path, "--year", "2025"] + bad)
            self.assertEqual(cm.exception.code, 2)


class TestArchetype(unittest.TestCase):
    def arch(self, **over):
        s = {"meetings": 100, "work_week_share_pct": 30.0, "back_to_back_record": {"meetings": 2, "date": "2025-01-01"},
             "one_on_one_pct": 10.0, "median_attendees": 4, "double_booked": 0, "recurring_share_pct": 20.0}
        s.update(over)
        return mt.archetype(s)["name"]

    def test_rules(self):
        self.assertEqual(self.arch(meetings=5), "The Calendar Ghost")
        self.assertEqual(self.arch(work_week_share_pct=55.0), "The Meeting Marathoner")
        self.assertEqual(self.arch(back_to_back_record={"meetings": 7, "date": "2025-03-03"}), "The Calendar Tetris Champion")
        self.assertEqual(self.arch(one_on_one_pct=45.0), "The 1:1 Collector")
        self.assertEqual(self.arch(double_booked=20), "The Double Booker")
        self.assertEqual(self.arch(recurring_share_pct=70.0), "The Ritual Keeper")
        self.assertEqual(self.arch(median_attendees=9), "The Town Hall Regular")
        self.assertEqual(self.arch(work_week_share_pct=10.0), "The Deep Worker")
        self.assertEqual(self.arch(), "The Balanced Calendar")


SECRET_TITLE = "Acquisition of <Globex> & layoffs"


class TestPrivacyAndCli(Base):
    def private_calendar(self):
        title = "SUMMARY:" + SECRET_TITLE.replace(",", "\\,")
        return self.write(cal(*[ev("RRULE:FREQ=WEEKLY;COUNT=30", title, "LOCATION:Secret Room 12",
                                   "DESCRIPTION:Dial-in pin 998877", *people("jane.doe", "ceo.person"),
                                   'ATTENDEE;CN="Jane Doe";PARTSTAT=ACCEPTED:mailto:jane.doe@example.test',
                                   uid="uid-leak-%d@example.test" % i, start="2025010%dT090000Z" % (6 + i),
                                   end="2025010%dT100000Z" % (6 + i)) for i in range(3)]),
                          name="jane.doe@example.test.ics")

    def test_nothing_private_in_card_md_or_default_outputs(self):
        path = self.private_calendar()
        svg = os.path.join(self.tmp, "card.svg")
        outputs = []
        for args in (["--md", "--show-titles"], ["--json"], [], ["--svg", svg, "--show-titles", "--rate", "90"]):
            code, out, err = self.run_main(path, "--year", 2025, *args)
            self.assertEqual(code, 0, err)
            if "--svg" in args:  # its text output shows titles on purpose; only the card and stderr are checked
                outputs.append(err)
            else:
                outputs += [out if args else out.split("\n", 2)[2], err]  # text names the file it read: skip that line
        with open(svg, encoding="utf-8") as fh:
            outputs.append(fh.read())
        for out in outputs:
            for leak in ("Acquisition", "Globex", "Secret Room", "998877", "Jane", "jane.doe", "ceo.person",
                         "example.test", "uid-leak"):
                self.assertNotIn(leak, out)

    def test_show_titles_only_in_local_text_and_json(self):
        path = self.private_calendar()
        code, out, _ = self.run_main(path, "--year", 2025, "--json", "--show-titles")
        s = json.loads(out)
        self.assertEqual(s["recurring"][0]["title"], SECRET_TITLE)
        self.assertNotIn("Secret Room", out)
        self.assertNotIn("jane.doe", out)
        code, out, _ = self.run_main(path, "--year", 2025, "--show-titles")
        self.assertIn(SECRET_TITLE, out)

    def test_svg_parses_themes_and_credit(self):
        path = self.private_calendar()
        svg = os.path.join(self.tmp, "card.svg")
        for theme, bg in (("dark", "#0d1117"), ("light", "#f6f8fa")):
            code, out, _ = self.run_main(path, "--year", 2025, "--svg", svg, "--theme", theme)
            self.assertEqual(code, 0)
            with open(svg, encoding="utf-8") as fh:
                card = fh.read()
            root = ET.fromstring(card)
            self.assertEqual((root.get("width"), root.get("height")), ("1200", "630"))
            self.assertIn(bg, card)
            self.assertIn("milad-ahmd/agent-skills", card)
            self.assertIn("card written to", out)
        self.run_main(path, "--year", 2025, "--svg", svg, "--no-credit")
        with open(svg, encoding="utf-8") as fh:
            self.assertNotIn("milad-ahmd/agent-skills", fh.read())

    def test_exit_codes(self):
        path = self.private_calendar()
        self.assertEqual(self.run_main(path, "--year", 2019)[0], 2)
        self.assertEqual(self.run_main(os.path.join(self.tmp, "missing.ics"), "--year", 2025)[0], 1)
        self.assertEqual(self.run_main(self.write("just text\n", "notes.ics"), "--year", 2025)[0], 1)
        os.mkdir(os.path.join(self.tmp, "empty"))
        self.assertEqual(self.run_main(os.path.join(self.tmp, "empty"), "--year", 2025)[0], 1)
        bad_out = os.path.join(self.tmp, "no", "dir", "c.svg")
        self.assertEqual(self.run_main(path, "--year", 2025, "--svg", bad_out)[0], 1)

    def test_no_network_imports(self):
        with open(os.path.join(HERE, "meetings.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIsNone(re.search(r"^\s*(import|from)\s+(urllib|socket|http|requests|ssl)\b", src, re.M))


if __name__ == "__main__":
    unittest.main()
