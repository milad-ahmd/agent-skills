# Sources

What `scripts/check_calendar.py` relies on. Add a row here before adding a finding.

| Rule | Source and what it says |
|---|---|
| Column names (`missing-column`) | This skill's CSV header in SKILL.md, section 3. Not a Notion, Sheets, Buffer or Later requirement; each tool maps columns on import |
| One cell per column (`malformed-row`), BOM allowed, quoted commas and line breaks | RFC 4180, "Common Format and MIME Type for CSV Files" (https://www.rfc-editor.org/rfc/rfc4180): fields with commas, quotes or line breaks must be in double quotes, and each record should have the same number of fields. Read with Python's `csv` module |
| `YYYY-MM-DD` dates, 24-hour `HH:MM` times | ISO 8601 date and time format, as in the SKILL.md example row. A choice of this skill so every importer reads the same date; not a rule of any one tool |
| `off-month` | The file is one month's calendar (`content-calendar-<yyyy-mm>.csv`). With no `--month`, the month most rows use is a heuristic |
| Platform list (`unknown-platform`) | This script's heuristic list of common networks, in lower case as in the SKILL.md example. Add a platform here and in `PLATFORMS` if the user posts somewhere else |
| `duplicate-slot`, `duplicate-copy` | Heuristic: two posts in one slot, or one caption pasted onto several rows, are usually planning mistakes |
| `empty-cell` (caption_draft, pillar, cta) | SKILL.md rule: every post needs a purpose (a pillar) and a CTA. An empty caption means the draft is missing |
| `over-capacity` (`--capacity`) | SKILL.md rule: never plan more content than the stated capacity. The capacity comes from the intake, not from this script |
| Posting cadence, caption length limits | Not checked: SKILL.md states neither. Platform limits change; check the platform's own help pages |
