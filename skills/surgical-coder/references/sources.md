# Sources

What `scripts/scope_meter.py` relies on, and which of its numbers are documented facts versus heuristics. Checked December 2026.

## Git behaviour (documented)

All from the `git diff` manual, https://git-scm.com/docs/git-diff (fetched December 2026).

| Used for | Option | What the docs say |
|---|---|---|
| Whitespace-only lines and files | `-w`, `--ignore-all-space` | "Ignore whitespace when comparing lines. This ignores differences even if one line has whitespace where the other line has none." A change that disappears under `-w` is counted as formatting. |
| `--staged` mode | `--cached` / `--staged` | Shows "the changes you staged for the next commit relative to the named <commit>", defaulting to `HEAD`. "`--staged` is a synonym of `--cached`." |
| Renamed files | `-M`, `--find-renames` | Detects renames; "The default similarity index is 50%." The script passes `-M` explicitly so user config can't turn it off. |
| `--range A..B` | `git diff A..B` | "synonymous to the earlier form (without the `..`) for viewing the changes between two arbitrary <commit>". |
| `--range A...B` | `git diff A...B` | "equivalent to `git diff $(git merge-base A B) B`". The script runs `git merge-base` itself. |
| New and deleted files | status letters | "`A`: addition of a file", "`D`: deletion of a file", "`R`: renaming of a file". The script reads them from the `new file mode`, `deleted file mode` and `rename from` lines of the patch. |

Untracked files come from `git ls-files --others --exclude-standard -z` (https://git-scm.com/docs/git-ls-files, fetched December 2026): `--others` will "Show other (i.e. untracked) files", `--exclude-standard` adds ".git/info/exclude, .gitignore in each directory, and the user's global exclusion file", and with `-z` "the filename is output verbatim". So ignored files are not counted.

Git runs with `GIT_OPTIONAL_LOCKS=0`. https://git-scm.com/docs/git describes `--no-optional-locks` as "Do not perform optional operations that require locks. This is equivalent to setting the `GIT_OPTIONAL_LOCKS` to `0`." The script also passes `-c core.quotepath=off` so non-ASCII paths are printed as-is (not re-checked against the git-config page for this skill). It never runs a command that writes to the repo or the index.

## Claude Code Stop hook (documented)

From https://code.claude.com/docs/en/hooks (fetched December 2026):

- Stop has no matcher support; a `matcher` on it is ignored.
- Every hook gets `cwd` on stdin; Stop also gets `stop_hook_active`, `true` when Claude is already continuing because of a stop hook.
- `systemMessage` is a JSON output field available to all hooks: "Warning message shown to the user".
- On Stop, `decision: "block"` or exit code 2 prevents Claude from stopping. `--hook` mode uses neither: it always exits 0 and only prints `systemMessage`.

## Heuristics (not from any standard)

Every number below is a judgment call, chosen so that a one-file bug fix with its test scores under 15 and a change that adds a dependency, a new class and unrelated files scores over 40. Tune them in the script's `WEIGHTS` and `VERDICTS`; nothing outside this repo defines them.

| Signal | Points per unit | Free units | Cap | Heuristic |
|---|---:|---:|---:|---|
| Files outside `--allow` | 12 | 0 | 36 | heuristic |
| Files touched (tests and lock files excluded) | 3 | 3 | 15 | heuristic |
| Lines changed (tests and lock files excluded), unit = 20 lines | 1 | 60 lines | 15 | heuristic |
| New non-test files | 4 | 1 | 12 | heuristic |
| Deleted files | 5 | 0 | 10 | heuristic |
| Whitespace-only lines | 1 | 3 | 15 | heuristic |
| Renamed definitions | 6 | 0 | 18 | heuristic |
| New dependencies | 10 | 0 | 20 | heuristic |
| New config or flag files | 6 | 0 | 12 | heuristic |
| New classes, interfaces, factories | 6 | 0 | 18 | heuristic |
| Comment-only lines | 1 | 5 | 10 | heuristic |
| Verdict `surgical` | score 0–15 | | | heuristic |
| Verdict `a bit wide` | score 16–40 | | | heuristic |
| Verdict `scope creep` | score 41–100 | | | heuristic |

Detection heuristics and their known misses:

- **Renamed definitions:** a removed and an added line in the same file that both define something (`def`, `function`, `class`, `func`, `fn`, `const`, `let`, `var`, `interface`, `type`, `struct`, `enum`) and are identical apart from the name. Renamed call sites and renames across files are not counted.
- **New abstractions:** added lines declaring a `class`, `interface`, `trait` or `protocol`, a Go `type X interface`, or a function whose name contains `Factory`/`factory`, when the name did not appear in the removed lines. A new class can be exactly what the task needs, which is what `--task` waivers and human judgment are for.
- **Comment-only lines:** changed lines starting with `#`, `//`, `/*`, `*`, `--`, `<!--` or triple quotes, in non-documentation files. C preprocessor lines and shebangs are excluded. `--` also matches SQL comments and some decrement lines.
- **Config files:** new files named like `.env*`, `*rc`, `*config*`, `*settings*`, `*flag*`, `*feature*`, or with a `.yaml`, `.yml`, `.toml`, `.ini`, `.cfg`, `.conf` or `.properties` extension; manifests and lock files are excluded.
- **Test files:** paths under `test/`, `tests/`, `__tests__/`, `spec/`, or named `test_*`, `*_test.*`, `*.test.*`, `*.spec.*`, `*Test.cs|java|kt|swift`.
- **Dependencies:** names read from the manifest before and after the change and compared, so version bumps don't count. `pyproject.toml` and `Cargo.toml` need Python 3.11+ (`tomllib`); on older Pythons they are skipped. Lock files are ignored.
- **`--task` waivers:** word-start keyword match on the task text, so "information" doesn't waive formatting but "user interface" does waive new abstractions (`rename`, `format`, `install`, `delete`, `refactor`, `config`, `comment` and similar; full list in `TASK_WAIVERS`). English only.
