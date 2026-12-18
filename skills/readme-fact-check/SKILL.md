---
name: readme-fact-check
description: Fact-checks a README or setup guide against the code: npm and make scripts, paths, env vars, CLI flags, Node and Python versions vs package.json, install command vs lockfile, ports, with a truth score. Use when asked if docs are accurate or stale.
---

# README Fact-Check

"Your README lies N times." Find every claim in the docs that the repo contradicts, show the evidence, and fix the docs only with the user's yes. This skill checks facts. It does not restyle the README.

## 1. Run the script

```bash
python3 scripts/fact_check.py /path/to/repo                    # text report, README GitHub would show
python3 scripts/fact_check.py . --docs                         # also CONTRIBUTING.md and docs/*.md
python3 scripts/fact_check.py . --readme docs/install.md       # one specific doc
python3 scripts/fact_check.py . --json                         # every finding, for follow-ups
python3 scripts/fact_check.py . --md                           # markdown table
python3 scripts/fact_check.py . --fix-suggestions > fix.patch  # git apply-able diff + manual fixes as # comments
python3 scripts/fact_check.py . --svg truth.svg                # 1200x630 card, dark theme
python3 scripts/fact_check.py . --svg truth.svg --square --theme light --no-credit
```

Offline and read-only: it never runs, installs or fetches anything. It skips node_modules, vendor, dist, build, .git, virtualenvs and agent worktrees.

| Check | A lie looks like | Top confidence |
|---|---|---|
| install | `npm install` but the only lockfile is `pnpm-lock.yaml` (or `packageManager` says so); `poetry install` with no Poetry project; `pip install -r` a missing file | high |
| scripts | `npm run x` / `pnpm x` / `yarn x` / `bun run x` with no `x` in any `package.json`, workspaces included | high (implicit `yarn x`: medium) |
| make | `make x` with no `x` target; `make` with no Makefile (CMake and autotools excepted) | high (Makefile with `include` or `%` rules: medium) |
| commands | `python -m pkg`, `python tools/x.py`, `node x.js`, `bash x.sh`, `./x`, `cp SRC` naming something absent | high (file found elsewhere: medium) |
| versions | "Node 18+" when `engines.node` is `>=20`; "Python 3.9+" when `requires-python` is `>=3.11`; pins in `.nvmrc` / `.python-version` | high (pins: medium) |
| paths | a path in inline code that does not exist (case-sensitive, like GitHub) | high (moved: medium, bare file name: low) |
| badges | a workflow badge for this repo pointing at a missing `.github/workflows/` file; Travis or CircleCI badge with no config | high |
| flags | `--flag` passed to the repo's own CLI that appears nowhere in its source | medium |
| ports | `localhost:4000` when the port appears nowhere and the code defaults to another one | medium |
| env | vars the code reads that no doc, `.env` example or compose file mentions (one finding); documented vars that nothing reads | medium |

Score: `100 x (claims - weighted findings) / claims`, minus 5 per high and 2 per medium finding (at most 50 off). "Lies" counts high and medium findings; low ones are worth a look. With no checkable claims the score is `n/a`, not 100.

Exit codes: `0` checked, no high-confidence lie · `1` at least one high-confidence lie · `2` no README, bad path, or the card could not be written.

What it cannot see: external URLs and badge images, markdown link and anchor targets, commands inside docker or on a server (absolute paths), and prose claims about behaviour. Say so in the summary. Sources for every rule are in `references/sources.md`.

Not this skill: broken links and anchors, or rewriting a README to get stars, is `readme-glow-up`. Leaked keys or a committed `.env` is `env-secrets-guard`. Explaining how the code works is `codebase-explainer`.

## 2. Verify before you call anything a lie

The script is precise, not perfect. For each high and medium finding, open the evidence it names before reporting it:

1. Read the doc line in context. A command after `cd web` in the paragraph above, or one meant to run inside a container, is not a lie.
2. Open the repo side: the `package.json`, Makefile, workflow folder or source file. Confirm the name really is missing, or really differs.
3. Drop findings that do not survive, and tell the user which ones you dropped and why.

Label low-confidence findings as "worth a look", never as lies. Never invent a finding the script did not report, and never invent the fix: if the true command, path or version is not in the repo, say it is unknown.

## 3. Report

1. The score and lie count, exactly as printed, then the verdict line.
2. The verified lies, ranked as the script ranks them (confidence, then check). For each: the stale claim with `file:line`, the evidence, and the fix.
3. The low-confidence notes, briefly, as worth a look.
4. What was not checked.

```text
README truth score 62/100, 7 lies.
1. README.md:23 says `npm install`, but the only lockfile is pnpm-lock.yaml. Fix: `pnpm install`.
2. README.md:31 runs `npm run start:dev`; package.json has `dev`, not `start:dev`. Fix: `npm run dev`.
```

## 4. Fix the docs, with approval

Show the patch first: `--fix-suggestions` prints a unified diff of the unambiguous fixes (a close-match script or target, the lockfile's manager, the declared minimum version, a single code default port, a single moved path) and the rest as `#` comments. Ask before applying anything. Then:

- Apply the approved hunks (`git apply fix.patch`) or make the edits by hand.
- Write the manual fixes from the evidence. For undocumented env vars, add them to the `.env` example with empty values and a one-line comment each. Never copy a value from a real `.env`.
- Change only the stale facts. Keep the author's wording, structure and tone.
- Run the script again. The fixed lies must be gone and the score higher. Report the before and after.

If the code is what is wrong (a documented flag that should exist), say so and leave the decision to the user.

## 5. Card (optional)

The card shows the score, the lie count, lies per check and the claims checked. It never shows paths, script names, env var names or doc text, so it is safe to post. Caption, with one number:

```text
My README's truth score was 62/100: it lied 7 times. Now it's 100.
```

## Do not

- Call a finding a lie before you have read its evidence.
- Present low-confidence findings as lies, or change a number the script printed.
- Edit the README, `.env` example or code without the user's yes.
- Put values from `.env` files, or secrets, into a report, patch or card.
