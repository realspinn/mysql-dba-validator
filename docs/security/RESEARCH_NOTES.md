# Research notes

Fetched 2026-12-16 through a page reader. Pages show no revision dates unless stated. Anything
not listed here was not read. Source text is paraphrased; the reader summarised the tail of long
MySQL pages, which is noted where it matters.

| Source | Status found | Used for |
|---|---|---|
| MySQL 8.4 [Security Guidelines](https://dev.mysql.com/doc/refman/8.4/en/security-guidelines.html) | loaded; least privilege, no all-host grants, firewall 3306, encrypt traffic | account privileges documented in `docs/innodb-lock-waits.md` and `docs/historical-schema-workload.md` |
| MySQL 8.4 [EXPLAIN](https://dev.mysql.com/doc/refman/8.4/en/explain.html) | loaded; `EXPLAIN ANALYZE` runs the statement. The reader could not confirm from the page whether plain EXPLAIN evaluates constant subqueries or functions, so "not found", not "absent" | keeps the project's refusal of ANALYZE and its function allowlist; live server behaviour remains untested |
| MySQL 8.4 [LOAD DATA LOCAL security](https://dev.mysql.com/doc/refman/8.4/en/load-data-local-security.html) | loaded; server-initiated file transfer risk, disabled by default, use VERIFY_IDENTITY | PyMySQL `local_infile` default off confirmed in code; never enabled |
| MySQL 8.4 [Encrypted connections](https://dev.mysql.com/doc/refman/8.4/en/using-encrypted-connections.html) | loaded (first part verbatim); default PREFERRED does not verify the server; VERIFY_CA / VERIFY_IDENTITY recommended | matches the connector's mandatory verified TLS |
| MySQL 8.4 [Privileges provided](https://dev.mysql.com/doc/refman/8.4/en/privileges-provided.html) | loaded; PROCESS shows all threads. Nothing found on `data_locks` | no change |
| OWASP [ASVS](https://owasp.org/projects/ASVS/) | loaded; latest stable 5.0.0 (no date on page) | checklist for headers, error handling, access control review |
| OWASP [Top 10:2025](https://top10.owasp.org/2025/) | loaded; categories include A03 Software Supply Chain Failures and A10 Mishandling of Exceptional Conditions; page does not say "final" | F3, F4, error-handling review |
| OWASP [API Security Top 10:2023](https://api-security.owasp.org/editions/2023/en/0x00-header/) | loaded; API4 Unrestricted Resource Consumption, API7 SSRF | F2, F1 |
| OWASP [SQL Injection Prevention](https://cheatsheetseries.owasp.org/cheatsheets/SQL_Injection_Prevention_Cheat_Sheet.html) | loaded | The validator never builds SQL from input and never runs submitted SQL, so the parameterised-query advice applies to the fixed internal queries only |
| OWASP [SSRF Prevention](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html) | loaded; domain allowlists alone do not stop DNS rebinding; validate resolved IPs and connect only to validated addresses; no second unchecked lookup | F1. Chosen fix: resolve no custom names at all for local targets. The company path already pins the validated IP |
| GitHub [hardening Actions](https://docs.github.com/en/actions/security-for-github-actions/security-guides/security-hardening-for-github-actions) | loaded; page now titled "Secure use reference"; pin to full SHA, read-only token, avoid untrusted input in scripts, caution with `pull_request_target` and `workflow_run` | F3, workflow review. It also mentions a workflow dependency lockfile as GitHub's preferred approach; not evaluated |
| NIST [SSDF publications](https://csrc.nist.gov/projects/ssdf/publications) | SP 800-218 v1.1 final (2022-02-03); SP 800-218 Rev. 1 (SSDF 1.2) is an **initial public draft** released 2025-12-17 as of the page's 2026-10-06 update. Use v1.1 as the baseline | process framing only |
| NIST [CSF 2.0](https://www.nist.gov/publications/nist-cybersecurity-framework-csf-20) | published 2024-02-26 (CSWP 29) | outline of the incident response order below |
| Render [free](https://render.com/docs/free), [security](https://render.com/security), [DDoS](https://render.com/docs/ddos-protection) | loaded; free services spin down after 15 min, "Do not use them for production"; DDoS protection included; no documented per-request rate limiting found | F2 remainder: no platform request limiting should be assumed |
| Trail of Bits [threat modeling](https://blog.trailofbits.com/2025/02/28/threat-modeling-the-trail-of-bits-way/) (2025-02-28) | loaded; substantive method: trust zones, actor paths, boundary-crossing scenarios | scenario table in `THREAT_MODEL.md` |
| Bishop Fox [threat modeling](https://bishopfox.com/resources/threat-modeling-methodology) | loaded; mostly a landing page for a guide, STRIDE-based | STRIDE checklist |
| NCC Group [threat modeling](https://www.nccgroup.com/technical-assurance/application-security/software-architecture-review/threat-modeling/) | loaded; marketing page with no usable method | none |
| OSV / GitHub advisories: [GHSA-mf5v-w3w3-f6cg](https://github.com/open-telemetry/opentelemetry-python/security/advisories/GHSA-mf5v-w3w3-f6cg), [GHSA-xmj3-9gf7-h52w](https://github.com/pypa/setuptools/security/advisories/GHSA-xmj3-9gf7-h52w), CVE-2026-145817 (VulnCheck; OSV entry) | read through the OSV API on 2026-12-16; setuptools PRs #5375 and #5398 checked through the GitHub API (open, unmerged) | F4a to F4c. The NVD pages were not opened |
| GitHub [Dependabot](https://docs.github.com/en/code-security/dependabot/working-with-dependabot/dependabot-options-reference) docs | loaded; middle sections only as a model summary; pip handles "any .txt file" but the file-discovery rule is not stated; SHA pins with a trailing version comment are updated | `.github/dependabot.yml` |
| github/codeql-action releases | v4.39.7 (2026-12-14) resolved to commit 536ab0cf... through the GitHub API | `.github/workflows/codeql.yml` pin |

**Not read:** CIS MySQL benchmark (needs registration), PCI SSC documents, AWS Well-Architected,
Docker security (Docker is not used), Microsoft SDL, Trail of Bits "Continuous TRAIL", Bishop Fox
penetration testing methodology, NCC architecture review page, OWASP ASVS requirement text.
**PCI:** the validator stores no cardholder data and is not payment software; no PCI claim is made.

## Incident response outline (proportionate)

1. Identify: a user report through GitHub private vulnerability reporting, or an advisory against a pinned dependency.
2. Contain: for the demo, suspend the Render service; for a bad release, mark it a draft or pre-release and pull the download links.
3. Revoke: the app stores no credentials. Release signing secrets, if added later, and any maintainer token are the items to rotate.
4. Investigate: Actions run logs and the release SHA256 sidecars; the app logs no SQL.
5. Recover: publish a fixed release; the in-app update check shows it.
6. Verify: rerun `tests/test_security_assessment.py` and the release smoke tests.
7. Learn: add a regression test for the cause.
