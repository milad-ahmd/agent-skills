# Sources

Every rule in `scripts/hunt.py` and the source behind it. Each URL returned HTTP 200 when fetched in December 2026.

**Severity and confidence are heuristic.** The severity per rule, the confidence levels (high/medium/low) and the SARIF `security-severity` numbers (critical 9.5, high 8.0, medium 5.5, low 3.0) are this skill's own judgement. They are not measured false-positive rates and do not come from CWE, OWASP or GitHub.

## OWASP Top 10 2021 mapping

Each CWE was checked against the "List of Mapped CWEs" on its category page:
A01 https://owasp.org/Top10/2021/A01_2021-Broken_Access_Control/ · A02 https://owasp.org/Top10/2021/A02_2021-Cryptographic_Failures/ · A03 https://owasp.org/Top10/2021/A03_2021-Injection/ · A05 https://owasp.org/Top10/2021/A05_2021-Security_Misconfiguration/ · A07 https://owasp.org/Top10/2021/A07_2021-Identification_and_Authentication_Failures/ · A08 https://owasp.org/Top10/2021/A08_2021-Software_and_Data_Integrity_Failures/ · A10 https://owasp.org/Top10/2021/A10_2021-Server-Side_Request_Forgery_(SSRF)/ (index: https://owasp.org/Top10/2021/)

| Rule | CWE | OWASP 2021 | Guidance |
|---|---|---|---|
| `sql-injection` | CWE-89 https://cwe.mitre.org/data/definitions/89.html | A03 | https://cheatsheetseries.owasp.org/cheatsheets/SQL_Injection_Prevention_Cheat_Sheet.html · https://cheatsheetseries.owasp.org/cheatsheets/Query_Parameterization_Cheat_Sheet.html · EF Core (FromSql/FromSqlInterpolated parameterise, FromSqlRaw does not): https://learn.microsoft.com/en-us/ef/core/querying/sql-queries · Go: https://go.dev/doc/database/sql-injection |
| `command-injection` | CWE-78 https://cwe.mitre.org/data/definitions/78.html | A03 | https://cheatsheetseries.owasp.org/cheatsheets/OS_Command_Injection_Defense_Cheat_Sheet.html · Python `shell=True`: https://docs.python.org/3/library/subprocess.html (Security Considerations) · Node: https://nodejs.org/api/child_process.html |
| `code-injection` | CWE-95 https://cwe.mitre.org/data/definitions/95.html | A03 | https://cheatsheetseries.owasp.org/cheatsheets/Injection_Prevention_Cheat_Sheet.html |
| `ssti` | CWE-94 https://cwe.mitre.org/data/definitions/94.html | A03 | https://owasp.org/www-project-web-security-testing-guide/latest/4-Web_Application_Security_Testing/07-Input_Validation_Testing/18-Testing_for_Server-side_Template_Injection |
| `xss` | CWE-79 https://cwe.mitre.org/data/definitions/79.html | A03 | https://cheatsheetseries.owasp.org/cheatsheets/Cross_Site_Scripting_Prevention_Cheat_Sheet.html · https://cheatsheetseries.owasp.org/cheatsheets/DOM_based_XSS_Prevention_Cheat_Sheet.html |
| `unsafe-deserialization` | CWE-502 https://cwe.mitre.org/data/definitions/502.html | A08 | https://cheatsheetseries.owasp.org/cheatsheets/Deserialization_Cheat_Sheet.html · pickle warning: https://docs.python.org/3/library/pickle.html · PyYAML: https://github.com/yaml/pyyaml/wiki/PyYAML-yaml.load(input)-Deprecation · BinaryFormatter: https://learn.microsoft.com/en-us/dotnet/standard/serialization/binaryformatter-security-guide · PHP `allowed_classes`: https://www.php.net/manual/en/function.unserialize.php |
| `path-traversal` | CWE-22 https://cwe.mitre.org/data/definitions/22.html | A01 | https://owasp.org/www-community/attacks/Path_Traversal · https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html |
| `open-redirect` | CWE-601 https://cwe.mitre.org/data/definitions/601.html | A01 | https://cheatsheetseries.owasp.org/cheatsheets/Unvalidated_Redirects_and_Forwards_Cheat_Sheet.html · ASP.NET Core `LocalRedirect`/`IsLocalUrl`: https://learn.microsoft.com/en-us/aspnet/core/security/preventing-open-redirects |
| `ssrf` | CWE-918 https://cwe.mitre.org/data/definitions/918.html | A10 | https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html |
| `jwt-unverified` | CWE-347 https://cwe.mitre.org/data/definitions/347.html | A02 | https://cheatsheetseries.owasp.org/cheatsheets/JSON_Web_Token_for_Java_Cheat_Sheet.html · jsonwebtoken `algorithms` (defaults by key type, which is why a missing list is low confidence): https://github.com/auth0/node-jsonwebtoken |
| `weak-password-hash` | CWE-916 https://cwe.mitre.org/data/definitions/916.html | A02 | https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html |
| `insecure-random` | CWE-338 https://cwe.mitre.org/data/definitions/338.html | A02 | https://cheatsheetseries.owasp.org/cheatsheets/Cryptographic_Storage_Cheat_Sheet.html (Secure Random Number Generation) · https://docs.python.org/3/library/secrets.html |
| `hardcoded-secret-key` | CWE-321 https://cwe.mitre.org/data/definitions/321.html | A02 | https://cheatsheetseries.owasp.org/cheatsheets/Secrets_Management_Cheat_Sheet.html · Flask `SECRET_KEY`: https://flask.palletsprojects.com/en/stable/config/ |
| `cors-wildcard-credentials` | CWE-942 https://cwe.mitre.org/data/definitions/942.html | A05 | https://cheatsheetseries.owasp.org/cheatsheets/HTML5_Security_Cheat_Sheet.html (Cross Origin Resource Sharing) |
| `insecure-cookie` | CWE-1004 https://cwe.mitre.org/data/definitions/1004.html (also CWE-614 https://cwe.mitre.org/data/definitions/614.html) | A05 | https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html · Express: https://expressjs.com/en/advanced/best-practice-security.html |
| `tls-verify-disabled` | CWE-295 https://cwe.mitre.org/data/definitions/295.html | A07 | https://cheatsheetseries.owasp.org/cheatsheets/Transport_Layer_Security_Cheat_Sheet.html |
| `debug-enabled` | CWE-489 https://cwe.mitre.org/data/definitions/489.html | A05 | https://cheatsheetseries.owasp.org/cheatsheets/Error_Handling_Cheat_Sheet.html · Flask debugger: https://flask.palletsprojects.com/en/stable/debugging/ |
| `allowed-hosts-wildcard` | CWE-183 https://cwe.mitre.org/data/definitions/183.html | A05 | Django `ALLOWED_HOSTS`: https://docs.djangoproject.com/en/stable/ref/settings/ |

