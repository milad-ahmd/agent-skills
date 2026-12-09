#!/usr/bin/env python3
"""Your year in meetings, from your own calendar export (.ics): hours, share of the work week, recurring
meetings ranked by what they cost, focus time left, an archetype, a shareable SVG card and a short
markdown recap. Stdlib only, read-only, offline.

Usage: python3 meetings.py CALENDAR [CALENDAR ...] [--year YYYY] [--me EMAIL ...] [--rate PER_HOUR]
                           [--work-hours 9-17] [--work-days Mon-Fri] [--skip-solo]
                           [--json] [--md] [--svg card.svg] [--theme dark|light] [--no-credit] [--show-titles]
  CALENDAR        an .ics file, a folder of .ics files, or the .zip Google Calendar exports
  --year YYYY     the year to report (default: this year, up to today)
  --me EMAIL      your address(es) in the calendar: events you declined are skipped (repeatable)
  --rate N        cost per person-hour. Turns on a cost estimate: hours x attendees x N. Default: no money shown
  --work-hours    working hours, "9-17" or "8:30-17:30" (default 9-17)
  --work-days     working days, "Mon-Fri", "Sun-Thu" or "Mon,Tue,Thu" (default Mon-Fri)
  --skip-solo     leave out events with fewer than 2 people listed (personal blocks, reminders)
  --json          all stats as JSON on stdout
  --md            a short markdown recap on stdout (counts, hours and the archetype only)
  --svg FILE      write a 1200x630 card (dark by default, --theme light)
  --no-credit     leave the "made with agent-skills" line off the card
  --show-titles   add event titles to the local text and JSON output. Never on the card or in --md.

Reads RFC 5545 VEVENTs: folded lines, TZID (IANA names via zoneinfo, common Windows names mapped), UTC and
floating times, DTEND or DURATION, RRULE (DAILY/WEEKLY/MONTHLY/YEARLY with INTERVAL, COUNT, UNTIL, BYDAY,
BYMONTHDAY, WKST), EXDATE and RECURRENCE-ID overrides. All-day events, cancelled events, events you declined
(with --me) and timed events of 24 hours or more are left out. Locations and descriptions are never read.

Exit codes: 0 report written
            1 a calendar could not be read or is not iCalendar, or an output file could not be written
            2 no meetings in that year (argparse also uses 2 for bad arguments)
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import re
import statistics
import sys
import zipfile
from collections import Counter, defaultdict
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

TZ = None      # report zone: local time; tests pin it to UTC
TODAY = None   # tests pin it
UTC = dt.timezone.utc
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
RDAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
SUPPORTED = {"FREQ", "INTERVAL", "COUNT", "UNTIL", "BYDAY", "BYMONTHDAY", "WKST"}
FREQS = {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}
BACK_TO_BACK = dt.timedelta(minutes=5)   # heuristic: next meeting starts within 5 minutes of the last one ending
FOCUS_MIN = 120                          # heuristic: a focus block is a free gap of 2 hours or more in work hours
MAX_EVENT = dt.timedelta(hours=24)       # heuristic: 24 h+ timed events are trips or conferences, not meetings
FLOATING = "floating"
# shortcut: the Windows zone names Outlook writes most often, not the full CLDR table; add more when a warning shows one
WINDOWS = {
    "UTC": "UTC", "GMT Standard Time": "Europe/London", "Greenwich Standard Time": "Africa/Abidjan",
    "W. Europe Standard Time": "Europe/Berlin", "Central Europe Standard Time": "Europe/Budapest",
    "Romance Standard Time": "Europe/Paris", "Central European Standard Time": "Europe/Warsaw",
    "E. Europe Standard Time": "Europe/Chisinau", "FLE Standard Time": "Europe/Helsinki",
    "GTB Standard Time": "Europe/Bucharest", "Russian Standard Time": "Europe/Moscow",
    "Turkey Standard Time": "Europe/Istanbul", "Israel Standard Time": "Asia/Jerusalem",
    "Iran Standard Time": "Asia/Tehran", "Arabian Standard Time": "Asia/Dubai",
    "India Standard Time": "Asia/Kolkata", "China Standard Time": "Asia/Shanghai",
    "Singapore Standard Time": "Asia/Singapore", "Tokyo Standard Time": "Asia/Tokyo",
    "Korea Standard Time": "Asia/Seoul", "AUS Eastern Standard Time": "Australia/Sydney",
    "New Zealand Standard Time": "Pacific/Auckland", "Eastern Standard Time": "America/New_York",
    "Central Standard Time": "America/Chicago", "Mountain Standard Time": "America/Denver",
    "US Mountain Standard Time": "America/Phoenix", "Pacific Standard Time": "America/Los_Angeles",
    "Alaskan Standard Time": "America/Anchorage", "Hawaiian Standard Time": "Pacific/Honolulu",
    "Atlantic Standard Time": "America/Halifax", "SA Pacific Standard Time": "America/Bogota",
    "E. South America Standard Time": "America/Sao_Paulo", "Argentina Standard Time": "America/Argentina/Buenos_Aires",
    "South Africa Standard Time": "Africa/Johannesburg", "Egypt Standard Time": "Africa/Cairo",
}


class Warnings:
    """Counts problems by kind. Messages never name an event, a title, a UID or a person."""

    def __init__(self):
        self.c = Counter()

    def add(self, msg):
        self.c[msg] += 1

    def lines(self):
        return [m if n == 1 else "%s (%d times)" % (m, n) for m, n in sorted(self.c.items())]


# ---------------------------------------------------------------- reading

def read_sources(path):
    """[(label, bytes)] for one .ics, a folder of .ics, or a .zip of .ics. Raises OSError."""
    if os.path.isdir(path):
        files = sorted(glob.glob(os.path.join(path, "**", "*.ics"), recursive=True))
        return [(f, open(f, "rb").read()) for f in files]
    if zipfile.is_zipfile(path):
        try:
            with zipfile.ZipFile(path) as z:
                return [(path + ":" + n, z.read(n)) for n in z.namelist() if n.lower().endswith(".ics")]
        except zipfile.BadZipFile as e:
            raise OSError(str(e))
    with open(path, "rb") as fh:
        return [(path, fh.read())]


def unfold(raw):
    """RFC 5545 3.1: CRLF + one space or tab continues the line. Done on bytes so a fold may split UTF-8."""
    raw = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    raw = re.sub(rb"\n[ \t]", b"", raw)
    return raw.decode("utf-8", "replace").lstrip("﻿").split("\n")


PARAM = r'[A-Za-z0-9-]+=(?:"[^"]*"|[^";:,]*)(?:,(?:"[^"]*"|[^";:,]*))*'
LINE = re.compile(r"^([A-Za-z0-9-]+)((?:;%s)*):(.*)$" % PARAM)
PARAM_RX = re.compile(r";([A-Za-z0-9-]+)=((?:\"[^\"]*\"|[^\";:,]*)(?:,(?:\"[^\"]*\"|[^\";:,]*))*)")


def content_line(line):
    """(NAME, {PARAM: value}, value) or None. Quoted parameter values may hold : ; and ,"""
    m = LINE.match(line)
    if not m:
        return None
    params = {k.upper(): v.strip('"') for k, v in PARAM_RX.findall(m.group(2))}
    return m.group(1).upper(), params, m.group(3)


def parse_calendar(raw):
    """VEVENTs as {NAME: [(params, value)]}. Properties of nested VALARMs and of VTIMEZONE are ignored."""
    lines = unfold(raw)
    if not any(l.strip().upper() == "BEGIN:VCALENDAR" for l in lines):
        raise ValueError("not an iCalendar file (no BEGIN:VCALENDAR)")
    events, stack, cur = [], [], None
    for line in lines:
        cl = content_line(line.rstrip())
        if not cl:
            continue
        name, params, value = cl
        if name == "BEGIN":
            stack.append(value.strip().upper())
            if stack[-1] == "VEVENT":
                cur = defaultdict(list)
        elif name == "END":
            if stack and stack[-1] == "VEVENT" and cur is not None:
                events.append(cur)
                cur = None
            if stack:
                stack.pop()
        elif stack and stack[-1] == "VEVENT" and cur is not None and name not in ("LOCATION", "DESCRIPTION"):
            cur[name].append((params, value))
    return events


def zone_of(tzid, warn, cache={}):
    """A tzinfo for a TZID: IANA name, Mozilla-style /prefix/Area/City, or a common Windows name."""
    if tzid in cache:
        return cache[tzid]
    tries = [tzid, WINDOWS.get(tzid)]
    if tzid.startswith("/"):
        parts = tzid.strip("/").split("/")
        tries += ["/".join(parts[-2:]), "/".join(parts[-3:])]
    for name in tries:
        if not name:
            continue
        try:
            cache[tzid] = ZoneInfo(name)
            return cache[tzid]
        except (ZoneInfoNotFoundError, ValueError):
            continue
    warn.add("unknown time zone %r: its events are read as local time" % tzid[:40])
    cache[tzid] = FLOATING
    return FLOATING


def attach(naive, zone):
    """Wall time in a zone to an aware datetime. Floating time is local (or the pinned report zone)."""
    if zone == FLOATING:
        return naive.replace(tzinfo=TZ) if TZ else naive.astimezone()
    return naive.replace(tzinfo=zone)


DT_RX = re.compile(r"^(\d{4})(\d{2})(\d{2})(?:T(\d{2})(\d{2})(\d{2})(Z?))?$")


def parse_dt(params, value, warn):
    """('date', date) for all-day values, else (naive wall time, zone)."""
    m = DT_RX.match(value.strip())
    if not m:
        return None
    y, mo, d, h, mi, s, z = m.groups()
    try:
        if h is None or params.get("VALUE", "").upper() == "DATE":
            return "date", dt.date(int(y), int(mo), int(d))
        naive = dt.datetime(int(y), int(mo), int(d), int(h), int(mi), min(int(s), 59))
    except ValueError:
        return None
    if z:
        return naive, UTC
    if "TZID" in params:
        return naive, zone_of(params["TZID"], warn)
    return naive, FLOATING


def parse_duration(value):
    m = re.match(r"^([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$", value.strip())
    if not m or value.strip() in ("P", "PT"):
        return None
    w, d, h, mi, s = (int(x or 0) for x in m.groups()[1:])
    delta = dt.timedelta(weeks=w, days=d, hours=h, minutes=mi, seconds=s)
    return -delta if m.group(1) == "-" else delta


def unescape(text):
    return re.sub(r"\\([\\;,nN])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), text)


def first(ev, name):
    return ev[name][0] if ev.get(name) else ({}, "")


def mail(value):
    return re.sub(r"(?i)^mailto:", "", value.strip()).lower()


def to_event(ev, me, warn):
    """A plain dict for one VEVENT, or None for all-day / unreadable ones (counted in warn)."""
    p, v = first(ev, "DTSTART")
    start = parse_dt(p, v, warn) if v else None
    if start is None:
        warn.add("an event without a readable DTSTART was skipped")
        return None
    if start[0] == "date":
        return "all-day"
    naive, zone = start
    begin = attach(naive, zone)
    p, v = first(ev, "DTEND")
    end = parse_dt(p, v, warn) if v else None
    if end and end[0] != "date":
        length = attach(*end).astimezone(UTC) - begin.astimezone(UTC)  # exact, across DST
    elif ev.get("DURATION") and parse_duration(first(ev, "DURATION")[1]) is not None:
        length = parse_duration(first(ev, "DURATION")[1])
    else:
        length = dt.timedelta(0)  # RFC 5545 3.6.1: a DATE-TIME DTSTART alone ends where it starts
    people, declined, listed = set(), False, False
    for params, value in ev.get("ATTENDEE", []):
        if params.get("CUTYPE", "").upper() in ("ROOM", "RESOURCE"):
            continue
        listed = True
        email, status = mail(value), params.get("PARTSTAT", "").upper()
        if status == "DECLINED":  # some clients put the address in an EMAIL= parameter instead of the value
            declined = declined or email in me or params.get("EMAIL", "").lower() in me
            continue
        people.add(email)
    if listed and ev.get("ORGANIZER"):
        people.add(mail(first(ev, "ORGANIZER")[1]))
    rid = None
    if ev.get("RECURRENCE-ID"):
        p, v = first(ev, "RECURRENCE-ID")
        r = parse_dt(p, v, warn)
        if r and r[0] != "date":
            rid = attach(*r).astimezone(UTC)
            if p.get("RANGE", "").upper() == "THISANDFUTURE":
                warn.add("RANGE=THISANDFUTURE overrides are applied to one occurrence only")
        else:
            warn.add("an all-day RECURRENCE-ID was ignored")
    exdates = set()
    for params, value in ev.get("EXDATE", []):
        for one in value.split(","):
            x = parse_dt(params, one, warn)
            if x:
                exdates.add(x[1] if x[0] == "date" else attach(*x).astimezone(UTC))
    if ev.get("RDATE"):
        warn.add("RDATE (extra one-off dates) is not expanded")  # shortcut: rare in exports; add when one shows up
    return {
        "uid": first(ev, "UID")[1].strip() or None, "naive": naive, "zone": zone, "length": length,
        "status": first(ev, "STATUS")[1].strip().upper(), "rrule": first(ev, "RRULE")[1].strip() or None,
        "exdates": exdates, "rid": rid, "declined": declined,
        "people": len(people) if listed else None, "title": unescape(first(ev, "SUMMARY")[1]).strip(),
    }


# ---------------------------------------------------------------- recurrence

def parse_rrule(text):
    parts = {}
    for chunk in text.split(";"):
        if "=" in chunk:
            k, v = chunk.split("=", 1)
            parts[k.strip().upper()] = v.strip().upper()
    return parts


def why_unsupported(parts):
    extra = sorted(set(parts) - SUPPORTED)
    if parts.get("FREQ") not in FREQS:
        extra.append("FREQ=%s" % parts.get("FREQ", "?"))
    byday = [d for d in parts.get("BYDAY", "").split(",") if d]
    if any(not re.fullmatch(r"([+-]?\d{1,2})?(MO|TU|WE|TH|FR|SA|SU)", d) for d in byday):
        extra.append("BYDAY")
    ordinals = any(re.match(r"[+-]?\d", d) for d in byday)
    if ordinals and parts.get("FREQ") != "MONTHLY":
        extra.append("BYDAY with a number outside MONTHLY")
    if byday and parts.get("FREQ") == "YEARLY":
        extra.append("BYDAY in YEARLY")
    if "BYMONTHDAY" in parts and (parts.get("FREQ") != "MONTHLY" or "BYDAY" in parts
                                  or not re.fullmatch(r"-?\d{1,2}(,-?\d{1,2})*", parts["BYMONTHDAY"])):
        extra.append("BYMONTHDAY")
    for k in ("INTERVAL", "COUNT"):
        if k in parts and not (parts[k].isdigit() and int(parts[k]) >= 1):
            extra.append(k)
    return extra


def month_days(y, m):
    nxt = dt.date(y + (m == 12), m % 12 + 1, 1)
    return (nxt - dt.date(y, m, 1)).days


def candidates(freq, start, k, interval, byday, bymonthday, wkst):
    """Wall-clock dates of period k (the k-th period counted by INTERVAL), and the period's first day."""
    d0 = start.date()
    if freq == "DAILY":
        day = d0 + dt.timedelta(days=k * interval)
        ok = not byday or day.weekday() in {w for _, w in byday}
        return ([day] if ok else []), day
    if freq == "WEEKLY":
        week = d0 - dt.timedelta(days=(d0.weekday() - wkst) % 7) + dt.timedelta(days=7 * k * interval)
        wds = [w for _, w in byday] or [d0.weekday()]
        return sorted({week + dt.timedelta(days=(w - wkst) % 7) for w in wds}), week
    if freq == "MONTHLY":
        idx = d0.year * 12 + d0.month - 1 + k * interval
        y, m = divmod(idx, 12)
        m += 1
        n = month_days(y, m)
        out = set()
        if byday:
            for nth, w in byday:
                days = [dt.date(y, m, i) for i in range(1, n + 1) if dt.date(y, m, i).weekday() == w]
                if nth is None:
                    out.update(days)
                elif 1 <= abs(nth) <= len(days):
                    out.add(days[nth - 1] if nth > 0 else days[nth])
        else:
            for md in bymonthday or [d0.day]:
                day = md if md > 0 else n + md + 1
                if 1 <= day <= n:  # RFC 5545 3.3.10: invalid dates (Feb 30) are ignored, not moved
                    out.add(dt.date(y, m, day))
        return sorted(out), dt.date(y, m, 1)
    y = d0.year + k * interval  # YEARLY
    try:
        return [dt.date(y, d0.month, d0.day)], dt.date(y, 1, 1)
    except ValueError:  # Feb 29 in a non-leap year
        return [], dt.date(y, 1, 1)


