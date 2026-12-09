---
name: code-vuln-hunter
description: Hunts injectable code (SQL or command injection, eval, unsafe deserialization, SSRF, XSS, open redirect, TLS checks off) in Python, JS/TS, C#, Java, PHP and Go, with exploit and fix. Use when asked for a SAST scan or to block insecure code in CI.
---

# Code Vuln Hunter

Find the lines an attacker could inject into before they merge. For each one, say in a line how it gets exploited, and give the fix for that language and framework.

## 1. Run

```bash
python3 scripts/hunt.py                          # whole repo (or pass a path)
python3 scripts/hunt.py --diff origin/main       # only lines changed since the merge-base: the PR gate
python3 scripts/hunt.py --json                   # for tooling
python3 scripts/hunt.py --sarif > hunt.sarif     # SARIF 2.1.0 for GitHub code scanning
python3 scripts/hunt.py --fail-on medium         # exit 1 at or above this severity (default: high)
python3 scripts/hunt.py --all                    # also show low-confidence findings (hidden by default, count printed)
```

Exit codes: `0` nothing at or above `--fail-on` · `1` findings at or above it · `2` bad input (missing path, not a git repo, unknown base). The script needs only Python 3.9+ (stdlib) and is read-only: it never runs, imports or edits what it scans.

| Rule | Severity | Languages |
|---|---|---|
| `command-injection` | critical | `shell=True` / `os.system` with built strings, `exec(\`…${x}\`)`, `Process.Start`, `Runtime.exec`, PHP `system($x)`, Go `sh -c` |
| `code-injection` | critical | `eval`/`exec`, `new Function`, PHP `eval`/`assert` on variables |
| `sql-injection` | high | `execute(f"…")`, `+`, `%`, `.format`, template literals, `$"…"`, `Sprintf` into a query call. Also the two-step form `sql = "…" + id` then `Query(sql)` |
| `unsafe-deserialization` | high | `pickle`, `yaml.load` without `SafeLoader`, `BinaryFormatter`, `TypeNameHandling.All`, `ObjectInputStream`, PHP `unserialize` |
| `path-traversal`, `ssrf`, `ssti` | high | request data reaching `open()`/`send_file`/`fs.*`, `requests.get`/`fetch`/`axios`, `render_template_string` |
| `jwt-unverified`, `weak-password-hash`, `hardcoded-secret-key` | high | `verify_signature: False` / `'none'`, MD5/SHA-1 near a password, literal `SECRET_KEY` or session secret |
| `xss`, `open-redirect`, `insecure-random`, `cors-wildcard-credentials`, `tls-verify-disabled`, `debug-enabled`, `allowed-hosts-wildcard` | medium | `innerHTML`/`dangerouslySetInnerHTML`/`Markup()`, `redirect(req.query…)`, `Math.random()` for tokens, `origin:'*'` + credentials, `verify=False`/`rejectUnauthorized:false`/`InsecureSkipVerify`, `DEBUG=True`, `ALLOWED_HOSTS=['*']` |
| `insecure-cookie` | low | cookies set in code without `Secure`/`HttpOnly` |

**How it decides.** Python is parsed with `ast`. Inside one function it follows values from `request.args/form/json/…`, route parameters, `sys.argv` and `input()` through assignments to the sink, and resolves import aliases. Request data gives high confidence, route parameters medium, argv/input low. A sanitiser on the way (`int()`, `secure_filename`, `shlex.quote`, …) clears it. The other languages use regexes over the code with comments blanked out. For PHP SQL it also checks where each pasted variable was last assigned in the enclosing function. `$_GET`/`getQueryParams()` there means high confidence. A cast, an escape, a literal or a DB row value means low confidence. A function parameter stays medium, because the caller is unknown. **Confidence is a heuristic label**, not a measured rate. Low-confidence findings are left out of every output format and the `--fail-on` gate unless you pass `--all`; the run prints how many it hid. In a fresh random sample of 25 real findings, all 3 high-confidence ones were real vulnerabilities, while none of the 16 medium ones was exploitable as written (11 were risky patterns worth fixing, 5 false positives). So report high findings as vulnerabilities, and medium ones as patterns to check: trace the value to its source before calling one exploitable. Snippets are cut to 160 characters, and string literals that look like secrets are masked to their first 4 characters plus `****`.

## 2. Triage (before anyone fixes anything)

Read the code around every critical and high finding. Then put each one in one of three buckets and say why:

- **Exploitable**: untrusted input reaches the sink. Name the entry point: "`GET /items?sort=` → `ORDER BY {sort}`".
- **Pattern, not exploitable**: the built string only holds constants, allow-listed identifiers or already-validated ints. Usually still worth parameterising. Say what makes it safe.
- **False positive**: the match is wrong (a method named `eval`, vendored or minified code, a test fixture).

Never drop a finding silently. List the false positives with one-line reasons, and offer a suppression for each:

- Inline, on the line or the comment line above: `# vuln-hunter: ignore sql-injection table name comes from CATALOG`. The reason is required. Without one, the comment is ignored.
- By path in `.vuln-hunter-ignore` at the repo root: `static/vendor/* code-injection xss` (one glob, then optional rule ids).

The report always prints how many findings were suppressed, so suppressions stay visible.

## 3. Fix the top findings

Work from most to least severe, exploitable ones first. For each:

1. Make the **smallest diff** that uses the fix the finding prints: parameters, an argument list instead of a shell, `safe_load`, an allow-list. Don't refactor the module around it.
2. Add **one regression test** that sends the attack value (`' OR 1=1 --`, `; id`, `../../etc/passwd`, `http://169.254.169.254/`) and asserts it is treated as data: no extra rows, no second command, a 400, a refused host.
3. Show the diff and the test, and apply them only with the user's OK.

## 4. Re-run

Run the same command again and show the counts before and after. Anything still open should be a decision with a stated reason.

## 5. Gate PRs in CI (optional)

Copy `scripts/hunt.py` into the repo (for example `tools/hunt.py`) and add this workflow. Actions are pinned to commit SHAs, as `gh-actions-auditor` recommends. Those SHAs were resolved in December 2026, so re-resolve them before use (`gh api repos/OWNER/REPO/tags`), and never invent one.

```yaml
name: code-vuln-hunter
on:
  pull_request:
permissions:
  contents: read
jobs:
  hunt:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      security-events: write   # upload SARIF
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          fetch-depth: 0              # --diff needs the merge-base
          persist-credentials: false
      - name: Scan changed lines
        id: hunt
        env:
          BASE_REF: ${{ github.base_ref }}
        run: |
          set +e
          python3 tools/hunt.py --diff "origin/$BASE_REF" --sarif --fail-on high > vuln-hunter.sarif
          echo "code=$?" >> "$GITHUB_OUTPUT"
      - uses: github/codeql-action/upload-sarif@819595899d1cfe1cc8699600736abce75d59edb3 # v4.39.6
        if: always() && steps.hunt.outputs.code != '2'
        continue-on-error: true       # the Gate step decides pass/fail, not the upload
        with:
          sarif_file: vuln-hunter.sarif
          category: code-vuln-hunter
      - name: Gate
        if: steps.hunt.outputs.code != '0'
        run: exit 1
```

The SARIF upload runs even when the gate fails, and a failed upload (for example, code scanning not enabled for the repo) does not hide the gate result.

## Limits (say these out loud)

- **Pattern scanning misses logic flaws**: missing authorization checks, IDOR, broken multi-step flows, race conditions, business rules. A clean run is not a security review. For those, suggest `threat-modeler` (what can go wrong, by design) and `api-auth-auditor` (which routes lack auth or ownership checks).
- Python taint is per function and ignores statement order. It does not follow values across functions or files.
- Other languages are regex-based. The two-step SQL check uses the nearest earlier assignment of the same name in the file, not real scopes. A matching string literal (`'eval(x)'`) can trigger a rule, and an apostrophe in JSX text or a regex literal can confuse the comment blanker.
- Files over 1 MB, files with syntax errors or undecodable text, and minified JS (average line over 200 characters) are skipped. The run lists them.
- `--diff` compares the working tree to the merge-base. Untracked files are not included (`git add -N` them first).
- It does not cover dependencies (`dependency-doctor`), leaked keys (`env-secrets-guard`), workflow files (`gh-actions-auditor`) or a general code review (`pr-reviewer-pro`).

## Rules

- Never paste secret values. Keep the masked snippet the script prints.
- Never commit, push or edit code without the user's OK. Propose diffs first.
- Every dropped finding gets a written reason. Every fix gets a regression test.

Sources for every rule (CWE, OWASP Top 10 2021, OWASP Cheat Sheets, SARIF 2.1.0): `references/sources.md`.
