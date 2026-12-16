# Security remediation

What changed on branch `security/assessment-2026-12` (pull request #59). Findings are in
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
- Effect, measured on the assessment PC with nothing else running: 2000 UPDATE statements 3.7 s of parsing before, 0.55 s after; 7000 `SELECT 1;` 4.3 s before, 0.72 s after.
- **Not reduced:** a single large statement still costs up to about 4.6 s here at 64 KiB (cost grows roughly with size). A demo-only lower limit (16 KiB would cut the worst case to about 1.1 s) was **not applied**: the compiled page tells users "Validation is limited to 64 KiB" and cannot be rebuilt on this PC (no Node), so a lower server limit would contradict the page. A worker process with a timeout was not built: not justified by a 5 s worst case with two slots. Render's request limiting was not found in the pages read, so none is assumed. Reassess if the demo sees abuse: lower the demo limit together with the page text, or add edge rate limiting.

## F2 follow-up: admission control for the public demo

Design, measurements and limits: [RATE_LIMITING_DESIGN.md](RATE_LIMITING_DESIGN.md). Summary of the change:

- `backend/rate_limit.py`: token buckets (global, and per client only when the client address is established), cost 1 to 16 units by SQL size, both checked under one lock. `backend/main.py` calls it in `/api/validate` before the concurrency cap is taken.
- 429 `rate_limited` (this client) and 503 `server_busy` (service-wide or limiter failure), both with `Retry-After`. The expensive route fails closed.
- No per-client limit unless `MDV_TRUSTED_PROXY_HOPS` is set. The hop count on Render is UNKNOWN and must be measured before it is set. No forwarded header is believed by default.
- Rejected: a thread-injected timeout (can leak the concurrency slot or corrupt shared parser state), Redis or any shared store (one instance), a limiter on cheap routes.
- Page: the compiled frontend shows the 429 message with the wait time and never retries by itself. The 64 KiB limit and its text are unchanged.
- Not done: any change on Render, a measurement of Render's CPU, a hard wall-clock limit on analysis.

## F3: workflow pin

- `.github/workflows/release-macos.yml`: `actions/upload-artifact@v4` replaced with the SHA already used elsewhere (`ea165f8d...`, v4.6.2).

## F4a: OpenTelemetry

- `release/requirements-build.txt` and `release/requirements-build-macos.txt`: `opentelemetry-api` 1.45.1 to 1.45.2. `requirements.txt`: floor `opentelemetry-api>=1.45.2,<2.0.0` with a comment. The floor means a Render install always gets a fixed version even when its FastAPI does not require the package. It fits FastAPI 0.142.2's `>=1.44.0` (installed together and the app ran).
- Not done locally: a frozen build or smoke test with 1.45.2 (the pull request's package check does it).
- A deterministic in-process test exercises the vulnerable parsing path with the installed version (fails on 1.45.1, passes on 1.45.2). It is the library's behaviour, not evidence that the app calls it; reachability is the separate test.

## F4b: setuptools

- Both build locks: `setuptools` 84.0.0 to 84.1.0, the first release with the GHSA-xmj3-9gf7-h52w fix. 84.1.0 does **not** address CVE-2026-145817 (F4c), which has no fixed release; nothing in this repository builds wheels or sdists. A test pins the minimum. The PyInstaller build and smoke tests with this version ran in the pull request's package check, which passed on the Windows and macOS jobs at head ed69458 (the build log does not print the setuptools version, so 84.1.0 is verified as a file pin and a successful build only).

## Connector

- `connector/server.py`: `TrustedHostMiddleware` (outermost) answers only `127.0.0.1` and `localhost`, any port; every other Host gets 400 before a route runs, including `OPTIONS` and unknown paths. CORS and the Origin check do not cover a rebound page, which is same-origin with its own name and sends no Origin on a plain GET.
- `connector/registry_store.py`: the registry folder is created with mode 0700 (POSIX).
- Ten connector test files now use `base_url="http://127.0.0.1:8765"` (the same change made earlier for the web app's Host check).
- `/health` unchanged (minimal already).

## Supply chain

- `.github/dependabot.yml`: monthly, grouped, at most three open pull requests per ecosystem, for GitHub Actions and pip (`/` and `/release`); `sqlglot` ignored (pinned on purpose). Whether Dependabot finds `requirements-build.txt` by that name is not confirmed by the docs read.
- `.github/workflows/codeql.yml`: CodeQL for Python on pull requests to main, pushes to main and weekly. The job is skipped for pull requests from forks, which get a read-only token and could not upload results. `permissions: {}` at the top, `contents: read` and `security-events: write` on the one job, no secrets, actions pinned to full SHAs (codeql-action v4.39.7 resolved to 536ab0cf... through the GitHub API on 2026-12-16). It has run on the pull request: the analyses of `refs/pull/59/merge` report zero results (matrix row 34). Zero results is not proof of absence of flaws.
- `release/check_pytest_skips.py`: lists the registry mode test as an expected Windows skip. The repository pins macOS skips to two Windows-only tests (`tests/test_release_macos.py`), so the telemetry test returns early instead of skipping where FastAPI has no telemetry.
- Not added: a pip-audit workflow (redundant with Dependabot alerts once enabled) and any change to secret scanning (read through the API on 2026-12-16: secret scanning and push protection already enabled).

## Tests added

`tests/test_security_assessment.py` (42 cases, 1 skipped on this PC): mixed and rebinding DNS answers, no lookup for other names, `localhost` rules, endpoint refusals, limit decided without parsing (parse patched to fail), parity corpus so scripts within the limit are never refused early, error precedence, and a fresh-process demo harness that records `getaddrinfo`, `gethostbyname`, `create_connection`, `socket.connect` and `pymysql.connect` across 7 methods, 25 odd paths and a websocket attempt, with a control run proving the harness detects a connection outside demo mode and a check that `GET /` is served in demo mode. Second pass: connector Host cases (accepted and rebound names, every method), `/health` shape, build-lock and requirements pins for opentelemetry-api, a traceparent reachability test (returns early where the installed FastAPI has no telemetry; it ran for real against FastAPI 0.142.2), a POSIX-only registry mode test (skipped on Windows) and a workflow test that every `uses:` is a commit or image digest. The old code fails 18 of the 19 non-subprocess cases.

## Outstanding recommendations

1. F4c, open: setuptools CVE-2026-145817. Track pypa/setuptools #5375 and #5398; once a release has the fix, move both locks and rely on the package check. F4b is addressed by the 84.1.0 lock bump; the package check passed with it on the pull request (see matrix row 33).
2. The package check on the pull request passed with the 1.45.2 pins. The release workflows themselves have not run with them; the release ZIP and macOS zip still need the draft-release verification in RELEASING.md before publishing.
3. Dependabot alerts were enabled on 2026-12-16 (API check: 204). After the merge, enable Dependabot security updates and review the first CodeQL run for noise.
4. Demo CPU: rate limiting is on this branch but its rates come from local measurements. Measure Render's free CPU and the `X-Forwarded-For` hop count there (with separate authorisation) before setting `MDV_TRUSTED_PROXY_HOPS` or tuning the limits. Merging does not deploy: `render.yaml` sets `autoDeployTrigger: "off"`; the live service's own setting was not checked.
5. Code-sign Windows and macOS builds when signing infrastructure exists.
6. Run the existing live MySQL plan (`docs/v2-live-mysql-validation-plan.md`) on a disposable 8.4 server.
