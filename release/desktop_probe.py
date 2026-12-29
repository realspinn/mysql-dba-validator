"""Drive the built desktop window in the release smoke tests.

The window's page is reached through WebView2's own remote debugging, switched on only by
an environment variable these tests set. The shipped program has no test hook, so what is
tested is what a user gets: requests leave the page and pass through the window to the
backend. Needs the `websockets` package (installed with uvicorn[standard]).
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

PAGE = "http://mdv.localhost/"
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
# Windows variables the WebView2 runtime needs that the smoke tests' minimal environment drops.
_NEEDED = ("PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "PROGRAMDATA", "ALLUSERSPROFILE",
           "COMMONPROGRAMFILES", "APPDATA", "PUBLIC")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


_POLICY = r"SOFTWARE\Policies\Microsoft\Edge\WebView2\AdditionalBrowserArguments"


def _debug_policy(exe_name: str, argument: str | None) -> None:
    """Set (or with None remove) WebView2's per-program argument policy.

    A program running as administrator, as on GitHub's runners, does not take the
    environment variable; the machine policy applies to it too. Without the right to
    write it, the environment variable is what is left.
    """
    import winreg

    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.CreateKeyEx(hive, _POLICY, 0, winreg.KEY_SET_VALUE) as key:
                if argument is None:
                    winreg.DeleteValue(key, exe_name)
                else:
                    winreg.SetValueEx(key, exe_name, 0, winreg.REG_SZ, argument)
        except OSError:
            pass


class Window:
    def __init__(self, exe: Path, env: dict, cwd: Path, arguments: tuple[str, ...] = (), debug: bool = True):
        self.debug_port = _free_port()
        env = dict(env)
        env.update({k: v for k, v in os.environ.items() if k.upper() in _NEEDED})
        argument = f"--remote-debugging-port={self.debug_port}"
        self.exe_name = exe.name
        if debug:
            env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = argument
            _debug_policy(exe.name, argument)
        else:
            _debug_policy(exe.name, None)
        self.proc = subprocess.Popen([str(exe), *arguments], cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._socket = None
        self._id = 0

    def _target(self) -> str | None:
        try:
            with _opener.open(f"http://127.0.0.1:{self.debug_port}/json/list", timeout=2) as response:
                targets = json.load(response)
        except (OSError, ValueError):
            return None
        for target in targets:
            if target.get("type") == "page" and target.get("url") == PAGE:
                return target["webSocketDebuggerUrl"]
        return None

    def pages(self) -> list[str]:
        """The addresses of the pages open in the program's windows."""
        try:
            with _opener.open(f"http://127.0.0.1:{self.debug_port}/json/list", timeout=2) as response:
                return [t.get("url", "") for t in json.load(response) if t.get("type") == "page"]
        except (OSError, ValueError):
            return []

    def evaluate(self, script: str, timeout: float = 30):
        """The value of a JavaScript expression in the page (a promise is awaited)."""
        from websockets.sync.client import connect

        if self._socket is None:
            url = self._target()
            if url is None:
                raise OSError("the window has no page yet")
            self._socket = connect(url, max_size=None, open_timeout=10, proxy=None)
        self._id += 1
        try:
            self._socket.send(json.dumps({"id": self._id, "method": "Runtime.evaluate", "params": {
                "expression": script, "awaitPromise": True, "returnByValue": True}}))
            while True:
                message = json.loads(self._socket.recv(timeout=timeout))
                if message.get("id") == self._id:
                    break
        except Exception as error:
            self.disconnect()
            raise OSError(f"the page did not answer: {error}") from error
        result = message.get("result", {})
        if "exceptionDetails" in result or "error" in message:
            raise OSError(f"script failed: {message}")
        return result.get("result", {}).get("value")

    def fetch(self, method: str, path: str, body=None, timeout: float = 30) -> tuple[int, dict]:
        """A request made by the page itself: (status, JSON answer or {})."""
        options = {"method": method, "cache": "no-store"}
        if body is not None:
            options.update(body=json.dumps(body), headers={"Content-Type": "application/json"})
        answer = self.evaluate(
            f"fetch({json.dumps(path)}, {json.dumps(options)}).then(async r => [r.status, await r.text()])", timeout)
        try:
            parsed = json.loads(answer[1])
        except ValueError:
            parsed = {}
        return answer[0], parsed if isinstance(parsed, dict) else {}

    def wait_ready(self, timeout: float = 90) -> bool:
        """The application's own page is showing and its backend answers."""
        end = time.time() + timeout
        while time.time() < end and self.proc.poll() is None:
            try:
                if self.evaluate("!!document.querySelector('nav button')", 10) and self.fetch("GET", "/api/health")[0] == 200:
                    return True
            except OSError:
                self.disconnect()
            time.sleep(0.5)
        return False

    def version(self) -> str | None:
        try:
            status, answer = self.fetch("GET", "/api/health", timeout=5)
        except OSError:
            return None
        return answer.get("version") if status == 200 else None

    def describe(self, data: Path) -> str:
        """Why the page could not be reached, for the test log."""
        lines = [f"window process exit code: {self.proc.poll()}"]
        try:
            with _opener.open(f"http://127.0.0.1:{self.debug_port}/json/list", timeout=2) as response:
                lines.append("debug targets: " + str([(t.get("type"), t.get("url")) for t in json.load(response)]))
        except (OSError, ValueError) as error:
            lines.append(f"debug port {self.debug_port}: {error!r}")
        script = (f"Get-Process -Id {self.proc.pid} -ErrorAction SilentlyContinue | ForEach-Object "
                  "{ 'main window title: ' + $_.MainWindowTitle }; Get-CimInstance Win32_Process | Where-Object "
                  "{ $_.Name -eq 'msedgewebview2.exe' -or $_.Name -like 'MySQL-DBA-Validator*' } | ForEach-Object "
                  "{ '{0} {1} parent={2} {3}' -f $_.Name, $_.ProcessId, $_.ParentProcessId, $_.CommandLine }")
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                             capture_output=True, text=True, timeout=60)
        lines += [line[:600] for line in out.stdout.splitlines() if "--type=" not in line]
        try:
            lines.append("page text: " + str(self.evaluate("location.href + ' | ' + document.body.innerText", 10))[:500])
        except OSError as error:
            lines.append(f"page text: {error}")
        log = data / "logs" / "desktop.log"
        lines.append("desktop.log: " + (log.read_text(encoding="utf-8", errors="replace")[-2000:]
                                        if log.is_file() else "not created"))
        return "\n".join(lines)

    def disconnect(self) -> None:
        if self._socket is not None:
            try:
                self._socket.close()
            except Exception:
                pass
            self._socket = None

    def close(self, timeout: float = 30) -> bool:
        """Close the window as a user does (WM_CLOSE); True when the program then exits."""
        self.disconnect()
        _debug_policy(self.exe_name, None)
        subprocess.run(["taskkill", "/PID", str(self.proc.pid)], capture_output=True)
        try:
            self.proc.wait(timeout=timeout)
            return True
        except subprocess.TimeoutExpired:
            return False

    def kill(self) -> None:
        self.disconnect()
        _debug_policy(self.exe_name, None)
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=10)


