# Sources

Every entry in `DEPRECATED` in `scripts/stack_roast.py`, with the maintainers' own statement. Add a row here, with a source you have read, before adding an entry to the script. Popular opinion ("X is old", "everyone moved to Y") is not a source.

## Deprecated or in maintenance mode

| Ecosystem | Package | Status in the script | Source |
|---|---|---|---|
| npm | request | deprecated since 2020 | github.com/request/request README: "As of Feb 11th 2020, request is fully deprecated. No new changes are expected to land." Background: github.com/request/request/issues/3142 |
| npm | tslint | deprecated in 2019 in favour of typescript-eslint | github.com/palantir/tslint README: "TSLint is deprecated", pointing to the "Roadmap: TSLint → ESLint" issue and the typescript-eslint roadmap. The 2019 date comes from that roadmap issue (not re-read when this skill was written) |
| npm | node-sass | end of life, deprecated on npm | sass-lang.com/blog/node-sass-is-end-of-life (24 July 2024): "Node Sass is end-of-life" and the npm package "has been marked as deprecated". Replacement: `sass` (Dart Sass) |
| npm | moment | maintenance mode, not deprecated | momentjs.com/docs/#/-project-status/: "Moment.js is a legacy project in maintenance mode." The alternatives the script suggests (Day.js, date-fns, Luxon) are also listed in dependency-weigh-in's sources.md |
| PyPI | nose | unmaintained | nose.readthedocs.io/en/latest/: "Nose has been in maintenance mode for the past several years" and "will likely cease without a new person/team to take over maintainership"; "New projects should consider using Nose2, py.test, or just plain unittest/unittest2." |

The README quotes for request, tslint, node-sass, moment and nose were read on 9 December 2026. The two notes below were not re-checked then.

Notes for the fixes (unverified):

- pytest removed its nose compatibility layer in pytest 8.0 (deprecated in 7.2), so nose-style `setup`/`teardown` methods need porting. The script suggests pytest or nose2 for that reason.
- `fetch` is on by default from Node 18 (nodejs.org docs), which is why the request fix suggests it first.

## Not sourced, so not in the script

- The `same-job` table is a judgement about overlapping purpose, not a claim about quality. Two libraries in the same row can both be fine; the finding is that a project keeps both.
- The `kitchen-sink` threshold (over 100 direct dependencies in one manifest) is a heuristic and is labelled as one in the output.
- The verdict lines and penalties are a joke scale with a stated formula, not a measurement.
