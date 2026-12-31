# Threat model

Scope: MySQL DBA Validator at main 81c7ad8 (v0.12.0), with the desktop window boundary added for v0.13.0. Grounded in the code read during the
December 2026 assessment. Components, flows and the full security model are already described in
[ARCHITECTURE.md](../../ARCHITECTURE.md) and [SECURITY.md](../../SECURITY.md); this file adds
the trust boundaries, assets and the abuse cases that were tried. It is not a certified
penetration test or audit.

## Components and trust boundaries

```mermaid
flowchart LR
  A[Desktop window, Windows] -- "random loopback port, per-run token" --> W
  B[Browser page] -- "127.0.0.1:8420, Host checked" --> W[Web app backend/main.py]
  B -- "127.0.0.1:8765, Origin + session" --> C[Connector connector/server.py]
  I[Internet visitor] -- "HTTPS, Render" --> D[Public demo: same app, MDV_PUBLIC_DEMO=1]
  W -- "loopback only, login per request" --> L[(Local MySQL)]
  C -- "approved target, pinned IP, verified TLS" --> M[(Company MySQL)]
  W -. "update check, GitHub API" .-> G[GitHub releases]
  D -. "release list for the New banner, fixed GET" .-> G
  U[Windows app] -- "download, size + sha256 + zip checks, never runs" --> G
```

| Boundary | Crossed by | Controls found |
|---|---|---|
| Internet to public demo | anonymous HTTP | route allowlist, body bound, 2 concurrent validations, TrustedHost, fail-fast config |
| Web page to local web app | any page in the user's browser | Host allowlist (DNS rebinding), no CORS origins, JSON-only bodies |
| Desktop window to its backend | requests forwarded by the window | 127.0.0.1 only on a port the system picks, every request needs a random per-run token the page never sees, no Tauri commands or capabilities, page locked to its own origin. The token does not protect against other programs running as the same user |
| Web page to connector | any page in the user's browser | Origin allowlist, pairing code at the console, scoped in-memory sessions, one-time approval codes |
| App to MySQL | SQL text, credentials | credentials per request (the Windows application can keep a company login in Credential Manager when asked), read-only session confirmed by read-back, EXPLAIN only for allowlisted plain SELECT, submitted SQL never executed |
| Build to user | release artefacts | SHA-pinned actions, minimal permissions, audited archives, checksums (no code signing) |

## Assets

Company MySQL credentials (in memory, per request), the databases the user can reach, the
approved-target registry (`%LOCALAPPDATA%`, host/port/trust only, no credentials), the release
pipeline and artefacts, and the availability of the free public demo.

## Capabilities by component

- **Reach MySQL:** web app (loopback only), connector (approved company targets only). The public demo has no path to MySQL.
- **Touch the operating system:** `update_download.py` (writes one ZIP under `%LOCALAPPDATA%`, opens Explorer, never runs it), connector registry file, installer (per user).
- **Talk to external services:** update check and download (GitHub hosts only, redirects limited); in demo mode, one fixed GET of the release list for the homepage banner, which no visitor input reaches.

## Scenarios tried

| # | Scenario | Result |
|---|---|---|
| 1 | Anonymous user finds a route meant for the desktop app | Not reachable in demo: 404 before route code, including odd paths, HEAD/OPTIONS, websocket (test) |
| 2 | Crafted SQL burns CPU | **Confirmed, low to medium** (finding F2). 64 KiB of nested or repeated SQL costs up to about 4.6 s of CPU on the assessment PC; there is no time limit |
| 3 | User-supplied host reaches an internal service | **Confirmed, low** (F1): a name with mixed DNS answers was accepted as "local". Fixed |
| 4 | Credentials stolen from another component | None stored; connector sessions in memory and scoped |
| 5 | Malicious dependency or workflow change | One mutable action tag (F3). Fixed. No code signing (open) |
| 6 | Demo connects to a real database | Disproved at the socket layer in a fresh process, with and without `MYSQL_*` set. The only connection seen is to `api.github.com:443` for the banner, and none with `MDV_UPDATE_CHECK=off` |
| 7 | Validation does more work than expected | Same as 2 |
| 8 | Input exposes paths, secrets or traces | Error bodies are fixed codes; existing tests cover redaction; the fixed oversize and nesting corpus found no leak (broader fuzzing was not run) |
| 9 | Cross-site POST to the local API | text/plain and form content types give 422; evil-origin preflight 400 |
| 10 | Dangerous SQL (INTO OUTFILE, LOAD DATA, GET_LOCK, SLEEP) | Never executed; plan eligibility allowlist refuses them. PyMySQL `local_infile` is off |
| 11 | Tampered update | Size, SHA-256 from the GitHub API, archive path checks; not code-signed, so the digest proves "the published file", not the builder |

STRIDE was used as a checklist for each boundary; the table above records only the cases that
had a real code path.

## Company connector in the desktop window (0.14.0)

The connector runs inside the desktop window's engine, under `/api/connector/`, behind the
same per-run token. It opens no port. Its origin check, Host check, browser session scope,
approved targets, DNS pinning, verified TLS and read-only session are unchanged.

The Console's second channel (a code shown only in its terminal) is replaced by a Windows
confirmation box raised by the engine. The page can ask to add or remove a target; only a
click in that box does it. Cancel has the focus, one box can be open at a time, and refused
boxes count towards the rate limit.

| # | Scenario | Result (automated test) |
|---|---|---|
| 12 | Page approves its own target | No route takes an approval; the Console's `/pair` and `/target-requests` routes answer 404 |
| 13 | Request from another origin or Host | 401 and 400 |
| 14 | Page asks for operator powers | Sessions are browser scope; operator routes answer 403 |
| 15 | Two connectors overwrite the registry | An exclusive lock; the second one is refused |
| 16 | Damaged registry or CA setting | Company connector off, file untouched, rest of the app works |
| 17 | Oversized request body | 413 |

Not covered: other programs running as the same user (they can read the engine's memory or
click its boxes), portable Consoles from 0.12.4 and earlier (they do not take the lock), and
a live company MySQL server, which has not been tested.