def message_box_text(pid: int) -> str:
    """The text of a process's message box(es): the title and every label."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    found: list[str] = []

    def text(window) -> str:
        buffer = ctypes.create_unicode_buffer(2048)
        user32.GetWindowTextW(window, buffer, len(buffer))
        return buffer.value

    def child(window, _):
        found.append(text(window))
        return True

    def top(window, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(window, ctypes.byref(owner))
        name = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(window, name, len(name))
        if owner.value == pid and name.value == "#32770":  # a dialog: what MessageBoxW opens
            found.append(text(window))
            user32.EnumChildWindows(window, callback_type(child), 0)
        return True

    user32.EnumWindows(callback_type(top), 0)
    return "\n".join(found)


def answer_message_box(pid: int, button: int) -> bool:
    """Click a button (1 OK, 2 Cancel) in a process's message box, as its user would."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    clicked: list[bool] = []

    def top(window, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(window, ctypes.byref(owner))
        name = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(window, name, len(name))
        if owner.value == pid and name.value == "#32770":
            clicked.append(bool(user32.PostMessageW(window, 0x0111, button, 0)))  # WM_COMMAND
        return True

    user32.EnumWindows(callback_type(top), 0)
    return any(clicked)


def webview_runtime_override(exe_name: str, folder: str | None) -> bool:
    """Point WebView2 at another runtime folder for one program (None removes it). An empty
    folder stands in for a computer without the runtime. Needs administrator rights."""
    import winreg

    key_path = r"SOFTWARE\Policies\Microsoft\Edge\WebView2\BrowserExecutableFolder"
    try:
        with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, key_path, 0, winreg.KEY_SET_VALUE) as key:
            if folder is None:
                winreg.DeleteValue(key, exe_name)
            else:
                winreg.SetValueEx(key, exe_name, 0, winreg.REG_SZ, folder)
        return True
    except OSError:
        return False


def process_ids(folder: Path, name: str) -> list[int]:
    """Running processes of `name` started from `folder`."""
    script = ("Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -eq $env:MDV_PROBE_EXE } "
              "| ForEach-Object { $_.ProcessId }")
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                         text=True, env={**os.environ, "MDV_PROBE_EXE": str(folder / name)}, timeout=60)
    return [int(line) for line in out.stdout.split()]


def webview_processes(data: Path) -> list[int]:
    """WebView2 processes still using this data folder's browser profile."""
    script = ("Get-CimInstance Win32_Process -Filter \"Name='msedgewebview2.exe'\" | Where-Object "
              "{ $_.CommandLine -like ('*' + $env:MDV_PROBE_DATA + '*') } | ForEach-Object { $_.ProcessId }")
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                         text=True, env={**os.environ, "MDV_PROBE_DATA": str(data / "webview")}, timeout=60)
    return [int(line) for line in out.stdout.split()]


def loopback_listeners(pid: int) -> list[str]:
    """Local addresses a process is listening on."""
    script = (f"Get-NetTCPConnection -State Listen -OwningProcess {int(pid)} -ErrorAction SilentlyContinue "
              "| ForEach-Object { '{0}:{1}' -f $_.LocalAddress, $_.LocalPort }")
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                         text=True, timeout=60)
    return out.stdout.split()


def browser_process_ids() -> set[int]:
    """Ordinary web browsers running now (not the WebView2 runtime's own processes)."""
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                          "Get-Process chrome,msedge,firefox -ErrorAction SilentlyContinue | ForEach-Object { $_.Id }"],
                         capture_output=True, text=True, timeout=60)
    return {int(line) for line in out.stdout.split()}
