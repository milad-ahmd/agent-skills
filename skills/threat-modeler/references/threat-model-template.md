# Threat model: <scope>

Reviewed: <paths> at commit <sha>, <date>, by <who>. Surface baseline: `<path to surface.json>`.

## 1. Scope

- **What it is:** <one line>
- **In scope:** <components, routes, data>
- **Out of scope:** <and why>
- **Assets:** <what an attacker wants>
- **Actors:** <anonymous, user, other tenant, admin, internal service, webhook sender...>
- **Assumptions:** <anything taken from a plan or from infrastructure the review could not see>

## 2. Attack surface

Counts from `map_surface.py`: routes N · GraphQL N · WebSockets N · jobs N · uploads N · outbound calls N (dynamic URL N) · data stores N · auth mechanisms N · SDKs N.

Entry points that matter for this scope (method, path, `file:line`, who can call it):

| Entry point | Location | Caller | Auth seen in code |
|---|---|---|---|

## 3. Data-flow diagram

```mermaid
flowchart LR
  %% one subgraph per trust boundary; number the flows F1, F2...
```

| Flow | From → To | What crosses | Boundary |
|---|---|---|---|

## 4. Threats (STRIDE)

Ranked by likelihood (1-3) × impact (1-3).

| ID | STRIDE | Target | Attack story | L | I | Score | Existing mitigation | Fix |
|---|---|---|---|---|---|---|---|---|
| T-01 | | F? / element | | | | | `file:line` or **missing** | |

## 5. Abuse cases (security test checklist)

- [ ] **AC-01 (T-01):** Given <attacker position>, When <action>, Then <expected safe outcome>. Test: <name>

## 6. Not reviewed

<out-of-scope parts, unparsed languages, infrastructure, third-party internals, anything only skimmed>.
This model lists the threats found in the reviewed scope. It does not show that the system is secure.

## 7. Change log

| Date | Change | Surface diff | Threats added / retired |
|---|---|---|---|
