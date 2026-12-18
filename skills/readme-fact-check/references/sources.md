# Sources

Every outside rule `scripts/fact_check.py` relies on, and where it comes from. All pages were read on 19 December 2026. Add a row here before adding a check to the script.

## Package scripts (npm, pnpm, yarn)

npm Docs, "npm-run-script": https://docs.npmjs.com/cli/v10/commands/npm-run-script

- "This runs an arbitrary command from a package's `"scripts"` object." A `npm run x` whose name is missing from every `package.json` is therefore a command that fails.
- "Use `--` to pass `-`-prefixed flags and options which would otherwise be parsed by npm." Flags after `--` belong to the script, so the flags check stops at `--`.
- `-w` / `--workspace` runs the command in a workspace: the script is looked up in every `package.json` in the repo, not only the root one.

npm Docs, "npm-start": https://docs.npmjs.com/cli/v10/commands/npm-start

- "If the "scripts" object does not define a "start" property, npm will run `node server.js`." So `npm start` with no start script is not a lie when `server.js` exists.

pnpm Docs, "pnpm run": https://pnpm.io/cli/run

- "`pnpm watch` is a shorthand for `pnpm run watch`" and "the shorthand works only for scripts whose name is not a pnpm command." Built-in commands (`install`, `add`, `dlx`, `exec`, ...) are skipped.
- Installed packages can be called by name, so a bare `pnpm x` or `yarn x` may run a binary from `node_modules/.bin`. That is why an implicit `pnpm x` / `yarn x` is medium confidence, and names that are dependencies are skipped.
- With `-r`, "if a package doesn't have the command, it is skipped", so a recursive run of a missing script is medium, not high.

## Lockfile and package manager

Corepack README: https://github.com/nodejs/corepack#readme

- "Set your package's manager with the `packageManager` field in `package.json`." "Permitted values for the package manager are `yarn`, `npm`, and `pnpm`." The script treats that field like a lockfile when it names the manager.
- Which lockfile belongs to which manager (`package-lock.json` npm, `pnpm-lock.yaml` pnpm, `yarn.lock` yarn, `bun.lock`/`bun.lockb` bun) is each tool's file name. The rule "an install with another manager ignores the pinned versions" follows from each lockfile being read only by its own manager. The check fires only when there is exactly one manager signal and the docs install with exactly one other manager.

## Make targets

GNU make manual, "Rule Syntax": https://www.gnu.org/software/make/manual/html_node/Rule-Syntax.html

- The general form is `targets : prerequisites`, and "the targets are file names, separated by spaces." The script reads targets with that pattern. It does not expand variables, `include`d makefiles or `%` pattern rules, so a missing target in such a Makefile is medium confidence.

## Runtime versions

npm Docs, "package.json", engines: https://docs.npmjs.com/cli/v10/configuring-npm/package-json#engines

- "You can specify the version of node that your stuff works on." A README minimum below `engines.node` contradicts the declared minimum.
- The field "is advisory only" unless `engine-strict` is set. The finding is about the docs disagreeing with the repo, not about installs failing.

Python Packaging User Guide, "pyproject.toml specification", requires-python: https://packaging.python.org/en/latest/specifications/pyproject-toml/#requires-python

- `requires-python` is "The Python version requirements of the project." It is read the same way as `engines.node`. Poetry's `python = "^3.10"` dependency and setup.py `python_requires` are read as the same fact.

`.nvmrc`, `.node-version`, `.python-version`, `.tool-versions` and `runtime.txt` are pins, not minimums. A pin that differs from an exact README version is medium confidence, because a pin is a dev choice.

## Environment variables

The Twelve-Factor App, "III. Config": https://12factor.net/config

- "The twelve-factor app stores config in environment variables." and "Env vars are easy to change between deploys without changing any code." Every env var the code reads is configuration a user must know about, so a var with no mention in any doc, `.env` example or compose file is reported. It is one aggregated medium finding: a gap in the docs, not a false statement.
- The reverse (documented, read by nothing) is medium only when a doc shows `NAME=value` and no code or config file contains the name in any letter case, also through a settings prefix such as pydantic's `env_prefix`. Libraries read some variables implicitly, which is why the script never rates this high.

## CI badges

GitHub Docs, "Adding a workflow status badge": https://docs.github.com/en/actions/how-tos/monitor-workflows/add-a-status-badge

- The badge URL is `https://github.com/OWNER/REPOSITORY/actions/workflows/WORKFLOW-FILE/badge.svg`. The script checks that `WORKFLOW-FILE` exists in `.github/workflows/` when `OWNER/REPOSITORY` is this repo's `origin` remote. The badge image itself is never fetched.

## Docs drift

Write the Docs, "Docs as Code": https://www.writethedocs.org/guide/docs-as-code/

- Docs as Code "refers to a philosophy that you should be writing documentation with the same tools as code", including automated tests. This script is such a test: it checks the docs against the code the way CI checks the code.

Diátaxis: https://diataxis.fr/

- "Diátaxis is a way of thinking about and doing documentation." It separates tutorials, how-to guides, reference and explanation. Reference material (commands, flags, env vars, versions, ports) is the part a script can verify, so that is all this skill checks. Prose about behaviour is listed under "not checked".

## Heuristics (no source claims these)

| Setting | Value | Where |
|---|---|---|
| confidence weights in the score | high 1, medium 0.6, low 0.25 | `CONF` |
| fixed cost per finding | high 5, medium 2, low 0, at most 50 | `SCORE_FIXED`, `SCORE_FIXED_CAP` |
| platform env vars never reported | `NODE_ENV`, `PATH`, `PORT`, CI and hosting variables ... | `PLATFORM_ENV`, `PLATFORM_PREFIX` |
| ports never reported | well-known service ports (Postgres, Redis, ...) | `SERVICE_PORTS` |
| framework default ports | Vite 5173, Next.js 3000, Django 8000 ... | `FRAMEWORK_PORTS` |
| folders treated as build output | dist, build, out, release, target ... | `GENERATED` |
| close-match fixes | `difflib` ratio 0.75 or more | `check_pm`, `check_make` |
