#!/usr/bin/env python3
"""Check a content calendar CSV (content-calendar-<yyyy-mm>.csv) before it goes into Notion,
Sheets, Buffer or Later: columns, dates, times, platforms, duplicates, empty cells and capacity.

    python3 check_calendar.py content-calendar-2026-11.csv
    python3 check_calendar.py calendar.csv --month 2026-11 --capacity 5
    cat calendar.csv | python3 check_calendar.py - --json

It expects the header from SKILL.md:
    date,time,platform,format,pillar,topic,hook,caption_draft,cta,hashtags,asset_needed,owner,status
Extra columns are allowed. A UTF-8 byte order mark (Excel, Sheets) is fine. Quoted commas and
line breaks inside a cell are fine; row numbers below are CSV data rows (row 1 is the first post).

Findings:
  missing-column     a SKILL.md column is absent (or spelled differently: "Date", "caption")
  malformed-row      a row with more or fewer cells than the header: an unquoted comma or a
                     broken quote; most importers drop or shift these rows
  bad-date           a date that is not YYYY-MM-DD
  off-month          a date outside the calendar month (--month, else the month most rows use)
  bad-time           a time that is not 24-hour HH:MM (empty is allowed: "no time yet")
  unknown-platform   a platform not in this script's list, or not written in lower case
  duplicate-slot     two posts on the same platform, date and time
  duplicate-copy     the same caption_draft on two rows
  empty-cell         an empty caption_draft, pillar or cta (SKILL.md: every post needs a pillar
                     and a CTA)
  over-capacity      (--capacity N) a week with more than N posts in total (SKILL.md: never plan
                     more than the stated capacity)

The summary counts posts per platform per ISO week (Monday start). The platform list is this
script's heuristic. SKILL.md states no posting cadence and no caption length limits, so this
script checks neither. Cannot see: whether the ideas are good, whether key dates and holidays
are right, whether the times suit the audience, or whether the team can produce the assets:
that is the agent's job.

Exit code: 0, or 2 if the input is not a readable CSV with a header and data rows.
Python 3.9+, stdlib only.
"""
import argparse
import csv
import datetime
import io
import json
import re
import sys
from collections import Counter, defaultdict

COLUMNS = ["date", "time", "platform", "format", "pillar", "topic", "hook", "caption_draft",
           "cta", "hashtags", "asset_needed", "owner", "status"]
REQUIRED_TEXT = ["caption_draft", "pillar", "cta"]
PLATFORMS = {"instagram", "facebook", "tiktok", "youtube", "linkedin", "x", "twitter", "threads",
             "pinterest", "bluesky", "mastodon", "snapchat", "reddit", "newsletter", "blog"}
TIME = re.compile(r"([01]\d|2[0-3]):[0-5]\d")


def read_rows(text):
    """Header and [(row number, cells)], or raise ValueError if it is not a usable CSV."""
    try:
        rows = list(csv.reader(io.StringIO(text.lstrip("﻿"), newline=""), strict=True))
    except csv.Error as e:
        raise ValueError("not a readable CSV: %s" % e)
    rows = [r for r in rows if any(c.strip() for c in r)]
    if len(rows) < 2:
        raise ValueError("no header and data rows found")
    return [c.strip() for c in rows[0]], list(enumerate(rows[1:], 1))