def expand(event, horizon, warn):
    """Start times (aware) of a series up to the horizon (aware). COUNT and UNTIL as in RFC 5545 3.3.10."""
    start, zone = event["naive"], event["zone"]
    first_one = attach(start, zone)
    if not event["rrule"]:
        return [first_one]
    parts = parse_rrule(event["rrule"])
    bad = why_unsupported(parts)
    if bad:
        warn.add("a recurring event uses %s, which this script does not expand: only its first occurrence counts"
                 % ", ".join(bad))
        return [first_one]
    interval, count = int(parts.get("INTERVAL", 1)), int(parts["COUNT"]) if "COUNT" in parts else None
    byday = []
    for d in filter(None, parts.get("BYDAY", "").split(",")):
        m = re.fullmatch(r"([+-]?\d{1,2})?(MO|TU|WE|TH|FR|SA|SU)", d)
        byday.append((int(m.group(1)) if m.group(1) else None, RDAYS[m.group(2)]))
    bymonthday = [int(x) for x in parts["BYMONTHDAY"].split(",")] if "BYMONTHDAY" in parts else []
    until = None
    if "UNTIL" in parts:
        u = parse_dt({}, parts["UNTIL"], warn)
        until = u[1] if u and u[0] == "date" else (attach(u[0], zone if u[1] == FLOATING else u[1]) if u else None)
    out, k = [first_one], 0  # DTSTART is always the first instance
    horizon_day = horizon.astimezone(UTC).date() + dt.timedelta(days=2)
    until_day = None if until is None else (until.date() if isinstance(until, dt.datetime) else until)
    while k < 100000:
        days, period = candidates(parts["FREQ"], start, k, interval, byday, bymonthday, RDAYS.get(parts.get("WKST"), 0))
        if period > horizon_day or (until_day is not None and period > until_day + dt.timedelta(days=1)):
            break
        for day in days:
            wall = dt.datetime.combine(day, start.time())
            if wall <= start:
                continue
            when = attach(wall, zone)
            if until is not None:
                if isinstance(until, dt.datetime):
                    if when > until:
                        return out
                elif day > until:
                    return out
            if when > horizon:
                return out
            if count and len(out) >= count:
                return out
            out.append(when)
        k += 1
    return out[:count] if count else out


