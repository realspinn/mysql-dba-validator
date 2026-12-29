# MySQL DBA Validator

**How risky is this SQL, and how sure are we about that?**

MySQL DBA Validator helps DBAs review MySQL SQL from tickets before it is run. Paste up to 16 statements to get deterministic risk scores, confidence, findings and a review checklist. Optionally, collect limited read-only evidence from a database.

It supports DBA judgement; it does **not** guarantee that SQL is safe.

**Current release: [v0.15.0](https://github.com/realspinn/mysql-dba-validator/releases/tag/v0.15.0)** · Pre-1.0 · A desktop application for Windows x64.

![The consequence map for an ALTER TABLE on a made-up shop database: counts of what can stop or break the change, a diagram of the tables, views, trigger, index and procedure connected to the changed table, and a list of what to check first](docs/images/validator-consequence-map.png)

*Consequence map: what a change can reach, the evidence for it and what is still unknown. Made-up data on a local test server. See [the map's documentation](docs/change-consequence-map.md).*

![The SQL review screen: four made-up statements in the editor and the result beside them, with overall risk CRITICAL 100/100 from statement 2 (a DELETE with no WHERE clause), confidence LIMITED, static analysis, and the execution plan, filter, limitation and unknown rows](docs/images/validator-sql-review.png)

*SQL review: paste the SQL, review it, and read the result next to it.*

![The dashboard for the same review: overall risk, confidence, statement count and review status, a priority findings table, the DBA actions and the evidence list, where table metadata and the execution plan are marked not collected](docs/images/validator-dashboard.png)

*Dashboard: the same review at a glance.*

![Settings, Company Connector: a made-up reporting server marked Production and in use, with the result of a passed connection test listing DNS, certificates, TCP, handshake, TLS and sign-in](docs/images/validator-settings.png)

*Settings: a company connection and the result of its test.*

The review and dashboard screenshots show made-up SQL reviewed with static analysis only, without a database login.

## What it does

- **Risk:** classifies and scores each statement using explicit rules. A batch takes the highest statement score; scores are not added together.
- **Confidence:** reported separately as `HIGH`, `LIMITED` or `LOW`. It describes how well the available evidence supports the assessment, not whether the SQL is safe.
- **Findings:** explains score reasons, known write scope, unknowns and DBA checks.
- **Database evidence (optional):** collects limited evidence such as an eligible plain-`SELECT` execution plan and table metadata. Results distinguish collected, unavailable and failed evidence.
- **Optimization advice:** flags selected SQL patterns using fixed advisory rules. It does not rewrite SQL, change risk scores or measure performance.
- **Observed performance (optional):** on request, reads the statement families MySQL has already recorded for one schema in Performance Schema. It does not measure the SQL in your review and never changes a result. See [docs/historical-schema-workload.md](docs/historical-schema-workload.md).
- **Lock diagnostics (optional):** on request, shows current InnoDB row lock waits in one schema: the waiting and blocking sessions, table, index and lock modes. Nothing is killed, committed or rolled back. See [docs/innodb-lock-waits.md](docs/innodb-lock-waits.md).
- **Consequence map (optional):** from a reviewed statement, shows what the change could affect (foreign keys, views, triggers, documented DDL behaviour), the evidence for each point and what stays unknown. See [docs/change-consequence-map.md](docs/change-consequence-map.md).
- **Settings:** company connections, startup and confirmation choices, theme and background motion, and a redacted diagnostic report you can read before copying.
- **No submitted SQL execution:** the validator never executes the SQL being reviewed. Risk decisions are deterministic; no AI or LLM makes them.

## Important limitations

- Risk and confidence are assessments, not guarantees. Review the SQL yourself before running it.
- SQL the parser cannot fully read is reported as **not analysed**, not treated as low risk. Some valid MySQL syntax is unsupported; see the [evidence contract](docs/v2-database-evidence-contract.md).
- A `SELECT` can still have effects, for example through locking clauses or functions. The validator applies restrictions, but cannot establish what an arbitrary stored function does.
- Optimization advice identifies patterns in SQL text. It cannot see the data, indexes or column types, and does not prove that a suggested change is equivalent or faster.
- **Live validation is limited.** The v0.8.0 adviser rules and `FROM DUAL` handling have not been checked against a real MySQL server. The Host check is covered by automated tests. Observed performance and lock diagnostics were checked against a disposable MySQL 8.4 server in CI only. Company infrastructure, VPN and company TLS are not verified. See [VERIFICATION.md](VERIFICATION.md).
- The Windows installer is not code-signed, so SmartScreen may warn. New releases have no macOS build.
- The in-app update (Windows) is covered by automated tests and by a packaged end-to-end run on a GitHub-hosted runner against a stand-in release. Clicking through the setup wizard and the Windows security prompts has not been tested by hand.
- The app is designed for one user on one machine; it has no user authentication.

## Download and run (Windows)

Download `MySQL-DBA-Validator-v0.15.0-windows-x64-setup.exe` from the [latest release](https://github.com/realspinn/mysql-dba-validator/releases/latest). It is the only download.

<img src="docs/images/validator-desktop-start.png" width="420" alt="The Windows application's start-up screen: the database mark, the name MySQL DBA Validator and the line Starting the analysis engine">

**Requirements**

- Windows 10 or Windows 11, 64-bit. It has been tested on Windows 10 22H2 and on GitHub's Windows Server runners; Windows 11 has not been tested.
- The Microsoft Edge WebView2 Runtime, which is part of Windows 11 and of up to date Windows 10. If it is missing, the application says so and gives Microsoft's download address. The installer does not include it.
- No Python, no browser and no database. MySQL is optional: static analysis works without it, offline.

**Install**

1. Check the file (PowerShell) and compare with the SHA-256 in the release notes:

   ```powershell
   Get-FileHash .\MySQL-DBA-Validator-v0.15.0-windows-x64-setup.exe -Algorithm SHA256
   ```

2. Run it. The installer is not code-signed, so SmartScreen may warn; do not turn off Windows security features to get past it. It installs for your user only, without administrator rights, into `%LOCALAPPDATA%\Programs\MySQL DBA Validator`, and adds a Start menu shortcut and an optional desktop shortcut. It does not start with Windows or add a service.
3. Open **MySQL DBA Validator** from the Start menu. A start-up screen appears, then the application in its own window. Closing the window stops everything.

**Connections**

Both connectors are part of the one application. There is nothing else to start and no code to type.

- **Local:** MySQL on this computer (`127.0.0.1:3306`). Enter your login and choose **Connect**.
- **Company:** open **Settings > Company Connector**, choose **Add connection**, enter a name, host name, port and which certificates to trust, then confirm the Windows box that shows the server's addresses. **Test** signs in without sending any SQL. Choose **Use**, then in SQL review enter your login and choose **Discover databases**. Connections are saved on this computer. A password is saved only if you ask for it, in Windows Credential Manager.

Company servers must offer TLS. The application refuses addresses on this computer, checks that the host still resolves to the approved addresses, and uses a read-only session. See [connector/README.md](connector/README.md).

**Updating**

The application checks GitHub for a newer release at startup, and **Check for updates** in the sidebar checks again. **Update** downloads the new setup file and verifies its size and the SHA-256 digest from GitHub; **Install** asks you to confirm, closes the application and opens the setup window. Nothing runs without that confirmation. GitHub receives your IP address and the installed version; no SQL, login or connection details are sent. Set `MDV_UPDATE_CHECK=off` to disable the check. Details: [SECURITY.md](SECURITY.md#security-model-in-brief).

**Coming from 0.13.0**

Choose **Update**, then **Install**, or run the new setup file. The separate Console shortcut is removed and saved company targets appear in the application. Close any Console window first.

**Coming from 0.12.4 or earlier**

- Installed with Setup (0.12.3 or 0.12.4): choose **Update**, then **Install**. Older installed versions: download the setup file, close the app and run it.
- Portable ZIP copy: close it, then run the setup file once. There is no new ZIP. Saved company targets and your `.env` file are kept.
- Theme and layout choices were stored by your browser; choose them once again in the application.
- macOS: no new builds are published. The [v0.12.4](https://github.com/realspinn/mysql-dba-validator/releases/tag/v0.12.4) build remains available.

To uninstall, use Windows **Settings > Apps > Installed apps**. Your data in `%LOCALAPPDATA%\MySQLDBAValidator` is kept; delete that folder yourself if you want it gone.

## Online demo

The [online demo](https://mysql-dba-validator-demo.onrender.com/) runs static analysis in your browser. It accepts no database login and offers no download of its own. It is deployed by hand, so it can be older than the latest release.

## Quick start

1. Open the app and paste the SQL from the ticket.
2. Choose **Validate SQL**.
3. Review the risk and confidence, then inspect each statement's findings, evidence and checklist.
4. Verify the change independently before running it.

Without a database login, analysis is based on SQL text only. Optional database evidence uses read-only connections. Company databases are reached only through the company connector and targets you approved; see [connector/README.md](connector/README.md).

## Documentation

| Document | What it covers |
| --- | --- |
| [Architecture](ARCHITECTURE.md) | Components, request flows, scoring and evidence model |
| [Change Consequence Map](docs/change-consequence-map.md) | What the map reads, what its labels mean and its limits |
| [Evidence contract](docs/v2-database-evidence-contract.md) | Result fields, evidence rules and known analysis limitations |
| [Security policy](SECURITY.md) | Security boundaries and private vulnerability reporting |
| [Verification](VERIFICATION.md) | What has and has not been tested |
| [Company connector](connector/README.md) | Company-target rules, and the separate console used when running from source |
| [Hosted online demo](docs/public-demo.md) | The static-only public mode (`MDV_PUBLIC_DEMO=1`) and its deployment |
| [Contributing](CONTRIBUTING.md) | Development setup, tests and pull requests |
| [Releasing](RELEASING.md) | Maintainer release procedure |
| [GitHub Releases](https://github.com/realspinn/mysql-dba-validator/releases) | Downloads, release notes and checksums |

## Run from source

Requires Python 3.14. From the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn backend.main:app --host 127.0.0.1 --port 8420
```

Open `http://127.0.0.1:8420`. Run the test suite with `python -m pytest -q` and check dependencies with `pip check`. More detail is in [CONTRIBUTING.md](CONTRIBUTING.md).

## Help and contributions

Report bugs and request features in [GitHub Issues](https://github.com/realspinn/mysql-dba-validator/issues). Use made-up SQL; never post credentials, company hostnames or customer data. Report security vulnerabilities privately using the process in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE).
