"""Smoke-test the built Windows release ZIP itself (not the source tree).

    python release\\smoke_test_artifact.py dist\\MySQL-DBA-Validator-v<version>-windows-x64.zip

What it does:

* extracts the ZIP into a fresh temporary folder whose path contains spaces;
* runs "MySQL-DBA-Validator Console.exe" with a minimal environment: PATH is only
  the Windows system folders (no Python), no PYTHON* variables, LOCALAPPDATA
  pointed at a temporary folder, and a working directory containing a decoy .env
  that must NOT be read;
* checks the page, the public API (static validation), the connector, origin
  enforcement, single-use pairing with the code printed in the console, the
  approved-target list, a company discovery request that must fail closed (no
  TLS CA), and that the test password never reaches the console, log, registry
  or program folder;
* stops the app gracefully (Ctrl+Break), restarts it, kills it hard, and checks
  that the backend child dies with it, the registry survives intact, old
  sessions are invalid and the program folder was never written to;
* runs the windowed MySQL-DBA-Validator.exe (GUI subsystem, no console): backend
  only, no connector, heartbeat accepted only from this machine's page, idle
  shutdown after the (shortened) timeout, a second start reusing the running app,
  and a hard kill stopping the backend child.

Fixture: before the first start, an approved target (``example.com``, a real
public DNS name used only as a stand-in; no MySQL connection is made because no
CA is configured) is written into the temporary registry with the source tree's
own connector code. Only standard library modules are used against the artifact.
Needs DNS resolution for example.com.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from release import desktop_probe  # noqa: E402
PAGE = "http://127.0.0.1:8420"
CONNECTOR = "http://127.0.0.1:8765"
SECRET = "Smoke-Artifact-Secret-8841"
USER = "smoke_user"
DECOY = "Decoy-Dotenv-Password-5150"

results: list[tuple[str, bool]] = []
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def check(label: str, ok, detail="") -> bool:
    results.append((label, bool(ok)))
    print(("PASS " if ok else "FAIL ") + label + (f"  [{detail}]" if detail and not ok else ""), flush=True)
    return bool(ok)


def request(method: str, url: str, body=None, headers=None, timeout=10):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=dict(headers or {}))
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, dict(resp.headers), raw
    except urllib.error.HTTPError as err:
        return err.code, dict(err.headers), err.read()


def as_json(raw: bytes):
    try:
        return json.loads(raw)
    except ValueError:
        return None


def port_open(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", port)) == 0


class App:
    """The packaged executable, started like a user would, with its console captured."""

    def __init__(self, exe: Path, env: dict, cwd: Path):
        self.lines: list[str] = []
        self.proc = subprocess.Popen(
            [str(exe), "--no-browser"], cwd=str(cwd), env=env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            self.lines.append(line.rstrip("\n"))

    def output(self) -> str:
        return "\n".join(self.lines)

    def wait_ready(self, timeout=90) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if self.proc.poll() is not None:
                return False
            if self.pairing_code() and port_open(8420) and port_open(8765):
                return True
            time.sleep(0.25)
        return False

    def pairing_code(self) -> str | None:
        match = re.search(r"Pairing code[^\n]*:\s*\n\s*\n\s+(\S+)", self.output())
        return match.group(1) if match else None

    def stop_graceful(self, timeout=20) -> bool:
        self.proc.send_signal(signal.CTRL_BREAK_EVENT)
        try:
            self.proc.wait(timeout=timeout)
            return True
        except subprocess.TimeoutExpired:
            self.proc.kill()
            return False

    def kill(self):
        self.proc.kill()  # TerminateProcess: like Task Manager "End task"
        self.proc.wait(timeout=10)


def wait_ports_closed(timeout=15) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if not port_open(8420) and not port_open(8765):
            return True
        time.sleep(0.25)
    return False


def seed_registry(registry: Path) -> bool:
    """Approve a stand-in target using the source tree's own operator commands."""
    sys.path.insert(0, str(ROOT))
    from connector import launcher as source_launcher

    config = source_launcher.build_config(
        ["--allow-origin", PAGE, "--registry", str(registry)], environ={})
    runtime = source_launcher.build_runtime(config)
    print("  fixture> " + source_launcher.run_operator_command(runtime, "register t-dns example.com 3306 Stand-in"))
    out = source_launcher.run_operator_command(runtime, "approve t-dns")
    print("  fixture> " + out)
    print("  fixture> " + source_launcher.run_operator_command(runtime, "register t-pending example.org 3306 Pending"))
    runtime.shutdown()
    return out.startswith("approved")


def pe_subsystem(exe: Path) -> int:
    """The PE optional header's Subsystem: 2 = Windows GUI (no console), 3 = console."""
    head = exe.read_bytes()[:4096]
    pe = int.from_bytes(head[0x3C:0x40], "little")
    return int.from_bytes(head[pe + 92:pe + 94], "little")


def wait_until(predicate, timeout: float) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.25)
    return False


def tree(folder: Path) -> dict[str, int]:
    return {p.relative_to(folder).as_posix(): p.stat().st_size for p in folder.rglob("*") if p.is_file()}