def occurrences(events, horizon, warn):
    """Expand every series, drop EXDATEs, apply RECURRENCE-ID overrides, de-duplicate across files."""
    masters, overrides = [], defaultdict(dict)
    for e in events:
        if e["rid"] is not None and e["uid"]:
            overrides[e["uid"]][e["rid"]] = e
        else:
            masters.append(e)
    out, used = [], set()
    for m in masters:
        series = bool(m["rrule"])
        if m["status"] == "CANCELLED":  # counted once as cancelled; a cancelled series takes its overrides with it
            out.append(dict(m, start=attach(m["naive"], m["zone"]), series=False, freq=None))
            used.add(m["uid"])
            continue
        ovr = overrides.get(m["uid"], {}) if m["uid"] else {}
        for when in expand(m, horizon, warn):
            utc = when.astimezone(UTC)
            if utc in m["exdates"] or when.date() in m["exdates"]:
                continue
            o = ovr.get(utc)
            if o is not None:
                out.append(dict(o, start=attach(o["naive"], o["zone"]), series=series, freq=m["rrule"]))
                continue
            out.append(dict(m, start=when, series=series, freq=m["rrule"]))
        if m["uid"]:
            used.add(m["uid"])
    for uid, ovr in overrides.items():  # overrides whose master is not in the export
        if uid not in used:
            for o in ovr.values():
                out.append(dict(o, start=attach(o["naive"], o["zone"]), series=False, freq=None))
    seen, unique = set(), []
    for o in out:
        key = (o["uid"], o["start"].astimezone(UTC)) if o["uid"] else id(o)
        if key not in seen:
            seen.add(key)
            unique.append(o)
    return unique


