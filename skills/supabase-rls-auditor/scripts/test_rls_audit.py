#!/usr/bin/env python3
"""Tests for rls_audit.py (stdlib unittest, offline, synthetic fixtures only).

Run: python3 -m unittest discover -s skills/supabase-rls-auditor/scripts
JWTs and secret keys are assembled at runtime so no file in this skill holds a key-shaped literal.
"""
import base64
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from rls_audit import allows_all, audit, classify, jwt_role, statements, tokenize  # noqa: E402

SCRIPT = os.path.join(HERE, "rls_audit.py")
FAKE_SIG = "Zq8vR2mK7pL4" * 3


def b64(obj):
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")


def make_jwt(role, iss="supabase"):
    return ".".join([b64({"alg": "HS256", "typ": "JWT"}), b64({"iss": iss, "ref": "abcdefghijklmnop", "role": role,
                                                              "iat": 1700000000, "exp": 2000000000}), FAKE_SIG])


SB_SECRET = "sb_" + "secret_" + "Q" * 24


def run(files, schemas=None):
    with tempfile.TemporaryDirectory() as t:
        for name, text in files.items():
            p = os.path.join(t, name)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as f:
                f.write(text)
        found, _ = audit(t, schemas)
        return found


def mig(*sqls):
    return {f"supabase/migrations/2024010100000{i}_m.sql": s for i, s in enumerate(sqls)}


def rules(files, schemas=None):
    return [(f["rule"], f["severity"]) for f in run(files, schemas)]


def rule_set(files, schemas=None):
    return {r for r, _ in rules(files, schemas)}


def cli(files, *args):
    with tempfile.TemporaryDirectory() as t:
        for name, text in files.items():
            p = os.path.join(t, name)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as f:
                f.write(text)
        r = subprocess.run([sys.executable, SCRIPT, t, *args], capture_output=True, text=True)
        return r.returncode, r.stdout


T = "create table public.notes (id bigint primary key, user_id uuid references auth.users, body text);\n"
ON = "alter table public.notes enable row level security;\n"


class Tokenizer(unittest.TestCase):
    def test_comments_are_dropped(self):
        toks = tokenize("-- alter table x enable row level security\n/* outer /* nested */ still */ select 1")
        self.assertEqual([t.val for t in toks], ["select", "1"])

    def test_dollar_quoted_body_is_one_token_and_not_split(self):
        toks = tokenize("create function f() returns void as $body$ begin; perform 1; end $body$ language plpgsql; select 2")
        self.assertEqual(len(list(statements(toks))), 2)
        self.assertTrue(any(t.kind == "dollar" and "perform 1;" in t.val for t in toks))

    def test_positional_parameter_is_not_a_dollar_quote(self):
        toks = tokenize("select $1 + $2; select 3")
        self.assertEqual(len(list(statements(toks))), 2)

    def test_strings_and_escape_strings(self):
        toks = tokenize("select 'it''s; fine', E'a\\'b;c'; select 1")
        self.assertEqual([t.val for t in toks if t.kind == "str"], ["it's; fine", "a\\'b;c"])
        self.assertEqual(len(list(statements(toks))), 2)

    def test_quoted_identifier_keeps_case_and_words_fold(self):
        toks = tokenize('CREATE TABLE "Public"."MyTable"')
        self.assertEqual([(t.kind, t.val) for t in toks if t.kind != "op"],
                         [("word", "create"), ("word", "table"), ("qident", "Public"), ("qident", "MyTable")])


