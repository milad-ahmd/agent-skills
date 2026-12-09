#!/usr/bin/env python3
"""Tests for hunt.py (stdlib unittest, no network).

Run: python3 -m unittest discover -s skills/code-vuln-hunter/scripts -p 'test_*.py'
Every vulnerable snippet has a safe twin, so false positives are tested too. Fake secrets are built by
joining pieces so secret scanners don't flag this file.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import hunt  # noqa: E402

SCRIPT = os.path.join(HERE, "hunt.py")
GIT_ENV = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", LC_ALL="C",
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
FAKE_SECRET = "sk_" + "live_" + "Zx9" * 9  # looks like a key, is not one


def write(path, text):
    with open(path, "w") as f:
        f.write(text)


def scan_text(name, text):
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, name), "w") as f:
            f.write(text)
        return hunt.scan(d)[0]


def rules(name, text):
    return sorted({f["rule"] for f in scan_text(name, text)})


def run(*args, cwd=None):
    r = subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True, cwd=cwd, env=GIT_ENV)
    return r.returncode, r.stdout, r.stderr


FLASK = "from flask import Flask, request\napp = Flask(__name__)\n@app.route('/x')\ndef view():\n    v = request.args.get('v')\n"


class Python(unittest.TestCase):
    def twin(self, rule, bad, good, head=FLASK):
        self.assertIn(rule, rules("app.py", head + bad), bad)
        self.assertNotIn(rule, rules("app.py", head + good), good)

    def test_sql_concat_vs_params(self):
        self.twin("sql-injection", "    cur.execute('SELECT * FROM t WHERE id = ' + v)\n",
                  "    cur.execute('SELECT * FROM t WHERE id = %s', (v,))\n")

    def test_sql_fstring_two_step_is_high_confidence(self):
        fs = scan_text("app.py", FLASK + "    q = f\"SELECT * FROM t WHERE name = '{v}'\"\n    cur.execute(q)\n")
        self.assertEqual([(f["rule"], f["confidence"]) for f in fs], [("sql-injection", "high")])

    def test_sql_constant_identifier_not_flagged(self):
        self.assertEqual(rules("db.py", "TABLE = 'users'\ndef f(cur):\n    cur.execute(f'SELECT * FROM {TABLE}')\n"), [])

    def test_shell_true_vs_list(self):
        self.twin("command-injection", "    subprocess.run('ls ' + v, shell=True)\n",
                  "    subprocess.run(['ls', v])\n", head="import subprocess\n" + FLASK)

    def test_os_system_via_alias(self):
        self.assertIn("command-injection", rules("a.py", "from os import system as s\nimport sys\ns('rm ' + sys.argv[1])\n"))

    def test_eval_vs_literal_eval(self):
        self.twin("code-injection", "    eval(v)\n", "    ast.literal_eval(v)\n")

    def test_pickle_and_yaml(self):
        self.twin("unsafe-deserialization", "    pickle.loads(request.data)\n", "    json.loads(request.data)\n", head="import pickle, json\n" + FLASK)
        self.twin("unsafe-deserialization", "    yaml.load(request.data)\n", "    yaml.load(request.data, Loader=yaml.SafeLoader)\n", head="import yaml\n" + FLASK)

    def test_path_traversal_vs_secure_filename(self):
        self.twin("path-traversal", "    open(os.path.join('/srv', v))\n", "    open(os.path.join('/srv', secure_filename(v)))\n", head="import os\n" + FLASK)

    def test_ssrf_vs_fixed_host(self):
        self.twin("ssrf", "    requests.get(v)\n", "    requests.get(f'https://api.example.com/items/{v}')\n", head="import requests\n" + FLASK)

    def test_requests_get_is_not_a_source(self):
        self.assertNotIn("ssrf", rules("a.py", "import requests\ndef f():\n    r = requests.get('https://x.example/')\n    requests.get(r.text)\n"))

    def test_ssti_and_redirect(self):
        self.twin("ssti", "    render_template_string('Hi ' + v)\n", "    render_template('hi.html', name=v)\n",
                  head="from flask import render_template_string, render_template\n" + FLASK)
        self.twin("open-redirect", "    return redirect(v)\n", "    return redirect(url_for('home'))\n", head="from flask import redirect, url_for\n" + FLASK)

    def test_route_param_is_medium_and_int_param_is_safe(self):
        head = "import os\nfrom flask import Flask\napp = Flask(__name__)\n"
        fs = scan_text("a.py", head + "@app.get('/f/<name>')\ndef f(name):\n    os.system('cat ' + name)\n")
        self.assertEqual([f["confidence"] for f in fs], ["medium"])
        self.assertEqual(rules("a.py", head + "@app.get('/f/<n>')\ndef f(n: int):\n    open('/srv/' + str(n))\n"), [])

    def test_config_smells(self):
        bad = ("import ssl, requests\nfrom flask import Flask\napp = Flask(__name__)\nDEBUG = True\nALLOWED_HOSTS = ['*']\n"
               "app.config['SECRET_KEY'] = 'dev-key-123'\nrequests.get('https://x', verify=False)\n"
               "def v(resp):\n    resp.set_cookie('sid', 'x')\napp.run(debug=True)\n")
        self.assertEqual(rules("settings.py", bad), ["allowed-hosts-wildcard", "debug-enabled", "hardcoded-secret-key",
                                                     "insecure-cookie", "tls-verify-disabled"])
        good = ("import os, requests\nfrom flask import Flask\napp = Flask(__name__)\nDEBUG = os.environ.get('DEBUG') == '1'\n"
                "ALLOWED_HOSTS = ['example.com']\napp.config['SECRET_KEY'] = os.environ['SECRET_KEY']\n"
                "requests.get('https://x')\ndef v(resp):\n    resp.set_cookie('sid', 'x', secure=True, httponly=True)\n")
        self.assertEqual(rules("settings.py", good), [])

    def test_jwt_hash_random(self):
        self.assertEqual(rules("a.py", "import jwt\njwt.decode(t, k, options={'verify_signature': False})\n"), ["jwt-unverified"])
        self.assertEqual(rules("a.py", "import jwt\njwt.decode(t, k, algorithms=['HS256'])\n"), [])
        self.assertEqual(rules("a.py", "import hashlib\nh = hashlib.md5(password.encode()).hexdigest()\n"), ["weak-password-hash"])
        self.assertEqual(rules("a.py", "import hashlib\nh = hashlib.md5(file_bytes).hexdigest()\n"), [])
        self.assertEqual(rules("a.py", "import random\nreset_token = ''.join(random.choice(abc) for _ in range(9))\n"), ["insecure-random"])
        self.assertEqual(rules("a.py", "import random\ndelay = random.random()\n"), [])

    def test_syntax_error_is_skipped_not_fatal(self):
        with tempfile.TemporaryDirectory() as d:
            write(os.path.join(d, "bad.py"), "def (:\n")
            fs, st = hunt.scan(d)
        self.assertEqual((fs, st["skipped"]), ([], 1))


class JavaScript(unittest.TestCase):
    def test_sql_template_vs_placeholder(self):
        self.assertEqual(rules("a.js", "db.query(`SELECT * FROM u WHERE id = ${req.params.id}`);\n"), ["sql-injection"])
        self.assertEqual(rules("a.js", "db.query('SELECT * FROM u WHERE id = $1', [req.params.id]);\n"), [])

    def test_sql_two_step(self):
        fs = scan_text("a.ts", "const sql = \"SELECT * FROM t WHERE a = '\" + name + \"'\";\nawait pool.query(sql);\n")
        self.assertEqual([(f["rule"], f["line"]) for f in fs], [("sql-injection", 2)])

    def test_exec_template_vs_execfile(self):
        head = "const { exec, execFile } = require('child_process');\n"
        self.assertEqual(rules("a.js", head + "exec(`ls ${dir}`);\n"), ["command-injection"])
        self.assertEqual(rules("a.js", head + "execFile('ls', [dir]);\n"), [])
        self.assertEqual(rules("a.js", "const m = /a/.exec(s);\n"), [])

    def test_xss_variable_vs_literal_and_sanitized(self):
        self.assertEqual(rules("a.js", "el.innerHTML = msg;\n"), ["xss"])
        self.assertEqual(rules("a.js", "el.innerHTML = '<b>hi</b>';\nel.innerHTML = DOMPurify.sanitize(msg);\nel.textContent = msg;\n"), [])
        self.assertEqual(rules("a.jsx", "<div dangerouslySetInnerHTML={{ __html: body }} />\n"), ["xss"])

    def test_eval_redirect_cors_tls(self):
        self.assertEqual(rules("a.js", "eval(code);\n"), ["code-injection"])
        self.assertEqual(rules("a.js", "const f = new Function('a', body);\n"), ["code-injection"])
        self.assertEqual(rules("a.js", "// eval(code);\n/* new Function(x) */\nconst url = 'http://x/*'; // eval(y)\n"), [])
        self.assertEqual(rules("a.js", "res.redirect(req.query.next);\n"), ["open-redirect"])
        self.assertEqual(rules("a.js", "app.use(cors({\n  origin: '*',\n  credentials: true,\n}));\n"), ["cors-wildcard-credentials"])
        self.assertEqual(rules("a.js", "app.use(cors({ origin: ['https://a.example'], credentials: true }));\n"), [])
        self.assertEqual(rules("a.js", "new https.Agent({ rejectUnauthorized: false });\n"), ["tls-verify-disabled"])

    def test_jwt_and_random_and_hash(self):
        self.assertEqual([(f["rule"], f["confidence"]) for f in scan_text("a.js", "jwt.verify(t, key);\n")], [("jwt-unverified", "low")])
        self.assertEqual(rules("a.js", "jwt.verify(t, key, { algorithms: ['RS256'] });\n"), [])
        self.assertEqual([f["confidence"] for f in scan_text("a.js", "jwt.verify(t, key, { algorithms: ['none'] });\n")], ["high"])
        self.assertEqual(rules("a.js", "const token = Math.random().toString(36);\n"), ["insecure-random"])
        self.assertEqual(rules("a.js", "const jitter = Math.random() * 100;\n"), [])
        self.assertEqual(rules("a.js", "const h = crypto.createHash('md5').update(password).digest('hex');\n"), ["weak-password-hash"])
        self.assertEqual(rules("a.js", "const etag = crypto.createHash('md5').update(body).digest('hex');\n"), [])


class OtherLanguages(unittest.TestCase):
    def test_csharp_sql(self):
        self.assertEqual(rules("A.cs", 'var c = new SqlCommand("SELECT * FROM U WHERE Id = " + id, conn);\n'), ["sql-injection"])
        self.assertEqual(rules("A.cs", 'db.Users.FromSqlRaw($"SELECT * FROM U WHERE N = \'{n}\'");\n'), ["sql-injection"])
        self.assertEqual(rules("A.cs", 'string sql = $"DELETE FROM T WHERE Id = {id}";\nusing var c = new SqlCommand(sql, conn);\n'), ["sql-injection"])
        safe = ('var c = new SqlCommand("SELECT * FROM U WHERE Id = @id", conn);\n'
                'db.Users.FromSql($"SELECT * FROM U WHERE N = {n}");\nconn.Query<U>("SELECT * FROM U WHERE Id = @Id", new { Id = id });\n')
        self.assertEqual(rules("A.cs", safe), [])

    def test_csharp_other(self):
        self.assertEqual(rules("A.cs", "var f = new BinaryFormatter();\n"), ["unsafe-deserialization"])
        self.assertEqual(rules("A.cs", 'Process.Start("cmd.exe", "/c dir " + folder);\n'), ["command-injection"])
        self.assertEqual(rules("A.cs", 'Process.Start(psi);\nProcess.Start("notepad.exe", path);\n'), [])
        self.assertEqual(rules("A.cs", "h.ServerCertificateCustomValidationCallback = (m, c, ch, e) => true;\n"), ["tls-verify-disabled"])
        self.assertEqual(rules("A.cs", "var o = new CookieOptions { HttpOnly = true };\n"), ["insecure-cookie"])
        self.assertEqual(rules("A.cs", "var o = new CookieOptions { HttpOnly = true, Secure = true };\n"), [])

    def test_java(self):
        self.assertEqual(rules("A.java", 'stmt.executeQuery("SELECT * FROM u WHERE id = " + id);\n'), ["sql-injection"])
        self.assertEqual(rules("A.java", 'conn.prepareStatement("SELECT * FROM u WHERE id = ?");\n'), [])
        self.assertEqual(rules("A.java", "Runtime.getRuntime().exec(cmd);\n"), ["command-injection"])
        self.assertEqual(rules("A.java", 'Runtime.getRuntime().exec("ls");\n'), [])

    def test_php(self):
        self.assertEqual(rules("a.php", '<?php\nmysqli_query($conn, "SELECT * FROM u WHERE id = $id");\n'), ["sql-injection"])
        self.assertEqual(rules("a.php", '<?php\n$s = $pdo->prepare("SELECT * FROM u WHERE id = ?");\n$s->execute([$id]);\n'), [])
        self.assertEqual(rules("a.php", "<?php\n$o = unserialize($_COOKIE['c']);\n"), ["unsafe-deserialization"])
        self.assertEqual(rules("a.php", "<?php\n$o = unserialize($s, ['allowed_classes' => false]);\n"), [])
        self.assertEqual(rules("a.php", "<?php\nclass C { public function eval($script) { return 1; } }\n"), [])
        self.assertEqual(rules("a.php", "<?php\neval($code);\n"), ["code-injection"])

    def test_two_step_uses_nearest_assignment(self):
        php = ('<?php\nfunction a($id) {\n  $sql = "SELECT * FROM u WHERE id = $id";\n  $db->query($sql);\n}\n'
               'function b($pdo) {\n  $sql = "SELECT * FROM u WHERE id = ?";\n  $stmt = $pdo->prepare($sql);\n}\n'
               'function c($db, $f) {\n  $sql = "SELECT * FROM u WHERE 1=1";\n  $sql .= " AND f = " . $f;\n  $db->query($sql);\n}\n')
        self.assertEqual([f["line"] for f in scan_text("a.php", php)], [4, 13])
        go = 'q := "SELECT * FROM u WHERE id = $1"\nrows, err := db.Query(q, id)\nq = "SELECT * FROM u WHERE n = \'" + n + "\'"\ndb.Query(q)\n'
        self.assertEqual([f["line"] for f in scan_text("a.go", go)], [4])

    def test_php_sql_confidence_by_origin(self):
        def conf(body):
            return [f["confidence"] for f in scan_text("r.php", "<?php\nfunction f($db, $id) {\n" + body + "}\n")]
        self.assertEqual(conf('  $q = $_GET["q"];\n  $db->query("SELECT * FROM t WHERE a = \'$q\'");\n'), ["high"])
        self.assertEqual(conf('  $db->query("SELECT * FROM t WHERE a = \'$id\'");\n'), ["medium"])  # parameter: caller unknown
        self.assertEqual(conf('  $n = intval($id);\n  $db->query("SELECT * FROM t WHERE a = $n");\n'), ["low"])
        self.assertEqual(conf('  $e = $db->real_escape_string($id);\n  $db->query("SELECT * FROM t WHERE a = \'$e\'");\n'), ["low"])
        self.assertEqual(conf('  $row = $res->fetch_assoc();\n  $db->query("UPDATE t SET n = 1 WHERE id = $row[id]");\n'), ["low"])
        self.assertEqual(conf('  $lim = 20;\n  $sql = "SELECT * FROM t WHERE a = 1 LIMIT $lim";\n  $db->query($sql);\n'), ["low"])
        self.assertEqual(conf('  $n = intval($id);\n  $db->query("SELECT * FROM t WHERE a = $n AND b = \'$id\'");\n'), ["medium"])
        self.assertEqual(conf('  $c = trim($id);\n  $c = $db->real_escape_string($c);\n  $db->query("SELECT * FROM t WHERE a = \'$c\'");\n'), ["low"])
        self.assertEqual(conf('  $c = intval($id);\n  $c = $id . "x";\n  $db->query("SELECT * FROM t WHERE a = \'$c\'");\n'), ["medium"])

    def test_go(self):
        self.assertEqual(rules("a.go", 'rows, _ := db.Query(fmt.Sprintf("SELECT * FROM u WHERE id = %s", id))\n'), ["sql-injection"])
        self.assertEqual(rules("a.go", 'rows, _ := db.QueryContext(ctx, "SELECT * FROM u WHERE id = $1", id)\n'), [])
        self.assertEqual(rules("a.go", 'exec.Command("sh", "-c", userCmd)\n'), ["command-injection"])
        self.assertEqual(rules("a.go", 'exec.Command("git", "log", file)\n'), [])
        self.assertEqual(rules("a.go", "cfg := &tls.Config{InsecureSkipVerify: true}\n"), ["tls-verify-disabled"])


class Output(unittest.TestCase):
    def test_secret_masked_everywhere(self):
        with tempfile.TemporaryDirectory() as d:
            write(os.path.join(d, "settings.py"), f"SECRET_KEY = '{FAKE_SECRET}'\n")
            for fmt in ([], ["--json"], ["--sarif"]):
                code, out, _ = run(d, *fmt)
                self.assertEqual(code, 1)
                self.assertNotIn(FAKE_SECRET, out)
                self.assertIn(FAKE_SECRET[:4] + "****", out)

    def test_signing_key_literal_always_masked(self):
        phrase = "my " + "secret phrase"
        fs = scan_text("settings.py", f"SECRET_KEY = '{phrase}'\n") + scan_text("a.js", "const t = jwt.sign(p, 'supersecret');\n")
        self.assertEqual([f["rule"] for f in fs], ["hardcoded-secret-key"] * 2)
        out = json.dumps(fs)
        self.assertNotIn("secret phrase", out)
        self.assertNotIn("supersecret", out)

    def test_mask_helper(self):
        self.assertEqual(hunt.mask("x = 'SELECT a FROM b'"), "x = 'SELECT a FROM b'")
        self.assertNotIn("hunter2pass", hunt.mask("connect('postgres://u:" + "hunter2pass" + "@db/x')"))
        self.assertTrue(len(hunt.mask("a" * 500)) <= 160)

    def test_sarif_shape(self):
        with tempfile.TemporaryDirectory() as d:
            write(os.path.join(d, "a.js"), "eval(code);\nel.innerHTML = msg;\n")
            code, out, _ = run(d, "--sarif")
            doc = json.loads(out)
            self.assertEqual(code, 1)
            self.assertEqual(doc["version"], "2.1.0")
            self.assertIn("sarif-2.1.0", doc["$schema"])
            run0 = doc["runs"][0]
            ids = [r["id"] for r in run0["tool"]["driver"]["rules"]]
            for r in run0["tool"]["driver"]["rules"]:
                self.assertRegex(r["properties"]["security-severity"], r"^\d+\.\d$")
                self.assertIn(r["properties"]["precision"], ("high", "medium", "low"))
                self.assertIn("security", r["properties"]["tags"])
            for res in run0["results"]:
                self.assertEqual(ids[res["ruleIndex"]], res["ruleId"])
                self.assertIn(res["level"], ("error", "warning", "note"))
                loc = res["locations"][0]["physicalLocation"]
                self.assertFalse(os.path.isabs(loc["artifactLocation"]["uri"]))
                self.assertGreaterEqual(loc["region"]["startLine"], 1)
            write(os.path.join(d, "a.js"), "const x = 1;\n")
            code, out, _ = run(d, "--sarif")
            self.assertEqual((code, json.loads(out)["runs"][0]["results"]), (0, []))

    def test_low_confidence_hidden_unless_all(self):
        with tempfile.TemporaryDirectory() as d:
            write(os.path.join(d, "a.js"), "jwt.verify(t, key);\n")  # medium severity, low confidence
            code, out, _ = run(d, "--fail-on", "low")
            self.assertEqual(code, 0)
            self.assertIn("1 low-confidence hidden (--all shows them)", out)
            self.assertNotIn("jwt-unverified", out)
            code, out, _ = run(d, "--fail-on", "low", "--all")
            self.assertEqual(code, 1)
            self.assertIn("jwt-unverified", out)
            doc = json.loads(run(d, "--json")[1])
            self.assertEqual((doc["findings"], doc["low_confidence_hidden"]), ([], 1))
            self.assertEqual(len(json.loads(run(d, "--sarif", "--all")[1])["runs"][0]["results"]), 1)

    def test_exit_codes(self):
        with tempfile.TemporaryDirectory() as d:
            write(os.path.join(d, "a.js"), "el.innerHTML = msg;\n")  # medium
            self.assertEqual(run(d)[0], 0)                       # default --fail-on high
            self.assertEqual(run(d, "--fail-on", "medium")[0], 1)
            self.assertEqual(run(os.path.join(d, "missing"))[0], 2)
            self.assertEqual(run(d, "--diff", "main")[0], 2)      # not a git repo


class Suppression(unittest.TestCase):
    def test_inline_needs_reason(self):
        code = "el.innerHTML = msg; // vuln-hunter: ignore xss msg is server-escaped\n"
        with tempfile.TemporaryDirectory() as d:
            write(os.path.join(d, "a.js"), code + "el.innerHTML = b; // vuln-hunter: ignore xss\n")
            fs, st = hunt.scan(d)
        self.assertEqual(([f["line"] for f in fs], st["suppressed"]), ([2], 1))

    def test_line_above_and_ignore_file(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "vendor_js"))
            write(os.path.join(d, "a.py"), "# vuln-hunter: ignore code-injection trusted config DSL\neval(x)\neval(y)\n")
            write(os.path.join(d, "vendor_js", "lib.js"), "eval(code);\n")
            write(os.path.join(d, ".vuln-hunter-ignore"), "# third party\nvendor_js/ code-injection\n")
            fs, st = hunt.scan(d)
        self.assertEqual(([(f["file"], f["line"]) for f in fs], st["suppressed"]), ([("a.py", 3)], 2))


class DiffMode(unittest.TestCase):
    def git(self, d, *a):
        subprocess.run(["git", "-C", d, *a], check=True, capture_output=True, env=GIT_ENV)

    def test_only_changed_lines(self):
        with tempfile.TemporaryDirectory() as d:
            self.git(d, "init", "-q", "-b", "main")
            p = os.path.join(d, "app.js")
            write(p, "eval(old);\nconst a = 1;\n")
            self.git(d, "add", ".")
            self.git(d, "commit", "-qm", "base")
            self.git(d, "checkout", "-qb", "feature")
            write(p, "eval(old);\nconst a = 1;\neval(added);\n")
            write(os.path.join(d, "new file.js"), "el.innerHTML = msg;\n")
            self.git(d, "add", ".")
            self.git(d, "commit", "-qm", "change")
            code, out, err = run(d, "--diff", "main", "--json", "--fail-on", "critical")
            doc = json.loads(out)
            self.assertEqual(code, 1, err)
            self.assertEqual(sorted((f["file"], f["line"]) for f in doc["findings"]), [("app.js", 3), ("new file.js", 1)])
            self.assertEqual(run(d, "--diff", "no-such-branch")[0], 2)
            self.assertEqual(len(hunt.scan(d)[0]), 3)  # full scan still sees the old line


class Table(unittest.TestCase):
    def test_rows_complete_and_cited(self):
        with open(os.path.join(HERE, "..", "references", "sources.md")) as f:
            sources = f.read()
        for r in hunt.RULES:
            for k in ("id", "lang", "check", "sev", "conf", "cwe", "owasp", "why", "fix", "title"):
                self.assertTrue(r[k], (r["id"], r["lang"], k))
            self.assertIn(r["sev"], hunt.SEV)
            self.assertIn(r["conf"], ("high", "medium", "low"))
            self.assertRegex(r["cwe"], r"^CWE-\d+$")
            self.assertRegex(r["owasp"], r"^A(0[1-9]|10):2021 ")
            self.assertIn("`%s`" % r["id"], sources)
            self.assertIn(r["cwe"], sources)
            if r["check"] != "ast":
                re.compile(r["check"].replace("{arg}", "x"))

    def test_every_python_rule_has_a_row(self):
        with open(os.path.join(HERE, "hunt.py")) as f:
            src = f.read()
        for rule in set(re.findall(r'self\.add\("([\w-]+)"', src)):
            self.assertIn((rule, "python"), hunt.BY_KEY)


if __name__ == "__main__":
    unittest.main()
