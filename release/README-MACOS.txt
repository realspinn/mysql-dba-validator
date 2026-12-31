MySQL DBA Validator - macOS (Apple Silicon)
===========================================

Deterministic risk review for MySQL ticket SQL. Paste SQL into the page and get
the statement classification, a risk score, confidence, findings and a DBA
checklist. Python is not required; everything needed is in the app.

This build is for Macs with Apple Silicon (M-series). It does not run on Intel
Macs. The minimum supported macOS version has not yet been independently
verified (the app declares macOS 11).


RUN
---
1. Drag "MySQL DBA Validator" to the Applications folder.
2. Open "MySQL DBA Validator" from Applications.
3. Your browser opens http://127.0.0.1:8420. The app has no window and no Dock
   icon; the page is its user interface.
4. To stop, close the page. The app stops on its own about 15 minutes after the
   last page of it was closed.

If the app is already running, browse to http://127.0.0.1:8420.

Signing: check the release notes of the build you downloaded. A build from the
project's release page says there whether it is signed with a Developer ID and
notarized by Apple. Test builds from the project's CI are unsigned: macOS will
not open them normally, and they are not meant for general use.

Verify a download against the SHA256 checksum published with it (Terminal):

    shasum -a 256 <downloaded file>

and compare with the .sha256 file published next to it.


WHAT RUNS
---------
- MySQL DBA Validator (the app): the web page and validation API on
  http://127.0.0.1:8420 (this machine only). No connector: static validation
  and local MySQL evidence.
- MySQL-DBA-Validator Console, inside the app: the same web page and API, plus
  the local connector on 127.0.0.1:8765 (this machine only), used only for
  approved remote/company MySQL targets. Run it from Terminal (see COMPANY
  TARGETS below); Terminal is the connector's operator console: it shows the
  pairing code and accepts operator commands. Type "help" there. Press Ctrl+C
  or close the Terminal window to stop it.

Static SQL validation needs no database and no configuration.


YOUR DATA
---------
The app is never written to. Per-user data lives in:

    ~/.local/state/MySQLDBAValidator/
        connector-targets.json   approved company targets (no credentials)
        trust/                   CA bundle files added from the page
        logs/backend.log         web app log, replaced on each start

(or $XDG_STATE_HOME/MySQLDBAValidator/ if XDG_STATE_HOME is set). MySQL
usernames and passwords typed into the page are used for that request only.
They are not written to disk, the target registry, the logs or browser storage.

Update notice: once per start, the web app asks GitHub (api.github.com) for
the latest official release, and the page shows a dismissible notice with a
link to its release notes when it is newer. GitHub sees your IP address and
the installed version; no SQL, login or connection details are sent, and
the app downloads and installs nothing itself: the notice's Download link
gets the release file through your browser, and you install it as the first
time. This check has not been tested on a Mac;
if the app cannot verify GitHub's certificate, no notice is shown. To turn it
off, add the line MDV_UPDATE_CHECK=off to a file named .env in the folder
above (or set it as an environment variable).

Updating (from any version): close the app (close its Terminal window, or
close its browser page and wait up to 15 minutes for it to stop; if it is
still running, the new copy says so instead of starting). Download the macOS
file from the release page (the macos-arm64-unsigned ZIP, checked against its
.sha256 file, or a signed disk image if the release provides one), and replace
the app in Applications with the new one. macOS asks again before opening an
unsigned app, as on the first install. Saved targets and the .env file in the
folder above, and the theme in your browser, are kept. logs/backend.log is
replaced when the new version starts: copy it first if you need it. The app
never saves logins; if you put MYSQL_* settings in .env yourself, that file
stays as it is.


LOCAL MYSQL EVIDENCE
--------------------
For EXPLAIN/metadata evidence against MySQL on this Mac (127.0.0.1:3306),
enter your MySQL login in the page, choose "Discover databases", select a
database and validate. Evidence uses that login, on one connection to the
selected database that is closed when the validation ends. The login is not
saved.

Your MySQL account's privileges decide what evidence is possible. The validator
never runs the SQL you submit; it only runs EXPLAIN of a plain SELECT and fixed
metadata queries, on a read-only connection. UPDATE and DELETE get no
execution plan (MySQL refuses EXPLAIN of writes on a read-only connection);
static analysis and table metadata still apply. Each result says which
evidence it has, and if evidence is missing, why.


OPTIONAL: COMPANY TARGETS THROUGH THE CONNECTOR
-----------------------------------------------
Company MySQL connections always use TLS, verified against a CA certificate
bundle that signs the company servers. Start the Console in Terminal:

    "/Applications/MySQL DBA Validator.app/Contents/MacOS/MySQL-DBA-Validator Console" --tls-ca /path/to/company-ca.pem

--tls-ca is the connector's CA bundle, used by targets registered in this
Terminal window. Without it the connector still starts, but those targets are
refused.

Paste the pairing code from Terminal into the page. Then add a target in one of
two ways; both need the Terminal window:
- From the page: under "Add a remote connection", enter a name, host name and
  port, and choose the trusted certificates: the connector CA bundle
  (--tls-ca) or a CA bundle file. "Windows certificate store" works only on
  Windows; macOS refuses it (the Keychain is not used). Terminal then shows the
  request (host, port, resolved addresses, certificates) and a one-time
  approval code. Check it, then enter the code in the page within 5 minutes.
- In Terminal: "register <id> <host> <port> <name>", then "approve <id>".
  These targets use the --tls-ca bundle.
Then in the page: choose the target, enter your own MySQL login, discover
databases, validate. The page can only ask for a target; nothing is approved
without the code shown in Terminal.

A CA bundle must be PEM text ("-----BEGIN CERTIFICATE-----" blocks, CA
certificates only, no private key, up to 256 KiB). A binary (DER) certificate
is refused, and renaming it to .pem does not convert it: export the CA
certificates as PEM, then open the file in a text editor and check that it
holds only such blocks.

Other options: --registry <file>, --session-ttl <seconds>,
--allow-origin <origin>, --no-browser. Run it with --help for details.

Note: company-infrastructure end-to-end use (real company MySQL, VPN, company
TLS) has not yet been verified for this release.


THIRD PARTY LICENCE
-------------------
SSH support uses Paramiko (LGPL-2.1). Its licence is inside the app bundle and its
source is at https://github.com/paramiko/paramiko.


TROUBLESHOOTING
---------------
- "port ... already in use": the validator is already running (close its page
  and wait, or stop the Console in its Terminal window), or another program
  uses port 8420 or 8765.
- "... is still running, so this copy cannot start yet": another version of
  the validator (usually the one you updated from) is still running. Close it
  as the message says, then open this copy again.
- The page does not open: browse to http://127.0.0.1:8420 yourself.
- "cannot load target registry": the registry file named in the message could
  not be loaded. The program refuses to start rather than change it. After an
  upgrade, one cause is a saved target whose host name the current, stricter
  rules refuse (a non-ASCII name, a last part that does not start with a
  letter such as db.1corp, or more than 253 characters); the message then ends
  in invalid_target:targets[N], the entry's position counting from 0. Keep a
  copy of the file and the trust folder next to it, remove only that entry,
  start again and add the target again with a name the current rules accept
  (it needs approval again): the xn-- form of a non-ASCII name, or, when the
  old name has no valid form, another DNS name or alias that resolves to the
  same server, if your DNS provides one. Otherwise the file is damaged: move
  or fix it.
- The web app did not start: read ~/.local/state/MySQLDBAValidator/logs/backend.log.