class RlsDisabled(unittest.TestCase):
    def test_table_without_rls_is_critical(self):
        self.assertIn(("rls-disabled", "critical"), rules(mig(T)))

    def test_enabled_in_later_migration_clears_it(self):
        self.assertNotIn("rls-disabled", rule_set(mig(T, ON)))

    def test_disabled_again_later_is_flagged(self):
        self.assertIn("rls-disabled", rule_set(mig(T, ON, "alter table public.notes disable row level security;")))

    def test_migrations_replay_in_filename_order_not_walk_order(self):
        files = {"supabase/migrations/20240201_b.sql": ON, "supabase/migrations/20240101_a.sql": T}
        self.assertNotIn("rls-disabled", rule_set(files))

    def test_case_and_quoting_and_only_if_exists(self):
        self.assertNotIn("rls-disabled", rule_set(mig('CREATE TABLE "public"."notes" (id int);',
                                                      "ALTER TABLE IF EXISTS ONLY Public.Notes ENABLE ROW LEVEL SECURITY;")))

    def test_quoted_mixed_case_is_a_different_table(self):
        self.assertIn("rls-disabled", rule_set(mig('create table "Notes" (id int);', "alter table notes enable row level security;")))

    def test_unqualified_name_uses_search_path(self):
        files = mig("set search_path = app;\ncreate table notes (id int);")
        self.assertNotIn("rls-disabled", rule_set(files))
        self.assertIn("rls-disabled", rule_set(files, ["app"]))

    def test_non_exposed_schema_ignored(self):
        self.assertEqual(rules(mig("create table private.secrets (id int);")), [])

    def test_rename_carries_state(self):
        self.assertNotIn("rls-disabled", rule_set(mig(T + ON, "alter table public.notes rename to memos;")))

    def test_drop_table_removes_it(self):
        self.assertEqual(rules(mig(T, "drop table if exists public.other, public.notes cascade;")), [])

    def test_temp_table_ignored(self):
        self.assertEqual(rules(mig("create temp table scratch (id int);")), [])

    def test_keyword_in_comment_or_string_does_not_count(self):
        files = mig(T + "-- alter table public.notes enable row level security;\n"
                        "select 'alter table public.notes enable row level security';")
        self.assertIn("rls-disabled", rule_set(files))

    def test_statement_inside_function_body_does_not_count(self):
        files = mig(T + "create function f() returns void language plpgsql as $$ begin "
                        "alter table public.notes enable row level security; end $$;")
        self.assertIn("rls-disabled", rule_set(files))

    def test_do_block_ddl_is_replayed(self):
        files = mig(T + "do $$ begin if true then alter table public.notes enable row level security; end if; end $$;")
        self.assertNotIn("rls-disabled", rule_set(files))

    def test_do_block_dynamic_enable_is_medium(self):
        files = mig(T + "do $$ declare r record; begin for r in select tablename from pg_tables loop "
                        "execute format('alter table %I enable row level security', r.tablename); end loop; end $$;")
        self.assertIn(("rls-disabled", "medium"), rules(files))

    def test_revokes_lower_severity(self):
        self.assertIn(("rls-disabled", "high"), rules(mig(T, "revoke all on public.notes from anon;")))
        self.assertIn(("rls-disabled", "low"), rules(mig(T, "revoke all on table public.notes from anon, authenticated;")))
        self.assertIn(("rls-disabled", "critical"),
                      rules(mig(T, "revoke all on public.notes from anon;", "grant select on public.notes to anon;")))

    def test_explicit_grant_is_cited(self):
        f = [x for x in run(mig(T, 'grant all on table "public"."notes" to "anon";')) if x["rule"] == "rls-disabled"][0]
        self.assertIn("explicitly granted to anon", f["why"])

    def test_grant_on_rls_table_is_not_a_finding(self):
        self.assertNotIn("rls-disabled", rule_set(mig(T + ON, "grant all on public.notes to anon;")))

    def test_policies_without_rls(self):
        files = mig(T, "create policy p on public.notes for select using (user_id = auth.uid());")
        self.assertEqual(rules(files), [("policies-without-rls", "critical")])

    def test_schema_dump_after_migrations_does_not_duplicate(self):
        files = mig(T + ON)
        files["supabase/schema.sql"] = "create table if not exists public.notes (id int);\n" + ON
        self.assertEqual(rule_set(files), {"rls-enabled-no-policy"})

    def test_fix_uses_owner_column(self):
        f = run(mig(T))[0]
        self.assertIn("alter table public.notes enable row level security;", f["fix"])
        self.assertIn("= user_id", f["fix"])


