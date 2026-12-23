# Changelog

⭐ Star or watch the repo to get notified about new skills, and [request a skill](https://github.com/milad-ahmd/agent-skills/issues/new). Popular requests get built first.

## 2026-12-23: v5.20 · CI bills, page weight, typos and licenses
Four new skills, each run on real code or real sites before release.
- 🏋️ **page-weight-roast**: fetches a page and the assets it references (scripts, styles, images including `srcset`, fonts from `@font-face`) and compares the total with the HTTP Archive 2025 median. It groups third-party domains into analytics, ads, tag managers, chat, session replay and more, flags render-blocking scripts, images that are not lazy-loaded, missing compression and legacy image formats, and estimates the bytes each fix saves. `--from-har` reads a DevTools export for single-page apps. Five public sites scored 38 to 100.
- 💸 **ci-receipt**: a GitHub Actions bill from run history at GitHub's per-runner list prices: billable minutes per workflow, p50 and p90 job time, queue time, and waste from re-runs, cancelled runs, push plus PR duplicates and runs that should have been cancelled. It finds flaky jobs that failed then passed on the same commit, and suggests fixes such as concurrency groups, path filters, caching and trimming macOS matrix legs. Public repos are labelled as paying $0 on standard runners.
- 🔤 **typo-hunter**: a hand-written dictionary of 470 misspellings, checked in UI strings, i18n values, docs, comments and split camelCase or snake_case names, ranked by who sees them. Names imported from packages you don't own are left out of the count. `--fix` corrects prose only, keeping case and line endings, and never renames code. On nine public repos, all 72 reported typos were real.
- ⚖️ **license-audit**: reads licenses from installed npm, PyPI, Go and Cargo packages, parses SPDX expressions, and falls back to the license text when metadata is missing. It judges each license against how you ship (SaaS, distributed, internal or library), shows the dependency path that pulls it in, and writes a NOTICE file and an SBOM as CSV or JSON. `--fail-on` makes it usable in CI. About 3,270 real packages were checked. Not legal advice.
- 2,547 unit tests in total; 86 skills run a script first.

## 2026-12-19: v5.19 · four new skills
Four new skills, each run on real code before release.
- 🙏 **code-confessions**: finds the most desperate comments in a codebase ("sorry", "no idea why this works", "don't touch", "here be dragons"), scores them, ages each with git blame, and lists them. Comments that point at real risk become a fix list. Plain TODO/FIXME markers stay with tech-debt-receipt. Swearing is censored and authors, emails and @handles are hidden unless you ask. On the Python standard library, the top three picks were all real confessions.
- 🔀 **pr-wrapped**: a year of a repo's pull requests from `gh`: median and p90 time to first review and to merge, rubber-stamp rate, merges with no outside review, weekend and late-night merges, review load per reviewer and a team archetype, then process fixes. Bots are excluded. If the rate limit cuts a fetch short, the report says how much it covered. Five public repos gave three different archetypes.
- 🔎 **readme-fact-check**: checks README and docs claims against the repo: npm/pnpm/yarn scripts, make targets, paths, env vars read but not documented, version pins, the install command vs the lockfile, workflow badges and ports. Each finding has a confidence level; you get a truth score and a patch that `git apply` accepts. Every high-confidence finding from 8 real repos was checked by hand, and all were real.
- 🔓 **supabase-rls-auditor**: replays Supabase migrations in order and judges the final schema. It flags tables without RLS, write policies with `using (true)`, policies that trust `user_metadata`, security definer views and functions without `search_path`, public buckets, and `service_role` keys in browser code or committed. Each finding comes with the SQL fix. It is static only. Tested on three public Supabase apps; every finding was checked by hand.
- 2,376 unit tests in total; 82 skills run a script first.

## 2026-12-11: v5.18 · ideas from the skills people share most
The most-shared agent skills right now are behaviour rules for coding agents, design-taste skills, and roast cards. These four are this repo's own take, each with a script, tests and a real run.
- 🔪 **surgical-coder**: six rules for the session. State the goal and assumptions, define done as checks, make the narrowest change, touch only the files you need, verify honestly, and end with a two-line receipt. `scope_meter.py` scores a diff 0 to 100 for scope creep: files outside `--allow`, whitespace-only churn, renames, new dependencies (manifests are parsed, so version bumps don't count) and new abstractions. Works on the working tree, `--staged`, `--base` or `--range`, with an opt-in Stop hook that prints the receipt. It measures size and spread, not correctness.
- 🌶️ **roast-my-code**: exact Python complexity via `ast`, and a counter for JS/TS, Java, C#, Go, PHP, Kotlin, Swift and Ruby. It measures nesting, parameters, magic numbers, commented-out code, naming crimes, swallowed exceptions and debug leftovers, crowns a Hall of Shame function, and names the offenders that cost the most points. Four real repos scored 10 to 47, and a clean fixture scores 100. The card shows numbers only.
- 🩺 **claude-md-doctor**: covers CLAUDE.md, AGENTS.md, GEMINI.md, Cursor, Copilot and Windsurf rules. It reports the tokens they cost every turn, resolves `@` imports (4 hops, with cycle detection), and finds dead paths and npm scripts, duplicates, contradictions, vague and default-behaviour rules, versions that disagree with `package.json`, and secrets (masked). It then rewrites the file with your OK. Of the findings on real files, 75 to 85% were real.
- 🎨 **distinctive-frontend**: pick one of 8 original design directions, each with verified Google Fonts pairings and contrast-checked palettes, then build with its tokens. `default_look_check.py` flags the stock AI look and computes real WCAG contrast. On 19 real frontend repos, three random holdout samples of 10 checked 10, 6 and about 7 real; every false positive found was fixed or documented.
- 2,177 unit tests in total; 78 skills run a script first.

## 2026-12-10: v5.17 · a security pack that catches problems before they ship
Five new skills and a `security` pack. Each one was run on real repos before release, and its findings were read by hand.
- 🗺️ **threat-modeler** maps the attack surface from code: routes, uploads, outbound calls, data stores, auth, and config names (never values). It covers Express, Next.js, NestJS, FastAPI, Flask, Django, ASP.NET, Spring, Go and Rails. The agent then draws the data flow with trust boundaries, ranks STRIDE threats with the mitigation it found in code or "missing", and writes THREAT_MODEL.md with abuse-case tests. `--diff` shows what surface a change added. On a 2,700-route ASP.NET API, the route count matched an independent count exactly.
- 🪲 **code-vuln-hunter** finds injectable code in Python (followed through each function with `ast`), JS/TS, C#, Java, PHP and Go. It reports SQL and command injection, eval, unsafe deserialization, SSRF, XSS, open redirects and TLS checks turned off. It scans the whole repo or only your diff, with SARIF output and a `--fail-on` gate (default high). Honest numbers from a fresh random sample of 25 real findings: high confidence was 3 of 3 real, and medium was 0 of 16 exploitable as written (11 risky patterns, 5 false positives). So medium findings are shown as patterns to check, and low ones are hidden unless you pass `--all`.
- 🛂 **api-auth-auditor** builds a route table with auth, roles and rate limits. It follows middleware order, guards, decorators, inherited `[Authorize]`, custom permission attributes and `[AllowAnonymous]`. It flags anonymous writes, sensitive public routes, likely IDOR, admin routes without role checks, inconsistent sibling routes and unthrottled login, OTP or reset routes. Of 16 findings checked by hand across 5 real APIs, 13 were real problems. On an ASP.NET API its counts matched the repo's own authorization tests.
- 🏗️ **iac-security-check** applies 37 rules across Dockerfiles, compose, Kubernetes, Helm, Terraform and CloudFormation. It has its own small YAML and HCL readers, SARIF output, inline suppression and masked secrets. After tuning, a spot-check found 11 of 11 real. Terraform and CloudFormation are covered by tests but haven't been tried on a real project yet.
- 🧪 **package-vetter** checks npm and PyPI packages before install: typosquats of the top 1,000 names, names that don't exist (often AI-hallucinated), brand-new packages, install scripts, low downloads, a missing or mismatched repo, and deprecated or yanked releases. `--diff` vets new dependencies in a PR. An optional Claude Code hook asks before `npm install` or `pip install` of a risky package, and falls back to the typosquat check alone when offline.
- New `security` pack: these five plus env-secrets-guard, gh-actions-auditor, prompt-injection-scanner, agent-guardrails, dependency-doctor and website-security-check.
- 2,014 unit tests in total; 74 skills run a script first.

## 2026-12-10: v5.16 · four more cards: AI share, code age, dev type, meetings
- 🧬 **ai-code-census** measures how much of a repo came from disclosed AI coding agents. It reads Co-authored-by trailers (Claude, Copilot, Cursor, Codex, Aider, Devin and more), AI bot accounts and "Generated with" markers, then shows the share of commits, lines added and code alive today (`git blame`). Dependabot and other automation are counted apart, and names and emails never appear. Every output says the number is a floor: undisclosed AI use leaves no trace. On real repos it ranged from 0% to 94%.
- 🌳 **code-rings** draws a repo as tree rings, one per year (or quarter or month for young repos) of code still alive at HEAD. It reports the oldest surviving line and the share older than 1, 3 and 5 years. It honours `.git-blame-ignore-revs`, so a mass reformat doesn't make old code look new. Cards come at 1200x630 or 1080x1080. A 2,400-file repo with 10,000 commits took 16 s.
- 🧠 **dev-personality** gives a 4-letter coding-style type computed from your code and commits: Tidy/Chaotic (style consistency), Documenter/Silent (comments and docs), Guarded/Wild (tests touched) and Early/Night (commit hours). The 16 types are named in this repo's own system, and the raw metric is shown on every axis. It's for fun, not a psychometric test.
- 📅 **meeting-wrapped** reads a calendar `.ics` export and reports hours in meetings, the share of the work week, the costliest recurring meetings, the longest meeting-free streak, focus time left and an archetype. Its stdlib RFC 5545 parser handles folded lines, time zones (Windows names included), RRULE with BYDAY, COUNT and UNTIL, EXDATE and moved or cancelled occurrences. Cost appears only with `--rate` and is labelled an estimate. Titles, names and locations never go on the card.
- All four are in the `fun` pack. 1,794 unit tests in total; 69 skills run a script first.

## 2026-12-09: v5.15 · 11 new skills: wrapped, roasts, tier lists and a job search pack
**Fun & viral** (each card is anonymous by default)
- 🤖 **agent-wrapped**: your year with Claude Code and Codex from local session logs. It shows prompts, active hours, streaks, top tools, models, tokens, interruptions, phrases you typed most ("fix it", "why") and an archetype. Sessions nobody typed into (scheduled tasks, loops) are counted apart. On a real year of logs, 1,068 of 1,258 sessions were automated, and counting them would have shown 795 hours instead of 544. No prompt text, paths or project names ever go on the card.
- 🐚 **shell-wrapped**: your terminal from zsh, bash or fish history. It shows top commands, git subcommands, a typo hall of fame, sudo and `rm -rf` counts, and the hour chart when timestamps exist. Every line is redacted as it's read, and 19 secret shapes are tested: AWS keys, GitHub and OpenAI tokens, JWTs, `KEY=value`, passwords in flags and URLs, and more. The card shows only command names.
- 🌶️ **stack-roast**: roasts a stack from its manifests (npm, Python, Go, Rust, Ruby, PHP, Dart). It flags libraries doing the same job, deprecated packages (only ones with a cited deprecation notice), mixed lockfiles and `@types` in dependencies. It gives a score with its formula and a card, then says what to remove first. It roasts the stack, never the developer.
- 🏆 **repo-tier-list**: every public repo of a GitHub user, S to F, as a tier-list image. Each repo is scored on README, license, CI, tests, recent pushes and stars (log-scaled). One tree call per repo, budgeted from the rate-limit header. Repos that weren't checked are scored at the checked repos' rates, and the image footer says how many were checked.

**Security**
- 🔒 **website-security-check**: grades a site you own, A+ to F. It checks HTTPS and TLS, the certificate's expiry, HSTS, CSP and other headers, cookie flags, security.txt and mixed content. It also checks for exposed `.git`, `.env`, `.DS_Store` and backups: a file counts only with a content signature and a body that differs from a random-path baseline, so a soft 404 doesn't. It sends 25 requests at most, passive only, and asks you to confirm you own the site. Exposed files are reported by size, never their contents. Fixes are given for nginx, Apache, Caddy, Cloudflare, Netlify, Vercel, Express and Next.js.

**Career & job search** (new `job-seeker` pack)
- 🎯 **job-matcher**: fetches real openings from the official public Greenhouse, Lever and Ashby job-board APIs for companies you name. It ranks them against your resume and lists the gaps per job, with apply, stretch or skip calls and a CSV tracker. It never scrapes LinkedIn or Indeed and never invents jobs or salaries.
- 📄 **github-to-resume**: an evidence report from your own commits. It shows ownership share, languages, tools you touched, tests and CI you added, and notable commits. It also reads merged PRs to other people's repos. Bullets are written only from that report, and impact numbers it can't know are marked `[ADD NUMBER]`.
- 🩻 **resume-diagnoser** (`check_resume.py`), 🔎 **resume-recruiter** (`keyword_gap.py`), ✏️ **resume-rewriter** and 🎤 **resume-hiring-manager**: four job-search skills, tidied and published. Two now have scripts: one measures ATS problems, the other ranks keywords from a job posting against your resume. None of them invents experience.

**Also**
- competitor-spy's description is sharper after an offline trigger-eval regression.
- `skill-finder`'s index now covers all 82 skills.
- 1,671 unit tests in total; 65 skills run a script first.

## 2026-12-08: v5.14 · the creator pack checks its drafts
Five creator skills now run a script on what the agent wrote, before you film or post it. Each one counts what a model tends to guess.
- 🎬 **youtube-script-writer · `check_script.py`** reads the spoken words of a draft (the two-column table, or plain text with `[cues]` removed). It reports word count and runtime, plus `slow-open` ("hey guys", "welcome back" in the first 30 seconds), `long-sentence` (over 25 words), `filler`, `unverified` (`[VERIFY]` tags left in) and `undisclosed-sponsor` (a code read out with no disclosure). With `--short`, it also reports `too-long` and `slow-hook`.
- 🎵 **tiktok-viral-creator · `check_tiktok.py`** reads the shot table. It reports `slow-hook` (an opener longer than about 2 seconds), `shot-overrun` (a shot's lines don't fit its time), `too-long`, `text-too-long` (on-screen text too long to read in its shot), `slow-open`, `caption-too-long` and `hashtag-count`.
- ♻️ **content-repurposer · `check_posts.py`** checks the X thread, LinkedIn post, Instagram carousel and caption, clip captions and titles, and newsletter against their length, hashtag and count limits. X posts are weighted the way X counts them (a URL counts as 23 characters, an emoji as 2). Pinterest, Threads and Facebook aren't checked yet, and the output says so.
- 🗓️ **social-media-calendar · `check_calendar.py`** validates the CSV before you import it. It flags missing columns, rows with the wrong number of cells, bad dates and times, posts outside the month, duplicate slots and captions, empty cells, and weeks over `--capacity`. It also prints posts per platform per week.
- ✍️ **seo-blog-writer · `check_post.py`** checks for exactly one H1 and that heading levels don't skip. It also checks meta title and description length, the keyword with `--keyword`, JSON-LD that parses, FAQ schema that matches the FAQ on the page, images without alt text, and placeholder links.
- **Calibrated on real videos:** the runtime pace was measured on the auto-captions of 10 public YouTube videos, which ran 157-228 words per minute (median about 196). The usual 150 overestimated every one of them by about 25%, so the default is now 190 (change it with `--wpm`). The same sample led to three more fixes:
  - a rate threshold for filler words;
  - a `no-punctuation` notice for raw transcripts;
  - sponsor detection that needs a code read out, because a Shopify tutorial explaining promo codes was flagged before.
- **Sources:** each rule's source is in the skill's `references/sources.md`, and heuristics are labelled as heuristics.
- 📖 **New guide:** [AI agent skills for YouTube and TikTok creators](guides/ai-agent-skills-for-youtube-and-tiktok-creators.md).
- **Descriptions and evals:** small description changes to brand-voice-guide, competitor-spy and social-media-manager fixed 2 of the 4 offline trigger-eval misses. New eval prompts cover the checking step.
- 1,408 unit tests in total; 56 skills now run a script first.

## 2026-11-29: v5.13 · cost-cutter reads the bill
- 💸 **`read_bill.py`** reads a FOCUS cost export (the FinOps Foundation's open bill format, which AWS, Azure and Google Cloud can export) as CSV or `.csv.gz`, and never connects to a cloud account. Per currency, it shows the invoice total (Billed Cost) next to the amortized total (Effective Cost). It breaks usage and purchases down by service, service category, sub account, region and resource, and lists credits, tax and adjustments apart. It shows what moved most between the last two complete months, credits that ran out included, and how much resource spend has no tags. Its one finding is `unused-commitment`: reservations and savings plans paid for and not used. It can't see idle or oversized resources, because a bill has no utilization data, and the skill says so.
- Each rule cites the FOCUS 1.4 spec or the provider's export docs in `references/sources.md`. Real exports differ, so `NULL` and empty count as null, `usage` matches `Usage`, a byte-order mark is fine, and a partial month is never compared with a full one, even when a month-long tax row runs to its end.
- **Tried on real bills:**
  - The FinOps Foundation's anonymized AWS, Azure, Google Cloud and Oracle sample (CC BY 4.0) read without errors at 1,000, 10,000 and 100,000 rows.
  - Microsoft's 204 MB Azure sample export (135,272 rows) read in 2.6 s using 14 MB of memory.
  - On both, every total checked matched sqlite3 queries over the same CSV.
  - Those samples hold a single month and no unused commitment worth a cent, so month-to-month changes and the finding are tested on small hand-made bills.
- The README now marks ad-copy-generator, app-store-optimizer, youtube-seo-optimizer and sql-optimizer with ⚙️ too; v5.11 and v5.12 added their scripts but missed the marker. The `description:` line is unchanged.
- 1,304 unit tests in total; 51 skills now run a script first.

## 2026-11-29: v5.12 · sql-optimizer reads the plan, not the SQL
sql-optimizer was left without a script on purpose: a script that pattern-matches SQL text can't see how the database actually ran the query, so it would raise false alarms. This one reads the plan instead.
- ⚡ **`read_plan.py`** reads a PostgreSQL `EXPLAIN (ANALYZE, BUFFERS)` plan (JSON or text, psql's aligned output included) and ranks where the time went. It reports, each with a confidence level: a seq scan run many times (`repeated-scan`), a filter that discarded nearly every row it read (`filter-discards`), the node where a row estimate first goes 10× wrong (`misestimate`), sorts, hash joins and hash aggregates that spilled to disk, and index-only scans that still visited the table (`heap-fetches`). It never connects to a database.
- It reads the numbers the way the PostgreSQL docs define them: rows, time and "Rows Removed" are per-loop averages, parallel workers overlap, and a LIMIT stops its children early, so it never calls that a misestimate. Each rule is cited in `references/sources.md`; the thresholds are labelled as this script's heuristics.
- **Tried on real plans:** 14 plans from PostgreSQL 17 on pgbench data. Healthy queries gave no findings, and each induced problem (missing index, `work_mem = 64kB`, stale statistics, a correlated subquery, updates without VACUUM) gave exactly its own finding. After the fix (an index, an `ANALYZE`) the finding was gone; the correlated subquery went from 71 ms to 0.2 ms. It also parsed all 421 plans in PostgreSQL's own regression test outputs with no crash and no false finding; that sweep found and fixed two parser bugs before release.
- PostgreSQL only: MySQL and SQLite plans are still read by hand, and the skill says so. The `description:` line is unchanged.
- 1,280 unit tests in total; 50 skills now run a script first.

## 2026-11-29: v5.11 · copy that fits, counted by a script
Ad, store and YouTube copy has hard character limits, and language models miscount characters. Three marketing skills told the agent to "count the characters"; now they run a script that does.
- 📏 **`copy_limits.py`** in ad-copy-generator, app-store-optimizer and youtube-seo-optimizer. Write the draft with one `[field]` header per section, run it, and every line comes back as OK, OVER, LONG (past the recommended length, may be cut off) or CHECK (has emoji, which no official page says how to count). Exit code 1 when anything is over.
- Fields checked: Google Search ads (headlines 30, descriptions 90, paths 15, 3–15 headlines and 2–4 descriptions per ad, Chinese, Japanese and Korean counted double), Google Play (title 30, short description 80, full description 4,000), YouTube (title 100, description 5,000), LinkedIn single-image ads (recommended and maximum lengths, up to 10 emoji). Every limit is cited from the platform's own help page in `references/sources.md`.
- ⏱️ **YouTube chapters checked:** first timestamp 0:00, at least three, ascending, each at least 10 seconds; `--duration` checks the last one too.
- Apple App Store, Meta and TikTok limits are **not** in the script: their official pages could not be verified when it was built. The skills say so and point to the live counter in each console.
- Tried on 308 real Google Play listings (every locale of NewPipe, Tusky and AnkiDroid, which Play has already accepted): no false OVER. The run caught two false emoji flags (a zero-width joiner inside Malayalam and Sinhala words, and `★`), fixed before release using Unicode's own emoji list.
- One script, three copies so each mirror stands alone; CI fails if they drift apart.
- 1,261 unit tests in total (the new suite runs once in each of the three skills); 49 skills now run a script first.

## 2026-11-29: v5.10 · descriptions that fit Claude Code's listing budget
Claude Code shows the model every installed skill's name and description on each turn, in a listing capped at 1% of the context window (the docs give 8,000 characters as the fallback). When the listing is over the cap, it keeps the names but drops the descriptions of the least-used skills, so Claude is less likely to pick them on its own ([docs](https://code.claude.com/docs/en/skills#skill-descriptions-are-cut-short)). Most of our descriptions were near the 1,024-character maximum, so even one pack went over.
- ✂️ **Every description rewritten to 250 characters or less:** what the skill does, then a "Use when" sentence with the phrases people actually type. How-it-works detail moved to the body. Descriptions went from 44,896 to 17,135 characters in total (median 539 → 244, longest 1,022 → 250).
- 📦 **Every pack now fits under 8,000 characters** of listing (developer, the biggest, is 7,036). All 71 together are about 18,580, still over, so the README now recommends installing a pack and explains why.
- 🎯 **Offline trigger evals went up, not down:** hit@3 364 → 369 of 373, top-1 341 → 361, confusions 3 → 2. These are the lexical offline evals; live triggering was not re-tested.
- 🩺 **skills-doctor reports the listing budget:** total listing characters for a skills folder against the documented 8,000 fallback (or `SLASH_COMMAND_TOOL_CHAR_BUDGET` when set), the biggest contributors, and descriptions Claude Code would cut at 1,536 characters. It is informational and never changes the exit code. New `--json` output.
- 📘 The guide [How to write a Claude Code skill that triggers](https://milad-ahmd.github.io/agent-skills/guides/how-to-write-a-claude-code-skill-that-triggers/) now covers the listing budget and recommends about 150 to 250 characters.
- 1,195 unit tests in total.

## 2026-11-28: v5.9 · four more skills check before they write
Four everyday developer skills were instructions only. Each now runs a read-only stdlib Python script first, tried on real open-source projects and every finding checked by hand.
- 🐳 **dockerize-anything.** `detect_stack.py` reads the runtime version, package manager and lockfile, the install command that honours it, start commands, the port (with file:line) and the *names* of env vars the code reads, and never opens `.env`. An existing Dockerfile and `.dockerignore` get a lint with each rule cited from Docker's docs: unpinned base, no USER, `ADD` for local files, apt cache left behind, `COPY . .` before the install, `.env` or `.git` in the build context.
- ♿ **a11y-fixer.** `a11y_scan.py` scans HTML, JSX/TSX, Vue and Svelte for 15 failures static markup can decide (missing alt, unlabelled controls, nameless buttons and links, click handlers with no keyboard path, positive tabindex, invalid roles), each mapped to its WCAG 2.2 criterion with a confidence level. `--fail-on high` makes it a CI gate. Colour contrast and anything set at runtime are out of scope, and it says so.
- ✨ **readme-glow-up.** `readme_audit.py` finds broken relative links and images, in-page anchors that don't resolve (GitHub's slug rules, checked against GitHub's own renderer, emoji headings included), images with no alt, code fences with no language, missing sections, and install commands that don't match the repo, such as `npm run test` with no test script. External URLs are listed, never fetched. It found two GIFs with no alt text in this README; both are fixed.
- 🧱 **commit-craft.** `commit_facts.py` lists staged, unstaged and untracked changes by kind, marks whitespace-only files as formatting, and measures the repo's own message style from its history (Conventional Commits, `area:` prefixes or free-form) so the agent matches it instead of imposing one. `--lint` checks a message; its Conventional Commits parser is the same one changelog-from-git uses, and CI keeps the two identical.
- The three v5.8 mirror repos now show real sample output in their READMEs.
- 1,191 unit tests in total; 46 skills now run a script first.

## 2026-11-28: v5.8 · three core dev skills now work from facts
Three of the most-used developer skills were instructions only. Each now runs a read-only stdlib Python script first, with tests, so the agent starts from your repo instead of guessing.
- 🧪 **test-gap-hunter.** `find_gaps.py` ranks source files by risk = commits in the last 180 days × how untested they are. It reads Cobertura (`coverage.xml`) and LCOV (`lcov.info`) reports when they exist; without one it pairs sources and tests by each language's naming conventions and labels every row as a guess. For Python it lists the biggest untested functions in the top files.
- 📝 **changelog-from-git.** `release_notes.py` reads the commits since the last tag, groups them by Conventional Commits 1.0.0 type with breaking changes first, takes PR numbers from squash and merge subjects, drops commits that were later reverted, folds dependency bumps into one counted line and suggests the next semver bump. `--md` prints a CHANGELOG section for the agent to rewrite in plain language.
- 🩺 **dependency-doctor.** `dep_audit.py` compares what package.json, pyproject.toml, requirements files and go.mod declare with what the code imports, and checks lockfiles (package-lock, pnpm, yarn v1, poetry, uv, go.sum): unused, undeclared, dev-only packages imported by app code, and manifests with no lockfile. Packages used only from scripts or config are listed separately, never called unused. Registry checks stay with `npm audit`, `pip-audit` and `govulncheck`, which the agent runs itself.
- 🔐 **env-secrets-guard:** the wider hard-coded secret rule from v5.7.1 no longer flags translation files: matches in `locales/`, `i18n/`, `lang/` or `translations/` folders, values that repeat the key name, and values that are one capitalised word (`"secret": "Geheimnis"`) are skipped. Key detectors such as AWS and GitHub tokens still scan those folders.
- 1,083 unit tests in total; 42 skills now run a script first.

## 2026-11-28: v5.7.1 · every script has tests
The six skills that shipped a script without tests now have them (144 new tests, 1,000 in total). Writing them turned up real bugs, all fixed:
- ⏳ **codebase-time-machine:** an empty repo or a folder that isn't a repo crashed; renamed files showed up as fake "cursed files"; commits made in the same second came out in the wrong order; `--max N` before the path was read as the path.
- 🔥 **roast-my-github:** one lazy-commit pattern could never match, an empty commit message crashed, and API errors printed tracebacks. New `--from-json FILE` runs it on saved API responses.
- 🔐 **env-secrets-guard:** file names with non-ASCII characters were skipped without a warning, Anthropic keys were also reported as OpenAI keys, and the hard-coded secret rule missed the most common forms: `DB_PASSWORD="…"`, `OPENAI_API_KEY="…"`, `SECRET_KEY = "…"` and JSON `"password": "…"`. Repos with those will now fail the scan, as they should.
- 📊 **social-analytics-reporter:** a row with extra cells crashed, `--top 0` printed every row, ID columns such as Meta post IDs were summed as metrics, a first-column "Total" row is now dropped so it isn't counted twice, and unreadable files gave a traceback.
- 🔎 **pr-reviewer-pro:** a branch with no common history with its base exited silently; it now says why.
- 🛠️ **skill-creator-pro:** `lint_skill.py .` warned about a folder named "."; a script path at the end of a sentence was reported missing.

## 2026-11-27: v5.7 · funerals, diets and clone families
Four more skills that make a number worth posting and then clean something up. Each ships a read-only stdlib Python tool with tests and a shareable card without paths or names.
- 🪦 **New: dead-code-funeral.** `find_dead.py` finds Python and JS/TS files nothing imports and top-level functions, classes and exports nothing names, skips entry points, tests and framework-convention files, and dates each item from git. The agent checks every suspect for dynamic loading and framework wiring, writes the obituaries from those facts, and deletes only approved items in tested commits.
- 🥗 **New: repo-diet.** `repo_diet.py` compares .git with the checkout, lists the biggest blobs ever committed (with the commit that added them and whether they still exist), committed junk with the .gitignore line that fixes it, and Git LFS candidates. History rewrites are printed as `git filter-repo` commands with their cost spelled out, never run.
- 👯 **New: copy-paste-detector.** `find_clones.py` groups duplicated code into clone families, in an exact tier and a renamed tier, marks copies that have drifted apart, and reports the % of duplicated lines; `--fail-over` turns it into a CI budget. About 1 second on a 100k-line repo.
- 💰 **New: codebase-valuation.** `valuation.py` counts code per language and applies basic COCOMO (organic mode, the constants and defaults SLOCCount and scc use, all sourced), then shows what git says really happened. Every output says it is a 1981 model estimate, not a valuation.
- 71 skills in total.

## 2026-11-27: v5.6 · roasts, buses and floppy disks
Four more skills that make something worth posting and leave the repo better. Each ships a stdlib Python tool with tests, and people stay anonymous unless you ask.
- 🪵 **New: commit-roast.** `commit_stats.py` scores a repo's commit history out of 100 (descriptive subjects, imperative mood, length, bodies on big commits, Conventional Commits, fix-the-fix chains, shouting) with the formula shown, and finds the five most roastable facts with evidence. The skill then writes commit rules that fit what this repo gets wrong.
- 🚌 **New: bus-factor.** `bus_factor.py` measures who knows each file from git blame and recent commits, finds files only one person owns, and computes the team's bus factor (an exact search, or a greedy upper bound after Avelino et al. 2016, counting lines). A shareable card shows the headline without names.
- ⚖️ **New: dependency-weigh-in.** `weigh_in.py` weighs node_modules (npm, pnpm, yarn, bun), venvs and Go modules, says how many floppy disks or copies of shareware Doom that is (every reference size is sourced), and lists the heaviest packages with what pulls them in, duplicate copies, dev-only weight and lighter alternatives.
- 🪪 **New: repo-card.** `repo_card.py` renders a 1280x640 social preview from your repo's real name, tagline, languages, license and stars in three templates, converts it to PNG with whatever converter the machine has, and prints og:image tags. You upload it in the repo's settings yourself.
- 67 skills at this release.

## 2026-11-27: v5.5 · wrapped season
Four skills that make something worth sharing and stay useful after the screenshot. Each ships a stdlib Python tool with tests.
- 🎁 **New: dev-wrapped.** `wrapped.py` reads your own commits across local repos for a year: commits, active days, streaks, hour and weekday patterns, languages by changed lines, favourite commit verbs and an archetype (The Night Owl, The Weekend Warrior…), then draws a 1200x630 card in a dark or light theme. The card and markdown recap show no repo names, paths or emails unless you ask.
- 🧾 **New: tech-debt-receipt.** `debt_receipt.py` finds every TODO, FIXME, HACK, XXX and lint suppression in tracked files, ages each with git blame, prices it by kind, age and how often its file changes, and prints a receipt (text or SVG) with the formula at the bottom. Then a ranked list of what to pay first, and `--fail-over` for a CI debt budget. Authors stay hidden unless you ask.
- 🌐 **New: github-portfolio.** `portfolio.py` builds a one-page portfolio from your public GitHub data inside the unauthenticated rate limit: featured projects, languages, recent activity. No JavaScript, light and dark themes, every repo description escaped. A `data.json` keeps your own wording across rebuilds.
- 🔤 **New: name-checker.** `check_names.py` checks candidate names against domains (DNS, then RDAP through the IANA bootstrap), GitHub, npm, PyPI, crates.io and Homebrew, applies each registry's naming rules, and ranks them. A timeout or rate limit shows as unknown, never as free.
- 63 skills at this release.

## 2026-11-25: v5.4 · triage, hooks and a shared language
Three new skills, picked from the most-installed skills on skills.sh that this collection didn't cover. Each ships a stdlib Python tool with tests.
- 🏷️ **New: issue-triage.** `triage.py` reads open issues (a saved `gh issue list --json` file, or `--repo` to fetch them read-only) and finds duplicate candidates by text similarity, bug reports missing a version, steps or expected/actual, threads waiting on the reporter or on maintainers, label suggestions and a priority order. The agent drafts replies; labels, comments and closes go to GitHub only after you approve each batch.
- 📖 **New: domain-modeler.** `domain_terms.py` pulls the domain words out of class, type, table and enum names across Python, TS/JS, Go, Java, Kotlin, C#, Ruby, SQL and Prisma, and flags one concept under several names, the same name in two contexts, and near-duplicate spellings. The skill turns that into a GLOSSARY.md and a domain doc, and `--glossary` checks new code against it in CI.
- 🚦 **New: pre-commit-setup.** `hooks_plan.py` detects the stack, the tools already configured and any existing hook setup, then picks pre-commit, husky + lint-staged or lefthook and writes the config (never over an existing one). Hooks run on staged files only, and the same checks are mirrored in CI so `--no-verify` can't skip them for good.
- 59 skills at this release.

## 2026-11-05: v5.3 · durable agent workflows
- ⏪ **New: durable-agent-workflows.** Turns a long, costly Python agent job into a durable workflow with [rewindable](https://github.com/milad-ahmd/rewindable): every model call, tool call and side effect becomes a journaled step, so a crash resumes where it stopped without re-paying finished calls, irreversible tools wait for a human, and a run can be rewound to a step after a fix. `durability_audit.py` reads the code and lists every call that would break replay (network and SDK calls, clock, randomness, file writes outside a step, tools that move money without approval) with the `ctx` replacement.
- skill-finder now leads with the questions it answers ("is there a skill for X?"), after live evals showed it was skipped for them.
- agent-guardrails points at `/hooks` after install.
- 56 skills at this release.

## 2026-11-01: v5.2 · the skills people install most
Seven new skills, picked from the most-installed skills on skills.sh that this collection didn't cover yet. Six ship a stdlib Python tool with tests.
- 🔀 **New: merge-conflict-resolver.** `conflicts.py` names the operation (merge, rebase with progress, cherry-pick, revert, am, stash pop) and what ours and theirs mean in it, then shows each hunk with base, both sides and the commits behind each side, so the agent merges intents instead of picking a side. Lockfiles are regenerated, never hand-merged, and `--check` finds leftover markers, staged ones included.
- 🚧 **New: agent-guardrails.** A Claude Code PreToolUse hook (with Cursor and Codex formats) that denies or asks before force pushes to main, `rm -rf` outside the project, reading `.env` and keys, `curl | bash`, `DROP TABLE` and `--no-verify`. It parses chains, wrappers, `bash -c` and `$(...)`, merges into settings.json with a backup, and ships a 59-command self-test. A seatbelt, not a sandbox, and the skill says so.
- 🏛️ **New: architecture-doctor.** `arch_report.py` measures fan-in, fan-out and instability, cycles, god files, layer violations and hidden coupling (files that change together without importing each other), weights each by git churn, and the skill turns the top ones into small, separately shippable refactors.
- 💅 **New: ui-taste.** `ui_lint.py` scores CSS, SCSS and Tailwind 0-100: font sizes, near-duplicate colours, off-grid spacing, radii and shadows, contrast, `!important`, arbitrary values and the generic AI look. `--baseline` shows the before/after.
- 🔴 **New: tdd-loop.** `tdd_guard.py` records red, green and refactor. It refuses a red that fails on an import or syntax error, and a green reached by editing, deleting or skipping the test.
- 🧭 **New: skill-finder.** Describe a task and get the matching skill from this collection, or a `npx skills find` search of the wider registry, installed only after you say yes.
- ✂️ **New: terse-mode.** Shorter replies that keep every command, path, number and warning. `terse_check.py --compare` proves nothing was lost.
- skills-doctor no longer reads `scripts/index.json` as a missing `scripts/index.js`.
- 55 skills at this release.

## 2026-10-30: v5.1 · from spec to debugger
Four new skills and two upgrades, picked from what people install most on skills.sh and star most on GitHub. Each one ships a stdlib Python tool with tests.
- 🕵️ **New: bug-detective.** Reproduce first, keep a hypothesis log, narrow by halves, fix with a failing test. `bisect_run.py` checks that the good ref passes and the bad ref fails before it starts, runs `git bisect` with a timeout and `--repeat` for flaky bugs, and always puts your HEAD back, even on Ctrl-C.
- 🎬 **New: demo-recorder.** Records a real demo of your CLI (a VHS `.tape`, or asciinema) or web app (a Playwright script), then shrinks it with ffmpeg and gifsicle. The script stays in the repo so you can re-record after changes.
- 🎭 **New: e2e-flow-tester.** `find_flows.py` maps routes, forms and existing test setup across Next.js, React Router, Remix, SvelteKit, Nuxt, Angular, Django, Rails, Laravel and Express, then the skill writes Playwright tests for the flows that matter, with stable locators and a CI job.
- 📐 **New: plan-griller.** Reads your code, then asks one decision at a time (with a recommended answer) until the plan is concrete, and writes a SPEC.md. `spec_lint.py` flags vague words, requirements with no acceptance criterion, criteria without Given/When/Then and gaps in the test plan.
- 🗺️ **codebase-explainer now measures before it explains.** `code_map.py` builds the import graph for Python, JS/TS (with tsconfig aliases) and Go: entry points, hub files, import cycles, orphans, a Mermaid diagram and a self-contained interactive HTML map.
- 🧠 **agent-memory-keeper adds handoffs.** HANDOFF.md holds the current task's state, next step and dead ends. `handoff.py` collects the git facts agents get wrong and, at the start of the next session, checks the repo still matches what the handoff says.
- 48 skills at this release.

## 2026-10-29: v5 · fewer, deeper skills
- 🔥 **Roast your GitHub in the browser:** [milad-ahmd.github.io/agent-skills/roast](https://milad-ahmd.github.io/agent-skills/roast/). No install, no login, no AI: real numbers from GitHub's public API, a /10 scorecard, a concrete glow-up plan and a downloadable scorecard image.
- 🧹 **ai-slop-detector is now a measurable tool:** 120 documented patterns in 9 categories, a weighted 0–100 score, `--json`, `--format github` and `--fail-above` for CI, before/after examples, and a small benchmark (62 passages; ROC-AUC 0.98 on the held-out half, with the caveats spelled out in `bench/README.md`). New [GitHub Action](https://github.com/milad-ahmd/ai-slop-detector#-use-it-in-ci) flags AI-sounding docs and PR descriptions.
- 🩺 **skills-doctor in CI:** `--format github` puts problems on the PR as annotations with file and line, plus a job summary. New [Skills Doctor Action](https://github.com/milad-ahmd/skills-doctor#-use-it-in-ci) for any repo with skills.
- 🛡️ **New: gh-actions-auditor.** Finds pwn requests, script injection, unpinned actions and over-broad permissions in workflows, then fixes them.
- 🪤 **New: prompt-injection-scanner.** Checks skills, CLAUDE.md/AGENTS.md, hooks and MCP configs for hidden Unicode, injection phrasing, exfiltration and unsafe settings before you trust them.
- 🧠 **9 platform skills merged into social-media-manager:** LinkedIn, X, Facebook, Pinterest, Threads, Reddit, Telegram, WhatsApp Business and Google Business Profile now live in `skills/social-media-manager/references/`, loaded one at a time. Less generic advice, more platform facts. Old names still work with `install.sh`, and their web pages redirect.
- 🧪 **Trigger evals:** `evals/` has prompts that should and shouldn't load each skill. CI runs a free offline check (hit@3 95%); `scripts/run_trigger_evals.py --live` runs them against Claude Code.
- CI now runs every skill's unit tests. 44 skills at this release.

## 2026-10-27: v4.3 · overlap as a reading, not a claim
Follow-up from **Wisp**, who re-ran f54e669: all four fixes held, but "0 overlaps" only meant "nothing crossed 0.20".
- 📏 The summary now always prints the **closest description pair and closest trigger-clause pair**, with score, threshold and status (`ok` / `close: review` / `over`).
- Made two near pairs more distinct: youtube-script-writer vs youtube-seo-optimizer (trigger clause 0.25 → 0.21), and instagram-growth-manager vs tiktok-viral-creator (description 0.19 → below the new closest pair).
- The closest description pair is now linkedin-growth-manager vs x-twitter-growth-manager at 0.18, flagged `close: review`. Platform skills share real vocabulary, so this is reported, not hidden.
- New regression test for the reading line.

## 2026-10-26: v4.2 · skills-doctor hardening
Thanks to **Wisp** for an independent review that found real gaps in the linter. Every point was reproduced and fixed:
- 🔀 **Overlap detection could never fire:** the threshold was 0.35, but the highest pair in the collection was 0.29. It now compares whole descriptions (≥ 0.20) **and** the "Use when…" trigger clauses (≥ 0.30). This caught 9 real overlaps between the social platform agents, whose trigger clauses are now distinct.
- 📝 **Folded or literal YAML descriptions** (`>` / `|`) were read as one character and caused false warnings. Folded, literal and quoted multi-line scalars now parse correctly.
- 🔐 **The secret scan missed common leaks:** `AWS_SECRET_ACCESS_KEY=…` with no AKIA prefix, and `scheme://user:pass@host`. It now also detects generic `*SECRET*`/`*PASSWORD*`/`*TOKEN*`/`*API_KEY*` assignments and credentials in URLs, with placeholder and code-expression filtering.
- 🚦 **New `--strict` flag:** exit `2` on warnings or overlaps, so CI can gate on them. The SKILL.md now says "no errors" is not a clean bill of health.
- 🧪 Added 12 regression tests, including the review's exact cases. CI runs them and lints the collection in strict mode.
- `skill-creator-pro`'s `lint_skill.py` now shares the same parser and secret checks.

## 2026-10-25: v4 · 51 skills
- 🎉 New: roast-my-github, codebase-time-machine, ai-slop-detector, startup-idea-validator
- 🦸 New: agent-memory-keeper, skill-creator-pro, skills-doctor
- 🛠️ New: cost-cutter, incident-commander, app-store-optimizer
- ⚙️ Real stdlib Python scripts: GitHub profile stats, git timeline, slop scanner, skills linter/doctor, secret scanner (env-secrets-guard)
- 🎒 Installer: `--pack <role>` and `--list`
- 🎬 Demo GIF gallery recorded from real runs

## v3 · 41 skills
- 🤖 Social platform agents: social-media-manager, LinkedIn, X, Facebook, Pinterest, Threads, Reddit, Telegram, WhatsApp, Google Business Profile

## v2 · 31 skills
- 📣 Marketing: Instagram, TikTok, YouTube SEO and scripts, repurposing, calendar, hooks, ads, SEO blog, email, brand voice, competitors, influencers, analytics

## v1 · 17 skills
- 💻 Developer workflows: PR review, commits, tests, deps, secrets, Docker, changelog, codebase explainer, a11y, SQL, launch posts, landing page roaster, migrations, API SDKs, screenshot to component, meeting notes to tickets, README glow-up

## 🗓️ Upcoming Skills of the Week (vote with 👍 on issues)
- `pitch-deck-builder`: investor deck outline and slide copy
- `job-hunt-copilot`: tailored CV, cover letter and interview prep
- `api-docs-writer`: OpenAPI to friendly docs with examples
- `newsletter-curator`: weekly curated newsletter from your sources
