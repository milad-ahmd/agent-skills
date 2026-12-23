---
name: ci-receipt
description: Prints a GitHub Actions bill as a receipt: billable CI minutes and dollars per workflow and runner, wasted minutes, slowest and flaky jobs, queue time, cheapest fixes. Use when asked what our CI costs, why Actions is slow, or which jobs are flaky.
---

# CI Receipt

"Your CI cost $X this month." This skill reads a repo's workflow run history and prints it as a shop receipt: minutes and list-price dollars per workflow and runner, the minutes that bought nothing, and the cheapest fixes with the minutes each would save. Every number on the receipt must come from the script.

This is not a workflow security audit (`gh-actions-auditor`), a cloud, SaaS or LLM bill (`cost-cutter`), pull request review stats (`pr-wrapped`) or a TODO count (`tech-debt-receipt`). Point there when the user asks for those.

## 1. Pick the repo and period

Ask for the repo (`owner/name`) unless the current directory is a clone of it, and the period: the last 30 days by default. `gh` must be installed and logged in (`gh auth status`). Private repos need an account that can read their Actions.

## 2. Run it

```bash
python3 scripts/ci_receipt.py --repo owner/name                          # last 30 days, newest 100 runs
python3 scripts/ci_receipt.py --repo owner/name --days 14 --limit 150 --save-json runs.json
python3 scripts/ci_receipt.py --from-json runs.json --json               # offline rerun, every number
python3 scripts/ci_receipt.py --from-json runs.json --md                 # summary for an issue or post
python3 scripts/ci_receipt.py --from-json runs.json --svg receipt.svg    # receipt-shaped card
python3 scripts/ci_receipt.py --from-json runs.json --svg card.svg --square --theme dark --no-credit
python3 scripts/ci_receipt.py --from-json runs.json --rate macos=0.08 --rate unknown=0.012   # your own prices
```

Fetching takes about 2-3 seconds per run, so 100 runs take 3-5 minutes. Run it with a long timeout or in the background, always with `--save-json`; it prints a progress line every 25 runs. Then rerun from the file for the card and follow-ups. The saved file keeps only the fields the script uses: no logins and no emails, but it does keep commit titles and branch names.

How it fetches: `gh api -i` on `/actions/runs?created=>=DATE` (100 a page, newest first), then `/runs/{id}/jobs?filter=all` for each run, which lists the jobs of every attempt. That is one API call per run, so `--limit` (default 100) caps the cost. Fetching stops early, keeping what it has, when fewer than 100 requests remain in the rate-limit hour (`X-RateLimit-Remaining`). A busy repo is therefore sampled: the receipt prints `sample: fetched the newest N of M runs` and the window it covers. Tell the user. A 30-day projection is printed only when the sample covers 3 days or more.

How it bills:

| Item | Rule |
|---|---|
| billable minutes | per job, rounded up to the next whole minute (GitHub's rule). Skipped, never-started and unfinished jobs bill 0 |
| runner | from the job's `runs-on` labels: `ubuntu-*`, `ubuntu-*-arm`, `ubuntu-slim`, `windows-*`, `windows-11-arm`, `macos-*`, `macos-*-large`, `macos-*-xlarge`, `*-N-cores` larger runners, `self-hosted` (free) |
| dollars | minutes x the runner's per-minute list price from the `RATES` dict (with its source and "as of" date). The `x` on the receipt is that rate divided by the Linux 2-core rate |
| amount due | public repos pay $0 on standard runners, so the receipt shows the list price and says so. Larger runners are billed even on public repos |
| unknown labels | custom runner labels the script cannot map are priced at $0 and listed. Ask the user what they are and rerun with `--rate unknown=X` |

What counts as wasted. Each minute lands in one bucket, in this order:

1. **re-run attempts**: a job that ran again in a later attempt of the same run. If it failed and then passed on the same commit, it is also a **flaky** job.
2. **cancelled**: jobs that ended as cancelled (manual cancel, `concurrency`, or `fail-fast`).
3. **push+PR twins**: the same workflow ran for `push` and `pull_request` on the same commit. The cheaper run counts as waste.
4. **superseded**: a run on a non-default branch still running when a newer commit started the same workflow on that branch. These are the minutes `concurrency: cancel-in-progress` would have saved.

It also reports the slowest jobs (p50 and p90 of successful runs, nearest rank) and queue wait (job created to job started).

Exit codes: `0` receipt written · `1` gh missing or failed, bad input file, bad `--rate`, or a file could not be written · `2` no completed runs in the period. On `1`, show the gh error: usually `gh auth login`, a repo typo, or Actions disabled.

## 3. Show the receipt

Paste the receipt in a code block so the columns line up, and open the SVG if one was written. Then walk through:

1. The total and the amount due, with the window. On a public repo say plainly that the dollars are list price and they pay $0 on standard runners; the minutes still cost the team time.
2. Which runner drives the bill. macOS costs about 10x the Linux rate per minute, so a few macOS jobs often dominate.
3. Wasted minutes by bucket, largest first.
4. The slowest job and the p50/p90 gap, flaky jobs by name, and queue wait if p90 is over a few minutes (often a concurrency limit or a busy self-hosted pool).

## 4. Cheapest fixes

The script prints fixes ranked by list-price dollars, each with the minutes it would save in this window (`fixes` in `--json`). Present at most three, with their numbers and their basis:

| Fix | Basis |
|---|---|
| `concurrency` group with `cancel-in-progress: true` on PR workflows | measured: superseded minutes |
| `on: push: branches: [main]` so PR branches only run `pull_request` | measured: push+PR twin minutes |
| fix or quarantine the flaky job | measured: minutes of failed attempts later passed |
| dependency caching (`cache:` input of setup-node, setup-python, setup-java, setup-go, or `actions/cache`) | heuristic: half the time spent in install steps of jobs with no cache step |
| `paths-ignore` for docs | heuristic: runs whose commit title starts with docs, readme or typo |
| trim a 6+ way matrix to 2 combinations on PRs | heuristic: PR minutes of that matrix x (1 - 2/n) |
| cut the macOS legs of matrices that also run on Linux (default branch or nightly only) | heuristic: dollars if those macOS minutes ran on Linux; macOS-only jobs are never counted |

Say which are measured and which are heuristics. Before suggesting a fix, read the workflow file (`.github/workflows/<name>`): it may already have `concurrency`, a cache, or a reason to run on macOS. Warn that `paths-ignore` leaves required status checks Pending. Offer to draft the YAML change. Do not commit or push it without a yes.

## 5. Caption

Offer one short draft built from one number and one honest detail:

> Our CI burned 1,240 minutes last month. 18% of them were runs nobody waited for. Adding a concurrency group today.

No hashtag stacks. Let the user edit it.

## Do not

- Invent, round up or "improve" a number, or quote a rate the script did not use. Rates change: if the user's invoice disagrees, use `--rate` and say so.
- Present list price as what a public repo pays, or a sampled window as the whole month.
- Claim exact billing: GitHub's own usage report is the source of truth. Included plan minutes, discounts and spending limits are not modelled.
- Blame people for re-runs or flaky jobs. Talk about jobs and workflows.
- Edit workflows, re-run or cancel runs, or change settings yourself.

## Blind spots

- Price comes from runner labels. A custom label on a GitHub-hosted larger runner is priced at $0 until you pass `--rate unknown=X`. A self-hosted runner without the `self-hosted` label is priced as unknown too.
- A run older than the window that was re-run inside it is missed, because runs are filtered by creation date.
- Superseded waste needs a newer commit on the same branch while the old run was still going. A run cancelled by an existing concurrency group shows as cancelled instead.
- The caching, docs-only and matrix savings are estimates, not measurements.
- The `created` filter returns at most 1,000 runs, whatever `--limit` says.