class Policies(unittest.TestCase):
    def go(self, policy, extra=""):
        return rules(mig(T + ON + extra, policy))

    def test_no_policy_is_info(self):
        self.assertEqual(rules(mig(T + ON)), [("rls-enabled-no-policy", "info")])

    def test_owner_scoped_policies_are_clean(self):
        self.assertEqual(self.go("create policy own on public.notes for all to authenticated using ((select auth.uid()) = user_id) "
                                 "with check ((select auth.uid()) = user_id);"), [])

    def test_update_true_for_authenticated_is_high(self):
        self.assertEqual(self.go("create policy u on public.notes for update to authenticated using (true);"),
                         [("permissive-write-policy", "high")])

    def test_no_to_clause_means_public_so_critical(self):
        self.assertEqual(self.go("create policy d on public.notes for delete using (true);"),
                         [("permissive-write-policy", "critical")])

    def test_no_for_clause_means_all(self):
        self.assertEqual(self.go("CREATE POLICY a ON notes TO anon USING ((TRUE));"), [("permissive-write-policy", "critical")])

    def test_insert_with_check_true_anon_is_medium(self):
        self.assertEqual(self.go("create policy i on notes for insert to anon with check (true);"),
                         [("permissive-write-policy", "medium")])

    def test_any_signed_in_user_expressions(self):
        for e in ("auth.role() = 'authenticated'", "(select auth.uid()) IS NOT NULL"):
            with self.subTest(e=e):
                self.assertEqual(self.go(f"create policy u on notes for update using ({e});"),
                                 [("permissive-write-policy", "high")])

    def test_restrictive_and_service_role_ignored(self):
        self.assertEqual(self.go("create policy r on notes as restrictive for delete using (true);"), [])
        self.assertEqual(self.go("create policy s on notes for all to service_role using (true);"), [])

    def test_drop_policy_later_clears(self):
        self.assertEqual(rules(mig(T + ON + "create policy own on notes for select using (auth.uid() = user_id);",
                                   "create policy d on notes for delete using (true);", "drop policy if exists d on public.notes;")), [])

    def test_alter_policy_later_clears(self):
        self.assertEqual(rules(mig(T + ON, "create policy u on notes for update using (true);",
                                   "alter policy u on notes using (auth.uid() = user_id);")), [])

    def test_select_true_is_low_unless_sensitive(self):
        self.assertEqual(self.go("create policy r on notes for select using (true);"), [("public-read-policy", "low")])
        sens = rules(mig("create table public.profiles (id uuid, email text);\nalter table profiles enable row level security;",
                         "create policy r on profiles for select using (true);"))
        self.assertEqual(sens, [("public-read-policy", "medium")])

    def test_user_metadata(self):
        out = self.go("create policy m on notes for select to authenticated using "
                      "((auth.jwt() -> 'user_metadata' ->> 'role') = 'admin');")
        self.assertEqual(out, [("user-metadata-in-policy", "high")])
        self.assertEqual(self.go("create policy m on notes for select to authenticated using "
                                 "((auth.jwt() -> 'app_metadata' ->> 'role') = 'admin');"), [])

    def test_storage_bucket_only_check_is_open(self):
        out = rules(mig("create policy up on storage.objects for insert to public with check (bucket_id = 'docs');"))
        self.assertEqual(out, [("permissive-write-policy", "medium")])
        self.assertEqual(rules(mig("create policy up on storage.objects for insert to authenticated with check "
                                   "(bucket_id = 'docs' and (storage.foldername(name))[1] = auth.uid()::text);")), [])

    def test_allows_all(self):
        self.assertEqual(allows_all(" ( TRUE ) ", ("public", "t")), "all")
        self.assertEqual(allows_all("1 = 1", ("public", "t")), "all")
        self.assertIsNone(allows_all("auth.uid() = user_id", ("public", "t")))


class FunctionsViewsBuckets(unittest.TestCase):
    F = "create or replace function public.is_admin(uid uuid) returns boolean language sql security definer {sp} as $$ select true $$;"

    def test_security_definer_without_search_path(self):
        self.assertEqual(rules(mig(self.F.format(sp=""))), [("security-definer-search-path", "medium")])

    def test_with_search_path_is_clean(self):
        self.assertEqual(rules(mig(self.F.format(sp="set search_path = ''"))), [])

    def test_search_path_inside_body_does_not_count(self):
        sql = ("create function public.f() returns void language plpgsql security definer as $$ begin "
               "set search_path = ''; end $$;")
        self.assertIn("security-definer-search-path", rule_set(mig(sql)))

    def test_alter_function_later_fixes(self):
        self.assertEqual(rules(mig(self.F.format(sp=""), "alter function public.is_admin(uuid) set search_path = '';")), [])

    def test_invoker_and_private_schema_clean(self):
        self.assertEqual(rules(mig("create function public.f() returns int language sql security invoker as $$ select 1 $$;")), [])
        self.assertEqual(rules(mig("create function private.f() returns int language sql security definer as $$ select 1 $$;")), [])

    V = T + ON + "create policy own on notes for select using (auth.uid() = user_id);\n"

    def test_view_over_rls_table(self):
        out = rules(mig(self.V + "create view public.feed as select body from notes;"))
        self.assertEqual(out, [("security-definer-view", "high")])

    def test_view_with_security_invoker_clean(self):
        self.assertEqual(rules(mig(self.V + "create view feed with (security_invoker = true) as select body from public.notes;")), [])
        self.assertEqual(rules(mig(self.V + "create view feed as select body from notes;",
                                   "alter view feed set (security_invoker = on);")), [])

    def test_view_over_auth_users(self):
        self.assertEqual(rules(mig("create view public.users_v as select id, email from auth.users;")),
                         [("auth-users-exposed", "critical")])

    def test_public_bucket(self):
        self.assertEqual(rules(mig("insert into storage.buckets (id, name, public) values ('docs', 'docs', true), ('a', 'a', false);")),
                         [("public-bucket", "medium")])
        self.assertEqual(rules(mig("insert into storage.buckets (id, name, public) values ('docs', 'docs', true);",
                                   "update storage.buckets set public = false where id = 'docs';")), [])


