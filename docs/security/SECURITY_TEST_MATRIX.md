# Security test matrix

Run 2026-12-16 on Windows 10, Python 3.13.5. Rows 1 to 8 were first run with the installed
sqlglot 30.17.0. The final results below (rows 9 to 10) were rerun with the repository-pinned
`sqlglot==30.21.0` (wheel installed to a separate folder on PYTHONPATH; version printed as 30.21.0
before the run), from PowerShell. Times are from a slow 4 GB PC and show relative cost only.

| # | Test | Method | Result |
|---|---|---|---|
| 1 | Mixed DNS answers accepted as local (baseline, before fix) | patched `getaddrinfo` to `[203.0.113.9, 127.0.0.1]`, POST `/api/connections/test` | FAIL before: probe was called. PASS after (tests 1 to 6 in `test_security_assessment.py`) |
| 2 | Parser/validation cost baseline (before) | `probe` script, one process per input, 64 KiB cap: baseline 0.03 s; deep parens 6.5 s; deep subquery 4.3 s; OR chain 17.3 s (`sql_too_complex`); AND chain 7.7 s; IN list 5.0 s; 7000 `SELECT 1;` 14.2 s; 2000 UPDATEs 21.3 s; 65 KB comment 0.6 s; 30000 `/*` 5.4 s; join chain 17.7 s; 7000 UNIONs 6.0 s; CASE nesting 4.0 s | Measured. Peak memory 55 to 104 MB, no memory problem seen |
| 3 | Same after F2 | `test_the_limit_is_decided_without_parsing` (parse patched to fail) | PASS for the statement-count vector. Single-statement cases **not changed**, not re-measured |
| 4 | Statement-limit parity | 8 scripts within the limit (comments, `;;`, `--`, quoted `;`) never refused early and parse to at most 16 statements | PASS |
| 5 | Public demo opens no lookup, socket or MySQL connection | fresh `python -I` process; patched `getaddrinfo`, `gethostbyname`, `create_connection`, `socket.connect`, `pymysql.connect`; 7 methods x 25 odd paths x 2 payloads plus a websocket attempt; with and without `MYSQL_*` set | PASS (0 calls, 0 server errors) |
| 6 | Harness control | same driver without `MDV_PUBLIC_DEMO` | PASS (records `pymysql.connect`) |
| 7 | Cross-origin simple POST | TestClient, text/plain and form content types to `/api/validate` | PASS (422); evil-origin preflight 400 |
| 8 | EXPLAIN eligibility excludes side-effect functions | inspected `PERMITTED_CALL_NAMES`; existing `test_review_remediation.py` cases | PASS (SLEEP, BENCHMARK, GET_LOCK, LOAD_FILE, RELEASE_LOCK etc. absent) |
| 9 | Full suite on pinned sqlglot 30.21.0 | `python -m pytest tests -q` from PowerShell, PYTHONPATH set to the 30.21.0 install | PASS: 2732 passed, 30 skipped, 0 failed (includes the 22 new tests). Earlier Git Bash run on 30.17.0: 2555 passed excluding release tests |
| 10 | Release, installer, macOS packaging tests | included in row 9; the 30 skips are the macOS and platform-specific cases | PASS on PowerShell. (Under Git Bash 4 `test_windows_test_step_fails_when_any_command_fails` cases fail because of the PowerShell script policy; not a product fault) |
| 11 | Secret scan of full history | regex script (AWS, GitHub, Slack, Anthropic/OpenAI keys, PEM headers, JWT, MySQL URIs, password assignments); values never printed | PASS with caveat: 8 hit groups, all in tests, scanner regexes or stub PEM headers; not a substitute for gitleaks |
| 12 | Dependency audit and advisory recheck | `uvx pip-audit -r release/requirements-build.txt --no-deps --disable-pip`; OSV and upstream GHSA text; FastAPI 0.142.2 source read for OpenTelemetry use | FAIL (open): opentelemetry-api 1.45.1 is shipped, reachability looks low but is untested; setuptools 84.0.0 is build-only (not re-verified against a built artefact). Detail in SECURITY_ASSESSMENT.md F4. `requirements.txt` has ranges, not pins, so it was not audited |
| 13 | Workflow review | read all 7 workflows: pins, permissions, triggers | PASS after F3; `pull_request_target` job does not check out PR code |
| 14 | Connector origin, session, pairing review | read `connector/server.py` middleware and origin logic | PARTIAL: read only, no dynamic test |
| 15 | Update download review | read `update_download.py`, `update_check.py` | PARTIAL: read only |
| 16 | Installer review | read `.iss` | PARTIAL: per-user, no registry or PATH changes; not built |
| 17 | Live MySQL tests (privileges, TLS, timeouts, disconnects, 8.0 and 8.4) | no disposable server, no authorised credentials | BLOCKED |
| 18 | Docker, Python 3.14, installer build, Render settings, load tests against the demo | not available or not permitted | NOT TESTED |
| 19 | Fuzzing with generated corpora (hypothesis, Unicode, NUL, control characters) | only the fixed oversize and nesting corpus in row 2 and existing parser tests | PARTIAL |
