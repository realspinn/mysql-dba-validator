MySQL DBA Validator - Windows desktop application
=================================================

Deterministic risk review for MySQL ticket SQL. Paste SQL into the window and
get the statement classification, a risk score, confidence, findings and a DBA
checklist. The submitted SQL is never executed. Python is not required.

The application is in the Start menu as MySQL DBA Validator. It is installed in
%LOCALAPPDATA%\Programs\MySQL DBA Validator. To upgrade it, use Update in the
application, or close it and run the newer setup file. Uninstall it from
Windows Settings > Apps; your data (below) is kept.


RUN
---
1. Open MySQL DBA Validator from the Start menu.
2. A start-up screen appears, then the application in its own window. No
   browser is used.
3. To stop, close the window; nothing keeps running. Opening it again while it
   is open brings that window to the front.

The window needs the Microsoft Edge WebView2 Runtime, which is part of
Windows 11 and of up to date Windows 10. If it is missing, the app says so and
gives Microsoft's download address.

Local and company connections are both in this window (see COMPANY TARGETS
below). There is nothing else to start.

Windows SmartScreen may warn about an unrecognised app because this build is
not code-signed. Verify the SHA256 checksum published with the release before
choosing "More info" > "Run anyway".

Verify a downloaded setup file (PowerShell):
    Get-FileHash .\MySQL-DBA-Validator-v<version>-windows-x64-setup.exe -Algorithm SHA256
and compare with the SHA-256 in the release notes.


WHAT RUNS
---------
- MySQL-DBA-Validator.exe: the application window. It starts its own engine
  (MySQL-DBA-Validator Console.exe, with no window) on a port Windows picks on
  127.0.0.1, which answers only this window. The company connector runs inside
  it. No console window and no other port.
- MySQL-DBA-Validator Console.exe: the web page and API on
  http://127.0.0.1:8420 for a browser, plus the local
  connector on 127.0.0.1:8765 (this machine only), used only for approved
  remote/company MySQL targets. Its console window is the connector's
  terminal: it shows the pairing code and accepts operator commands. Type
  "help" there for the commands.

Static SQL validation needs no database and no configuration.


YOUR DATA
---------
The program folder is never written to. Per-user data lives in:

    %LOCALAPPDATA%\MySQLDBAValidator\
        connector-targets.json   approved company targets (no credentials)
        company-profiles.json    other connection settings (no passwords)
        connector-targets.access.json
                                 connection profiles (no passwords or keys)
        trust\                   CA bundle files added from the page
        logs\desktop.log         the application's log, replaced on each start
        logs\backend.log         the Console edition's log, replaced on each start
        webview\                 the window's saved settings (theme and layout)
MySQL usernames and passwords typed for a review are used for that request
only. A saved company connection keeps its username in company-profiles.json.
Its password is kept only if you choose to save it, in Windows Credential
Manager. Passwords are never written to these files or the logs.

Update notice: once per start, the web app asks GitHub
(api.github.com) for the latest official release, and the page shows a
dismissible notice with a link to its release notes when it is newer. GitHub
sees your IP address and the installed version; no SQL, login or connection
details are sent. To turn it off, add the line MDV_UPDATE_CHECK=off to a file
named .env in the folder above (or set it as an environment variable).

Updating: choose Update in the notice, or Check for updates in the sidebar.
The app downloads the new setup file into the updates folder inside the folder
above and verifies it (size and the SHA-256 digest published by GitHub).
Nothing runs until you choose Install and confirm. The app then closes and the
setup window opens. Finish it to install the new version over this one. If you
cancel it, open the app again from the Start menu. Windows asks you to confirm
("The publisher could not be verified"), because the app is not code signed:
choose Run. The prompt can appear behind the window. The Console edition only
downloads.
Going back after a Setup update: uninstall, then run the previous setup file.
Your saved settings in the folder above are not removed.

LOCAL MYSQL EVIDENCE
--------------------
For EXPLAIN/metadata evidence against MySQL on this machine (127.0.0.1:3306),
enter your MySQL login in the page, choose "Discover databases", select a
database and choose "Review SQL". Evidence uses that login, on one connection to the
selected database that is closed when the validation ends. No configuration
file is needed and the login is not saved.

Your MySQL account's privileges decide what evidence is possible: EXPLAIN
needs the same privileges as the statement it explains. The validator never
runs the SQL you submit; it only runs EXPLAIN of a plain SELECT and fixed
metadata queries, on a read-only connection. UPDATE and DELETE get no
execution plan (MySQL refuses EXPLAIN of writes on a read-only connection);
static analysis and table metadata still apply. Each result says which
evidence it has: whether table metadata was collected (and whether each table
was found), whether an execution plan was collected, and if not, why.

If evidence is missing, the result says why (for example, no login entered,
login rejected, database not found, or missing privileges).


OPTIONAL: COMPANY TARGETS
-------------------------
Company MySQL connections always use TLS, verified against the certificates
that sign the company servers.

1. Open Settings > Company Connector and choose Add connection. Enter a name,
   host name and port, and choose the certificates to trust: the Windows
   certificate store or a CA bundle file.
2. A Windows box shows the host, port, resolved addresses and certificates.
   Check them and choose OK. It may appear behind the window.
3. Choose Test to check the sign-in, then Use. In SQL review, enter your own
   MySQL login (unless you saved it), discover databases and review.

Remove a connection with its Remove button; the same box confirms it, and any
saved password is deleted. A password is saved only if you ask for it, in
Windows Credential Manager. Other programs running as your Windows user can
read it. Uninstalling keeps saved passwords: remove the connections first.
Your network or VPN must already reach the server.

To reach a server through an SSH bastion, or to sign in with AWS IAM,
Microsoft Entra or a client certificate, open Connection profiles under the
saved connection, add a profile and choose Use. AWS IAM and Microsoft Entra
need the AWS or Azure command line tool and have not been tested against a real
cloud database. SSH passwords and key passphrases are forgotten when the
application closes.

SSH support uses Paramiko (LGPL-2.1). Its licence is in the _internal folder
and its source is at https://github.com/paramiko/paramiko.

A CA bundle must be PEM text ("-----BEGIN CERTIFICATE-----" blocks, CA
certificates only, no private key, up to 256 KiB). A binary (DER) certificate
is refused, and renaming it to .pem does not convert it. A .cer file is often
DER (PowerShell's Export-Certificate writes .cer files as DER), so export the
CA certificates as PEM, then open the file in Notepad and check that it holds
only such blocks.

Note: company-infrastructure end-to-end use (real company MySQL, VPN, company
TLS) has not yet been verified for this release.


TROUBLESHOOTING
---------------
- "port(s) ... already in use" (Console edition): it is already running (close
  its window), or another program uses port 8420 or 8765. The application
  window does not use those ports.
- "... is still running, so this copy cannot start yet": another version of
  the validator (usually the one you updated from) is still running. Close it
  as the message says, then open this copy again.
- The window says the engine stopped: close it and open the app again, and
  read %LOCALAPPDATA%\MySQLDBAValidator\logs\desktop.log.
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
- The Console edition did not start: read logs\backend.log in the same folder.
