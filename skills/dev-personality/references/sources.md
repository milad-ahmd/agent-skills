# Where the numbers come from

This is **not a psychometric instrument**. It has not been validated against anything, it measures no trait, and two runs on different repos can give different types. Every metric, weight and cut-off below is **heuristic**: a choice made by this skill so the result is computable and arguable, not a finding from research. The only facts are the raw counts git gives us.

## Inputs (facts)

- Commits: `git log --branches --tags --remotes --no-merges --no-renames --numstat --format=%H %ae %aI %B`. Author email must match one of the given emails exactly (lowercased). The same sha seen in two clones counts once.
- `--since`: git itself turns the text into an epoch (`git rev-parse --since=…`); the script then compares it to the **author** date, because `git log --since` filters on committer date.
- Hours: the hour of `%aI`, which is the author date in the author's own offset. 23:30 at +03:30 is 23, not 20.
- Code files: the files the selected commits touched that have a known source extension, read at `HEAD` with one `git cat-file --batch` per repo. Up to 400 most-touched files per repo, skipping blobs over 300 KB, binary blobs (a NUL byte) and paths that no longer exist at HEAD. Lockfiles, vendored, minified and generated files are excluded.

## Heuristics

- **Whole files, not only your lines (heuristic).** T/C and D/S read the files your commits touched, as they are now. Teammates' lines in those files count too, and so do later edits. Reading only added lines would be more personal but misses the "file mixes tabs and spaces" signal, and costs a full patch log.
- **T/C messiness (heuristic).** `mixed_indent_pct + 3 × trailing_ws_pct + max(0, line_length_sd − 30) + naming_mix_pct`. Tidy at **20 or less**. Score toward T = `100 − 2.5 × messiness`, clamped to 0-100.
  - `mixed_indent_pct`: share of files with at least one indented line where some non-blank lines start with a tab and others with two or more spaces. Files indented with tabs plus a single-space continuation (` * comment`) do not count.
  - `trailing_ws_pct`: share of non-blank lines ending in spaces or tabs (a CRLF `\r` is stripped first). Weighted ×3 because it is usually well under 5%.
  - `line_length_sd`: the standard deviation of non-blank line lengths (tabs as 4) in each file, then the **median** across files. The median keeps one minified or generated file from dominating. Only the part above 30 characters counts; 30 is about where hand-formatted code sat when this was written.
  - `naming_mix_pct`: identifiers from `def/fn/func/function/fun/const/let/var/val NAME` and `NAME =` / `NAME :=`, classified as snake_case or camelCase (single words, PascalCase and CONSTANTS are ignored). Per language, the minority style is the inconsistency; summed over languages and divided by all classified identifiers. A Python file and a JavaScript file each following their own convention is not a mix.
- **D/S docs score (heuristic).** `comment_pct + 0.25 × documented_defs_pct + 0.25 × doc_commits_pct`. Documenter at **20 or more**. Score toward D = `2.5 × docs score`, clamped.
  - `comment_pct`: comment lines over non-blank lines. `#` languages (Python, Ruby, shell and others; `#!` excluded), `//` and `/* … */` languages (C family, JS/TS, Go, Rust, Java, Swift and others), `--` languages (SQL, Lua, Haskell). Python lines starting a triple-quoted string, and the lines inside it, count as docstring lines and as comments; a triple-quoted string opened mid-line (`q = """`) is code, not a comment. String literals that merely contain comment markers are not parsed.
  - `documented_defs_pct`: definitions (`def`, `fn`, `func`, `function`, `fun`, `class`, with common modifiers) that have a docstring on the next line (Python) or a comment just above them, after skipping decorators and attributes (other languages). Java/C# methods without one of those keywords are not seen.
  - `doc_commits_pct`: commits touching `README*`, or `.md/.mdx/.rst/.adoc` files, or `.txt` under a `docs/` folder.
- **G/W test score (heuristic).** Mean of `test_files_pct` (test file touches over all file touches, one per file per commit) and `test_commits_pct` (commits touching at least one test file). Guarded at **20 or more**. Score toward G = `2.5 × test score`, clamped. A test file is under a `test/tests/__tests__/spec/specs/testing/e2e/integration_tests` folder, or named like `test_*.py`, `*_test.go|py|rb|ex`, `*.test.*`, `*.spec.*`, `*Test.java`, `*Tests.swift`, `*_spec.rb`. Fixtures and snapshots in those folders count; tests in the same file as the code (Rust `#[cfg(test)]`, doctests) do not.
- **E/N night share (heuristic).** Share of commits with author-local hour 22, 23, 0, 1, 2, 3 or 4. Early at **25% or less**, Night above. Score toward E = `100 − 2 × night_pct`, clamped. Commit time is when the commit was made, not when the code was written; rebases and amends keep the author date.
- **Ties (heuristic).** The first letter (T, D, G, E) wins at exactly the cut-off, so a score of 50 is always the first letter. Scores are rounded, then held at 49 or below for the second letter so rounding never shows a score on the wrong side.
- **Low data (heuristic).** T/C and D/S are marked "treat as a guess" under 200 non-blank code lines; G/W and E/N under 10 commits.
- **Flavour stats.** Average full message length in characters; favourite verb is the first word or Conventional Commits type, with common inflections folded (`fixed` → `fix`, `feat` → `add`); biggest refactor is the largest added+removed line count among commits whose verb is refactor, rename, move, clean, simplify, extract, restructure or reorganize; emoji rate counts Unicode emoji and `:shortcode:` in the message. Longest function added was left out: it needs a parser per language.

## Type names

The 16 names and one-liners are original to this skill and written to be fun, never insulting. They are not taken from, and do not map to, any commercial personality test.
