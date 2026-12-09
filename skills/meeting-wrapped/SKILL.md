---
name: meeting-wrapped
description: Recaps a year of .ics calendar exports: hours in meetings, share of the work week, what recurring syncs cost, focus time left, an archetype and a shareable card. Use when someone wants their calendar recapped, time lost to calls, or sync cost.
---

# Meeting Wrapped

A Wrapped-style recap of someone's year in meetings, built only from their own calendar export. Every number on the card must come from the script. Calendars are sensitive (titles leak deals, hires, health, layoffs), so the card and the markdown recap carry counts, hours and the archetype only.

## 1. Get an export

Ask the user to export their calendar themselves. Don't read the macOS Calendar database, a calendar connector or any calendar file they didn't point you to.

- **Google Calendar (web):** gear icon → Settings → Import & export → Export. It downloads a `.zip` with one `.ics` per calendar they own. Pass the `.zip` as it is.
- **Apple Calendar (Mac):** select the calendar in the sidebar, then File → Export → Export…
- **Outlook (classic, Windows):** File → Save Calendar. Under More Options, pick the date range and "Full details"; "Availability only" drops titles and attendees, so people and cost stats fall back to just the user.
- **New Outlook, Outlook on the web, Outlook for Mac:** menus change between versions; check Microsoft's help page for exporting or saving a calendar as `.ics`.

Ask which email addresses are theirs in the calendar, so meetings they declined are skipped (`--me`), and whether they want a cost estimate (`--rate`, a per-person hourly figure they choose).

## 2. Run it

```bash
python3 scripts/meetings.py ~/Downloads/calendar-export.zip --me me@work.com --year 2026
python3 scripts/meetings.py work.ics personal.ics --json                        # every stat
python3 scripts/meetings.py work.ics --rate 85 --svg meetings.svg --theme light  # adds a cost estimate
python3 scripts/meetings.py work.ics --svg meetings.svg --no-credit             # same card without the small "made with agent-skills" line
python3 scripts/meetings.py work.ics --md                                       # recap for a README or post
python3 scripts/meetings.py work.ics --work-days Sun-Thu --work-hours 8:30-17:30
python3 scripts/meetings.py work.ics --show-titles                              # adds titles, local text/JSON only
```

Inputs: `.ics` files, a folder of them, or Google's `.zip`. The same event in two calendars counts once (same UID and start).

What it reads (RFC 5545): folded lines, `TZID` (IANA names, Mozilla-style prefixes, common Outlook Windows names), UTC and floating times, `DTEND` or `DURATION`, `RRULE` with `FREQ=DAILY/WEEKLY/MONTHLY/YEARLY`, `INTERVAL`, `COUNT`, `UNTIL`, `BYDAY` (lists, and `2TU`/`-1FR` in monthly rules), `BYMONTHDAY` and `WKST`, then `EXDATE` and `RECURRENCE-ID` overrides (moved, shortened or cancelled instances). Any other rule part (`BYSETPOS`, `BYMONTH`, `BYWEEKNO`, ...) prints a warning and that series counts its first occurrence only; `RDATE` extra dates are ignored with a warning. Tell the user the totals may be low.

Left out and reported as such: all-day events, `STATUS:CANCELLED`, events the `--me` address declined, zero-length events, and timed events of 24 hours or more (trips, conferences). Without `--me` declined meetings still count, and the output says so. `--skip-solo` drops events with fewer than 2 people listed; suggest it when `solo_events` is high (gym, lunch, focus holds), but not for an Outlook "Availability only" export, where every event looks solo.

What it counts, in the report zone (the machine's local time): meetings and hours (overlaps counted once; listed hours too), share of the work week (meeting time inside `--work-hours` on `--work-days`, default 9-17 Mon-Fri), focus blocks (free gaps of 2 h or more inside work hours), the longest run of work days without a meeting, the back-to-back record (next meeting starts within 5 minutes of the last one ending; a double-booked meeting stretches the chain but doesn't add to its count), the longest meeting, double-booked meetings, a weekday × hour heatmap, recurring series ranked by yearly hours ("your weekly sync took 52 hours"), median attendees and 1:1 share (exactly 2 people; rooms and people who declined don't count), and an archetype with its rule (6 back to back in one day makes you The Calendar Tetris Champion). Holidays are not known, so the work-week share counts them as work days. For the current year it stops at today.

Cost: only with `--rate`. Each meeting is listed hours × attendees × rate; events without an attendee list count as one person. It is an estimate of time spent, not a bill, and every output labels it that way. Say so too.

Exit codes: `0` report written · `1` a calendar could not be read or is not iCalendar, or the card could not be written · `2` no meetings in that year (also bad arguments).

## 3. Show the card and the story

Open the SVG for the user, then walk through the numbers that make it fun: the archetype and its rule, the hours, the share of the week, the top recurring meeting's yearly hours (and cost, if they gave a rate), the back-to-back record, the longest meeting-free streak, the heatmap's hot spot. Ask before reading anything into a number: 40% 1:1s might be a manager doing their job well. If warnings say series were cut to their first occurrence, mention that the totals are a floor.

## 4. Privacy

The card, `--md`, default text and default JSON hold counts, hours, cadences, dates and the archetype. Never titles, attendee names or emails, locations or descriptions; locations and descriptions are not even read. Titles appear only with `--show-titles`, only in local text and JSON. Warnings never name an event. Export file names can contain the calendar's email address (Google's often do), so don't paste file names into a post. The script never touches the network.

## 5. Caption for X or LinkedIn

Offer one or two short drafts in the user's own voice, built from one specific number and one honest detail:

> 412 hours of meetings this year. Our weekly sync alone was 52 of them. Moving it to every other week in January.

Keep it plain: no "thrilled to share", no stacked emoji, one or two hashtags at most. If a cost is in the caption, call it an estimate. Let the user pick and edit.

## Do not

- Read a calendar database, connector or file the user didn't hand you.
- Put titles, people, emails, rooms or locations on the card or in a post, or quote `--show-titles` output anywhere shared.
- Present the cost estimate as a real cost, or use it to single out a colleague's meetings.
- Inflate numbers or hide the warnings about rules that were not expanded.
- Send any calendar data over the network, or post anything yourself. Hand the user the card and the caption.