### Mapping notes

- `ssti` uses CWE-94 (on the A03 list). The specific weakness, CWE-1336 https://cwe.mitre.org/data/definitions/1336.html, is not on the 2021 mapped list.
- `debug-enabled` (CWE-489) and `allowed-hosts-wildcard` (CWE-183) are not on the A05 mapped list. A05 is the closest category ("overly informative error messages", insecure framework settings). The A05 list's own debug entry, CWE-11, is specific to ASP.NET.

## SARIF and GitHub code scanning

- SARIF 2.1.0 (OASIS Standard): https://docs.oasis-open.org/sarif/sarif/v2.1.0/sarif-v2.1.0.html
- JSON schema used in `$schema`: https://json.schemastore.org/sarif-2.1.0.json
- GitHub's supported properties (`security-severity` bands: over 9.0 critical, 7.0–8.9 high, 4.0–6.9 medium, 0.1–3.9 low; `precision`; `tags`; relative URIs resolved from the repo root; fingerprints filled in by `upload-sarif` when missing): https://docs.github.com/en/code-security/code-scanning/integrating-with-code-scanning/sarif-support-for-code-scanning

## Not checked against a primary source

- The SQL keyword test, the "UPPER_CASE names are constants" shortcut, the sanitizer list (`int`, `secure_filename`, `shlex.quote`, ...) and the "looks minified" cut-off (average line over 200 chars) are this tool's heuristics.
- Treating `sys.argv` and `input()` as low-confidence sources (the person running a CLI usually controls its arguments) is a judgement call, not a standard.