def company_connector_checks(window: desktop_probe.Window, engines, data: Path) -> None:
    """The company connector inside the window: no code, and the Windows box decides.

    The target is a public name that is only resolved, never connected to."""
    window.evaluate(
        "window.mdvCall = (path, body, token) => fetch('/api/connector' + path, {method: 'POST', cache: 'no-store',"
        " headers: Object.assign({'Content-Type': 'application/json'}, token ? {Authorization: 'Bearer ' + token} : {}),"
        " body: JSON.stringify(body || {})}).then(async r => JSON.stringify([r.status, await r.json()])); true")

    def call(path, body=None, token=None):
        return json.loads(window.evaluate(f"window.mdvCall({json.dumps(path)}, {json.dumps(body)}, {json.dumps(token)})"))

    status, session = call("/desktop/session")
    token = session.get("session_token")
    if not check("desktop window: the company connector connects with no code", status == 200 and bool(token), (status, session)):
        return
    for button, expected, saved in ((2, "declined", 0), (1, "approved", 1)):
        status, asked = call("/desktop/add", {"display_name": "Smoke", "host": "one.one.one.one", "port": 3306,
                                              "trust": "system"}, token)
        pid = engines()[0]
        shown = wait_until(lambda: re.search(r"^Host:\s+one\.one\.one\.one\s*$", desktop_probe.message_box_text(pid), re.M), 30)
        if not check("adding a company target raises a Windows confirmation box", status == 200 and shown, (status, asked)):
            return
        check("no listener is opened for the connector", not port_open(8765))
        desktop_probe.answer_message_box(pid, button)
        decision = {}

        def decided() -> bool:
            decision.update(call("/desktop/decision", {"request_id": asked.get("request_id")}, token)[1])
            return decision.get("status") != "awaiting_approval"

        wait_until(decided, 30)
        listed = call("/desktop/targets", {}, token)[1].get("targets", [])
        check(f"the box's answer is followed ({expected})",
              decision.get("status") == expected and len(listed) == saved, (decision, listed))
    saved_hosts = [t["host"] for t in json.loads((data / "connector-targets.json").read_text("utf-8"))["targets"]]
    check("the approved target is in the registry file", saved_hosts == ["one.one.one.one"], saved_hosts)


