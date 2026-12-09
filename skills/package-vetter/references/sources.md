# Sources

Every source below was fetched on 2026-12-10 while this skill was written. The thresholds at the end are heuristics chosen for this skill. No standard defines them.

## Registry APIs (the only hosts `vet.py` contacts)

- **npm registry API**: https://github.com/npm/registry/blob/main/docs/REGISTRY-API.md. `GET /{package}` returns the package metadata document ("packument").
- **npm package metadata format**: https://github.com/npm/registry/blob/main/docs/responses/package-metadata.md. It defines `time` (maps each version to its publish time, plus `created` and `modified`), `deprecated` (per version), `maintainers`, `_npmUser` ("the npm user who published this version"), `license` and `repository`. REGISTRY-API.md lists `scripts`, `repository` and `license` on each version object. The `gypfile` flag is not documented in either file; it is read on a best-effort basis, and its test uses a synthetic document. A probe on the same day showed that both `@slack%2fclient` and `@slack/client` return 200. `vet.py` sends the `%2F` form.
- **npm download counts API**: https://github.com/npm/registry/blob/main/docs/download-counts.md. `GET https://api.npmjs.org/downloads/point/last-week/{package}`; the docs show scoped names unencoded (`/last-month/@slack/client`).
- **PyPI JSON API**: https://docs.pypi.org/api/json/. `GET /pypi/<project>/json` returns `info` (`version`, `yanked`, `yanked_reason`, `project_urls`, `home_page`, `license`, `license_expression`, `classifiers`), `urls` (files of the latest release, with `packagetype` and `yanked`) and `releases` (marked deprecated in favour of the Index API, still served). The response has no owner list and no per-release uploader, so `single-maintainer` and the maintainer-change part of `new-version-burst` are npm-only.
- **PEP 503 name normalisation**: https://peps.python.org/pep-0503/. Normalise with `re.sub(r"[-_.]+", "-", name).lower()`. On PyPI, `Foo_Bar`, `foo-bar` and `foo.bar` are therefore the same project. A separator *variant* is not a typosquat there, but adding or dropping a separator (`pythondateutil`) is.
- **crates.io** is not supported. It was optional, and no sourced top-crates list was bundled.

## npm install-time code

- **npm scripts docs**: https://docs.npmjs.com/cli/v10/using-npm/scripts. `npm install` runs `preinstall`, `install` and `postinstall` of a package. If the package root has a `binding.gyp` and no `install` or `preinstall` script, npm runs `node-gyp rebuild` by default. That is why `gypfile: true` counts as an install script.
- **npm config, `ignore-scripts`**: https://docs.npmjs.com/cli/v10/using-npm/config. "If true, npm does not run scripts specified in package.json files."

## Bundled popular-name lists (`data/top-packages.json`)

- **npm**: `npm-high-impact@1.14.0`, `lib/top-download.js`, by Titus Wormer, MIT licence (https://github.com/wooorm/npm-high-impact). The list holds packages downloaded 1,000,000+ times a week, most downloaded first. Fetched from the jsDelivr mirror of the published package. The first 1000 names are the typosquat targets (`top`). Names 1001-5000 are `known`: they are never flagged themselves, but they are not used as targets.
- **PyPI**: "Top PyPI Packages" by Hugo van Kemenade, https://hugovk.dev/top-pypi-packages/top-pypi-packages.min.json. It is a monthly dump of the 15,000 most-downloaded projects over 30 days; this copy has `last_update` 2026-12-01. Names were PEP 503-normalised, then split into `top` (1000) and `known` (1001-5000) like the npm list. The repository shows no licence file; only the project names (factual data) are bundled, with attribution.
- Regenerate both lists from those URLs; do not hand-edit them. Both lists rank by downloads. On npm that favours deep transitive dependencies (`ansi-styles`, `ms`), so a few well-known direct dependencies (for example `moment`) fall outside the top 1000 and are not typosquat targets.

## Typosquatting, slopsquatting and package hallucination

- Ohm, Plate, Sykosch, Meier, *Backstabber's Knife Collection: A Review of Open Source Software Supply Chain Attacks* (2020), https://arxiv.org/abs/2005.09535. It collects 174 malicious packages from real attacks on npm, PyPI and RubyGems (2015-2019) and lays out attack trees, typosquatting among them.
- Spracklen, Wijewickrama, Sakib, Maiti, *We Have a Package for You! A Comprehensive Analysis of Package Hallucinations by Code Generating LLMs* (2024), https://arxiv.org/abs/2406.10279. Across 576,000 generated code samples, hallucinated packages averaged at least 5.2% for commercial models and 21.7% for open-source models. The study found 205,474 unique hallucinated names.
- Wikipedia, *Slopsquatting*, https://en.wikipedia.org/wiki/Slopsquatting, and Socket, *Slopsquatting: How AI Hallucinations Are Fueling a New Class of Supply Chain Attacks*, https://socket.dev/blog/slopsquatting-how-ai-hallucinations-are-fueling-a-new-class-of-supply-chain-attacks. Both say the term was coined by PSF Developer-in-Residence Seth Larson and popularised by Andrew Nesbitt. It means registering a package name that LLMs hallucinate, so that people who copy an AI's install command get the attacker's package.

## Heuristic thresholds (this skill's choices, not a standard)

| Threshold | Value | Why |
|---|---|---|
| typosquat, one edit | target name 4+ characters | `ms`/`ws`/`mz` are one edit apart and all legitimate |
| typosquat, two edits | target name 8+ characters, medium only | two edits on short names match too much |
| homoglyphs | `rn`→`m`, `vv`→`w`, `0`→`o`, `1`→`l`, `i`→`l` | ASCII lookalikes; registry names are ASCII |
| established (typosquat downgraded to low) | npm 50,000+ weekly downloads and first published 2+ years ago (downloads alone can be botted); PyPI first release 2+ years ago and 10+ releases | a long-lived, widely used lookalike is usually just a similar name (`preact`) |
| brand-new | first publish < 30 days | |
| new-version-burst | latest < 7 days and a different `_npmUser` than the previous version | |
| low-adoption | < 1000 npm downloads last week | |
| cache | 1 hour, 200 and 404 only | |

Measured on 2026-12-10, offline: the typosquat check flagged 28 of 2000 legitimate npm packages ranked 5001-7000 (1.4%) and 55 of 2000 PyPI projects ranked 5001-7000 (2.75%). Most were two-edit or short-name hits (`nuxt`/`next`, `simpy`/`sympy`). With the network on, the "established" rule downgrades such hits. With `--offline` they stay, so an offline typosquat hit needs a human look.