def load(paths, me, warn):
    """All timed events from the given calendars, plus per-file event counts and skipped counts."""
    events, sources, skipped = [], [], Counter()
    for path in paths:
        for label, raw in read_sources(path):
            got = parse_calendar(raw)
            n = 0
            for ev in got:
                e = to_event(ev, me, warn)
                if e == "all-day":
                    skipped["all-day"] += 1
                elif e:
                    events.append(e)
                    n += 1
            sources.append({"file": label, "events": n})
    return events, sources, skipped


# ---------------------------------------------------------------- stats

def pct(part, whole):
    return round(100.0 * part / whole, 1) if whole else 0.0


def local(x):
    return x.astimezone(TZ) if TZ else x.astimezone()


def union_minutes(spans):
    """Total minutes covered by (start, end) pairs, overlaps counted once."""
    total, cur_s, cur_e = 0.0, None, None
    for s, e in sorted(spans):
        if cur_e is None or s > cur_e:
            if cur_e is not None:
                total += (cur_e - cur_s).total_seconds() / 60
            cur_s, cur_e = s, e
        else:
            cur_e = max(cur_e, e)
    if cur_e is not None:
        total += (cur_e - cur_s).total_seconds() / 60
    return total


def freq_label(rrule):
    parts = parse_rrule(rrule or "")
    base = {"DAILY": "daily", "WEEKLY": "weekly", "MONTHLY": "monthly", "YEARLY": "yearly"}.get(parts.get("FREQ"), "recurring")
    n = int(parts.get("INTERVAL", "1")) if parts.get("INTERVAL", "1").isdigit() else 1
    unit = {"daily": "days", "weekly": "weeks", "monthly": "months", "yearly": "years"}.get(base)
    return "every %d %s" % (n, unit) if n > 1 and unit else base


