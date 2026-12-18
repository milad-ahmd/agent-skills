# Sources and thresholds

All pages below were read on 19 December 2026.

## PR size

Google Engineering Practices, "Small CLs": https://google.github.io/eng-practices/review/developer/small-cls.html

- "100 lines is usually a reasonable size for a CL, and 1000 lines is usually too large, but it's up to the judgment of your reviewer."
- "A 200-line change in one file might be okay, but spread across 50 files it would usually be too large."

The script's "PR size limit" fix fires when the median merged PR is over 200 lines or the p90 is over 1,000. It suggests a CI warning at about 400 lines. The 1,000 comes from the quote above. The 200 and 400 are judgements for this skill, set between Google's "reasonable" and "too large".

## Time to first review

Google Engineering Practices, "Speed of Code Reviews": https://google.github.io/eng-practices/review/reviewer/speed.html

- "One business day is the maximum time it should take to respond to a code review request (i.e., first thing the next morning)."

The "First-review SLA" fix fires when the median first review takes over 24 hours. That is calendar hours, not business days, so a team that opens PRs on Friday evening will trip it more often.

## Time to merge and delivery speed

DORA, "DORA's software delivery performance metrics": https://dora.dev/guides/dora-metrics-four-keys/

- Change lead time: "The amount of time it takes for a change to go from committed to version control to deployed in production."

Time to merge (PR opened to PR merged) covers only part of change lead time. It leaves out time before the PR opens and time from merge to deploy. Say so if the user calls it "lead time".

## GitHub API

- GraphQL rate limits: https://docs.github.com/en/graphql/overview/rate-limits-and-node-limits-for-the-graphql-api. The limit is "5,000 points per hour per user". The `rateLimit` object has `cost`, `remaining` and `resetAt`. The script asks for `rateLimit` on every page and stops when fewer than 100 points remain (`MIN_POINTS`).
- Search results cap: https://docs.github.com/en/rest/search/search. "the GitHub REST API provides up to 1,000 results for each search." The GraphQL `search` field used here hits the same cap. A busy repo with more than 1,000 PRs in a year is therefore only sampled: the newest 1,000 at most.

## Review rotation

GitHub Docs, "Managing code review settings for your team": https://docs.github.com/en/organizations/organizing-members-into-teams/managing-code-review-settings-for-your-team

- With auto assignment, "any time your team has been requested to review a pull request, the team is removed as a reviewer and a specified subset of team members are assigned in the team's place."
- The routing algorithms are "round robin" and "load balance".

The "Review rotation" fix fires when one person did 40% or more of at least 10 reviews.

## Heuristic thresholds (no source claims these)

Every value below is a judgement chosen for this skill, not a standard.

| Setting | Value | Where |
|---|---|---|
| rubber stamp | first outside review is an approval with no body, no inline comments, under 5 minutes after the PR opened, on a merged PR over `--stamp-lines` (default 200) changed lines | `STAMP_MINUTES`, `is_rubber_stamp` |
| late night | 22:00-05:59 in `--tz` | `NIGHT` |
| bot authors | GraphQL `Bot` type, `is_bot`, a login ending in `[bot]`, `-bot` or `_bot`, or a known login (`BOT_LOGINS`) | `person` |
| review load | each reviewer counts once per PR; the author's own reviews and bot reviews are left out | `compute` |
| archetypes | first matching rule wins, in this order: Quiet Repo (under 5 merged), Rubber Stamp Factory (25%+ of 5+ eligible), Self-Merge Society (50%+ merged without outside review), One-Reviewer Band (50%+ of 10+ reviews, 3+ authors), Mega-PR Club (median 400+ lines), Slow Cookers (median merge 7+ days), Night Shift (30%+ off-hours merges), Speed Mergers (median merge 4h or less), Small-Batch Pros (median 60 lines or less and first review in 8h or less), else Steady Shippers | `archetype` |
| fixes | required reviews at 20%+ unreviewed merges; silent big approvals at 10%+; merge window at 20%+ off-hours; stale PR sweep at p90 merge over 14 days | `fixes` |

## Known blind spots

- Repos that review outside GitHub's review feature, for example Prow `/lgtm` or bors `r+` comments, show as unreviewed self-merges, and the merger is often a bot.
- Stacked PRs and backports are often approved minutes after opening because the code was already reviewed elsewhere. They can look like rubber stamps.
- Time to first review starts at PR creation. For a PR opened as a draft, GitHub's API gives no ready-for-review time in this query, so the wait looks longer than it was.
- Only the first 50 reviews of each PR are read.
