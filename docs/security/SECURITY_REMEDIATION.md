# Security remediation

What changed on branch `security/assessment-2026-12` (local, not pushed). Findings are in
[SECURITY_ASSESSMENT.md](SECURITY_ASSESSMENT.md).

## F1: local target check

- `backend/main.py`: new `_is_loopback_name`. A local target is a loopback IP literal, or exactly `localhost` whose every resolved address is loopback. No other name is resolved. `_validate_local_only_target` and `classify_target` use it. Other names classify as REMOTE (no lookup), so they go only through the connector's approved, DNS-pinned path.
- Why not connect to a pinned IP: `localhost` resolves to `::1` first on the assessment PC; connecting to one address would break IPv4-only MySQL servers that today work through `create_connection`'s fallback. Dropping name resolution removes the attack and keeps the fallback. (Suggested by the reviewer.)
- Behaviour change: a hosts-file alias for loopback (a custom name) is no longer accepted as a local target. Use `localhost`, `127.0.0.1` or `::1`.
- The company connector path already pins the validated IP and is unchanged.

## F2: statement limit before parsing

- `backend/validation_results.py`: `too_many_statements` and `early_script_error` count real statements from one tokenizer pass (same `--` preparation as `parse_sql`, comment-only and empty fragments ignored) and return the existing codes in the existing order: executable comment, unsupported script, then `statement_limit_exceeded`. Scripts that cannot be tokenized fall through to the full parse.
- Used by `backend/main.py` (`_validate`) and `connector/server.py` (company validate).
- Behaviour change: a script over 16 statements that fails strict parsing, but whose statements each parse on their own, now reports `statement_limit_exceeded` instead of one unreadable result (a script with any individually unreadable statement was already refused).
- Effect: 2000 statements cost one tokenizer pass (about 1.5 s on the assessment PC) instead of 21 to 29 s.
- **Not fixed:** a single large statement still costs seconds. Options if it matters: a lower `MAX_SQL_BYTES` for the demo only (not measured against real DBA queries, so not changed), or a worker process with a timeout (not done: complexity). Platform-level request limits are not documented by Render for free services; none were assumed.

## F3: workflow pin

- `.github/workflows/release-macos.yml`: `actions/upload-artifact@v4` replaced with the SHA already used elsewhere (`ea165f8d...`, v4.6.2).

## Tests added

`tests/test_security_assessment.py` (22 cases): mixed and rebinding DNS answers, no lookup for other names, `localhost` rules, endpoint refusals, limit decided without parsing (parse patched to fail), parity corpus so scripts within the limit are never refused early, error precedence, and a fresh-process demo harness that records `getaddrinfo`, `gethostbyname`, `create_connection`, `socket.connect` and `pymysql.connect` across 7 methods, 25 odd paths and a websocket attempt, with a control run proving the harness detects a connection outside demo mode. The old code fails 18 of the 19 non-subprocess cases.

## Outstanding recommendations

0. F4, open: bump `opentelemetry-api` to 1.45.2 and `setuptools` to 84.1.0 in both build locks, add an `opentelemetry-api>=1.45.2` floor to `requirements.txt` for Render, and run the release workflows from a branch. Evidence and reachability reasoning are in SECURITY_ASSESSMENT.md.
1. Add a Host allowlist to the connector; set owner-only permissions on its registry file.
2. Enable Dependabot alerts and CodeQL (owner decision; repository settings).
3. Measure Render's free CPU and decide on a demo-only lower SQL size or a request timeout.
4. Code-sign Windows and macOS builds when signing infrastructure exists.
5. Run the existing live MySQL plan (`docs/v2-live-mysql-validation-plan.md`) on a disposable 8.4 server.
