# Sources and decisions

## The dictionary (`scripts/misspellings.tsv`)

The dictionary was written by hand for this skill. About 470 entries cover common English misspellings (for example `occured`, `seperate`, `accomodate`, `definately`) and misspellings typical of code (`lenght`, `widht`, `paramter`, `retreive`, `existant`, `funtion`, `retrun`). It is **not** copied from, or generated from, either list below. Both were used only as prior art: they show that a curated misspelling-to-correction list is a proven approach.

- **Wikipedia, "Lists of common misspellings"**: https://en.wikipedia.org/wiki/Wikipedia:Lists_of_common_misspellings (read on 23 December 2026). The page says the lists "are used to correct typographical errors throughout Wikipedia". They are split alphabetically, with separate pages for homophones and grammar, and a machine-readable version. The text is under CC BY-SA 4.0, which is one reason no entries were imported.
- **codespell**: https://github.com/codespell-project/codespell (read on 23 December 2026). Described as "check code for common misspellings". The script is GPL v2. Its `dictionary.txt` files "are derivative works of English Wikipedia" and are "released under the Creative Commons Attribution-Share-Alike License 3.0". This skill does not use, bundle or derive from codespell's dictionary. Use codespell when you want much higher recall with more noise.

Rules applied to every entry, checked by `test_tsv_integrity` and `test_known_risky_words_are_absent`:

- The misspelling is never a valid modern English word. Every key was checked against `/usr/share/dict/words` (Webster's Second International, shipped with macOS). That check removed `wether` (a real word). It also flagged `orignal`, `recommand`, `repositary` and `untill`, which are listed there only as archaic forms; they were kept because in code they are always typos.
- One obvious correction. Words with two plausible fixes are left out.
- No British/American variants (`colour`, `licence`, `cancelation`, `writeable`, `dependant`).
- No real spellings used by standards or APIs: `referer` is the HTTP header name, and `creat` is the POSIX system call.
- Keys are 4+ letters, and a key is never another entry's correction.
- A plain plural is derived: `recievers` uses `reciever`.

## Calibration

The script was run on several private application repositories and on public repositories: Mastodon, Ansible, pdf.js, Moment.js, Ghost, jQuery UI, Express, Flask and Vim. Every reported occurrence was read in context.

- Private repositories: almost no misspellings. The one hit was a real misspelled icon name exported by a third-party package. It led to the rule that names on a third-party import line are listed as "not yours" and not counted.
- Public repositories, final run: 72 occurrences reported, all real typos (for example `IntialStateRole`, `VISIBLITY_ICONS`, `exisitingSubscriptions`, `overriden` in comments, `occured` in an error message). Recall was checked with a plain dictionary grep: none of the misspellings the script missed were in prose.

False positives found along the way, each now a synthetic test:

- **Locale files in uncommon languages.** Mastodon's Interlingue, Interlingua, Ladino, Aragonese, Filipino, Scots and Taiwanese Hokkien files produced 116 hits (`autentication`, `adresses`, `previos` are correct or common there). i18n files whose name or folder is any 2-3 letter code other than `en` are now skipped, not only codes on a fixed list.
- **`teh`** is the name of an Arabic letter ("teh marbuta" in pdf.js tests and Vim's Arabic support). It was removed from the dictionary.
- **Vendored code** under `external/` (jQuery UI ships jQuery, QUnit and Globalize there). `external` is now a skipped folder.
- **Strings in test files** (test names, assert messages) were ranked as UI. They now rank as comments.

## Word splitting

- **Unicode Standard Annex #29, "Unicode Text Segmentation"**: https://www.unicode.org/reports/tr29/ (read on 23 December 2026). Section 4 says "Word boundaries are used in a number of different contexts", such as selection and whole-word search. The script uses a much simpler ASCII rule, because the dictionary is ASCII English: a word is a run of letters `[A-Za-z]+`. In names, the runs are split at camelCase humps (`getHTTPAdress` becomes `get`, `HTTP`, `Adress`), underscores, digits and dots.
- In prose, a camelCase or snake_case token is treated as a name, not a word, so a comment that mentions `recieveData` is never "fixed" into a name that does not exist.

## Heuristics (no source claims these)

| Setting | Value | Where |
|---|---|---|
| visibility | ui 4, docs 3, identifier 2, comment 1 | `WEIGHT` |
| ranking | highest visibility the word reaches, then count | `summarize` |
| headline count | each prose occurrence once; each misspelled name once | `summarize` |
| shortest dictionary part inside a name | 4 letters | `MIN_IDENT_PART` |
| "external" | the name sits on an import from a non-relative module (JS/TS), or from a Python module that is not in the repo | `external_source` |
| test file | path has `test/`, `tests/`, `spec/`, `__tests__/`, `e2e/`, or a name like `x.test.ts`, `x_spec.rb`, `test_x.py` | `TEST_FILE` |
| verdicts | 0, 1+, 10+, 30+, 100+ typos; a joke scale | `VERDICTS` |

## Git facts

**git ls-files**: https://git-scm.com/docs/git-ls-files. The script runs `git ls-files -co --exclude-standard -z` (tracked plus untracked files, minus the standard exclusions, NUL-separated), the same as `code-confessions`. If the list is empty, the folder is walked instead.

## Not measured

Grammar, homophones (`its`/`it's`, `then`/`than`), words outside the dictionary, non-English text, Vim script and other languages whose comment syntax the script does not know, `.txt` files and notebooks. The script does not check style: AI-sounding prose is `ai-slop-detector`, stale README claims are `readme-fact-check`, and vague names are `roast-my-code`.
