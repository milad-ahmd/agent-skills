# Sources

The GitHub REST endpoints `scripts/tier_list.py` calls, the limits it plans around, and what is only a heuristic. Pages read on docs.github.com, December 2026; claims the docs don't state are marked as such.

## Endpoints

| Call | Used for | Docs |
|---|---|---|
| `GET /users/{username}/repos?type=owner&per_page=100&page=N` | the repo list and every listing signal: description, topics, license, stargazers_count, pushed_at, homepage, has_pages, size, fork, archived, private, default_branch | https://docs.github.com/en/rest/repos/repos#list-repositories-for-a-user |
| `GET /repos/{owner}/{repo}/git/trees/{default_branch}?recursive=1` | README, CI and tests in one call: a `README*` at the root, in `docs/` or in `.github/`; a `.yml`/`.yaml` file under `.github/workflows/`; any path that looks like a test dir or test file. `tree_sha` accepts a branch or tag name. GitHub truncates recursive trees over 100,000 entries or 7 MB (`truncated: true`); the script also scans at most 5,000 paths. A truncated tree with no hit, or any error such as the documented 409 Conflict (the docs don't say when; assumed to be empty repos), leaves whatever was not found unknown, not missing | https://docs.github.com/en/rest/git/trees#get-a-tree |

Pagination follows `per_page=100` pages until a short page (max 100 per page per the docs; the script stops at 10 pages, 1,000 repos). Pagination guide: https://docs.github.com/en/rest/using-the-rest-api/using-pagination-in-the-rest-api

## Rate limits

https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api

- Unauthenticated: 60 requests per hour. Authenticated with a token: 5,000 per hour.
- Unauthenticated requests are counted per originating IP address, so other tools on the same machine share the 60.
- `x-ratelimit-remaining` is documented as "the number of requests remaining in the current rate limit window". The script reads it from the last listing page and makes at most that many minus 5 tree calls. Without the header (some proxies strip it) it makes none.
- Going over returns 403 or 429. The script treats either as "rate limited": on the listing it exits 1; on a tree call it stops, keeps the repos already checked, and marks the rest "(partial)".
- Tree calls go to the top repos by stars, then last push. Repos with `size: 0` get no call. Their README, CI and tests stay unknown.

Auth header: `Authorization: Bearer <token>` (https://docs.github.com/en/rest/authentication/authenticating-to-the-rest-api). A fine-grained token with no extra permissions is enough for public data.

## Heuristic, not a standard

The weights, the 90-day "recent" window, the imputation for unchecked repos (an unknown README, CI or tests signal is worth its weight times the share of fully checked repos that have it, an expected value that assumes unchecked repos look like checked ones, though the checked ones are the most starred and most recently pushed), the 100-star cap, the test-path pattern and the tier cut-offs are this skill's own choices. No GitHub doc or study backs them. They reward repo hygiene a visitor can see in ten seconds, and they say nothing about code quality. Change `WEIGHTS`, `TIERS`, `RECENT_DAYS` or `STAR_FULL` in the script and the tests that pin them if they don't fit.

Not verified:

- The README pattern (root, `docs/`, `.github/`) mirrors where GitHub shows a README; the docs for the README endpoint don't list the folders, and this script no longer calls it.
- Orgs: the docs describe `/users/{username}/repos` as "Lists public repositories for the specified user" and don't mention organizations. The script uses it for orgs too.
- `Authorization: Bearer` and the fine-grained token note come from memory of the authentication page, not re-read here.
