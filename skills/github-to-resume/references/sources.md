# Sources

Where each rule and default in `scripts/evidence.py` and `SKILL.md` comes from. Heuristics are labelled as heuristics. Add a row here before changing one.

## The XYZ bullet form

| Claim | Source |
|---|---|
| "Accomplished [X] as measured by [Y], by doing [Z]" is attributed to Laszlo Bock, then Google's head of People Operations, from a 2014 LinkedIn post, "My Personal Formula for a Winning Resume" | The LinkedIn post itself could not be fetched (the URL found returned 404). Not verified at the original. |
| Bock's wording quoted as "accomplished X by doing Y as measured by Z" | GovExec, "Advice for Job-switchers and Newbies from Google's Hiring Chief", 30 April 2015: [govexec.com](https://www.govexec.com/management/2015/04/advice-job-switchers-and-newbies-googles-hiring-chief/111508/) |

The order of the three clauses differs between sources: the GovExec page above uses "by doing Y as measured by Z". The skill's wording, "as measured by [Y], by doing [Z]", is the one repeated by many career sites, but it was not verified against Bock's original post. The three parts mean the same in either order.

## GitHub REST API

| Use in the script | Source |
|---|---|
| `GET /users/{username}/repos`, `type=owner`, `per_page` max 100 | [List repositories for a user](https://docs.github.com/en/rest/repos/repos#list-repositories-for-a-user) |
| `GET /repos/{owner}/{repo}/releases`, `per_page` max 100. Published releases are public; drafts are visible only with push access, and the script skips them | [Releases](https://docs.github.com/en/rest/releases/releases) |
| `GET /search/issues`. Search allows 10 requests a minute unauthenticated and 30 authenticated, and returns up to 1,000 results per search | [Search](https://docs.github.com/en/rest/search/search) |
| Qualifiers `type:pr`, `author:USER`, `is:merged`, `is:public`, and `-` to exclude a qualifier | [Searching issues and pull requests](https://docs.github.com/en/search-github/searching-on-github/searching-issues-and-pull-requests) |

`-user:USER` is built from two documented rules: the `user:` qualifier and the minus sign for exclusion. The docs page gives no `-user:` example, so this combination was not verified there. `is:public` keeps private repos out when `GITHUB_TOKEN` can see them. The script reads one page of up to 100 search results, so `listed` can be lower than `total`.

## Commit types

| Rule | Source |
|---|---|
| `<type>[optional scope]: <description>`, with `feat` and `fix` defined by the spec and `build`, `chore`, `ci`, `docs`, `style`, `refactor`, `perf`, `test` as common extra types | [Conventional Commits 1.0.0](https://www.conventionalcommits.org/en/v1.0.0/) |
| Mapping a non-conventional subject's first word (for example "Add", "Fixed", "Optimize") to a type | Heuristic. The table is `FIRST_WORD` in the script. |

## Heuristics (not sourced)

- **Duplicate repos**: two repos with the same root commits count once (a second clone, but also a fork or a copy made from a template). The skip is printed to stderr with both paths and counted in `scope.skipped_as_duplicate`. A repo is marked seen only after it produced evidence, so an earlier copy without the user's commits never hides a later one.
- **Python dependencies**: from `requirements*.txt` the first name on each line; from `pyproject.toml`, `Pipfile`, `setup.py` and `setup.cfg` a quoted requirement (`"fastapi>=0.110"`) or a table key (`django = "*"`). Prose in a description is not read as a dependency, but a project named like a library can still match.
- **Ownership** is the user's commit count divided by all non-merge commits in the same refs and the same `--since` window. A count of commits, not of code or effort.
- **Languages** are counted by lines changed per file extension. Markdown, JSON, YAML, TOML and XML count toward lines but not as languages. The exclusion lists (lockfiles, vendored and build directories, minified and generated files) are copied from `skills/dev-wrapped`.
- **Moved files**: with rename detection off, a move shows as delete plus create. A created file whose file name was deleted in the same commit counts as a move. Its lines and its "file added" are left out. This can miss renames and can misread an unrelated file with the same name.
- **Test files** match `TEST_PATH`: `tests/`, `__tests__/`, `spec/`, `e2e/` folders, `test_*.py`, `*_test.py`, `*_test.go`, `*.test.js|ts`, `*.spec.js|ts`, `*Test.java|kt|cs`, `*_spec.rb` and `*Tests.swift`.
- **CI added**: a file the user created that matches a CI path (`.github/workflows/*.yml`, `.gitlab-ci.yml`, `.circleci/config.yml`, `Jenkinsfile` and others in `FILES`).
- **Tools** come from manifests and config files tracked at HEAD and read from the working tree. Manifests under `fixtures/`, `testdata/` or `examples/` are skipped. A Kubernetes manifest is a YAML file with a top-level `apiVersion:` and a `kind:` such as `Deployment`. "Your commits touching" counts the user's commits that changed one of the files where the tool was found. It is a sign of hands-on work, not proof of skill.
- **Notable commits** are the user's five largest commits by lines changed whose type is `feat` or `perf`, or whose subject contains a word such as add, implement, migrate, optimize, introduce, rewrite or integrate. Fixes, docs, tests and chores are left out.
- **Skills ranking** sorts by the number of repos where the user's own commits show the skill, then by commits, then by lines.
