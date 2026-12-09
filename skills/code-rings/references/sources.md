# Sources

What `scripts/rings.py` relies on, and which parts are documented behaviour versus heuristics.

## git blame (documented)

Checked against the git-blame manual on git-scm.com, page for git 2.56.0 (December 2026): https://git-scm.com/docs/git-blame

| Used for | What the manual says |
|---|---|
| `--line-porcelain` | "Show the porcelain format, but output commit information for each line, not just the first time a commit is referenced. Implies `--porcelain`." So every line carries its own `author-time`, and the parser needs no per-commit lookup table. |
| Header line | First line per blamed line: commit SHA, line number in the original file, line number in the final file, and the group size on the first line of a group. |
| `author-time`, `author-tz` | "the author name (`author`), email (`author-mail`), time (`author-time`), and time zone (`author-tz`)" follow the header. |
| Line content | "The contents of the actual line are output after the above header, prefixed by a TAB." Only tab-prefixed rows are content. |
| `-w` | "Ignore whitespace when comparing the parent's version and the child's to find where the lines came from." |
| `--ignore-revs-file` | "Ignore revisions listed in <file>, which must be in the same format as an `fsck.skipList`." Passed when `.git-blame-ignore-revs` exists at the repo root. |

Observed, not stated on that page: `author-time` is Unix seconds and `author-tz` is `+HHMM` / `-HHMM`. The manual does not describe what blame reports for uncommitted lines; the script avoids the question by blaming the `HEAD` revision explicitly.

Other git commands, checked on git-scm.com (git 2.56.0 pages, December 2026):

- `git diff --numstat -z <empty tree> HEAD` finds binary files: "For binary files, outputs two `-` instead of saying `0` `0`." With `-z`, NULs terminate fields (https://git-scm.com/docs/git-diff#_other_diff_formats).
- `git rev-parse --show-toplevel` ("Show the (by default, absolute) path of the top-level directory of the working tree"), `--verify -q HEAD` (no commits: exits non-zero silently) and `--is-shallow-repository` ("When the repository is shallow print 'true'") (https://git-scm.com/docs/git-rev-parse).

Not checked against the docs, only exercised by the tests: `git ls-tree -r -z HEAD` (modes `100644` and `100755` kept, so symlinks and submodules are skipped) and `git hash-object -t tree /dev/null` for the empty tree (so SHA-256 repositories get the right hash; no SHA-256 repo was tested).

## Heuristics (not from any spec)

| Heuristic | Rule |
|---|---|
| Period size (auto) | year when the surviving lines span 3 years or more, quarter from 182 days, month below that |
| Bucketing | each line's author date in the author's own time zone, so 23:30 on 31 December in New York counts in that year |
| Vendored | any path segment in `vendor`, `node_modules`, `third_party`, `dist`, `build`, `generated` and similar (list in the script) |
| Lockfiles | fixed list of names (`package-lock.json`, `yarn.lock`, `go.sum`, `Cargo.lock` ...) plus any `*.lock` |
| Generated | file name patterns (`.min.js`, `.map`, `_pb2.py`, `.pb.go`, `.generated.*`, `.svg`, `.ipynb`, `.snap`) or "@generated", "DO NOT EDIT", "auto-generated" in the first 5 lines |
| Minified | average length of the first 20 lines over 300 characters, except prose files (`.md`, `.txt`, `.rst`, `.csv` ...) |
| Sampling | `--max-files N` takes every (total / N)th file of the sorted list |
| Ring width on the card | share of lines times the radius, plus a 2 px floor per ring so tiny years stay visible; the legend shows the real share |
| Shares | one decimal, largest-remainder rounding so they add up to exactly 100.0 |
| Ages | 1 year = 365.25 days; median is the age of the middle line, weighted by line count |
