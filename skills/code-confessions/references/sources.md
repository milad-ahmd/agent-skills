# Sources and weights

## Git facts the script relies on

**git blame**: https://git-scm.com/docs/git-blame (read on 19 December 2026).

- `--porcelain`: for each commit the output gives "the author name (`author`), email (`author-mail`), time (`author-time`), and time zone (`author-tz`)". The script reads `author-time` for the date and `author` only with `--show-names`. It never reads `author-mail`.
- `-w`: "Ignore whitespace when comparing the parent's version and the child's to find where the lines came from." A re-indent does not make a confession look younger.
- `-L <start>,<end>`: "Annotate only the line range given by <start>,<end> ... May be specified multiple times." The script passes one `-L n,n` per confession line, one `git blame` call per file.
- Blame gives the date the line **last changed**, not when the comment was first written. A reworded or moved comment looks younger than it is. Lines that were never committed carry the all-zeros commit id in git's output; the script treats them as undated. That behaviour was checked against real `git blame` output in the test fixture, because the documentation page does not describe it.

**git ls-files**: https://git-scm.com/docs/git-ls-files (read on 19 December 2026). The script runs `git ls-files -co --exclude-standard -z`: `--cached` shows "all tracked files", `--others` shows "other (i.e. untracked) files", `--exclude-standard` adds "the standard Git exclusions: .git/info/exclude, .gitignore in each directory, and the user's global exclusion file", and `-z` gives NUL-terminated names that are not quoted. If the list is empty (the folder is ignored, or not a repository), the script walks the folder instead.

## Where the phrases come from

The phrase list is a judgement for this skill. These are the well-known places the genre comes from, so the patterns cover the classics:

- Stack Overflow, "What is the best comment in source code you have ever encountered?", question 184618: https://stackoverflow.com/questions/184618 . The best-known collection of funny code comments; the "hours wasted here" counter, "magic / more magic" and "when I wrote this, only God and I understood it" style comments come from there and its many copies. Not re-read for this skill: the site refused automated fetches on 19 December 2026, so no quote from it is used here.
- "Here be dragons": https://en.wikipedia.org/wiki/Here_be_dragons (read on 19 December 2026). The article says the phrase "is a phrase used to indicate dangerous or unexplored territories", from the Latin *hic sunt dracones*, which appears on the Hunt-Lenox Globe. Programmers use it as a warning above code nobody wants to enter, so it carries the top `warning` weight (5).
- "This is fine": https://en.wikipedia.org/wiki/This_is_fine (read on 19 December 2026). The meme comes from KC Green's webcomic *Gunshow*, a 2013 strip called "On Fire" in which a dog sits calmly in a burning room. The pattern only counts "this is fine" when it ends a sentence (`this is fine.`, `this is fine!`), because mid-sentence it is usually literal.
- "You are not expected to understand this": the comment in the Sixth Edition Unix kernel (`slp.c`, process swapping), known through John Lions' commentary on that source. It is the ancestor of the `bewildered` category. Cited from memory; Dennis Ritchie's own page about it was not reachable on 19 December 2026, so no quote is used.

## Heuristic weights and thresholds (no source claims these)

Every number below is a judgement chosen for this skill. The output labels the score as a heuristic and prints its formula.

| Setting | Value | Where |
|---|---|---|
| phrase weights | 1 to 5 per pattern; strong confessions ("here be dragons", "abandon all hope") 5, clear ones ("no idea why", "don't touch this", "forgive me") 4, common ones ("sorry", "WTF", profanity) 3, ambiguous ones ("this is fine.", "sigh", "hacky", "should never happen", "it's only temporary") 2, "ugly"/"terrible" 1 | `PATTERNS` |
| per category | only the strongest phrase in each category counts, so "sorry sorry sorry" is still 3 | `judge` |
| variety bonus | +1 per category beyond the first | `score_of` |
| shout bonus | +1 for `!!`, `?!` or an ALL-CAPS phrase of 4+ letters | `SHOUT`, `judge` |
| age bonus | +1 per full year since the line last changed, at most 5 | `AGE_CAP` |
| listed when | phrase points 3+, or phrase points 2+ and at least 2 full years old | `MIN_SCORE`, `OLD_WEAK` |
| comment run | consecutive comment lines are one comment, split every 12 lines so a long licence or doc block is not one giant confession | `MAX_BLOCK` |
| risky categories | warning, bewildered, hack, temporary | `RISKY`, `ACTIONS` |
| verdicts | 0, 1+, 5+, 15+, 40+ confessions; a joke scale | `VERDICTS` |

## Precision rules (from calibration)

The patterns were tuned on several private application repositories, where they found no false positives, and on public code with real human comments (a CPython standard library and a large `node_modules` tree), where the top hits were real confessions. The false positives found along the way are now tests with synthetic text:

- "better safe than sorry" and "sorry state" are idioms, not apologies.
- "magic" alone is not a confession (magic number, magic link, MagicMock, ImageMagick); only "black/dark/pure/deep/voodoo/arcane magic", "magic happens", "voodoo", "witchcraft", "sorcery" count.
- "we don't know how many ..." is a description; "don't know why", "no idea why" and "don't know how this works" count.
- "prayer" alone matched emoji names in a Unicode data table; only "I/we/let us/just pray", "praying" and "say a prayer" count.
- `\bshit` matched a romanised Japanese word; profanity patterns list exact suffixes instead of `\w*`.
- "temporary"/"temporarily" alone is usually literal ("temporary file", "temporarily changed the path"); only "this is / it's / only / just temporary" counts, and only when old or with company. Plain temporary-workaround markers belong to `tech-debt-receipt`.
- "this is fine" mid-sentence is literal; it counts only at the end of a sentence.
- Quoted text, code spans and URLs are removed from a comment before matching, so a comment that describes the UI copy `"Sorry, try again"` is not a confession.
- Lint directives (`eslint-disable`, `noqa`, `@ts-ignore`, `pylint:`) are not read at all.

## Not measured

Whether the confessed code is actually broken, test coverage, TODO and FIXME counts or age (`tech-debt-receipt`), function size and naming (`roast-my-code`), commit messages (`commit-roast`). The score ranks how desperate a comment sounds, not how risky the code is; the fix list in SKILL.md step 4 is where the code gets read.
