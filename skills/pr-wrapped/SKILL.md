---
name: pr-wrapped
description: Wraps up a year of a GitHub repo's pull requests as team stats: time to merge, PR size, rubber-stamp approvals, self-merges, who carries the approvals, an archetype and fixes. Use when asked for PR stats, a PR Wrapped, or how slow our merges are.
---

# PR Wrapped

A year in review for a repo's pull request process, built from GitHub's own data. It measures how the team reviews and merges, not who writes the most code. Every number on the card must come from the script.

This is not a personal commit recap (`dev-wrapped`), a review of one PR's code (`pr-reviewer-pro`), code ownership from git blame (`bus-factor`) or issue triage (`issue-triage`). Point there when the user asks for those.

## 1. Pick the repo, period and timezone

Ask for:

- the repo (`owner/name`), unless the current directory is a clone of it;
- the period: the last 365 days by default;
- the team's timezone, for weekend and late-night merges. The default is UTC, which is wrong for most teams.

`gh` must be installed and logged in (`gh auth status`). Private repos need an account that can read them.

## 2. Run it

```bash
python3 scripts/pr_wrapped.py --repo owner/name --tz Europe/Berlin
python3 scripts/pr_wrapped.py --repo owner/name --since 2026-01-01 --limit 1000 --save-json prs.json
python3 scripts/pr_wrapped.py --from-json prs.json --repo owner/name --json   # offline rerun, every stat
python3 scripts/pr_wrapped.py --from-json prs.json --repo owner/name --md     # recap for a README or post
python3 scripts/pr_wrapped.py --from-json prs.json --repo owner/name --svg pr-wrapped.svg
python3 scripts/pr_wrapped.py --from-json prs.json --repo owner/name --svg card.svg --square --theme light --no-credit
python3 scripts/pr_wrapped.py --from-json prs.json --repo owner/name --svg card.svg --show-names   # logins on the card
```

Fetch once with `--save-json`, then rerun from the file for the card and follow-ups. It costs nothing and gives the same numbers.

How it fetches: `gh api graphql`, searching `repo:R is:pr created:>=SINCE`, newest first, 50 PRs a page. The period is by PR creation date. `--limit` (default 500) keeps the newest N, and GitHub search stops at 1,000. Each page reports its rate-limit cost. Fetching stops early, keeping what it has, when fewer than 100 points remain. A failed page after the first does the same. When the fetch is cut short, the report says so and the period starts at the oldest PR fetched. Tell the user that this is a sample.

`--from-json` also reads `gh pr list --state all --json number,title,url,state,createdAt,mergedAt,closedAt,additions,deletions,author,comments,reviews`.

What it measures:

| Stat | How |
|---|---|
| time to first review | PR opened to the first review by someone other than the author, bots left out. Median and p90 (nearest rank) |
| time to merge | PR opened to merged, merged PRs only |
| size | additions plus deletions of merged PRs |
| rubber stamp | the first outside review is an approval with no body and no inline comments, under 5 minutes after opening, on a merged PR over `--stamp-lines` (default 200). Rate = stamps / merged big PRs with an approval |
| no outside review | merged PRs with no review from anyone but the author |
| off-hours merges | merged on Saturday or Sunday, or 22:00-05:59, in `--tz` |
| review load | each reviewer counts once per PR. Top reviewer's share, and how few people did half the reviews (the review bus factor) |
| highlights | longest open (open PRs count up to now), biggest merged PR, most discussed (comments + inline comments + review bodies) |

Bot authors (dependabot, renovate, `*[bot]`, `*-bot`) and bot reviews are left out unless `--include-bots` is given. Thresholds and sources are in `references/sources.md`.

Exit codes: `0` report written · `1` gh missing or failed, bad input file, bad `--since` or `--tz`, or a file could not be written · `2` no PRs in the period. On `1`, show the gh error. It is usually `gh auth login` or a repo name typo.

## 3. Show the card and the story

Open the SVG for the user, then walk through what is interesting:

1. The archetype and the rule that picked it, exactly as printed.
2. Review speed: median and p90 for the first review and for the merge. The gap between median and p90 shows how long the slow PRs wait.
3. The rubber-stamp rate and the no-outside-review share. Before calling them a problem, ask whether the team reviews outside GitHub (Prow `/lgtm`, bors, pairing) or uses stacked PRs or backports. Those look like stamps or self-merges.
4. Review load: "one person did 38% of 58 reviews; two people did half". If that person leaves, the reviews stall.
5. The highlights by PR number. Ask what happened with the longest-open PR before joking about it.

Example from a public repo, newest 200 PRs:

```text
The Speed Mergers: the median PR merges 4h after opening
first review     median 7.1h, p90 38.5d (47 PRs reviewed)
time to merge    median 4h, p90 24.4h
review load      58 reviews by 15 people; top reviewer 38%, 2 people did half
```

## 4. Process fixes

The script prints fixes tied to its numbers (`fixes` in `--json`). Present at most three, the biggest first, each with its number:

| The numbers show | Fix |
|---|---|
| median PR over 200 lines or p90 over 1,000 | PR size limit: warn in CI above about 400 changed lines; split work into stacked PRs |
| one reviewer did 40%+ of reviews | review rotation: CODEOWNERS with team auto-assignment (round robin or load balance) |
| median first review over 24h | a first-review SLA of one business day |
| 20%+ merges without outside review | branch protection with one required approval |
| 10%+ rubber stamps | ask for one comment or a checklist on PRs over the size limit |
| 20%+ off-hours merges | a merge window for non-urgent changes |
| p90 time to merge over 14 days | a weekly stale-PR sweep |

Offer to draft the concrete change, such as a CODEOWNERS file, a size-check workflow or the branch protection settings. Do not apply any of them without a yes.

## 5. Privacy

The card and `--md` show counts, durations and PR numbers only. Logins appear there only with `--show-names`. PR titles never appear on the card. The text report and `--json` are for the user and include logins and PR titles: do not paste them into a public post. For a private repo, ask before sharing anything, because the repo name is on the card.

Do not rank or shame people. Review load is about the process: a lopsided share is a risk to fix, not one person's fault. Do not turn author or reviewer counts into a leaderboard.

## 6. Caption

Offer one short draft built from one number and one honest detail:

> Our median PR waited 7 hours for a first review this year. The slowest 10% waited over a month. Adding a review rotation in January.

No "thrilled to share", no hashtag stacks. Let the user edit it.

## Do not

- Invent, round up or "improve" a number, or compare it with industry benchmarks the script did not measure.
- Call time to merge "DORA lead time". It covers only PR open to merge.
- Present a sampled period (`partial` in the report) as the full year.
- Put logins or PR titles on a card or in a post unless the user asked for `--show-names`.
- Post, comment or change repo settings yourself.
