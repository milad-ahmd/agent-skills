# Sources

Every rule in `scripts/license_audit.py` that is a fact rather than a judgement, with the page it came from. All pages were fetched on 23 December 2026 through a web-fetch agent; quotes are verbatim from its fetch. Only the first 40 KB of the GNU license list was read.

## License ids and expressions

| Claim in the script | Source |
|---|---|
| License ids, and which are OSI-approved. `BSL-1.0` is "Boost Software License 1.0" (OSI approved). `BUSL-1.1` is "Business Source License 1.1" (not OSI). `Elastic-2.0` ("Elastic License 2.0") and `SSPL-1.0` ("Server Side Public License, v 1") are not OSI. Bare `AGPL-3.0` is deprecated in favour of `-only` / `-or-later` | SPDX License List, spdx.org/licenses/ (v3.29.0) |
| `Classpath-exception-2.0` and `LLVM-exception` are SPDX exception ids | spdx.org/licenses/exceptions-index.html |
| Precedence: "+ WITH AND OR", "where a lower order operator is applied before a higher order operator". Parentheses override it. `+` means "the current version of the license or any later version". "License expression operators (AND, OR and WITH) should be matched in a case-sensitive manner" (the script is lenient here on purpose; SKILL.md says so) | SPDX Specification v2.3.1, Annex D, spdx.github.io/spdx-spec/v2.3.1/SPDX-license-expressions/ |
| OSI list of approved licenses; it does not list BUSL-1.1, SSPL-1.0 or Elastic-2.0 | opensource.org/licenses |

## Ecosystem metadata

| Claim | Source |
|---|---|
| npm: single licenses use an SPDX identifier, several use "SPDX license expression syntax version 2.0". `"SEE LICENSE IN <filename>"` points to "a file named <filename> at the top level of the package". `"UNLICENSED"` is for when you "do not wish to grant others the right to use a private or unpublished package under any terms". License objects and the `licenses` array: "Those styles are now deprecated" | docs.npmjs.com/cli/v10/configuring-npm/package-json#license |
| Python: `License-Expression` "is specified to contain a text string that is a valid SPDX license expression". `License-File` is optional. The `License` field "is deprecated and replaced by the new License-Expression field", and license classifiers are deprecated too. That is why the script reads `License-Expression` first | PEP 639, peps.python.org/pep-0639/ ; core metadata spec, packaging.python.org/en/latest/specifications/core-metadata/#license-expression ("Added in version 2.4") |
| Cargo: crates.io "interprets the license field as an SPDX 2.3 license expression". "Previously multiple licenses could be separated with a /, but that usage is deprecated" (the script reads `/` as OR) | doc.rust-lang.org/cargo/reference/manifest.html#the-license-and-license-file-fields |
| Go: "An // indirect comment indicates that no package from the required module is directly imported". From go 1.17, go.mod lists every module that provides "any package transitively imported by a package or test in the main module" (so go.sum is only needed for older go.mod files) | go.dev/ref/mod#go-mod-file-require |
| Go module cache: "Capital letters in module paths and versions are escaped using exclamation points (Azure is escaped as !azure)" | go.dev/ref/mod#module-cache |

## Compatibility and obligations (the severity table)

| Claim | Source |
|---|---|
| Apache-2.0 "is not compatible with GPL version 2" and is "compatible with version 3 of the GNU GPL". Expat (MIT) is "compatible with the GNU GPL" | GNU license list, gnu.org/licenses/license-list.html |
| AGPL: "your server must also allow them to download the source code corresponding to the modified version". The license list describes it as letting "users who interact with the licensed software over a network to receive the source" | gnu.org/licenses/why-affero-gpl.html ; gnu.org/licenses/license-list.html |
| LGPL static linking: "you must also provide your application in an object (not necessarily source) format". Dynamic linking to a library already on the user's machine: "you need not convey the library's source" | GNU GPL FAQ, gnu.org/licenses/gpl-faq.html#LGPLStaticVsDynamic |
| Apache-2.0 §4(d): derivative works "must include a readable copy of the attribution notices contained within such NOTICE file" (why `--notice` copies upstream NOTICE files) | apache.org/licenses/LICENSE-2.0 |
| SSPL: "section 13, which makes clear the condition to offering MongoDB as a service". "The SSPL has not been approved by the OSI" | mongodb.com/legal/licensing/server-side-public-license/faq |
| Elastic License 2.0: "You may not provide the software to third parties as a hosted or managed service" | elastic.co/licensing/elastic-license |
| Business Source License 1.1 grants the right to "make non-production use of the Licensed Work", and the terms change on the Change Date ("or the fourth anniversary of the first publicly available distribution") | mariadb.com/bsl11/ |
| Plain-language comparison of permissions and conditions, for explaining a finding to a non-lawyer | choosealicense.com/licenses/ |

## Judgements, not sourced facts

- `OR` keeps the most permissive choice and `AND` the strictest. This is the usual reading of a choice of licenses versus licenses that all apply; the spec wording for it was not captured.
- The deprecated npm `licenses` array is read as OR (alternatives), following how old packages used it for dual licensing. The npm docs only say the style is deprecated.
- Several license files or several classifiers in one package are read as AND, to stay on the strict side.
- The severity matrix (which category is high for which model) is this skill's reading of the sources above, not a legal rule. It is meant to rank what a human should look at first.
- Dev-only downgrades assume dev tools are neither shipped nor served. That holds for typical builds, but not if a dev dependency ends up in the bundle.
- Text fingerprints are short phrase checks written for this skill. They are not the SPDX matching guidelines or a license scanner, and the output labels them (`LICENSE text`, `README text`, `METADATA License text`) so they can be spot-checked.
- The free-text alias and classifier tables come from spellings seen in real package metadata.