def compute(occ, year, work=(540, 1020), workdays=(0, 1, 2, 3, 4), rate=None, skip_solo=False, skipped=None):
    today = TODAY or dt.date.today()
    first_day = dt.date(year, 1, 1)
    last_day = min(dt.date(year, 12, 31), today) if year == today.year else dt.date(year, 12, 31)
    notes, dropped = [], Counter(skipped or {})
    keep = []
    for o in occ:
        s = local(o["start"])
        if not first_day <= s.date() <= last_day:
            continue
        if o["status"] == "CANCELLED":
            dropped["cancelled"] += 1
        elif o["declined"]:
            dropped["declined"] += 1
        elif o["length"] <= dt.timedelta(0):
            dropped["zero-length"] += 1
        elif o["length"] >= MAX_EVENT:
            dropped["24 hours or longer"] += 1
        elif skip_solo and (o["people"] or 0) < 2:
            dropped["solo"] += 1
        else:
            keep.append(dict(o, s=s, e=local(o["start"].astimezone(UTC) + o["length"])))
    if year == today.year and last_day < dt.date(year, 12, 31):
        notes.append("%d is not over: counted up to today (%s)" % (year, today.isoformat()))
    stats = {"year": year, "first_day": first_day.isoformat(), "last_day": last_day.isoformat(),
             "meetings": len(keep), "skipped": dict(dropped), "notes": notes}
    if not keep:
        return stats
    keep.sort(key=lambda o: o["s"])
    spans = [(o["s"].astimezone(UTC), o["e"].astimezone(UTC)) for o in keep]
    listed_minutes = sum(o["length"].total_seconds() for o in keep) / 60
    busy_minutes = union_minutes(spans)
    overlapping = set()
    for i in range(len(spans)):
        for j in range(i + 1, len(spans)):
            if spans[j][0] >= spans[i][1]:
                break
            overlapping.update((i, j))

    by_day = defaultdict(list)
    heat = [[0.0] * 24 for _ in range(7)]
    for o in keep:
        t = o["s"]
        while t < o["e"]:  # split at hour boundaries for the heatmap and at midnight for the day views
            nxt = min(o["e"], (t.replace(minute=0, second=0, microsecond=0) + dt.timedelta(hours=1)))
            heat[t.weekday()][t.hour] += (nxt - t).total_seconds() / 60
            by_day[t.date()].append((t, nxt))
            t = nxt
    ws, we = work
    workday_list = [first_day + dt.timedelta(days=i) for i in range((last_day - first_day).days + 1)]
    workday_list = [d for d in workday_list if d.weekday() in workdays]
    in_work, focus_blocks, focus_minutes = 0.0, 0, 0.0
    for d in workday_list:
        clipped = []
        for s, e in by_day.get(d, []):  # minutes since midnight, clipped to work hours
            a = s.hour * 60 + s.minute + s.second / 60
            a, b = max(a, ws), min(a + (e - s).total_seconds() / 60, we)
            if b > a:
                clipped.append((a, b))
        merged = []
        for a, b in sorted(clipped):
            if merged and a <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        in_work += sum(b - a for a, b in merged)
        edge = ws
        for a, b in merged + [[we, we]]:
            if a - edge >= FOCUS_MIN:
                focus_blocks += 1
                focus_minutes += a - edge
            edge = max(edge, b)
    work_total = len(workday_list) * (we - ws)

    met_days = {o["s"].date() for o in keep}
    best = run = 0
    best_end = run_start = None
    best_start = None
    for d in workday_list:
        if d in met_days:
            run = 0
            continue
        if run == 0:
            run_start = d
        run += 1
        if run > best:
            best, best_start, best_end = run, run_start, d

    day_groups = defaultdict(list)
    for o in keep:
        day_groups[o["s"].date()].append(o)
    b2b = {"meetings": 0, "date": None, "hours": 0.0}
    for d in sorted(day_groups):  # earliest day wins a tie
        group = day_groups[d]
        chain, end = [group[0]], group[0]["e"]
        for o in group[1:] + [None]:
            if o is not None and o["s"] < end:  # double-booked: stretches the chain, but you sat in one of them
                end = max(end, o["e"])
                continue
            if o is not None and o["s"] <= end + BACK_TO_BACK:
                chain.append(o)
                end = max(end, o["e"])
                continue
            if len(chain) > b2b["meetings"]:
                b2b = {"meetings": len(chain), "date": d.isoformat(),
                       "hours": round((end - chain[0]["s"]).total_seconds() / 3600, 1)}
            if o is not None:
                chain, end = [o], o["e"]

    longest = max(keep, key=lambda o: (o["length"], -o["s"].timestamp()))
    known = [o["people"] for o in keep if o["people"] is not None]
    no_list = len(keep) - len(known)
    solo = sum(1 for o in keep if (o["people"] or 0) < 2)

    def cost(o):
        return o["length"].total_seconds() / 3600 * max(o["people"] or 1, 1) * rate

    series = defaultdict(list)
    for o in keep:
        if o["series"] and o["uid"]:
            series[o["uid"]].append(o)
    recurring = []
    for uid, group in series.items():
        hours = sum(o["length"].total_seconds() for o in group) / 3600
        ppl = [o["people"] for o in group if o["people"] is not None]
        r = {"occurrences": len(group), "hours": round(hours, 1),
             "minutes_each": int(statistics.median(o["length"].total_seconds() / 60 for o in group)),
             "cadence": freq_label(group[0]["freq"]), "people": int(statistics.median(ppl)) if ppl else None,
             "_title": group[0]["title"]}
        if rate:
            r["cost_estimate"] = round(sum(cost(o) for o in group))
        recurring.append(r)
    recurring.sort(key=lambda r: (-r["hours"], -r["occurrences"]))
    recurring_minutes = sum(r["hours"] for r in recurring) * 60

    weekday_minutes = [sum(row) for row in heat]
    hour_minutes = [sum(heat[d][h] for d in range(7)) for h in range(24)]
    stats.update({
        "hours": round(busy_minutes / 60, 1), "listed_hours": round(listed_minutes / 60, 1),
        "work_week_share_pct": pct(in_work, work_total), "work_days": len(workday_list),
        "meetings_per_work_day": round(len(keep) / len(workday_list), 1) if workday_list else 0.0,
        "double_booked": len(overlapping),
        "meeting_free_streak": {"work_days": best, "from": best_start.isoformat() if best_start else None,
                                "to": best_end.isoformat() if best_end else None},
        "back_to_back_record": b2b,
        "longest_meeting": {"minutes": int(longest["length"].total_seconds() // 60), "date": longest["s"].date().isoformat(),
                            "_title": longest["title"]},
        "heatmap_minutes": [[round(x) for x in row] for row in heat],
        "busiest_weekday": DAYS[max(range(7), key=lambda d: (weekday_minutes[d], -d))],
        "busiest_hour": max(range(24), key=lambda h: (hour_minutes[h], -h)),
        "recurring": recurring[:5], "recurring_series": len(recurring),
        "recurring_share_pct": pct(recurring_minutes, listed_minutes),
        "median_attendees": statistics.median(known) if known else None,
        "one_on_one_pct": pct(sum(1 for p in known if p == 2), len(known)),
        "without_attendee_list": no_list, "solo_events": solo,
        "focus_blocks": focus_blocks, "focus_hours": round(focus_minutes / 60, 1),
    })
    if no_list:
        notes.append("%d of %d meetings have no attendee list: they count as just you in people and cost stats"
                     % (no_list, len(keep)))
    if rate:
        stats["cost_estimate"] = {"total": round(sum(cost(o) for o in keep)), "rate_per_person_hour": rate,
                                  "label": "estimate: listed hours x attendees x rate; not a real cost"}
    stats["archetype"] = archetype(stats)
    return stats


def archetype(s):
    """First matching rule wins; the rule text is shown next to the title."""
    if s["meetings"] < 20:
        return {"name": "The Calendar Ghost", "rule": "fewer than 20 meetings all year"}
    b2b = s["back_to_back_record"]
    rules = [
        (s["work_week_share_pct"] >= 50, "The Meeting Marathoner",
         "%.0f%% of the work week spent in meetings" % s["work_week_share_pct"]),
        (b2b["meetings"] >= 6, "The Calendar Tetris Champion",
         "%d meetings back to back on %s" % (b2b["meetings"], b2b["date"])),
        (s["one_on_one_pct"] >= 40 and s["median_attendees"] is not None, "The 1:1 Collector",
         "%.0f%% of meetings were 1:1s" % s["one_on_one_pct"]),
        (pct(s["double_booked"], s["meetings"]) >= 15, "The Double Booker",
         "%d meetings overlapped another one" % s["double_booked"]),
        (s["recurring_share_pct"] >= 60, "The Ritual Keeper",
         "%.0f%% of meeting hours were recurring meetings" % s["recurring_share_pct"]),
        ((s["median_attendees"] or 0) >= 8, "The Town Hall Regular",
         "the median meeting had %g people" % (s["median_attendees"] or 0)),
        (s["work_week_share_pct"] < 15, "The Deep Worker",
         "only %.0f%% of the work week in meetings" % s["work_week_share_pct"]),
    ]
    for hit, name, rule in rules:
        if hit:
            return {"name": name, "rule": rule}
    return {"name": "The Balanced Calendar", "rule": "%.0f%% of the work week in meetings, no extreme habit"
            % s["work_week_share_pct"]}


def public(stats, titles=False):
    """Copy of the stats without titles, unless --show-titles asked for them (local text and JSON only)."""
    out = json.loads(json.dumps(stats))
    for item in out.get("recurring", []) + ([out["longest_meeting"]] if "longest_meeting" in out else []):
        t = item.pop("_title", "")
        if titles:
            item["title"] = t
    return out


# ---------------------------------------------------------------- output

def short(n):
    for div, suffix in ((1e6, "M"), (1e3, "k")):
        if n >= div:
            v = n / div
            return (("%.1f" % v).rstrip("0").rstrip(".") if v < 100 else "%d" % v) + suffix
    return ("%.1f" % n).rstrip("0").rstrip(".") if isinstance(n, float) else str(n)


def fit(text, chars):
    return text if len(text) <= chars else text[:chars - 1] + "…"


def plural(n, word):
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def recurring_line(r):
    who = ", %d people" % r["people"] if r["people"] else ""
    return "%s, %d min%s: %s h over %d meetings" % (r["cadence"], r["minutes_each"], who, short(r["hours"]), r["occurrences"])


def text_report(s):
    a = s["archetype"]
    out = ["Your %d in meetings: %s (%s)" % (s["year"], a["name"], a["rule"]), "",
           "meetings        %d (%s per work day)" % (s["meetings"], s["meetings_per_work_day"]),
           "hours           %s in meetings (%s listed; overlaps counted once)" % (s["hours"], s["listed_hours"]),
           "work week       %.1f%% of %d work days" % (s["work_week_share_pct"], s["work_days"]),
           "focus blocks    %d gaps of 2 h+ in work hours (%s h)" % (s["focus_blocks"], s["focus_hours"]),
           "no-meeting run  %s%s" % (plural(s["meeting_free_streak"]["work_days"], "work day"),
                                                " (%s to %s)" % (s["meeting_free_streak"]["from"], s["meeting_free_streak"]["to"])
                                                if s["meeting_free_streak"]["work_days"] else ""),
           "back to back    %s on %s (%s h)" % (plural(s["back_to_back_record"]["meetings"], "meeting"), s["back_to_back_record"]["date"],
                                                         s["back_to_back_record"]["hours"]),
           "longest         %d min on %s%s" % (s["longest_meeting"]["minutes"], s["longest_meeting"]["date"],
                                              ": " + s["longest_meeting"]["title"] if "title" in s["longest_meeting"] else ""),
           "double-booked   %d meetings overlapped another" % s["double_booked"],
           "busiest         %s, %02d:00" % (s["busiest_weekday"], s["busiest_hour"]),
           "people          median %s, 1:1s %.0f%%" % ("%g" % s["median_attendees"] if s["median_attendees"] is not None else "unknown",
                                                     s["one_on_one_pct"]),
           "recurring       %d series, %.0f%% of meeting hours" % (s["recurring_series"], s["recurring_share_pct"])]
    for i, r in enumerate(s["recurring"], 1):
        line = "  #%d            %s" % (i, recurring_line(r))
        if "cost_estimate" in r:
            line += ", est. cost %s" % short(r["cost_estimate"])
        if "title" in r:
            line += "  [%s]" % r["title"]
        out.append(line)
    if "cost_estimate" in s:
        c = s["cost_estimate"]
        out.append("cost estimate   %s at %g per person-hour (%s)" % (short(c["total"]), c["rate_per_person_hour"], c["label"]))
    if s["skipped"]:
        out.append("left out        " + ", ".join("%s %d" % kv for kv in sorted(s["skipped"].items())))
    for n in s["notes"]:
        out.append("note            " + n)
    return "\n".join(out)


def markdown(s):
    a = s["archetype"]
    out = ["## My %d in meetings: %s" % (s["year"], a["name"]), "",
           "- %d meetings, %s hours" % (s["meetings"], short(s["hours"])),
           "- %.0f%% of my work week in meetings" % s["work_week_share_pct"],
           "- Longest stretch without a meeting: %s" % plural(s["meeting_free_streak"]["work_days"], "work day"),
           "- Back-to-back record: %d meetings in a row" % s["back_to_back_record"]["meetings"],
           "- %s of 2 hours or more left free" % plural(s["focus_blocks"], "focus block")]
    if s["recurring"]:
        r = s["recurring"][0]
        out.append("- My biggest recurring meeting (%s, %d min) took %s hours this year" % (r["cadence"], r["minutes_each"], short(r["hours"])))
    if "cost_estimate" in s:
        out.append("- Estimated cost: %s at %g per person-hour (an estimate, not a bill)"
                   % (short(s["cost_estimate"]["total"]), s["cost_estimate"]["rate_per_person_hour"]))
    out += ["", "_%s: %s._" % (a["name"], a["rule"])]
    return "\n".join(out)


THEMES = {
    "dark": {"bg": "#0d1117", "panel": "#161b22", "fg": "#e6edf3", "muted": "#8b949e", "accent": "#d29922"},
    "light": {"bg": "#f6f8fa", "panel": "#e7ebef", "fg": "#1f2328", "muted": "#57606a", "accent": "#9a6700"},
}
FONT = "Inter, 'Helvetica Neue', Arial, sans-serif"
CREDIT = "made with github.com/milad-ahmd/agent-skills"


def credit(svg, on=True):
    if not on:
        return svg
    return svg.replace("</svg>", '<text x="1160" y="44" font-size="16" fill="#6e7681" text-anchor="end">%s</text>\n</svg>' % CREDIT)


def svg_card(s, theme="dark"):
    """Counts, hours and the archetype only: never a title, a person or a place."""
    t = THEMES[theme]
    a = s["archetype"]
    el = []

    def text(x, y, body, size, color, weight="400", anchor="start"):
        el.append('<text x="%d" y="%d" font-size="%d" font-weight="%s" fill="%s" text-anchor="%s">%s</text>'
                  % (x, y, size, weight, color, anchor, escape(body)))

    el.append('<rect width="1200" height="630" fill="%s"/>' % t["bg"])
    el.append('<rect x="0" y="0" width="12" height="630" fill="%s"/>' % t["accent"])
    text(60, 72, "MY %d IN MEETINGS" % s["year"], 24, t["accent"], "700")
    text(60, 146, fit(a["name"], 28), 60, t["fg"], "800")
    text(60, 190, fit(a["rule"], 80), 24, t["muted"])
    fourth = ((short(s["cost_estimate"]["total"]), "est. cost at %g/h" % s["cost_estimate"]["rate_per_person_hour"])
              if "cost_estimate" in s else (str(s["focus_blocks"]), "focus blocks left"))
    tiles = [(short(s["meetings"]), "meetings"), (short(round(s["hours"]) if s["hours"] >= 100 else s["hours"]), "hours"),
             ("%.0f%%" % s["work_week_share_pct"], "of the work week"), fourth]
    for i, (big, label) in enumerate(tiles):
        x = 60 + i * 275
        el.append('<rect x="%d" y="222" width="255" height="124" rx="14" fill="%s"/>' % (x, t["panel"]))
        text(x + 24, 292, big, 48, t["fg"], "800")
        text(x + 24, 328, fit(label, 20), 22, t["muted"])
    text(60, 398, "Recurring meetings, hours this year", 22, t["fg"], "700")
    top = s["recurring"][:4]
    peak = top[0]["hours"] if top else 1
    for i, r in enumerate(top):
        y = 420 + i * 40
        w = max(4, int(200 * r["hours"] / (peak or 1)))
        el.append('<rect x="60" y="%d" width="%d" height="26" rx="5" fill="%s"/>' % (y, w, t["accent"]))
        text(72 + w, y + 20, "%s h  %s, %d min" % (short(r["hours"]), r["cadence"], r["minutes_each"]), 20, t["fg"])
    if not top:
        text(60, 440, "no recurring meetings", 20, t["muted"])
    text(640, 398, "When the meetings happen", 22, t["fg"], "700")
    heat = s["heatmap_minutes"]
    hp = max(max(row) for row in heat) or 1
    for d in range(7):
        text(640, 432 + d * 20, DAYS[d], 14, t["muted"])
        for h in range(24):
            v = heat[d][h] / hp
            el.append('<rect x="%d" y="%d" width="17" height="17" rx="3" fill="%s" fill-opacity="%.2f"/>'
                      % (684 + h * 20, 419 + d * 20, t["accent"] if v else t["panel"], max(v, 0.15) if v else 1))
    for h in (0, 6, 12, 18):
        text(684 + h * 20, 574, "%02d" % h, 14, t["muted"])
    foot = ["no-meeting streak: %s" % plural(s["meeting_free_streak"]["work_days"], "work day"),
            "%d back to back" % s["back_to_back_record"]["meetings"],
            "longest %s h" % short(round(s["longest_meeting"]["minutes"] / 60, 1))]
    if s["median_attendees"] is not None:
        foot.append("1:1s %.0f%%" % s["one_on_one_pct"])
    text(60, 612, fit("  ·  ".join(foot), 100), 20, t["muted"])
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="630" viewBox="0 0 1200 630" '
            'font-family="%s">\n<title>%s</title>\n%s\n</svg>\n'
            % (escape(FONT, {'"': "&quot;"}), escape("My %d in meetings: %s" % (s["year"], a["name"])), "\n".join(el)))


