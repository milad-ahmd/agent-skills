---
name: social-media-calendar
description: Builds a monthly cross-platform content calendar with themes, post ideas, drafts and posting times, exported as CSV for Notion or Buffer. Use when asked for a content calendar, posting schedule, 30-day social plan, or what to post each day.
---

# Social Media Calendar

A month of content planned in one go, realistic for the team that has to produce it.

## 1. Intake

Brand, audience, goals and KPIs for the month, active platforms, team capacity (posts per week you can really produce), upcoming launches, events, promotions and the region (for holidays).

## 2. Plan the month

- A **monthly theme** plus a weekly sub-theme.
- **Pillars and their ratio**, for example 40% educate, 25% entertain, 20% community or proof, 15% promote.
- **Key dates**: launches, relevant holidays, awareness days and cultural moments for the user's region. Mark them `[VERIFY]` if the date might be wrong.
- Create one **hero piece** per week (a long video, blog post or live session) and **repurpose** it into smaller posts (see `content-repurposer`).

## 3. Calendar output

A Markdown table **and** a CSV file (`content-calendar-<yyyy-mm>.csv`):

```csv
date,time,platform,format,pillar,topic,hook,caption_draft,cta,hashtags,asset_needed,owner,status
2026-11-03,18:00,instagram,reel,educate,"...","...","...","Save this","#a #b","15s talking head",Sara,idea
```

Default posting times are only a starting point, so tell the user to replace them with the best times from their own analytics.

## 4. Check the CSV with the script

Save the CSV and run:

```bash
python3 scripts/check_calendar.py content-calendar-2026-11.csv
python3 scripts/check_calendar.py content-calendar-2026-11.csv --month 2026-11 --capacity 5  # capacity from the intake, posts per week
```

It prints posts per platform per week, and these findings: `missing-column` (a header from section 3 is absent or misspelled), `malformed-row` (a row with the wrong number of cells, which breaks imports), `bad-date` (not `YYYY-MM-DD`), `off-month` (outside the calendar month), `bad-time` (not 24-hour `HH:MM`), `unknown-platform`, `duplicate-slot` (same platform, date and time), `duplicate-copy` (same caption twice), `empty-cell` (empty `caption_draft`, `pillar` or `cta`). With `--capacity` it also reports `over-capacity` (a week with more posts than the team can produce).

Fix what it flags, run it again, and give the user the weekly counts it prints. It can't judge the ideas, the key dates or the posting times; that is still your job. Sources and heuristics: [references/sources.md](references/sources.md).

## 5. Production checklist

A list of assets to create grouped into a **batch-production day** (film all the Reels together, design all the carousels together), with deadlines set 2–3 days before publish dates.

## 6. Weekly check-in template

What was published, the top performer and why, what to change next week.

## Rules

- Never plan more content than the stated capacity. Consistency matters more than volume.
- Every post needs a purpose (a pillar) and a CTA.
- Import into Notion, Sheets, Buffer, Later or Metricool only through tools the user has connected, and after confirming with them.
