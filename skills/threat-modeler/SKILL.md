---
name: threat-modeler
description: Threat-models a feature or service before it ships: maps the attack surface from code, draws a trust-boundary data-flow diagram, ranks STRIDE threats. Use when asked for a threat model, STRIDE, security design review or what an attacker could do.
---

# Threat Modeler

Answer the four threat-modeling questions for one system, grounded in its code: what are we working on, what can go wrong, what are we going to do about it, and did we do a good enough job. The output is a `THREAT_MODEL.md` the team can act on and a checklist of abuse cases they can turn into tests.

## 1. Scope

Pin down what is being modelled, in one line, and get a yes: "The new patient-export endpoint and the worker that builds the CSV", or "the whole `billing` service". Then write down:

- **In scope:** the components, routes and data you will look at.
- **Out of scope:** what you won't (the identity provider itself, the cloud account, the mobile app). Say it now so nobody reads the model as covering it.
- **Assets:** what an attacker wants. Personal or health data, money movement, admin rights, API keys, availability during business hours.
- **Actors:** anonymous visitor, signed-in user, other tenant, admin, internal service, third-party webhook.

For a planned feature that has no code yet, read the spec or PR description and the code it will touch, and mark which parts of the model are assumed from the plan. If the user wants the plan itself questioned (scope, edge cases, acceptance criteria) rather than its security, that is `plan-griller`.

## 2. Map the attack surface

```bash
python3 scripts/map_surface.py .                     # text inventory, file:line for each item
python3 scripts/map_surface.py services/billing --json > .threat-model/surface.json   # one service only
python3 scripts/map_surface.py . --mermaid           # starter data-flow diagram
```

It lists HTTP routes (Express/Fastify/Koa, Next.js, NestJS, FastAPI/Flask/Django, ASP.NET controllers and minimal APIs, Spring, Go net/http, gin/echo/chi, Rails), GraphQL, WebSockets, queue and cron consumers, upload handlers, outbound HTTP calls, data stores, auth mechanisms, config sources and third-party SDKs. Env vars and connection strings appear by **name only**. Outbound URLs appear by host only, or as `dynamic URL` when the target isn't a literal (those are where SSRF lives). The script only reads files. Exit codes: `0` ok · `2` not a directory, nothing found, or an unreadable `--diff` file.

**Limits:** it is a regex inventory, not a call graph. It misses routes built at runtime, router prefixes from Flask blueprints or Django `include()`, and every language it doesn't parse. It never says whether a route enforces auth. Read the code for that. Open the entry points it found, follow one request end to end, and add what it missed by hand.

## 3. Draw the data-flow diagram

Start from the `--mermaid` output and make it true. Use one node per process, data store and external entity that matters for this scope, and label each arrow with what crosses it ("JWT + JSON body", "SQL", "S3 presigned PUT"). Draw a `subgraph` for every trust boundary: internet to app, app to database, app to third party, tenant to tenant, user to admin. Most threats sit on an arrow that crosses a boundary, so number the arrows (F1, F2...) to cite them later. Keep it to one diagram for the scope. If it needs more than about 15 nodes, the scope is too big, so split it.

## 4. STRIDE per element

Walk each element and each boundary-crossing flow through the six categories:

| | Threat | Property it breaks | Ask |
|---|---|---|---|
| S | Spoofing | authentication | Can someone act as another user, service or webhook sender? |
| T | Tampering | integrity | Can data be changed in transit, at rest, or in a request the server trusts (IDs, prices, roles)? |
| R | Repudiation | accounting (non-repudiation) | Could someone deny an action, and could you prove otherwise? Which actions are logged, with who and when? |
| I | Information disclosure | confidentiality | Can someone read data they shouldn't (other tenants, verbose errors, logs, backups, cache)? |
| D | Denial of service | availability | Can one caller exhaust CPU, memory, connections, queue depth, money (paid API calls) or storage? |
| E | Elevation of privilege | authorization | Can a user reach admin actions, another tenant's objects, or code execution? |

Keep only threats that apply to this system. Each one gets:

- **ID and target:** `T-03 · F2 (browser → /api/export)`.
- **Attack story:** two or three sentences an engineer can picture. "A signed-in clinic user changes `clinicId` in the export request and downloads another clinic's patients, because the handler trusts the body over the token."
- **Likelihood × impact:** each rated 1 to 3, with the product (1 to 9) as the rank. Say why in a phrase ("any signed-in user, one request" / "health data of every tenant"). Ranking by likelihood times impact follows the OWASP cheat sheet. The 1-to-3 scale is this skill's heuristic. If the team already uses a risk scale, use theirs.
- **Existing mitigation:** cite `file:line` of the code that stops it, or write **missing**. "Probably handled by the framework" doesn't count. Find the line or call it missing and say what you checked.
- **Fix:** the smallest change that closes it, and where it goes.

Rank by score, highest first. Be specific to the code. "Use input validation" is not a fix. "Take `clinicId` from the token claim in `ExportController.cs:41` and ignore the body field" is. Don't pad the model with every generic threat in a checklist. Five real threats beat thirty theoretical ones.

Related skills go deeper on single areas once the model points there. Use `env-secrets-guard` for leaked keys, `gh-actions-auditor` for CI workflows, `website-security-check` for headers and TLS on a live site, and `prompt-injection-scanner` for agent configs.

## 5. Write THREAT_MODEL.md and the abuse-case checklist

Fill in [references/threat-model-template.md](references/threat-model-template.md). Save it where the user says. Otherwise use `docs/security/threat-model-<scope>.md` if `docs/` exists, or `THREAT_MODEL.md` at the repo root. Save the `--json` surface next to it (for example `.threat-model/surface.json`) so step 6 has a baseline.

The checklist turns each threat with a missing or partial mitigation into an abuse case written as Given / When / Then. Each case names the threat ID and a test the team can write:

```
AC-03 (T-03): Given a user of clinic A with a valid token,
When they POST /api/export with clinicId of clinic B,
Then the response is 403 and no file is generated. Test: ExportTests.Rejects_cross_clinic_export
```

The model must state what was reviewed (paths, commit, date) and what wasn't (out-of-scope parts, languages the script can't parse, infrastructure, anything you only skimmed). **Never call the system "secure".** Say what the review found and what it didn't cover.

## 6. Re-run on change

When the feature changes or before each release, diff the surface against the saved baseline:

```bash
python3 scripts/map_surface.py services/billing --diff .threat-model/surface.json
```

Pass the same path the baseline was taken from. Items are keyed on file paths relative to it, so a different root shows everything as added and removed.

Items match on kind, method, name and file, and line moves are ignored. Every added route, upload handler, outbound call, data store or auth change needs a STRIDE pass. Update the model and its abuse cases, then save a fresh `--json` baseline. Removed items can retire their threats.

## Rules

- Read-only by default. Don't change code, config or infrastructure while modelling. Offer the fixes as a follow-up.
- Never print, copy or commit secret values. Refer to config by name. If you notice a live secret in the code, say where (`file:line`) without the value and point to `env-secrets-guard`.
- Cite `file:line` for every claimed mitigation, or say "missing". Don't guess.
- Label assumptions (planned features, infrastructure you can't see) as assumptions.
- Don't run attacks against live systems. Abuse cases are tests for the team's own test suite and environments.
- Don't commit the model without asking.