def analyse(text, month=None, capacity=None):
    try:
        header, rows = read_rows(text)
    except ValueError as e:
        return {"rows": 0, "findings": [], "error": str(e)}
    findings = []
    for col in COLUMNS:
        if col not in header:
            near = [h for h in header if h.lower().replace(" ", "_") == col]
            findings.append({"kind": "missing-column", "column": col,
                             "fix": "rename %r to %r" % (near[0], col) if near else "add the %r column" % col})

    posts = []
    for n, cells in rows:
        if len(cells) != len(header):
            findings.append({"kind": "malformed-row", "row": n, "cells": len(cells), "expected": len(header),
                             "fix": "quote cells that contain commas or line breaks, and close every quote"})
            continue
        posts.append((n, {h: c.strip() for h, c in zip(header, cells)}))

    dates = {}
    for n, p in posts:
        try:
            dates[n] = datetime.date.fromisoformat(p.get("date", ""))
        except ValueError:
            findings.append({"kind": "bad-date", "row": n, "text": p.get("date", ""),
                             "fix": "write dates as YYYY-MM-DD"})
    if not month and dates:
        month = Counter(d.strftime("%Y-%m") for d in dates.values()).most_common(1)[0][0]
    for n, d in dates.items():
        if month and d.strftime("%Y-%m") != month:
            findings.append({"kind": "off-month", "row": n, "text": d.isoformat(), "month": month,
                             "fix": "move it into %s or into next month's calendar" % month})

    for n, p in posts:
        t = p.get("time", "")
        if t and not TIME.fullmatch(t):
            findings.append({"kind": "bad-time", "row": n, "text": t, "fix": "write times as 24-hour HH:MM, e.g. 18:00"})
        pl = p.get("platform", "")
        if "platform" in header and pl not in PLATFORMS:
            findings.append({"kind": "unknown-platform", "row": n, "text": pl,
                             "fix": "use one lower-case name: " + ", ".join(sorted(PLATFORMS))})
        for col in REQUIRED_TEXT:
            if col in header and not p[col]:
                findings.append({"kind": "empty-cell", "row": n, "column": col, "fix": "fill in %s" % col})

    seen_slot, seen_copy = {}, {}
    for n, p in posts:
        slot = (p.get("platform", "").lower(), p.get("date", ""), p.get("time", ""))
        if all(slot) and slot in seen_slot:
            findings.append({"kind": "duplicate-slot", "row": n, "same_as": seen_slot[slot], "text": " ".join(slot),
                             "fix": "move one post to another day or time, or merge them"})
        seen_slot.setdefault(slot, n)
        copy = " ".join(p.get("caption_draft", "").lower().split())
        if copy and copy in seen_copy:
            findings.append({"kind": "duplicate-copy", "row": n, "same_as": seen_copy[copy],
                             "fix": "adapt the caption to each platform, or delete the copy"})
        seen_copy.setdefault(copy, n)

    weeks = defaultdict(Counter)
    for n, p in posts:
        if n in dates:
            y, w, _ = dates[n].isocalendar()
            weeks["%d-W%02d" % (y, w)][p.get("platform", "") or "(none)"] += 1
    if capacity:
        for wk, c in sorted(weeks.items()):
            if sum(c.values()) > capacity:
                findings.append({"kind": "over-capacity", "week": wk, "posts": sum(c.values()), "capacity": capacity,
                                 "fix": "cut or move posts; consistency matters more than volume"})

    findings.sort(key=lambda f: f.get("row", 0))
    return {"rows": len(rows), "month": month, "per_week": {k: dict(sorted(v.items())) for k, v in sorted(weeks.items())},
            "findings": findings}


def render(r):
    out = ["Posts: %d · month %s" % (r["rows"], r["month"] or "unknown")]
    for wk, c in r["per_week"].items():
        out.append("  %s: %d (%s)" % (wk, sum(c.values()), ", ".join("%s %d" % kv for kv in c.items())))
    if not r["findings"]:
        out.append("No findings.")
    for f in r["findings"]:
        detail = ", ".join("%s %s" % (k, v) for k, v in f.items() if k not in ("kind", "fix"))
        out.append("- %s: %s. Fix: %s" % (f["kind"], detail, f["fix"]))
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Check a content calendar CSV.")
    ap.add_argument("path", nargs="?", default="-", help="CSV file, or - for stdin")
    ap.add_argument("--month", help="calendar month, YYYY-MM (default: the month most rows use)")
    ap.add_argument("--capacity", type=int, help="most posts per week the team can produce")
    ap.add_argument("--json", action="store_true", help="print findings as JSON")
    a = ap.parse_args(argv)
    if a.month and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", a.month):
        ap.error("--month must be YYYY-MM")
    if a.capacity is not None and a.capacity <= 0:
        ap.error("--capacity must be positive")
    try:
        if a.path == "-":
            text = sys.stdin.read()
        else:
            with open(a.path, encoding="utf-8", newline="") as f:
                text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        print("check_calendar: cannot read %s: %s" % (a.path, e), file=sys.stderr)
        return 2
    r = analyse(text, a.month, a.capacity)
    if r.get("error"):
        print("check_calendar: " + r["error"], file=sys.stderr)
        return 2
    print(json.dumps(r, indent=2, ensure_ascii=False) if a.json else render(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