# ---------------------------------------------------------------- main

def parse_hours(text):
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?-(\d{1,2})(?::(\d{2}))?", text.strip())
    if not m:
        raise ValueError(text)
    a = int(m.group(1)) * 60 + int(m.group(2) or 0)
    b = int(m.group(3)) * 60 + int(m.group(4) or 0)
    if not 0 <= a < b <= 1440:
        raise ValueError(text)
    return a, b


def parse_days(text):
    out = set()
    for part in text.split(","):
        ends = [p.strip()[:3].title() for p in part.split("-")]
        if any(e not in DAYS for e in ends) or len(ends) > 2:
            raise ValueError(text)
        a, b = DAYS.index(ends[0]), DAYS.index(ends[-1])
        out.update((a + i) % 7 for i in range((b - a) % 7 + 1))  # Sun-Thu wraps
    return tuple(sorted(out))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog="Exit codes: 0 report written, 1 read or write error, 2 no meetings in that year")
    p.add_argument("calendars", nargs="+", help=".ics file, folder of .ics files, or Google's export .zip")
    p.add_argument("--year", type=int)
    p.add_argument("--me", action="append", default=[])
    p.add_argument("--rate", type=float)
    p.add_argument("--work-hours", default="9-17")
    p.add_argument("--work-days", default="Mon-Fri")
    p.add_argument("--skip-solo", action="store_true")
    p.add_argument("--json", action="store_true")
    p.add_argument("--md", action="store_true")
    p.add_argument("--svg")
    p.add_argument("--theme", choices=sorted(THEMES), default="dark")
    p.add_argument("--no-credit", action="store_true", help="leave the \"made with agent-skills\" line off the card")
    p.add_argument("--show-titles", action="store_true")
    args = p.parse_args(argv)
    try:
        work = parse_hours(args.work_hours)
    except ValueError:
        p.error("--work-hours wants something like 9-17 or 8:30-17:30")
    try:
        workdays = parse_days(args.work_days)
    except ValueError:
        p.error("--work-days wants something like Mon-Fri, Sun-Thu or Mon,Tue,Thu")
    if args.rate is not None and args.rate <= 0:
        p.error("--rate must be above 0")
    year = args.year or (TODAY or dt.date.today()).year
    me = {m.strip().lower() for m in args.me}

    warn = Warnings()
    events, sources = [], []
    skipped = Counter()
    for path in [os.path.expanduser(c) for c in args.calendars]:
        try:
            got, src, sk = load([path], me, warn)
        except (OSError, ValueError) as e:
            print("could not read %s: %s" % (path, e), file=sys.stderr)
            return 1
        if not src:
            print("no .ics files in %s" % path, file=sys.stderr)
            return 1
        events += got
        sources += src
        skipped += sk
    horizon = (dt.datetime(year + 1, 1, 1, tzinfo=TZ) if TZ else dt.datetime(year + 1, 1, 1).astimezone()) + dt.timedelta(days=1)
    occ = occurrences(events, horizon, warn)
    if not me:
        warn.add("no --me given: meetings you declined are still counted")
    stats = compute(occ, year, work, workdays, args.rate, args.skip_solo, skipped)
    stats["notes"] += warn.lines()
    for w in warn.lines():
        print("warning: " + w, file=sys.stderr)
    if not stats["meetings"]:
        print("No meetings in %d in %s." % (year, ", ".join(args.calendars)), file=sys.stderr)
        return 2
    if args.svg:
        try:
            with open(args.svg, "w", encoding="utf-8") as fh:
                fh.write(credit(svg_card(stats, args.theme), not args.no_credit))
        except OSError as e:
            print("could not write %s: %s" % (args.svg, e), file=sys.stderr)
            return 1
    shown = public(stats, titles=args.show_titles and not args.md)
    if args.json:
        print(json.dumps(dict(shown, calendars=len(sources), timed_events=sum(x["events"] for x in sources)), indent=2))
    elif args.md:
        print(markdown(shown))
    else:
        print("\n".join("read %s (%d timed events)" % (x["file"], x["events"]) for x in sources) + "\n")
        print(text_report(shown))
        if args.svg:
            print("\ncard written to " + args.svg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
