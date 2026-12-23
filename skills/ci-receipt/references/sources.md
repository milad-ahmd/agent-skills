# Sources and thresholds

All pages below were read on 23 December 2026. Quotes were checked against the page HTML.

## Per-minute rates and rounding

GitHub Docs, "Actions runner pricing": https://docs.github.com/en/billing/reference/actions-runner-pricing

- Standard runners, USD per minute: Linux 1-core `actions_linux_slim` $0.002, Linux 2-core `actions_linux` $0.006, Linux 2-core arm64 `actions_linux_arm` $0.005, Windows 2-core `actions_windows` $0.010, Windows 2-core arm64 `actions_windows_arm` $0.010, macOS 3- or 4-core `actions_macos` $0.062.
- Larger runners (x64): Linux 4/8/16/32/64/96-core $0.012 / $0.022 / $0.042 / $0.082 / $0.162 / $0.252; Windows 4/8/16/32/64/96-core $0.022 / $0.042 / $0.082 / $0.162 / $0.322 / $0.552; macOS 12-core `macos_l` $0.077; macOS 5-core M2 Pro `macos_xl` $0.102.
- "GitHub rounds the minutes and partial minutes each job uses up to the nearest whole minute."
- "Larger runners are not free for public repositories."

These are the `RATES` dict in `scripts/ci_receipt.py`, with `RATES_AS_OF = "2026-12-23"`. The pricing pages list no minute multipliers: each runner has its own rate. The `x` shown on the receipt is derived: the runner's rate divided by the Linux 2-core rate (Windows about 1.7x, macOS about 10.3x). Arm64 larger runners and GPU runners are not in the dict. Pass them with `--rate`.

## Public repos and what is free

GitHub Docs, "GitHub Actions billing": https://docs.github.com/en/billing/concepts/product-billing/github-actions

- "The use of standard GitHub-hosted runners is free: In public repositories ..." (the same list also names GitHub Pages and Dependabot).
- Self-hosted runners are listed as usage that "remains free".
- Included usage is a dollar amount per plan, not minutes: "As a guide, $300 USD covers 50,000 minutes on a standard Linux runner at $0.006 USD per minute."

That is why the receipt prints the list price and then "list price; public repos pay $0 on standard runners". It does not model included plan usage or discounts.

## REST API

- Workflow runs: https://docs.github.com/en/rest/actions/workflow-runs. `GET /repos/{owner}/{repo}/actions/runs` with `created`, `per_page` (max 100) and `page`. "This endpoint will return up to 1,000 results for each search when using the following parameters: actor, branch, check_suite_id, created, event, head_sha, status." The attempt endpoint is `GET /repos/{owner}/{repo}/actions/runs/{run_id}/attempts/{attempt_number}`. The `/timing` endpoint (billable ms per OS) is marked as closing down, so the script computes minutes from job timestamps instead.
- Workflow jobs: https://docs.github.com/en/rest/actions/workflow-jobs. `GET /repos/{owner}/{repo}/actions/runs/{run_id}/jobs` takes `filter=latest|all`, default `latest`: "latest returns jobs from the most recent execution of the workflow run". The script asks for `filter=all`, so one call returns every attempt's jobs, each with `run_attempt`, `labels`, `runner_name`, `created_at`, `started_at`, `completed_at`, `conclusion` and `steps`.
- Rate limits: https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api. Authenticated users get "5,000 requests per hour". The `x-ratelimit-remaining` header is "The number of requests remaining in the current rate limit window". The script reads it from `gh api -i` and stops below 100 (`MIN_REMAINING`).

Observed on a public repo during calibration: after "re-run failed jobs", the jobs that were not re-run appear again under the new attempt with new ids and identical timestamps. The script bills a (name, started_at, completed_at) triple once.

## Fixes

- Concurrency: https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency. "To also cancel any currently running job or workflow in the same concurrency group, specify cancel-in-progress: true". The page's PR example groups on `github.head_ref || github.run_id`; the script suggests `github.head_ref || github.ref`, which also cancels superseded pushes to the same non-default branch.
- Path filters: https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax. "When all the path names match patterns in paths-ignore, the workflow will not run." Also: if a workflow is skipped by path filtering, "checks associated with that workflow will remain in a "Pending" state", which blocks a PR that requires them.
- Caching: https://docs.github.com/en/actions/reference/workflows-and-actions/dependency-caching. For npm, Yarn, pnpm, pip, Poetry, Gradle, Maven, RubyGems, Go and NuGet, "using their respective setup-* actions requires minimal configuration and will create and restore dependency caches for you".

## Heuristic thresholds (no source claims these)

| Setting | Value | Where |
|---|---|---|
| waste priority | re-run, then cancelled, then push+PR twin, then superseded; a minute lands in one bucket | `WASTE_ORDER`, `compute` |
| push+PR twin | same `workflow_id` and `head_sha`, one `push` and one `pull_request` run; the cheaper counts | `compute` |
| superseded | same workflow, event, head repo and non-default branch; a newer commit's run was created before the older run's `updated_at`; jobs that finished after that moment count | `compute` |
| flaky | in one run, a job failed or timed out in an attempt and passed in a later attempt | `compute` |
| percentiles | nearest rank, successful jobs only | `pctile` |
| caching saving | 50% of install-step time (step names with install, dependencies, npm ci, yarn, pnpm, pip, poetry, bundle, restore, cargo fetch, go mod) in jobs with no step containing "cache" | `INSTALL`, `fixes` |
| docs-only | commit title starts with docs, doc, readme, typo or chore(docs) | `fixes` |
| matrix trim | jobs named `name (…)` with 6 or more variants; PR minutes x (1 - 2/n) | `fixes` |
| macOS legs | macOS jobs whose run also has a Linux job of the same base name (a cross-OS matrix) are 25%+ of list price; saving = those minutes x (macOS rate - Linux rate) | `fixes` |
| fix shown | saves 5+ minutes or $1+ | `fixes` |
| projection | per-30-day figure printed only when the window covers 3+ days | `compute`, `receipt` |

## Known blind spots

- Pricing relies on `runs-on` labels. Custom labels on hosted larger runners are "unknown" ($0 until `--rate unknown=X`).
- Runs are filtered by creation date, so a re-run inside the window of a run created before it is missed.
- The caching, docs-only and matrix savings cannot be measured from run history and are labelled as heuristics.