def desktop_checks(app_dir: Path, exe: Path, env: dict, cwd: Path, data: Path, version: str) -> None:
    """The desktop window: its own page, its own backend, and nothing left behind."""
    engine = "MySQL-DBA-Validator Console.exe"

    def engines() -> list[int]:
        return desktop_probe.process_ids(app_dir, engine)

    imports = exe.read_bytes().lower()
    check("the window needs no Visual C++ runtime DLL beside it", b"vcruntime140.dll" not in imports)
    browsers = desktop_probe.browser_process_ids()
    # First exactly as a user starts it, with no test debugger: the backend's own log shows
    # whether the window went on from its starting page to the application's page.
    window = desktop_probe.Window(exe, env, cwd, debug=False)
    desktop_log = data / "logs" / "desktop.log"
    try:
        def page_requested() -> bool:
            return desktop_log.is_file() and '"GET / HTTP/1.1" 200' in desktop_log.read_text("utf-8", "replace")

        check("without a test debugger the window loads the application page", wait_until(page_requested, 90),
              desktop_log.read_text("utf-8", "replace")[-800:] if desktop_log.is_file() else "no log")
    finally:
        window.kill()
    wait_until(lambda: not engines(), 20)
    window = desktop_probe.Window(exe, env, cwd)
    splash = desktop_probe.PAGE + "splash"
    try:
        check("the start-up screen is shown first", wait_until(lambda: splash in window.pages(), 45), window.pages())
        if not check("desktop window starts and its backend answers", window.wait_ready(), window.proc.poll()):
            print(window.describe(data))
            return
        check("the start-up screen then gives way to the application window",
              wait_until(lambda: splash not in window.pages()
                         and window.evaluate("document.visibilityState") == "visible", 30), window.pages())
        check("desktop window: reports the release version", window.version() == version, window.version())
        status, answer = window.fetch("POST", "/api/validate", {"sql": "DELETE FROM users"})
        check("desktop window: static validation works",
              status == 200 and answer.get("overall_risk_level") in {"HIGH", "CRITICAL"}, (status, answer))
        status, answer = window.fetch("POST", "/api/consequence-map", {"sql": "ALTER TABLE orders DROP COLUMN status"})
        check("desktop window: the consequence map answers from the SQL alone",
              status == 200 and "error" not in answer and answer.get("connection") == "not_attempted", (status, answer))
        status, _ = window.fetch("POST", "/api/validate", {
            "sql": "SELECT 1", "host": "127.0.0.1", "port": 3306, "username": "smoke_fake_user",
            "password": SECRET, "database": "smoke_fake_db"})
        check("desktop window: a request carrying a login is answered", status == 200, status)
        check("desktop window: the page's own requests are accepted (Origin reaches the backend)",
              window.fetch("POST", "/api/heartbeat")[0] == 204)
        pids = engines()
        check("exactly one backend process", len(pids) == 1, pids)
        listening = [address for pid in pids for address in desktop_probe.loopback_listeners(pid)]
        check("the backend listens on one loopback port only, not 8420",
              len(listening) == 1 and listening[0].startswith("127.0.0.1:") and not listening[0].endswith(":8420"), listening)
        port = listening[0].rsplit(":", 1)[1] if listening else "0"
        for label, path, headers in (("health", "/api/health", {}), ("the page", "/", {}),
                                     ("validation", "/api/validate", {"x-mdv-token": "0" * 64})):
            try:
                status = request("GET", f"http://127.0.0.1:{port}{path}", headers=headers)[0]
            except OSError as error:
                status = repr(error)
            check(f"without this run's token {label} is refused", status == 401, status)
        check("the page has no Tauri command access",
              window.evaluate("window.__TAURI_INTERNALS__ ? window.__TAURI_INTERNALS__.invoke('plugin:window|close')"
                              ".then(() => 'allowed', () => 'refused') : 'absent'") in ("refused", "absent"))
        check("clipboard writing is available to the page",
              window.evaluate("window.isSecureContext && !!(navigator.clipboard && navigator.clipboard.writeText)") is True)
        window.evaluate("localStorage.setItem('mdv-smoke', 'kept')")
        second = desktop_probe.Window(exe, env, cwd)
        try:
            second.proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            pass
        check("a second start focuses the running window and exits",
              second.proc.poll() == 0 and window.proc.poll() is None and len(engines()) == 1, second.proc.poll())
        second.kill()
        check("no browser was opened", desktop_probe.browser_process_ids() <= browsers)
        check("closing the window ends the program", window.close(), window.proc.poll())
        check("closing the window ends the backend", wait_until(lambda: not engines(), 20), engines())
        first_log = desktop_log.read_text(encoding="utf-8", errors="replace")
        check("the log of the session that received SQL and a password holds neither, nor the token header",
              '"POST /api/validate HTTP/1.1" 200' in first_log and "DELETE FROM" not in first_log
              and SECRET not in first_log and "x-mdv-token" not in first_log.lower(), first_log[-600:])
        check("closing the window ends its WebView2 processes",
              wait_until(lambda: not desktop_probe.webview_processes(data), 30), desktop_probe.webview_processes(data))
    finally:
        window.kill()

    window = desktop_probe.Window(exe, env, cwd)
    try:
        check("desktop window opens again", window.wait_ready(), window.proc.poll())
        check("saved settings survive a restart (new backend port, same page origin)",
              window.evaluate("localStorage.getItem('mdv-smoke')") == "kept")
        for pid in engines():
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
        check("an ended backend is reported in the window",
              wait_until(lambda: "stopped unexpectedly" in str(window.evaluate("document.body.innerText")), 30))
        window.kill()
        check("killing the window leaves no backend", wait_until(lambda: not engines(), 20), engines())
    finally:
        window.kill()

    window = desktop_probe.Window(exe, env, cwd)
    try:
        ready = window.wait_ready()
        window.kill()
        check("a hard kill of a running window ends its backend (Job Object)",
              ready and wait_until(lambda: not engines(), 20), engines())
    finally:
        window.kill()


COLD_STARTS = 8


def desktop_company_checks(app_dir: Path, exe: Path, env: dict, cwd: Path, work: Path) -> None:
    """In its own data folder: it adds a target, and the other checks compare the registry."""
    root = work / "Company Data"
    root.mkdir()
    window = desktop_probe.Window(exe, {**env, "LOCALAPPDATA": str(root)}, cwd)
    try:
        if check("desktop window starts for the company connector", window.wait_ready(), window.proc.poll()):
            company_connector_checks(
                window, lambda: desktop_probe.process_ids(app_dir, "MySQL-DBA-Validator Console.exe"),
                root / "MySQLDBAValidator")
        window.close()
    finally:
        window.kill()
        wait_until(lambda: not desktop_probe.process_ids(app_dir, "MySQL-DBA-Validator Console.exe"), 20)


