---
name: supabase-rls-auditor
description: Audits Supabase row level security in migrations: tables without RLS, using (true) write policies, user_metadata trust, definer views, public buckets, service_role keys in browsers. Use when asked "is my Supabase app secure" or about anon key leaks.
---

# Supabase RLS Auditor

A Supabase app's browser talks to the database directly with the anon (publishable) key, which every visitor can read from the JavaScript bundle. Row level security is the only thing between that key and every row. This skill finds the places where it's missing or too loose, explains what someone with the anon key can do, and gives the exact SQL to fix each one.

This is the hole behind CVE-2025-48757: Lovable-generated apps whose missing or weak RLS let unauthenticated visitors read and write their databases with the public anon key. Apps built with any AI builder, or by hand, can have the same hole.

Scope: Supabase and plain Postgres RLS. Route-level auth in app code is `api-auth-auditor`'s job, generic leaked secrets belong to `env-secrets-guard`, Terraform/Kubernetes/Docker go to `iac-security-check`, and live headers/TLS to `website-security-check`. Firebase rules are out of scope.

## 1. Scan

```bash
python3 scripts/rls_audit.py .                        # text report, most severe first
python3 scripts/rls_audit.py . --md > rls-audit.md    # report for the PR or the user
python3 scripts/rls_audit.py . --json                 # for tooling
python3 scripts/rls_audit.py . --schemas public,api   # extra exposed schemas
python3 scripts/rls_audit.py . --fail-on high         # CI gate
```

Exit codes: `0` nothing at or above `--fail-on` (without `--fail-on` it always exits 0) · `1` findings at or above it · `2` no `.sql` or code files found. The script is stdlib-only, read-only and offline. It never connects to a database and never prints a full key.

**How it reads the project.** It reads every `.sql` file. Files in a `migrations/` folder are replayed first, in file-name (timestamp) order, then schema dumps and `seed.sql`. Only the **final state** is judged, so a later `alter table … enable row level security`, `drop policy`, `alter policy`, `alter view … set (security_invoker = on)`, `alter function … set search_path` or `drop table` changes the verdict. Its small SQL tokenizer handles `--` and nested `/* */` comments, `'…'` and `E'…'` strings, `"Quoted"` identifiers, `$tag$` dollar-quoted bodies, schema-qualified names and any letter case. Function bodies are opaque. DDL inside `DO $$ … $$` blocks is replayed.

Exposed schemas come from `[api] schemas` in `supabase/config.toml`, else `public`. `storage` and `graphql_public` are left out because Supabase manages them. `storage.objects` policies are still checked.

| Rule | Severity | Fires when |
|---|---|---|
| `rls-disabled` | critical (high if `anon` is revoked, low if `anon` and `authenticated` are, medium if a dynamic `DO` block may enable it) | a table in an exposed schema ends without `enable row level security` |
| `policies-without-rls` | critical | the table has policies, but RLS was never enabled, so none of them apply |
| `permissive-write-policy` | critical for anon/public UPDATE/DELETE/ALL, high for authenticated. INSERT is medium for anon, low for authenticated. | the row filter is `true`, `1=1`, `auth.role() = 'authenticated'`, `auth.uid() is not null`, or for `storage.objects` only `bucket_id = '…'` |
| `public-read-policy` | low (medium when columns look private: email, phone, token…) | a SELECT policy returns every row |
| `user-metadata-in-policy` | high | a policy reads `user_metadata` / `raw_user_meta_data`, which users edit themselves |
| `auth-users-exposed` | critical | a view in an exposed schema selects from `auth.users` without `security_invoker` |
| `security-definer-view` | high | a view without `security_invoker` reads a table that has RLS, so it bypasses those policies |
| `security-definer-search-path` | medium | a `security definer` function in an exposed schema has no `set search_path` in its header |
| `public-bucket` | medium | `storage.buckets` ends with `public = true` |
| `rls-enabled-no-policy` | info | RLS is on with no policies. The API returns nothing, which is fine for server-only tables. |
| `service-role-in-client` | critical (high for a bare env reference) | a `NEXT_PUBLIC_`/`VITE_`/`EXPO_PUBLIC_`… variable named like a service-role or secret key, or a hardcoded `service_role` JWT or `sb_secret_` key in browser or mobile code |
| `service-role-key-committed` | high | a hardcoded service-role key sits in server code, SQL or an example env file |

