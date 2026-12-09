# Sources

Checked 2026-12-09, by reading each docs page and calling each endpoint once.

## APIs

| ATS | Endpoint used | Official docs |
|---|---|---|
| Greenhouse | `GET https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs?content=true` | https://developers.greenhouse.io/job-board.html (now redirects to https://docs.greenhouse.io/job-board.html) |
| Lever | `GET https://api.lever.co/v0/postings/{site}?mode=json` | https://github.com/lever/postings-api |
| Ashby | `GET https://api.ashbyhq.com/posting-api/job-board/{job_board_name}?includeCompensation=true` | https://developers.ashbyhq.com/docs/public-job-posting-api |

### What the docs say

- **Greenhouse**: the Job Board API is public, and GET requests need no authentication. Only the application POST needs Basic Auth. `content=true` adds the description (`content`), `departments` and `offices`. `content` is HTML converted to entities, so `find_jobs.py` unescapes it before stripping tags. The docs say requests "may be rate limited for security and traffic reasons", with no numbers. Pay ranges (`pay_input_ranges`, in cents) come only from the single-job endpoint with `pay_transparency=true`. The list endpoint has none, so this tool shows no Greenhouse salaries rather than fetching every job one by one.
- **Lever**: the Postings API publishes the postings a company has made public. Only applying (POST) needs an API key, rate limited to 2 per second. No limit is documented for GET. Fields used: `text`, `categories.location` / `allLocations`, `workplaceType` (`unspecified`, `on-site`, `remote`, `hybrid`), `descriptionPlain`, `lists[]` (`text` + HTML `content`), `additionalPlain`, `hostedUrl`, `salaryRange` (`currency`, `interval`, `min`, `max`, optional).
- **Ashby**: the docs describe the API as a way to populate a careers page with the company's open jobs. They mention no authentication and no rate limits. Fields used: `title`, `location`, `secondaryLocations[].location`, `isRemote`, `workplaceType`, `isListed`, `descriptionPlain` / `descriptionHtml`, `publishedAt`, `jobUrl`, and `compensation` (`scrapeableCompensationSalarySummary`, `compensationTierSummary`) when `includeCompensation=true`. The docs say an `isListed: false` job should be reachable only by direct link, so this tool skips it.

### Observed live, not documented

- Every vendor returns **404** for an unknown board, each with a different body. Greenhouse sends JSON `{"status":404,...}`, Lever JSON `{"ok":false,...}`, and Ashby plain text `Not Found`. The script branches on the status code only.
- Lever's `createdAt` is epoch milliseconds. The script shows it as the posted date.
- Greenhouse's list response also carries `first_published` and `company_name`. The docs show these only on the single-job endpoint.
- Ashby's docs example puts `compensation` at the top level, but the field table and the live response put it on each job. The script reads it per job. It also honours `shouldDisplayCompensationOnJobPostings: false`, which is undocumented but present live, by showing no salary.

## Terms and politeness

- These are the vendors' official endpoints for showing a company's public openings. This tool only reads them: no login, no application POST, no personal data.
- It sends one request at a time, with a 20 s timeout, a `User-Agent` that names the tool, and a 1-hour on-disk cache. Errors are never cached.
- LinkedIn's User Agreement forbids scraping and automated access, and Indeed's terms restrict automated collection. This tool does not touch them. Use pasted text instead. (This line comes from those sites' published terms and was not re-fetched for this file.)
- A company's postings stay its content. Use them for your own job search, not to republish.

## Scoring heuristic

`score = 100 × (0.30·title + 0.45·skills + 0.15·location + 0.10·seniority)`, from `WEIGHTS` in `find_jobs.py`. These weights are this tool's choice, not research-backed.

| Part | Rule |
|---|---|
| title | share of `--role` words (minus level and filler words) found in the job title. "back-end" = "backend" |
| skills | matched ÷ the job's vocabulary skills. 0.5 if the job names none (neutral, never full) |
| location | 1 if it matches `--location` (substring) or `--remote` with a remote job. 0.5 for a remote job when only a city was given. 1 when neither was given |
| seniority | 1 − 0.5 × level distance (intern 0 … director 6). Your level comes from `--role`, else from "N years" in the resume, else it is ignored |

Filters: title share 0 or location fit 0 drops the job.

Skills come from the curated `VOCAB` dict (languages, frameworks, data, ML, cloud, practices, soft skills), matched with symbol-aware word edges so `C++`, `C#`, `.NET` and `Node.js` work. `Go` and `Rails` must be capitalised. Capitalised tool names from the resume (`FastAPI`, `gRPC`, in-house names) count as extra matches when a job mentions them, never as gaps.

Known limits: no required versus nice-to-have split, no synonyms outside `VOCAB`, no years per skill, and nothing on visa, language or clearance. The agent closes these by reading the posting (SKILL.md step 3).