def desktop_startup_checks(app_dir: Path, exe: Path, env: dict, cwd: Path, data: Path) -> None:
    """Starting, stopping while starting, and failing to start."""
    engine = app_dir / "MySQL-DBA-Validator Console.exe"
    desktop_log, window_log = data / "logs" / "desktop.log", data / "logs" / "window.log"

    def engines() -> list[int]:
        return desktop_probe.process_ids(app_dir, engine.name)

    def page_requested() -> bool:
        return desktop_log.is_file() and '"GET / HTTP/1.1" 200' in desktop_log.read_text("utf-8", "replace")

    loaded, retried = 0, 0
    for _ in range(COLD_STARTS):
        desktop_log.unlink(missing_ok=True)
        window = desktop_probe.Window(exe, env, cwd, debug=False)
        try:
            loaded += wait_until(page_requested, 90)
            retried += window_log.is_file()
        finally:
            window.kill()
        wait_until(lambda: not engines() and not desktop_probe.webview_processes(data), 30)
    print(f"cold starts: {loaded}/{COLD_STARTS} loaded the page; {retried} needed the page sent again", flush=True)
    check(f"all {COLD_STARTS} cold starts load the application page", loaded == COLD_STARTS, loaded)

    window = desktop_probe.Window(exe, env, cwd)
    try:
        shown = wait_until(lambda: desktop_probe.PAGE + "splash" in window.pages(), 45)
        check("closing during start-up (as Alt+F4) ends the program", shown and window.close(), window.proc.poll())
        check("closing during start-up leaves no backend and no WebView2 process",
              wait_until(lambda: not engines() and not desktop_probe.webview_processes(data), 30), engines())
    finally:
        window.kill()

    def message_for(label: str, expected: str) -> None:
        window = desktop_probe.Window(exe, env, cwd, debug=False)
        try:
            wait_until(lambda: expected in desktop_probe.message_box_text(window.proc.pid), 60)
            text = desktop_probe.message_box_text(window.proc.pid)
            check(label, expected in text and not engines(), (window.proc.poll(), text))
        finally:
            window.kill()

    hidden = engine.with_name("engine.hidden")
    engine.rename(hidden)
    try:
        message_for("a missing engine is explained in a message", "is missing from the program folder")
    finally:
        hidden.rename(engine)

    empty = data.parent / "no webview runtime"
    empty.mkdir(exist_ok=True)
    if desktop_probe.webview_runtime_override(exe.name, str(empty)):
        try:
            message_for("a missing WebView2 runtime is explained in a message", "WebView2 Runtime")
        finally:
            desktop_probe.webview_runtime_override(exe.name, None)
    elif os.environ.get("GITHUB_ACTIONS") == "true":
        check("a missing WebView2 runtime can be simulated", False)
    else:
        print("NOT VERIFIED missing WebView2 message: no right to set the policy", flush=True)

    # The engine cannot open its log, so it ends while starting: the window says so.
    desktop_log.unlink(missing_ok=True)
    desktop_log.mkdir()
    window = desktop_probe.Window(exe, env, cwd)
    try:
        def error_page() -> bool:
            try:
                return "did not start" in str(window.evaluate("document.body.innerText", 10)) \
                    and window.evaluate("document.visibilityState", 10) == "visible"
            except OSError:
                return False

        check("an engine that fails to start is reported in the window", wait_until(error_page, 90))
    finally:
        window.close()
        window.kill()
        desktop_log.rmdir()


def database_evidence_checks(exe: Path, env: dict, cwd: Path, work: Path) -> None:
    """The consequence map and evidence from a real database, asked for by the window's page.
    A disposable MySQL on 127.0.0.1:3306 (the only local port the app allows)."""
    import pymysql

    def not_verified(why: str) -> None:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            check("a disposable MySQL is available for the evidence checks", False, why)
        else:
            print(f"NOT VERIFIED database evidence in the window: {why}", flush=True)

    found = sorted(Path(r"C:\Program Files\MySQL").glob("*/bin/mysqld.exe")) + sorted(Path("C:\\").glob("mysql*/bin/mysqld.exe"))
    mysqld = shutil.which("mysqld") or (str(found[-1]) if found else None)
    if mysqld is None:
        return not_verified("no mysqld on this computer")
    if port_open(3306):
        return not_verified("port 3306 is already in use")
    datadir, log = work / "mysql data", work / "mysqld.log"
    subprocess.run([mysqld, "--no-defaults", "--initialize-insecure", f"--datadir={datadir}"],
                   check=True, capture_output=True, timeout=600)
    with open(log, "w", encoding="utf-8") as out:
        server = subprocess.Popen([mysqld, "--no-defaults", "--console", f"--datadir={datadir}", "--port=3306",
                                   "--bind-address=127.0.0.1", "--mysqlx=OFF"], stdout=out, stderr=out)
    window = None
    try:
        if not wait_until(lambda: server.poll() is None and port_open(3306), 180):
            return not_verified("the disposable MySQL did not start: " + log.read_text("utf-8", "replace")[-400:])
        password = "Smoke-Evidence-7301"
        admin = pymysql.connect(host="127.0.0.1", port=3306, user="root", password="", autocommit=True)
        with admin.cursor() as cursor:
            for statement in (
                    "CREATE DATABASE mdv_smoke",
                    "CREATE TABLE mdv_smoke.orders (id INT PRIMARY KEY, status VARCHAR(20))",
                    "CREATE TABLE mdv_smoke.order_items (id INT PRIMARY KEY, order_id INT, "
                    "CONSTRAINT fk_item_order FOREIGN KEY (order_id) REFERENCES mdv_smoke.orders (id))",
                    "CREATE VIEW mdv_smoke.open_orders AS SELECT id, status FROM mdv_smoke.orders",
                    "INSERT INTO mdv_smoke.orders VALUES (1, 'open')",
                    f"CREATE USER 'smoke_ro'@'%' IDENTIFIED BY '{password}'",
                    "GRANT SELECT, SHOW VIEW, TRIGGER ON mdv_smoke.* TO 'smoke_ro'@'%'"):
                cursor.execute(statement)
        login = {"host": "127.0.0.1", "port": 3306, "username": "smoke_ro", "password": password,
                 "database": "mdv_smoke"}
        window = desktop_probe.Window(exe, env, cwd)
        check("desktop window starts for the database checks", window.wait_ready(), window.proc.poll())
        status, answer = window.fetch("POST", "/api/consequence-map",
                                      {"sql": "ALTER TABLE orders DROP COLUMN status", **login}, timeout=60)
        text = json.dumps(answer)
        check("desktop window: the consequence map reads the database",
              status == 200 and answer.get("connection") == "connected", (status, text[:400]))
        check("desktop window: the map shows the dependent table and view from the database",
              "order_items" in text and "open_orders" in text, text[:600])
        status, answer = window.fetch("POST", "/api/validate",
                                      {"sql": "SELECT * FROM orders WHERE id = 1", **login}, timeout=60)
        evidence = ((answer.get("statements") or [{}])[0]).get("evidence") or {}
        check("desktop window: read-only evidence is collected from the database",
              status == 200 and evidence.get("connection", {}).get("state") == "connected"
              and evidence.get("metadata", {}).get("state") == "collected"
              and evidence.get("overall") not in {"unavailable", "static_only"},
              (status, json.dumps(evidence)[:400]))
        print("evidence: " + json.dumps(evidence)[:300], flush=True)
        window.fetch("POST", "/api/validate", {"sql": "DROP TABLE orders", **login}, timeout=60)
        with admin.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM mdv_smoke.orders")
            check("the submitted SQL was not executed: the table and its row are still there",
                  cursor.fetchone()[0] == 1)
        admin.close()
        log_text = (Path(env["LOCALAPPDATA"]) / "MySQLDBAValidator" / "logs" / "desktop.log").read_text("utf-8", "replace")
        check("neither the database password nor the SQL is in the window's engine log",
              password not in log_text and "DROP" not in log_text, log_text[-400:])
    finally:
        if window is not None:
            window.close()
            window.kill()
        server.kill()
        server.wait(timeout=60)


