# Sources

The iCalendar rules `scripts/meetings.py` follows, and where each one comes from (checked December 2026 against RFC 5545, https://www.rfc-editor.org/rfc/rfc5545). Rules marked **heuristic** are not in the RFC; they are choices this script makes and can be argued with.

## RFC 5545

| Rule | Section |
|---|---|
| A line folded with CRLF followed by one space or tab is unfolded by removing both; a fold may split a multi-octet UTF-8 character, so unfolding is done on bytes | 3.1 Content Lines |
| Parameter values may be quoted, and quoted values may hold `:`, `;` and `,` | 3.1, 3.2 |
| `CUTYPE=ROOM` / `RESOURCE` mark attendees that are not people | 3.2.3 Calendar User Type |
| `PARTSTAT=DECLINED` on an `ATTENDEE` | 3.2.12 Participation Status, 3.8.4.1 Attendee |
| `RANGE=THISANDFUTURE` on `RECURRENCE-ID` | 3.2.13 Recurrence Identifier Range (applied to one instance only here: see below) |
| `TZID` names a time zone; the script resolves it with `zoneinfo` instead of the file's `VTIMEZONE` | 3.2.19 Time Zone Identifier |
| `VALUE=DATE` (8 digits) is a date: all-day | 3.3.4 Date |
| Date-times come in three forms: floating (no zone), UTC (`Z` suffix) and local with `TZID` | 3.3.5 Date-Time |
| `DURATION` values like `PT1H30M`, `P1D`, `P2W` | 3.3.6 Duration, 3.8.2.5 Duration |
| `RRULE` parts `FREQ`, `INTERVAL`, `COUNT`, `UNTIL`, `BYDAY` (with optional ordinal in MONTHLY), `BYMONTHDAY`, `WKST` | 3.3.10 Recurrence Rule |
| `UNTIL` is inclusive and may be a DATE or a DATE-TIME | 3.3.10 |
| `COUNT` counts occurrences starting with `DTSTART` | 3.3.10, 3.8.2.4 Date-Time Start |
| Invalid dates (Feb 30, Feb 29 in a common year) are ignored, not moved | 3.3.10 (example of an invalid date being ignored) |
| `TEXT` escapes `\\`, `\;`, `\,` and `\n` | 3.3.11 Text |
| A `VEVENT` may hold `VALARM` components; their properties are not the event's | 3.6.1 Event Component |
| A DATE-TIME `DTSTART` without `DTEND` or `DURATION` ends where it starts (zero length) | 3.6.1 |
| `STATUS:CANCELLED` | 3.8.1.11 Status |
| `SUMMARY` is the title | 3.8.1.12 Summary |
| `DTEND` is the non-inclusive end | 3.8.2.2 Date-Time End |
| `ORGANIZER` | 3.8.4.3 Organizer |
| `RECURRENCE-ID` plus the same `UID` overrides one instance of a series | 3.8.4.4 Recurrence ID, 3.8.4.7 Unique Identifier |
| `EXDATE` removes instances after expansion, so `COUNT` is applied before `EXDATE` | 3.8.5.1 Exception Date-Times, 3.8.5.3 Recurrence Rule |
| `RDATE` adds instances (not expanded here: warned) | 3.8.5.2 Recurrence Date-Times |

## Not from the RFC

| Rule | Source |
|---|---|
| Windows zone names (`W. Europe Standard Time` -> `Europe/Berlin`), a short list of the common ones | **heuristic**, written from memory of the Unicode CLDR `windowsZones` mapping and not re-checked against it; not the full table |
| Mozilla-style TZIDs like `/mozilla.org/20050126_1/Europe/Berlin` resolve by their last two or three parts | **heuristic** |
| An unknown TZID is read as local time, with a warning | **heuristic** |
| Unsupported `RRULE` parts: warn and count the first occurrence only | **heuristic**: under-counting is safer than inventing meetings |
| `RANGE=THISANDFUTURE` changes only the one instance it names | **heuristic**, simplification |
| The same `UID` and start in two files is one meeting | **heuristic** |
| Back to back: the next meeting starts within 5 minutes of the chain's end; a meeting that overlaps the chain stretches it but is not counted | **heuristic** |
| Focus block: a free gap of 2 hours or more inside work hours on a work day | **heuristic** |
| Timed events of 24 hours or more are not meetings | **heuristic** |
| Attendees: unique `ATTENDEE` addresses (people only, minus those who declined) plus the `ORGANIZER`; an event with no `ATTENDEE` lines has no attendee list | **heuristic** |
| 1:1 means exactly 2 people | **heuristic** |
| Cost estimate: listed hours x attendees x the user's rate; no attendee list counts as 1 | **heuristic**, labelled as an estimate in every output |
| Archetype thresholds (20 meetings, 50% share, 6 back to back, 40% 1:1s, 15% double-booked, 60% recurring, median 8 people, 15% share) | **heuristic** |
| Export menus: Google Calendar Settings -> Import & export -> Export; Apple Calendar File -> Export -> Export...; classic Outlook File -> Save Calendar | from memory, **not re-checked** against the vendor help pages in this version; menus change, so `SKILL.md` sends users to the help page for other Outlook versions |
