# Security policy

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub: open the repository's
**Security** tab and choose **Report a vulnerability**. Do not open a public
issue for a suspected vulnerability.

Please include the version, from `/api/health` or the release file name, along
with steps to reproduce and the impact you expect. Never include real database
credentials, company hostnames or customer data in a report.

## Supported versions

Only the latest release receives fixes while the project is pre-1.0.

## Security model in brief

How the components and request flows fit together is described in
[ARCHITECTURE.md](ARCHITECTURE.md). What has and has not been verified is in
[VERIFICATION.md](VERIFICATION.md).

- The local app (`127.0.0.1:8420`) and the local connector (`127.0.0.1:8765`)
  bind to loopback only.
- In the Windows application the connector has no port of its own. It runs
  inside the application's engine, which answers only requests carrying a
  random token made for that run. There is no pairing code or console: the
  window gets a browser-scoped session, and a native Windows confirmation box,
  not the page, approves adding or removing a target. The box shows the whole
  host name, the port, the resolved addresses (and those approved before) and
  the certificate trust. The console rules below apply to the Console program
  and to running from source.
- The local app answers only requests whose `Host` is `127.0.0.1` or
  `localhost` (plus exact names in `MDV_ALLOWED_HOSTS`, for a self-hosted
  setup); any other `Host` gets HTTP 400 before a route runs. This stops a web
  page whose DNS name is rebound to `127.0.0.1` from using the validation,
  connection-test and discovery endpoints.
- Company MySQL credentials are supplied per request and used for that
  operation. The connector never persists them, and neither does the browser.
  The one exception is opt-in and only in the Windows application: if you choose
  **Save the password on this computer** in Settings, the username and password
  are written to Windows Credential Manager as a generic credential for your
  Windows user. The saved password is never sent back to the page and is not put
  in any file, log or report. It is used only for the approved connection it was
  saved for: editing the host, port or certificate trust discards it. Any other
  program running as your Windows user can read Credential Manager entries, so
  do not save a password on a shared or untrusted account. Uninstalling keeps
  your data and saved logins; to remove a login, use **Delete saved password** or
  **Remove** first, or delete the `MySQLDBAValidator/company/...` entries in
  Windows Credential Manager.