def desktop_outside_world(app_dir: Path, exe: Path, env: dict, cwd: Path) -> None:
    """The window with the connector, with links to other sites, and with no network."""
    console = (app_dir / "MySQL-DBA-Validator Console.exe").resolve()  # long form: the firewall needs it
    connector = App(console, env, cwd)
    window = None
    try:
        check("Console edition starts beside the desktop window's data", connector.wait_ready(), connector.output()[-800:])
        window = desktop_probe.Window(exe, env, cwd)
        check("desktop window starts while the Console edition runs", window.wait_ready(), window.proc.poll())
        # One connector per registry: the Console has it, so the window's stays off and
        # the window cannot reach the Console's either.
        status, answer = window.fetch("POST", "/api/connector/desktop/session", {})
        check("desktop window: says the company connector is in use by the Console edition",
              status == 503 and answer.get("error_code") == "connector_in_use", (status, answer))
        reached = window.evaluate(f"fetch('{CONNECTOR}/health').then(r => 'reached', () => 'blocked')", 30)
        check("desktop window: the page cannot call the Console's connector port", reached == "blocked", reached)

        before = desktop_probe.browser_process_ids()
        window.evaluate("window.open('https://example.com/'), 1")
        check("an external https link opens in the default browser",
              wait_until(lambda: desktop_probe.browser_process_ids() - before, 45))
        window.evaluate("setTimeout(() => { location.href = 'https://example.org/' }, 0), 1")
        time.sleep(5)
        check("the window itself stays on the application's page",
              window.evaluate("location.origin") == "http://mdv.localhost")
    finally:
        if window is not None:
            window.close()
            window.kill()
        connector.stop_graceful()

    # No network for the program: outbound connections of the engine are blocked by the
    # Windows firewall (loopback is not filtered). Needs administrator rights, as on a runner.
    def firewall(script: str) -> subprocess.CompletedProcess:
        return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                              text=True, env={**os.environ, "MDV_PROGRAM": str(console)}, timeout=120)

    added = firewall("$ErrorActionPreference = 'Stop'; New-NetFirewallRule -DisplayName mdv-smoke-offline "
                     "-Direction Outbound -Action Block -Program $env:MDV_PROGRAM | Out-Null")
    if added.returncode:
        why = added.stderr.strip()[:300]
        if os.environ.get("GITHUB_ACTIONS") == "true":  # a runner can add the rule: not doing so is a failure
            check("offline: outbound traffic can be blocked for the test", False, why)
        else:
            print(f"NOT VERIFIED offline behaviour: no firewall rule: {why}", flush=True)
        return
    window = desktop_probe.Window(exe, env, cwd)
    try:
        check("offline: the desktop window starts", window.wait_ready(), window.proc.poll())
        status, answer = window.fetch("POST", "/api/validate", {"sql": "DELETE FROM users"})
        check("offline: local SQL analysis works",
              status == 200 and answer.get("overall_risk_level") in {"HIGH", "CRITICAL"}, (status, answer))
        status, answer = window.fetch("POST", "/api/update-check", timeout=60)
        check("offline: the update check says it is unavailable",
              status == 200 and answer.get("state") == "unavailable", (status, answer))
    finally:
        window.close()
        window.kill()
        firewall("Remove-NetFirewallRule -DisplayName mdv-smoke-offline")


