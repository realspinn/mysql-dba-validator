# MySQL DBA Validator

**How risky is this SQL, and how sure are we about that?**

MySQL DBA Validator helps DBAs review MySQL SQL from tickets before it is run. Paste up to 16 statements to get deterministic risk scores, confidence, findings and a review checklist. Optionally, collect limited read-only evidence from a database.

It supports DBA judgement; it does **not** guarantee that SQL is safe.

**Current release: [v0.12.4](https://github.com/realspinn/mysql-dba-validator/releases/tag/v0.12.4)** · Pre-1.0 · Windows x64 installer and portable ZIP, and unsigned macOS Apple Silicon builds.

![The consequence map for an ALTER TABLE on a made-up shop database: counts of what can stop or break the change, a diagram of the tables, views, trigger, index and procedure connected to the changed table, and a list of what to check first](docs/images/validator-consequence-map.png)

*Consequence map (in development, not part of the v0.12.4 release): what a change can reach, the evidence for it and what is still unknown. Made-up data on a local test server. See [the map's documentation](docs/change-consequence-map.md).*

![The SQL review screen: four made-up statements in the editor and the result beside them, with overall risk CRITICAL 100/100 from statement 2 (a DELETE with no WHERE clause), confidence LIMITED, static analysis, and the execution plan, filter, limitation and unknown rows](docs/images/validator-sql-review.png)

*SQL review: paste the SQL, review it, and read the result next to it.*

![The dashboard for the same review: overall risk, confidence, statement count and review status, a priority findings table, the DBA actions and the evidence list, where table metadata and the execution plan are marked not collected](docs/images/validator-dashboard.png)

*Dashboard: the same review at a glance.*

Both screenshots show made-up SQL reviewed with static analysis only, without a database login.

## What it does

- **Risk:** classifies and scores each statement using explicit rules. A batch takes the highest statement score; scores are not added together.
- **Confidence:** reported separately as `HIGH`, `LIMITED` or `LOW`. It describes how well the available evidence supports the assessment, not whether the SQL is safe.
- **Findings:** explains score reasons, known write scope, unknowns and DBA checks.
- **Database evidence (optional):** collects limited evidence such as an eligible plain-`SELECT` execution plan and table metadata. Results distinguish collected, unavailable and failed evidence.
- **Optimization advice:** flags selected SQL patterns using fixed advisory rules. It does not rewrite SQL, change risk scores or measure performance.
- **Observed performance (optional):** on request, reads the statement families MySQL has already recorded for one schema in Performance Schema. It does not measure the SQL in your review and never changes a result. See [docs/historical-schema-workload.md](docs/historical-schema-workload.md).
- **Lock diagnostics (optional):** on request, shows current InnoDB row lock waits in one schema: the waiting and blocking sessions, table, index and lock modes. Nothing is killed, committed or rolled back. See [docs/innodb-lock-waits.md](docs/innodb-lock-waits.md).
- **Consequence map (optional):** from a reviewed statement, shows what the change could affect (foreign keys, views, triggers, documented DDL behaviour), the evidence for each point and what stays unknown. See [docs/change-consequence-map.md](docs/change-consequence-map.md).
- **No submitted SQL execution:** the validator never executes the SQL being reviewed. Risk decisions are deterministic; no AI or LLM makes them.

## Important limitations

- Risk and confidence are assessments, not guarantees. Review the SQL yourself before running it.
- SQL the parser cannot fully read is reported as **not analysed**, not treated as low risk. Some valid MySQL syntax is unsupported; see the [evidence contract](docs/v2-database-evidence-contract.md).
- A `SELECT` can still have effects, for example through locking clauses or functions. The validator applies restrictions, but cannot establish what an arbitrary stored function does.
- Optimization advice identifies patterns in SQL text. It cannot see the data, indexes or column types, and does not prove that a suggested change is equivalent or faster.
- **Live validation is limited.** The v0.8.0 adviser rules and `FROM DUAL` handling have not been checked against a real MySQL server. The Host check is covered by automated tests. Observed performance and lock diagnostics were checked against a disposable MySQL 8.4 server in CI only. Company infrastructure, VPN and company TLS are not verified. See [VERIFICATION.md](VERIFICATION.md).
- The Windows build is not code-signed. The macOS build is ad hoc signed, not notarized, and has not been tested on a real Mac.
- The in-app update (Windows) is covered by automated tests and by a packaged end-to-end run on a GitHub-hosted runner against a stand-in release. Clicking through the setup wizard and the Windows security prompts has not been tested by hand.
- The app is designed for one user on one machine; it has no user authentication.

## Download and run

Get the ZIP and its matching `.sha256` file from the [v0.12.4 release page](https://github.com/realspinn/mysql-dba-validator/releases/tag/v0.12.4). Verify the checksum before running the application.

**Windows x64** has two downloads. Both run the same application, in its own window on your computer (it needs the Microsoft Edge WebView2 Runtime, part of Windows 11 and of up to date Windows 10). Python is not needed, and MySQL is optional (static analysis works without it).

<img src="docs/images/validator-desktop-start.png" width="420" alt="The Windows application's start-up screen: the database mark, the name MySQL DBA Validator and the line Starting the analysis engine">

- **Installer** (`MySQL-DBA-Validator-v<version>-windows-x64-setup.exe`) for a normal Windows installation. It installs for your user only, without administrator rights, into `%LOCALAPPDATA%\Programs\MySQL DBA Validator`, and adds Start menu shortcuts (the application, and the Console edition for company targets) and an optional desktop shortcut. It does not start with Windows or add a service. The installer is not in v0.11.0; it comes with the first release that lists a `-setup.exe` file.
- **Portable ZIP** (`MySQL-DBA-Validator-v<version>-windows-x64.zip`) if you prefer to extract and run it, or cannot install software.

Verify either file before running it (PowerShell), and compare with the `.sha256` file or the value on the release page:

```powershell
Get-FileHash .\<file name> -Algorithm SHA256
```

*Installer:* run the setup file, choose a folder if you want a different one, and finish. Start **MySQL DBA Validator** from the Start menu; the application opens in its own window. Closing the window stops everything (the Console edition opens a console window and your browser, and stops when you close the console window). To upgrade, download the newer setup file, close the app, and run it: it upgrades the same installation. Setup will not close a running copy for you and will not replace a newer version with an older one. To uninstall, use Windows **Settings > Apps > Installed apps**. Uninstalling keeps your data in `%LOCALAPPDATA%\MySQLDBAValidator` (approved targets, your `.env`, trust files, logs); delete that folder yourself if you want it gone.

*Portable ZIP:* extract it and run `MySQL-DBA-Validator.exe`. The application opens in its own window.

For approved company targets, run the Console edition (`MySQL-DBA-Validator Console.exe`, or the **Console (company connector)** Start menu shortcut) instead; it provides the local connector's operator console. Company access still needs the connector's pairing and target approval, unchanged. See [connector/README.md](connector/README.md).

Neither Windows download is code-signed, so Windows SmartScreen may warn about them. That is a limit of these releases, not a sign the file is safe or unsafe: check the checksum, and do not turn off Windows security features to get past it.

**macOS (Apple Silicon only)**

Download `MySQL-DBA-Validator-v0.12.4-macos-arm64-unsigned.zip`, verify it with its checksum file, then follow the opening instructions in the [release notes](https://github.com/realspinn/mysql-dba-validator/releases/tag/v0.12.4). The app is not notarized.

**Updates:** the app checks GitHub for a newer release at startup, and **Check for updates** in the sidebar checks again. On Windows, **Update** downloads the new release (the setup file for an installed copy, the ZIP for a portable one) and verifies its size and the SHA-256 digest from GitHub. **Install** then asks you to confirm, closes the app and either opens the setup window or unpacks the new version beside the old folder and starts it. Nothing runs without that confirmation. The Console edition only downloads. On macOS the notice links to the release file for your browser to download. **Upgrading from v0.12.2 or earlier:** those versions cannot install an update themselves. An installed copy links to the release page, where you download and run the setup file; a portable copy downloads the ZIP, which you extract yourself. v0.7.0 and v0.8.0 only link to the release page. GitHub receives your IP address and the installed version; no SQL, login or connection details are sent. Set `MDV_UPDATE_CHECK=off` to disable the check. Details: [SECURITY.md](SECURITY.md#security-model-in-brief).

## Quick start

1. Open the app and paste the SQL from the ticket.
2. Choose **Validate SQL**.
3. Review the risk and confidence, then inspect each statement's findings, evidence and checklist.
4. Verify the change independently before running it.

Without a database login, analysis is based on SQL text only. Optional database evidence uses read-only connections. Company databases are accessed through the local connector and operator-approved targets; see [connector/README.md](connector/README.md).

## Documentation

| Document | What it covers |
| --- | --- |
| [Architecture](ARCHITECTURE.md) | Components, request flows, scoring and evidence model |
| [Change Consequence Map](docs/change-consequence-map.md) | What the map reads, what its labels mean and its limits |
| [Evidence contract](docs/v2-database-evidence-contract.md) | Result fields, evidence rules and known analysis limitations |
| [Security policy](SECURITY.md) | Security boundaries and private vulnerability reporting |
| [Verification](VERIFICATION.md) | What has and has not been tested |
| [Local connector](connector/README.md) | Company-target setup and operator console |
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