class ClientKeys(unittest.TestCase):
    def test_jwt_role_decoding(self):
        self.assertEqual(jwt_role(make_jwt("service_role")), ("service_role", "supabase"))
        self.assertEqual(jwt_role("not.a.jwt"), (None, None))

    def test_public_env_var_named_service_role(self):
        out = rules({".env.local": "NEXT_PUBLIC_SUPABASE_SERVICE_ROLE_KEY=abc\n"})
        self.assertIn(("service-role-in-client", "critical"), out)

    def test_service_jwt_in_server_env_is_fine(self):
        self.assertEqual(rules({".env.local": f"SUPABASE_SERVICE_ROLE_KEY={make_jwt('service_role')}\n"}), [])

    def test_service_jwt_in_public_env_var(self):
        self.assertIn(("service-role-in-client", "critical"), rules({".env": f"VITE_SUPABASE_KEY={make_jwt('service_role')}\n"}))

    def test_anon_and_demo_keys_ignored(self):
        code = f"'use client'\nconst a = '{make_jwt('anon')}'\nconst b = '{make_jwt('service_role', 'supabase-demo')}'\n"
        self.assertEqual(rules({"app/page.tsx": code, "package.json": '{"dependencies": {"next": "15"}}'}), [])

    def test_service_jwt_in_use_client_file_is_critical_and_redacted(self):
        tok = make_jwt("service_role")
        found = run({"app/page.tsx": f"'use client'\nexport const k = '{tok}'\n",
                     "package.json": '{"dependencies": {"next": "15"}}'})
        self.assertEqual([(f["rule"], f["severity"]) for f in found], [("service-role-in-client", "critical")])
        self.assertNotIn(tok, json.dumps(found))
        self.assertEqual(found[0]["line"], 2)

    def test_service_jwt_in_server_code_is_high(self):
        found = rules({"app/api/admin/route.ts": f"const k = '{make_jwt('service_role')}'\n",
                       "package.json": '{"dependencies": {"next": "15"}}'})
        self.assertEqual(found, [("service-role-key-committed", "high")])

    def test_sb_secret_key_in_vite_src(self):
        files = {"package.json": '{"devDependencies": {"vite": "6"}}', "src/lib/supabase.ts": f"export const k = '{SB_SECRET}'\n"}
        self.assertEqual(rules(files), [("service-role-in-client", "critical")])

    def test_env_var_reference_client_vs_server(self):
        ref = "createClient(url, process.env.SUPABASE_SERVICE_ROLE_KEY!)\n"
        self.assertEqual(rules({"components/x.tsx": "'use client'\n" + ref}), [("service-role-in-client", "high")])
        self.assertEqual(rules({"lib/admin.ts": "import 'server-only'\n" + ref}), [])
        self.assertEqual(rules({"src/app/actions.ts": ref, "package.json": '{"dependencies": {"next": "15"}}'}), [])

    def test_classify(self):
        with tempfile.TemporaryDirectory() as t:
            with open(os.path.join(t, "package.json"), "w") as f:
                f.write('{"devDependencies": {"vite": "6"}}')
            c = {}
            self.assertEqual(classify(os.path.join(t, "src/App.tsx"), "", t, c), "client")
            self.assertEqual(classify(os.path.join(t, "supabase/functions/x/index.ts"), "", t, c), "server")
            self.assertEqual(classify(os.path.join(t, "vite.config.ts"), "", t, c), "server")
            self.assertEqual(classify(os.path.join(t, "lib/x.dart"), "", t, c), "client")
            self.assertEqual(classify(os.path.join(t, "src/x.ts"), "'use server'\n", t, c), "server")


class Cli(unittest.TestCase):
    def test_fail_on_and_formats(self):
        files = mig(T)
        self.assertEqual(cli(files)[0], 0)
        self.assertEqual(cli(files, "--fail-on", "high")[0], 1)
        code, out = cli(mig(T + ON), "--fail-on", "low")
        self.assertEqual(code, 0)
        data = json.loads(cli(files, "--json")[1])
        self.assertEqual(data["counts"]["critical"], 1)
        self.assertIn("| critical | `rls-disabled` |", cli(files, "--md")[1])

    def test_no_files_exit_2(self):
        self.assertEqual(cli({"README.md": "hi"})[0], 2)

    def test_schemas_flag_and_config(self):
        files = mig("create table api.items (id int);")
        self.assertEqual(json.loads(cli(files, "--json")[1])["counts"]["critical"], 0)
        self.assertEqual(json.loads(cli(files, "--json", "--schemas", "public,api")[1])["counts"]["critical"], 1)
        files["supabase/config.toml"] = '[api]\nenabled = true\nschemas = ["public", "storage", "api"]\n[db]\nport = 1\n'
        data = json.loads(cli(files, "--json")[1])
        self.assertEqual(data["stats"]["schemas"], ["public", "api"])
        self.assertEqual(data["counts"]["critical"], 1)


if __name__ == "__main__":
    unittest.main()
