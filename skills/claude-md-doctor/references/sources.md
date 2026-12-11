# Sources and heuristics

Checked 2026-12-11. Paraphrased; follow the links for the exact wording.

## Verified

- **Claude Code memory docs:** https://code.claude.com/docs/en/memory
  - The locations are `~/.claude/CLAUDE.md` (user), `./CLAUDE.md` or `./.claude/CLAUDE.md` (project), `./CLAUDE.local.md` (local) and `.claude/rules/*.md`.
  - Files in and above the working directory load at launch. Files in subdirectories load on demand, when Claude reads or edits a file there.
  - Size: "target under 200 lines per CLAUDE.md file". Longer files consume more context and reduce adherence. This is the source of the default `--max-lines 200`.
  - The docs say "The more specific and concise your instructions, the more consistently Claude follows them." If two instructions contradict each other, Claude may pick one arbitrarily.
  - `@path` imports resolve relative to the file that contains them, not the working directory. Absolute and `~` paths work. The maximum depth is four hops. Imports inside Markdown code spans and fenced blocks are not evaluated. Imports do not reduce context cost, because imported files load together with the file that imports them.
  - External imports (outside the working directory) in project files need a one-time approval.
  - Block-level HTML comments are stripped before the content is injected, so the script doesn't count them.
  - `.claude/rules/` files without `paths:` frontmatter load at launch. Files with `paths:` load only when Claude works with matching files.
  - AGENTS.md: by default Claude Code reads `AGENTS.md` only when there is no `CLAUDE.md` or `CLAUDE.local.md` in the working directory or above it. A `CLAUDE.md` can import it with `@AGENTS.md`.
  - `/doctor prompt-audit` is a built-in, model-driven audit for outdated or conflicting instructions and references to missing files or commands.
- **AGENTS.md:** https://agents.md/
  - A plain Markdown "README for agents" at the repo root. Nested files are allowed in monorepos, and the nearest file to the edited file takes priority.
  - Many tools read it (Codex, Jules, Gemini CLI, Cursor, Copilot coding agent, Zed, Windsurf, Amp, and others).
  - No required fields and no size limit.

## Partly verified

- **Cursor rules:** https://cursor.com/docs/context/rules
  - On 2026-12-11 this URL returned a 308 redirect to `https://docs.grok.com/build/agents-window/rules`. That page is branded "Grok Build", but it describes the Cursor format.
  - Format: rules live in `.cursor/rules/*.mdc` with `description`, `globs` and `alwaysApply` frontmatter. Rule types are always, intelligently (by description), specific files (globs) and manual. The page recommends keeping rules under 500 lines.
  - The `orphan-file` check for an `.mdc` with none of those three fields rests on this page.
  - **Unverified:** the current status of the legacy root `.cursorrules` file, because that page does not mention it. The finding is labelled low confidence for that reason.
- **GitHub Copilot** (`.github/copilot-instructions.md`), **Gemini CLI** (`GEMINI.md`) and **Windsurf** (`.windsurfrules`): the file names come from those tools' docs as of 2026, but they were not re-fetched for this skill. The script treats them as always loaded when they sit at the project root. That is an assumption.

## Known limits

- `orphan-file` means "a rule that never loads" or "an empty file". The script can't tell from a repo whether a tool is still in use.
- `stale-version` reads only `package.json`, `.nvmrc` and `.node-version`. It doesn't read Python, Go or other manifests.
- Files pulled in by `@import` are counted for tokens and their imports are followed, but their rules are not linted.

## Heuristics (not documented anywhere)

- **Tokens:** `ceil(chars / 4)`. This is a common rule of thumb for English prose and code. Real tokenizers differ, often by around ±20% (also a rule of thumb, not measured here), and more for non-Latin text. It is always shown as approximate.
- **Every-turn cost:** files that load at session start stay in the context on every turn. The script doesn't model prompt caching, which lowers the price but not the context use.
- **`too-long` by tokens:** 3,000 tokens with imports (`--max-tokens`).
- **Score:** the weights, the 25-point cap per kind and the token penalty (1 point per 500 tokens above 2,000, capped at 20) are judgement calls, as described in SKILL.md.
- **Duplicates:** Jaccard similarity ≥ 0.6 on word bigrams of stemmed content words, for rules with at least 3 content words.
- **Contradictions:**
  - Opposite polarity: a rule with "always/must/should/use" and one with "never/don't/avoid" whose objects overlap by ≥ 0.75 Jaccard. Rules with "unless/except/only/instead/without" are skipped.
  - Keyword pairs: package managers, tabs vs spaces or indent width, quote style, semicolons.
- **`vague` / `default-behaviour`:** small curated phrase lists. A vague rule is only flagged when it has nothing checkable: no backticks, digits, paths, quotes or CamelCase names.
- **`shouting`:** 5 or more lines with IMPORTANT, CRITICAL, NEVER, ALWAYS, MUST, DO NOT, WARNING, `!!` or runs of capitalised words. Anthropic's prompting guidance for recent Claude models warns that aggressive emphasis can cause over-triggering. This was not re-fetched here, so treat it as context, not a citation.
- **`dead-path`:** a path counts as found if it exists next to the file, at the project root, or as a path suffix anywhere in the project. That catches paths written relative to `src/`. Skipped:
  - globs, placeholders (`<x>`, `path/to`), URLs, and tokens with `=`
  - git refs (`origin/`, `upstream/`, `feature/`, `release/`, `hotfix/`, `bugfix/`)
  - `node_modules/`, `Class.method/...`, and tokens with an all-digit segment (ticket ids like `ABC-1/2/3`)
  - a leading `/` (usually a slash command or route) or `.` (an extension)
  - lines that talk about creating, generating, outputs, examples, legacy code, "never commit" / "not committed", or files that live "on the server" or "on each machine"
  - when an `or` line lists alternatives, one existing path is enough

  Each skip was added after a false positive on real files. Each one also costs some recall.
