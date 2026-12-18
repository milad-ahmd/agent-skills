# Sources

These are the sources behind each rule in `scripts/rls_audit.py` and each piece of advice in `SKILL.md`. Every URL below was fetched in December 2026. The Supabase advisor lints are documented on one page and addressed with `?lint=<id>`. `database-linter` and `database-advisors` serve the same content.

## Supabase

| Rule / advice | Source |
|---|---|
| `rls-disabled`: "Enable RLS on every table in an exposed schema". A table in an exposed schema without RLS "is readable and writable by any role with a grant on it". | Row Level Security: https://supabase.com/docs/guides/database/postgres/row-level-security · advisor lint `0013_rls_disabled_in_public`: https://supabase.com/docs/guides/database/database-advisors?lint=0013_rls_disabled_in_public |
| `policies-without-rls` | Advisor lint `0007_policy_exists_rls_disabled` (same page, `?lint=0007_policy_exists_rls_disabled`) |
| `rls-enabled-no-policy`: once RLS is on, "no data is accessible through the API when using a publishable key, until you create policies" | RLS guide above · advisor lint `0008_rls_enabled_no_policy` |
| `permissive-write-policy`, `public-read-policy`: always-true conditions such as `USING (true)` | Advisor lint `0024_permissive_rls_policy` |
| `user-metadata-in-policy`: `raw_user_meta_data` "can be updated by the authenticated user" and isn't a good place for authorization data. Use `raw_app_meta_data`. | RLS guide above · advisor lint `0015_rls_references_user_metadata` |
| `security-definer-view`: views bypass RLS by default because they're usually owned by `postgres`. On Postgres 15+ set `security_invoker = true`. On older versions, revoke access or move the view out of the exposed schema. | RLS guide above · advisor lint `0010_security_definer_view` |
| `auth-users-exposed` | Advisor lint `0002_auth_users_exposed` |
| `security-definer-search-path`: set `search_path = ''` and schema-qualify names, and don't create security definer functions in exposed schemas. Anon can call them through `/rest/v1/rpc/<name>`. | RLS guide above · advisor lints `0011_function_search_path_mutable` and `0028_anon_security_definer_function_executable` |
| `public-bucket`: "anyone with a file's public URL can download it", and Storage "skips access controls when it serves a file from a public bucket". Uploads, listing and deletes still need policies. | Storage buckets: https://supabase.com/docs/guides/storage/buckets/fundamentals · related advisor lint `0025_public_bucket_allows_listing` |
| `service-role-in-client`, `service-role-key-committed`: secret and service-role keys bypass every RLS policy. "Never put one in a browser, a shipped application, or source control." Publishable/anon keys are safe to expose. Rotate leaked keys. | API keys: https://supabase.com/docs/guides/api/api-keys |
| `(select auth.uid())` and `to authenticated` in fixes: the result is cached per statement, and naming the role keeps anon requests from evaluating the policy. A policy with no `to` applies to `public`, which includes `anon`. | RLS guide above |

## PostgreSQL

| Behaviour the script models | Source |
|---|---|
| No `TO` means `PUBLIC` (all roles). No `FOR` means `ALL`. Without `WITH CHECK`, `USING` is used for both. Permissive policies are OR-ed together and restrictive ones AND-ed, so a restrictive policy never grants access alone. | CREATE POLICY: https://www.postgresql.org/docs/current/sql-createpolicy.html |

## The incident class

| Claim | Source |
|---|---|
| CVE-2025-48757: "An insufficient database Row-Level Security policy in Lovable through 2025-04-15 allows remote unauthenticated attackers" to read or write arbitrary database tables of generated sites. The supplier disputes it, saying each customer is responsible for protecting its application's data. | NVD: https://nvd.nist.gov/vuln/detail/CVE-2025-48757 (the description was read through Tenable's copy, https://www.tenable.com/cve/CVE-2025-48757, because the NVD page renders client-side) |
| The researcher's write-up: Lovable apps query the database from the client with the public anon key and rely entirely on RLS, which was missing or insufficient. | Matt Palmer: https://mattpalmer.io/posts/CVE-2025-48757/ |

## Heuristics (this skill's own judgement, not a standard)

- Every severity, including critical for anon/public write access and medium for anon INSERT with `with check (true)`, because waitlists and contact forms often do that on purpose.
- Treating `auth.role() = 'authenticated'`, `auth.uid() is not null` and, on `storage.objects`, a bare `bucket_id = '…'` as "every row".
- The column-name list that raises `public-read-policy` to medium (email, phone, token, secret, password, address, birth, salary, card, iban, stripe…).
- The client/server file classification (directives, folder names, file names, and SPA vs SSR dependencies in the nearest `package.json`).
- Ignoring `iss: supabase-demo` JWTs, which are the Supabase CLI's local-development keys.
- Not treating `grant … to anon` as a finding on its own, since Supabase grants it by default and RLS is the control.
- Replay order: migration folders first, in file-name order, then the other `.sql` files in path order.