- Connection profiles (Windows application) add SSH tunnels, AWS IAM, Microsoft
  Entra and client certificates. SSH host keys are approved in a Windows box and
  a changed key stops the connection before any login is sent. SSH passwords and
  key passphrases are kept in memory only, and private keys are read from the
  files you name, never copied. Cloud tokens come from your own `aws` or `az`
  tool, run with fixed arguments and no shell, so whoever can replace that tool
  or your `PATH` can see what it sees. TLS verification and read-only evidence
  sessions apply to every profile. See
  [connector/README.md](connector/README.md#connection-profiles).
- The optional historical schema workload routes (app and connector) read
  only fixed Performance Schema columns, never `QUERY_SAMPLE_TEXT`, and accept
  no SQL. The static-only mode does not serve them. The digest-table privilege they
  need is server-wide, so granting it is the DBA's decision; see
  [docs/historical-schema-workload.md](docs/historical-schema-workload.md).
  *(Released in v0.10.0.)*
- The optional InnoDB lock waits routes (app and connector) read only fixed
  lock columns, never `LOCK_DATA` (row key values) or SQL text, accept no SQL or
  session ID, and never kill, commit or roll back anything. The static-only mode does
  not serve them. Their privileges show lock waits for every schema, so granting
  them is the DBA's decision; see [docs/innodb-lock-waits.md](docs/innodb-lock-waits.md).
  *(Released in v0.10.0.)*
- The optional consequence map routes (app and connector) take the SQL only
  to read it; it is never sent to MySQL. They send fixed, bound metadata queries
  on a session confirmed read only, and can list names of foreign keys and views
  in other schemas that the login can see. Stored definitions and grant text are
  not returned. The static-only mode does not serve them. See
  [docs/change-consequence-map.md](docs/change-consequence-map.md). *(Released in v0.13.0.)*
- In the Console program, the browser can use only connector targets approved at the
  console. The page may request a target, but the request is approved only
  with a one-time code that the console prints next to the exact host, port,
  resolved addresses and TLS trust (single use, 5 minutes, bound to the paired
  session, cancelled after three wrong codes). A request opens no connection,
  and changed DNS answers are never approved automatically. The code shows
  that someone at the console relayed it; it cannot show that they read the
  request.
- Each company connection re-validates the approved DNS identity and requires
  TLS verified against the target's trust source: the configured CA, an
  uploaded CA bundle checked by SHA-256 on every connection, or the Windows
  certificate store. A missing, changed or unknown trust source refuses the
  connection; there is no fallback. Python's `VERIFY_X509_STRICT` flag is off,
  as PyMySQL set it before; chain and host-name verification always apply.
- Host names must be ASCII (no look-alike Unicode names) and console output
  escapes every value, so a page-supplied name cannot rewrite the approval
  display. The connector's HTTP access log is off.
- Console browser sessions require a single-use pairing code shown only in the
  connector console. Sessions are held in memory and cannot manage targets.
- Evidence queries are fixed or bounded: `SELECT 1`, `EXPLAIN` and fixed
  metadata queries. There is no generic SQL endpoint, and the submitted SQL is
  never executed (never `EXPLAIN ANALYZE`).
- Local evidence uses only the MySQL login supplied with that validation, on
  one connection to the selected database that is closed when the validation
  ends. The login is not saved and there is no other credential source.
- MySQL account privileges are the authorization boundary; the validator's
  statement restrictions are the application safety boundary.
- Every evidence connection, local and company, is set to read-only
  transactions and MySQL must confirm it (`@@SESSION.transaction_read_only`
  reads back as 1) before any evidence query, and again on the same cursor
  immediately before each plan request. Without that confirmation nothing is
  sent, the connection is closed and no further evidence is collected on it.
- The read-only transaction is a second control, not a guarantee about
  functions. The MySQL manual says a read-only transaction prohibits changes
  to tables, but temporary tables stay writable, and it does not stop a
  function from sleeping, taking locks or otherwise using the server. It is
  also a session setting, not a privilege: it does not replace a
  least-privileged account. Whether a real server keeps it through every
  route (for example a connection-multiplexing proxy) has not been tested.
- A plan request is sent only when the exact outgoing statement is one plain
  `SELECT` with no `INTO`, no locking clause and no unqualified `DUAL` (the
  parser rewrites `FROM DUAL` as a quoted table name), and every word written
  directly before `(` in both the submitted text and the outgoing text is on a
  reviewed list of MySQL 8.4 built-in functions and reserved syntax words
  (`backend/db_evidence.py`, `PERMITTED_CALL_NAMES`). A name sqlglot happens to
  recognise is not enough: names such as `SPLIT` or `LEVENSHTEIN` are not MySQL
  built-ins, and MySQL resolves them to a loadable or stored function. Quoted
  and schema-qualified calls (`` `f`(x) ``, `db.f(x)`) are always refused, as
  is any name that is not a plain ASCII word (`fünf(x)`, `1split(x)`) and any
  literal written before `(` (`9e(x)`),
  and so are functions that sleep, wait, take locks, read files, or read or
  change session state. A statement that fails this check is still analysed;
  only its plan is not requested. This relies on the manual's rule that an
  unqualified built-in name resolves to the built-in; how a real server
  resolves and evaluates functions during `EXPLAIN` has not been tested.
- `UPDATE`, `DELETE` and everything else get no plan request, locally or
  through the connector, so the validator never needs an account with write
  privileges. There is no writable evidence connection and no switch to
  enable one.
- Each result reports its database evidence from what was actually collected
  (the per-statement `evidence` object). Missing or failed evidence never
  lowers a risk score and never changes confidence. A plan is reported only
  for a statement the validator parsed faithfully: a `SELECT … INTO` in any
  form is not analysed and gets no plan request, locally and through the
  connector.
- API responses, including request-validation errors, do not include submitted
  credential values.
- Submitted SQL is not stored. The page keeps the SQL, its result and the History
  list in memory only, and they are gone when the window is closed or reloaded.
- Submitted SQL is not logged. The SQL parser's own warnings quote the whole
  statement (including any password in `ALTER USER ... IDENTIFIED BY`), so
  they are silenced. The log is replaced each time the app starts
  and can be deleted: `%LOCALAPPDATA%\MySQLDBAValidator\logs\backend.log` on
  Windows, `~/.local/state/MySQLDBAValidator/logs/backend.log` on macOS.
- **Update check and update download (the only requests to the internet).** When the page opens,
  the app asks GitHub for the latest official release, at most once per
  start: one `GET` with no body to
  `https://api.github.com/repos/realspinn/mysql-dba-validator/releases/latest`,
  over TLS with certificate and host-name verification. It sends no SQL,
  login, host name, schema or other connection details. GitHub sees your IP
  address and a User-Agent naming the installed version
  (`MySQL-DBA-Validator/<version>`). A newer release is shown as a
  dismissible notice with a link to its official release page. Any failure
  (offline, timeout, failed TLS verification, rate limit, unexpected answer)
  shows nothing. Only this server's own loopback page can trigger it
  (`POST /api/update-status`, checked like the heartbeat), so it does not run
  when the page is served to other machines. To turn it off, set the
  environment variable `MDV_UPDATE_CHECK=off` (or add that line to the `.env`
  file in the data folder, `%LOCALAPPDATA%\MySQLDBAValidator\` on Windows):
  nothing is sent, and no update is offered.

  Only when the user chooses **Update**, the packaged Windows app downloads the
  setup file for Windows x64 (`backend/update_download.py`; a portable copy of an
  older release downloads the ZIP, when a release has one). It fetches only
  the file the check found: exact name, uploaded state, plausible size, a
  SHA-256 digest from GitHub's API and the official download address, over
  verified HTTPS, following redirects only to GitHub's download hosts. It
  checks the size, the SHA-256 digest and the contents (for a ZIP: one release
  folder, no absolute, drive, backslash or `..` paths, the app inside, intact
  data; for a setup file: a Windows program), then marks the file as downloaded
  from the internet (Mark of the Web), so SmartScreen checks it as after a
  browser download. Anything that fails is deleted. Nothing runs until the user
  chooses **Install** and confirms (`POST /api/update-apply`, windowed app only,
  checked like the update check, takes no data). The app hashes the file again,
  then starts it through the Windows shell: the setup file with its normal
  wizard, or, for a portable copy, the app in a newly unpacked folder beside the
  old one, which is left untouched. The started process does not get the values
  the app read from its `.env` file. The
  digest shows the file is the one published on the official release page,
  not who built it (the app is not code signed). Downloads live only in
  `%LOCALAPPDATA%\MySQLDBAValidator\updates\` and are removed once that
  version or a later one runs. The update endpoints (`/api/update-check`,
  `-download`, `-progress`, `-cancel`, `-show`, `-apply`) are checked like the
  update status and are not served in static-only mode. On macOS, and when
  running from source, the notice links to the release file and the browser
  downloads it, so Gatekeeper checks it as any download. Setup installs for the
  current user only and never asks for administrator rights.
- The website's server (static-only mode or homepage preview) sends one fixed GET to
  GitHub's release list, `api.github.com`, at most once an hour
  per process, to show the newest release's `New:` line. In static-only mode the
  first request is made at startup. Visitors' browsers do not
  contact GitHub; `MDV_UPDATE_CHECK=off` turns it off.

## Known limitations

- End-to-end use against real company infrastructure has not been verified.
  That includes company MySQL, VPN/LAN and company TLS.
- Software running as the same Windows user can read the connector console
  and change the target registry and trust files, or read the application's
  engine and click its confirmation box. Target approval does not protect
  against that.
- There is no user authentication. The tool is for a single user on their own
  machine, or a trusted self-hosted setup. It is not an internet-facing
  service, except in the static-only mode (`MDV_PUBLIC_DEMO=1`), which is
  different: the server refuses every database and connector operation; see
  [docs/public-demo.md](docs/public-demo.md).
- Local evidence runs with the privileges of the login you enter, so prefer
  the least-privileged account that can review the SQL.
- `UPDATE`/`DELETE` statements get no execution-plan evidence, locally or
  through the connector, because evidence connections are read-only and MySQL
  refuses `EXPLAIN` of writes there. Static analysis and table metadata still
  apply; a unique key confirmed in table metadata can still bound a write to at
  most one row.
- Grant the evidence account only what review needs: `SELECT` on the tables
  under review (for `EXPLAIN SELECT` and table metadata). Do not grant `UPDATE`
  or `DELETE` to obtain plans; the validator never requests write plans.
- Release builds are not code-signed. Verify the published SHA256 checksum.
