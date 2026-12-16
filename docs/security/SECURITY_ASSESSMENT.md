# Security assessment

Target: main 81c7ad8 (v0.12.0), assessed 2026-12-16 on a branch off it. Method: source review,
targeted probes against disposable in-process fixtures, a history pattern scan, workflow
review. No real database, credentials or the public deployment were touched. This is an
engineering review, not a penetration test, PCI assessment or third-party audit. See
[THREAT_MODEL.md](THREAT_MODEL.md), [SECURITY_TEST_MATRIX.md](SECURITY_TEST_MATRIX.md) and
[RESEARCH_NOTES.md](RESEARCH_NOTES.md).

Overall: the project was already carefully hardened (existing tests cover most of the demo,
read-only and EXPLAIN controls). Three weaknesses were confirmed. None gives access to data or
code execution. Two are fixed; one is reduced and its remainder documented.

## Confirmed findings

| ID | Severity | Finding | Status |
|---|---|---|---|
| F1 | Low | **Local target check accepted a mixed DNS answer.** `_validate_local_only_target` and `classify_target` returned "local" if *any* address a name resolved to was loopback, then PyMySQL resolved the name again to connect. With answers `[203.0.113.9, 127.0.0.1]` for `evil.example`, `POST /api/connections/test` called the probe. Reach is limited (loopback-bound app, Host check, credentials supplied by the same user), so Low, not higher. | Fixed |
| F2 | Medium (public demo availability) | **Unbounded CPU per validation.** One 64 KiB request costs 4 to 21 s on the assessment PC (a slow 4 GB machine; Render's free CPU is unmeasured): OR chain 17 s, join chain 17.7 s, deep parentheses 6.5 s, 2000 UPDATEs 21 to 29 s. The 2000-statement case was refused with `statement_limit_exceeded` only *after* every statement was parsed. The demo allows two at once, so two slow requests keep both slots busy and others get 503. No data impact. | Statement-count case fixed. Single-statement cost **remains** |
| F3 | Low | `release-macos.yml` used the mutable tag `actions/upload-artifact@v4` in a job that builds release artefacts. | Fixed |

| F4 | Low in this app (advisory rated Moderate upstream); remediation open | Two advisories against pinned build-lock packages, rechecked 2026-12-16 against OSV and the upstream GitHub advisories. **opentelemetry-api 1.45.1** (GHSA-mf5v-w3w3-f6cg / CVE-2026-126360, CVSS 3.1 AV:N/AC:L/PR:N/UI:N/A:L, fixed in 1.45.2): ReDoS in `TraceContextTextMapPropagator.extract()` through a `traceparent` value with long whitespace and an embedded newline. **It is shipped**: `fastapi` 0.142.2 declares `opentelemetry-api>=1.44.0` as a hard dependency, so it is a runtime transitive package in the Windows bundle (`release/requirements-build.txt`, 'Runtime transitive') and in any `pip install -r requirements.txt`. **Reachability looks low, not proven absent**: FastAPI's native telemetry (`fastapi/telemetry/_asgi.py:283`) calls `propagate.extract` only when a tracer provider is configured; the SDK and exporters are optional extras that are not in the lock, nothing in this repository imports OpenTelemetry, and the advisory itself says conforming HTTP header values cannot carry the newline it needs. Not tested at runtime. **setuptools 84.0.0** (GHSA-xmj3-9gf7-h52w, CWE-22, severity Low, fixed in 84.1.0): on Windows, a crafted wheel's `namespace_packages.txt` can make setuptools' legacy `install_as_egg` create an empty `__init__.py` outside the target folder. It sits under 'Build tooling' (PyInstaller's dependency), needs a malicious wheel installed through that legacy path, and the project record says it is not bundled; this was **not re-verified against a built artefact**. Safe remediation: raise `opentelemetry-api` to 1.45.2 (a patch release that FastAPI's `>=1.44.0` allows) and `setuptools` to 84.1.0 in both build locks, then build and smoke-test from a pushed branch in CI; for Render add a floor such as `opentelemetry-api>=1.45.2` to `requirements.txt` after the same check. Not applied here: no Python 3.14 or packaging on this PC. | Open |

## Weak or missing controls (not fixed)

- **No code signing** of Windows or macOS artefacts (documented in `SECURITY.md`). The update digest comes from the same GitHub release, so it proves integrity of the published file only.
- **Connector has no Host check.** Origin is enforced on every route except unauthenticated `GET /health`, which a DNS-rebound page could read (version and pairing state only, no credentials). Low. A Host allowlist like the web app's would be a small follow-up.
- **Connector registry file** has no explicit permissions. On Windows it inherits the per-user profile ACL; on macOS the default umask applies. It holds host, port and trust data, no credentials. Low.
- **Dependabot and CodeQL** are not enabled (see `VERIFICATION.md`). No automated alert for new dependency advisories.
- **sqlglot is pure Python**: parse cost is inherent. Only a process boundary with a timeout would bound it; that was judged out of proportion for a free demo.

## Checked and found sound

Demo route allowlist and fail-fast configuration; no MySQL connection in demo mode (socket-layer proof); `local_infile` off; read-only session read-back; EXPLAIN eligibility allowlist excludes SLEEP, BENCHMARK, GET_LOCK, LOAD_FILE and friends; submitted SQL never executed; cross-origin text/plain and form POSTs rejected; update download never runs anything and pins GitHub hosts; installer is per user (`PrivilegesRequired=lowest`, no registry or PATH changes); all other workflow actions pinned by SHA with job-level permissions; `ai-review.yml` never checks out pull request code.

## Not tested

Live MySQL behaviour (no disposable server or authorised credentials), Docker, Python 3.14 (Render's runtime), the Inno Setup build, Windows on a clean PC, installer DLL search behaviour, Render platform settings. Secret scanning was pattern based over history (all hits were synthetic test fixtures, scanner regexes or stub PEM headers); it is not a substitute for a dedicated tool.