def main() -> int:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    zip_path = Path(sys.argv[1]).resolve()
    version_match = re.search(r"-v(\d+\.\d+\.\d+[^-]*)-windows-x64\.zip$", zip_path.name)
    if not version_match:
        sys.exit("expected a file named MySQL-DBA-Validator-v<version>-windows-x64.zip")
    version = version_match.group(1)
    if port_open(8420) or port_open(8765):
        sys.exit("ports 8420/8765 are in use; stop any running validator first")

    work = Path(tempfile.mkdtemp(prefix="mdv smoke "))
    install = work / "Program Files Test"
    appdata = work / "Local App Data"
    cwd = work / "cwd with decoy"
    for folder in (install, appdata, cwd):
        folder.mkdir()
    (cwd / ".env").write_text(f"MYSQL_HOST=127.0.0.1\nMYSQL_USER=decoy\nMYSQL_PASSWORD={DECOY}\n", encoding="utf-8")
    print(f"work folder: {work}")

    with zipfile.ZipFile(zip_path) as archive:
        archive.extractall(install)
    tops = [p for p in install.iterdir()]
    check("zip has exactly one top-level folder", len(tops) == 1 and tops[0].is_dir(), tops)
    app_dir = tops[0]
    exe = app_dir / "MySQL-DBA-Validator Console.exe"
    windowed_exe = app_dir / "MySQL-DBA-Validator.exe"
    check("both executables present after extraction", exe.is_file() and windowed_exe.is_file())
    check("MySQL-DBA-Validator.exe is a windowed (GUI) program; the Console version is a console program",
          pe_subsystem(windowed_exe) == 2 and pe_subsystem(exe) == 3,
          (pe_subsystem(windowed_exe), pe_subsystem(exe)))
    before = tree(app_dir)

    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    # Not the bare SystemRoot folder: an all-users Python install puts py.exe there
    # (C:\Windows\py.exe on GitHub's Windows runners), which would make Python reachable.
    path = os.pathsep.join([str(Path(system_root) / "System32"),
                            str(Path(system_root) / "System32" / "Wbem")])
    env = {k: v for k, v in os.environ.items()
           if k.upper() in {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "TEMP", "TMP", "COMPUTERNAME",
                            "USERNAME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "NUMBER_OF_PROCESSORS",
                            "PROCESSOR_ARCHITECTURE", "OS", "PATHEXT", "COMSPEC"}}
    env.update(PATH=path, LOCALAPPDATA=str(appdata))
    found_python = shutil.which("python", path=path)
    found_py = shutil.which("py", path=path)
    print(f"diagnostic: app PATH = {path}")
    print(f"diagnostic: shutil.which('python', path=<app PATH>) -> {found_python}")
    print(f"diagnostic: shutil.which('py', path=<app PATH>) -> {found_py}")
    check("Python is not reachable on the app's PATH", found_python is None and found_py is None)
    check("no PYTHON* variables in the app's environment", not any(k.upper().startswith("PYTHON") for k in env))

    data = appdata / "MySQLDBAValidator"
    registry = data / "connector-targets.json"
    check("fixture: stand-in target approved in the default registry location", seed_registry(registry))
    registry_before = registry.read_bytes()

    # ------------------------------------------------------------------ first run
    app = App(exe, env, cwd)
    try:
        check("app starts: page, API and connector listening, pairing code printed", app.wait_ready(), app.output()[-2000:])
        out = app.output()
        check("console shows version, data folder and registry path",
              f"MySQL DBA Validator {version}" in out and str(data) in out and str(registry) in out, out[:1500])
        check("console reports company TLS CA not configured", "NOT CONFIGURED" in out)

        status, headers, body = request("GET", PAGE + "/")
        check("page served", status == 200 and b"<html" in body.lower() and b'<div id="root"></div>' in body, status)
        check("page has security headers", "default-src 'self'" in headers.get("content-security-policy", ""))
        # The page's own hashed script and stylesheet, as it links them; the script is the
        # validator (its target list offers Local and company targets).
        linked = re.findall(rb'(?:src|href)="(/static/app/assets/[\w.-]+\.(?:js|css))[^"]*"', body)
        check("page links its built script and stylesheet",
              sorted(p.rsplit(b".", 1)[1] for p in linked) == [b"css", b"js"], linked)
        for path in linked:
            kind = "text/javascript" if path.endswith(b".js") else "text/css"
            status, headers, asset = request("GET", PAGE + path.decode())
            check(f"page file {path.decode()} served as {kind}",
                  status == 200 and headers.get("content-type", "").startswith(kind), status)
            if kind == "text/javascript":
                check("page script is the validator", b"Local (this machine)" in asset)
        status, _, body = request("GET", PAGE + "/api/health")
        health = as_json(body) or {}
        check("API health ok and reports the release version",
              status == 200 and health.get("status") == "ok" and health.get("version") == version, body[:200])
        check("decoy .env in working directory was NOT read",
              health.get("database", {}).get("configured") is False, health)
        status, _, body = request("POST", PAGE + "/api/validate", {"sql": "DELETE FROM users"})
        result = as_json(body) or {}
        check("static validation works (unrestricted DELETE is high risk)",
              status == 200 and result.get("statement_count") == 1
              and result.get("overall_risk_level") in {"HIGH", "CRITICAL"}, body[:300])
        status, _, body = request("POST", PAGE + "/api/validate", {"sql": "SELECT id FROM users WHERE id = 1"})
        result = as_json(body) or {}
        check("SQLGlot parsing works in the frozen build (simple SELECT is low risk)",
              status == 200 and result.get("overall_risk_level") == "LOW", body[:300])
        statement = (result.get("statements") or [{}])[0]
        check("evidence contract: static-only result says so (no claim of database evidence)",
              result.get("analysis_mode") == "STATIC"
              and statement.get("confidence") in {"HIGH", "LIMITED", "LOW"}
              and (statement.get("evidence") or {}).get("overall") == "static_only"
              and (result.get("evidence_summary") or {}).get("connection", {}).get("state") == "not_attempted",
              body[:600])
        # A local login against 127.0.0.1:3306 where no test MySQL with this login exists:
        # the connection fails, and the result must say evidence is unavailable, claim no
        # metadata, and never echo the login.
        fake_login = {"host": "127.0.0.1", "port": 3306, "username": "smoke_fake_user",
                      "password": "Smoke-Fake-Password-4417", "database": "smoke_fake_db"}
        status, _, body = request("POST", PAGE + "/api/validate",
                                  {"sql": "UPDATE users SET active = 0 WHERE status = 'old'", **fake_login})
        result = as_json(body) or {}
        evidence = ((result.get("statements") or [{}])[0]).get("evidence") or {}
        check("evidence contract: failed local connection is 'unavailable', claims no metadata, no login echoed",
              status == 200 and result.get("analysis_mode") == "STATIC_DATABASE_UNAVAILABLE"
              and evidence.get("connection", {}).get("state") == "failed"
              and evidence.get("connection", {}).get("reason") in {"unreachable", "auth_failed", "database_not_found"}
              and evidence.get("metadata", {}).get("state") == "not_attempted"
              and evidence.get("overall") == "unavailable"
              and b"Smoke-Fake-Password-4417" not in body and b"smoke_fake_user" not in body, body[:800])

        status, _, body = request("GET", CONNECTOR + "/health")
        check("connector health ok", status == 200 and (as_json(body) or {}).get("loopback_only") is True, body[:200])
        status, headers, _ = request("OPTIONS", CONNECTOR + "/pair", headers={
            "Origin": PAGE, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"})
        check("connector CORS allows this machine's page",
              headers.get("access-control-allow-origin") == PAGE, (status, headers))
        status, headers, _ = request("OPTIONS", CONNECTOR + "/pair", headers={
            "Origin": "http://evil.example", "Access-Control-Request-Method": "POST"})
        check("connector CORS refuses other origins", headers.get("access-control-allow-origin") is None, headers)
        status, _, body = request("POST", CONNECTOR + "/pair", {"pairing_token": app.pairing_code()},
                                  headers={"Origin": "http://evil.example"})
        check("pairing from a foreign origin refused", status == 401, (status, body[:200]))

        code = app.pairing_code()
        status, _, body = request("POST", CONNECTOR + "/pair", {"pairing_token": code}, headers={"Origin": PAGE})
        paired = as_json(body) or {}
        token = paired.get("session_token")
        check("pairing with the console code works (browser scope)",
              status == 200 and token and paired.get("scope") == "browser", (status, body[:200]))
        status, _, _ = request("POST", CONNECTOR + "/pair", {"pairing_token": code}, headers={"Origin": PAGE})
        check("pairing code is single use", status == 403, status)
        auth = {"Origin": PAGE, "Authorization": f"Bearer {token}"}

        status, _, body = request("GET", CONNECTOR + "/company/targets", headers=auth)
        listed = body.decode(errors="replace")
        check("approved target listed from persisted registry; pending one hidden",
              status == 200 and "t-dns" in listed and "t-pending" not in listed, listed[:300])
        status, _, body = request("POST", CONNECTOR + "/company/targets", {
            "target_id": "evil", "display_name": "e", "host": "evil.example", "port": 3306}, headers=auth)
        check("browser session cannot register targets (403)", status == 403, status)
        status, _, body = request("POST", CONNECTOR + "/company/targets/t-dns/databases",
                                  {"username": USER, "password": SECRET}, headers=auth, timeout=30)
        disc = as_json(body) or {}
        check("company discovery fails closed without a TLS CA",
              status >= 400 and not disc.get("databases"), (status, body[:300]))
        status, _, body = request("POST", CONNECTOR + "/company/targets/t-dns/validate",
                                  {"sql": "SELECT 1", "username": USER, "password": SECRET}, headers=auth, timeout=30)
        check("remote validation answered by connector without exposing the password",
              SECRET not in body.decode(errors="replace"), status)
        check("company password never echoed in discovery response", SECRET not in json.dumps(disc))

        status, _, _ = request("POST", CONNECTOR + "/unpair", {}, headers=auth)
        status2, _, _ = request("GET", CONNECTOR + "/company/targets", headers=auth)
        check("unpair ends the session", status == 200 and status2 == 401, (status, status2))
    finally:
        graceful = app.stop_graceful()
    check("Ctrl+Break stops the app", graceful)
    check("both ports released after graceful stop (backend child stopped)", wait_ports_closed())

    # ------------------------------------------------------------------ restart + hard kill
    app2 = App(exe, env, cwd)
    try:
        check("restart works", app2.wait_ready(), app2.output()[-1500:])
        check("new pairing code issued on restart", app2.pairing_code() and app2.pairing_code() != code)
        status, _, _ = request("GET", CONNECTOR + "/company/targets", headers=auth)
        check("previous session invalid after restart (sessions are in memory only)", status == 401, status)
        status, _, body = request("POST", CONNECTOR + "/pair", {"pairing_token": app2.pairing_code()},
                                  headers={"Origin": "http://localhost:8420"})
        token2 = (as_json(body) or {}).get("session_token")
        status, _, body = request("GET", CONNECTOR + "/company/targets",
                                  headers={"Origin": "http://localhost:8420", "Authorization": f"Bearer {token2}"})
        check("localhost:8420 origin also pairs; target still approved after restart",
              token2 and status == 200 and "t-dns" in body.decode(), (status, body[:200]))
        status, _, body = request("GET", PAGE + "/api/health")
        check("backend responds after restart", status == 200)
        busy = App(exe, env, cwd)
        busy.proc.wait(timeout=60)
        check("second instance refuses to start while ports are in use",
              busy.proc.returncode == 3 and "already in use" in busy.output(), (busy.proc.returncode, busy.output()[-500:]))
    finally:
        app2.kill()
    check("hard kill of the launcher also stops the backend child (Job Object)", wait_ports_closed())

    # ------------------------------------------------------------------ desktop window
    desktop_checks(app_dir, windowed_exe, env, cwd, data, version)
    desktop_company_checks(app_dir, windowed_exe, env, cwd, work)
    desktop_startup_checks(app_dir, windowed_exe, env, cwd, data)
    database_evidence_checks(windowed_exe, env, cwd, work)
    desktop_outside_world(app_dir, windowed_exe, env, cwd)

    # ------------------------------------------------------------------ persistent state + leaks
    after = tree(app_dir)
    check("program folder unchanged (nothing written next to the exe)", before == after,
          sorted(set(after) ^ set(before)) or "sizes changed")
    files = sorted(tree(data))
    desktop_files = {"desktop-version.txt", "logs/desktop.log", "logs/window.log"}
    others = {f for f in files if f not in desktop_files and not f.startswith("webview/")}
    check("app data contains only the registry, the logs and the window's own files",
          others <= {"connector-targets.json", "connector-targets.json.lock", "logs/backend.log"}
          and "logs/backend.log" in others, sorted(others))
    reg_text = registry.read_text(encoding="utf-8")
    check("registry is valid JSON with the target intact after kill",
          json.loads(reg_text)["kind"] and "t-dns" in reg_text and registry.read_bytes() == registry_before)
    log_text = (data / "logs" / "backend.log").read_text(encoding="utf-8", errors="replace")
    everything = [app.output(), app2.output(), log_text, reg_text] + [
        p.read_text(encoding="utf-8", errors="replace") for p in app_dir.rglob("*.txt")]
    check("test password never in console output, log, registry or program folder",
          not any(SECRET in t for t in everything))
    check("decoy .env password never appears anywhere", not any(DECOY in t for t in everything))
    # The window's WebView2 profile holds the browser engine's own databases; instead of
    # names, its contents are searched for the passwords used above.
    webview = data / "webview"
    # "Microsoft" holds what the default browser wrote when the link test opened it.
    stores = [p.relative_to(appdata).as_posix() for p in appdata.rglob("*")
              if p.suffix in {".db", ".sqlite", ".key", ".pem"} and webview not in p.parents
              and p.relative_to(appdata).parts[0] != "Microsoft"]
    check("no credential store created (no new files beyond registry/log)", not stores, stores[:10])
    needles = [text.encode(encoding) for text in (SECRET, DECOY) for encoding in ("utf-8", "utf-16-le")]
    holding = [p.relative_to(data).as_posix() for p in webview.rglob("*")
               if p.is_file() and any(n in p.read_bytes() for n in needles)]
    check("no password is stored in the window's profile", webview.is_dir() and not holding, holding)

    passed = sum(ok for _, ok in results)
    print(f"\n{passed}/{len(results)} artifact checks passed")
    shutil.rmtree(work, ignore_errors=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