**Client vs server files.** A file counts as client code when it starts with `'use client'`, is a `.vue`/`.svelte`/`.html`/mobile (`.dart`, `.swift`, `.kt`) file, sits under `public/`, or sits under `src/`/`app/`/`components/` in a Vite, CRA or Expo project that has no SSR framework. A file counts as server code when it has `'use server'` or `import 'server-only'`, sits under `api/`, `server/`, `supabase/functions/`, `scripts/` and similar folders, or is named `route.ts`, `middleware.ts`, `*.server.ts`, `actions.ts`, or a config file. Anything else is unknown and only gets hardcoded-key checks. JWT payloads are base64-decoded without verification. `anon` keys are ignored, and so are the local-CLI demo keys (`iss: supabase-demo`).

**Precision notes.**
- Grants to `anon` are not findings on their own. Supabase grants `anon` and `authenticated` access to `public` tables by default, and `supabase db diff` writes `grant … to "anon"` for every table, so RLS is the real control. A `revoke … from anon` does lower `rls-disabled`. An explicit grant on a table without RLS is cited in that finding.
- `set search_path = public` counts as set, matching Supabase's own advisor. The fix suggests `''`.
- Tables made in the dashboard and never pulled into a migration or dump are invisible. Ask for `supabase db dump --schema public` (or `pg_dump --schema-only`) if `stats.tables` looks low.
- Dynamic SQL (`execute format('alter table %I enable row level security', …)`) can't be followed. Affected tables are reported as medium "maybe".

## 2. Triage with the user

Start with critical and high. For each one, read the migration lines and say in one sentence what an attacker can do: "anyone with the anon key can read every row of `profiles`, including emails", or "any signed-up user can delete every order". Then ask what only the user knows:

- Is the table meant to be public, like a product catalogue? Then `public-read-policy` is fine, and write policies should still be owner-scoped.
- Is the table only touched by server code using the service role? Then `rls-enabled-no-policy` is correct as it stands.
- Is the bucket meant for public assets like avatars, or for private uploads?
- Is the frontend code that references the service-role key really shipped to browsers?

Group the low and info findings into one line per rule with a count.

## 3. Fix (with the user's OK)

Each finding has a `fix` with the exact SQL. Adapt the owner column when it shows `<owner_column>`, and write the fixes as a **new migration** (`supabase migration new fix_rls`). Never edit migrations that have already been applied.

- **Enabling RLS on a live table blocks the browser until policies exist.** Add the owner-scoped policies in the same migration, then test the app's main flows.
- Use `(select auth.uid())` rather than bare `auth.uid()` in policies so Postgres evaluates it once per query, and name the role (`to authenticated`) so anon requests skip the check.
- Put authorization claims in `app_metadata` (only the service role can write it) or in a `user_roles` table. Never put them in `user_metadata`.
- For views on Postgres 15+, use `security_invoker = on`. On older versions, move the view to an unexposed schema or revoke it from `anon, authenticated`.
- For a service-role key in the client: **tell the user to rotate it first** (Dashboard → Project Settings → API Keys), because it's already in every visitor's bundle and in git history. Then move the privileged call to a server route, server action or Edge Function.

## 4. Optional live check (the user's own project only)

Static analysis can't see tables created in the dashboard. If the user wants proof, suggest they run this themselves against **their own** project with **their own** anon key. Never run it against a project they don't own:

```bash
export SUPABASE_URL=https://<project-ref>.supabase.co SUPABASE_ANON_KEY=<anon or publishable key>
curl -s "$SUPABASE_URL/rest/v1/profiles?select=*&limit=1" \
  -H "apikey: $SUPABASE_ANON_KEY" -H "Authorization: Bearer $SUPABASE_ANON_KEY"
```

A row in the response means anonymous visitors can read that table. `[]` does **not** prove RLS works, because the table may just be empty, and a 401 or 404 can mean the table isn't exposed. Only read with `limit=1`. Never send write requests (POST/PATCH/DELETE) to test, and never paste the returned row data into reports. The Supabase dashboard's Security Advisor runs the server-side versions of these lints and is worth checking too.

## 5. Re-run

Run the script again and show the before and after counts per severity. Add `--fail-on high` to CI so a new table without RLS fails the PR.

## Rules

- Authorized use only: audit projects the user owns or is allowed to test. The live check is for the user's own project and key.
- Read-only until the user approves a fix. Don't run `supabase db push`, don't apply migrations, don't commit or push.
- Never print, log or paste full keys or JWTs. Use the redacted form the script shows.
- Never present a clean run as "the app is secure". The scan can't see dashboard-only tables, dynamic SQL, function bodies or app logic, and it never tests anything live.
- Read the migration lines before reporting a finding, and treat `public-read-policy` and `public-bucket` as questions, not verdicts.
- See [references/sources.md](references/sources.md) for the docs behind each rule and for which thresholds are this skill's own heuristics.
