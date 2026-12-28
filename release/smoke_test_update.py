"""Test the in-app update end to end with packaged builds: an older copy of this source
downloads, verifies and applies the release built in dist\\.

    python release\\smoke_test_update.py

Run after release\\build_windows.py and release\\build_installer.py. It builds a second,
older application (version 0.0.1) from a temporary copy of the source in which only the two
functions that contact GitHub are replaced by a local stand-in release. Everything else,
including the download checks and backend.update_apply, is the code being released. Then:

* portable: the old copy downloads the ZIP, unpacks it beside itself and starts it; the new
  version must answer on the same port, the old folder unchanged, user data kept;
* installed: the old copy, installed with its setup file, downloads the setup file and
  starts it; the app must close and Setup must keep running. The wizard is not clicked
  through here: it is closed, and the same file is then run silently to finish the upgrade.

Nothing from the test stand-in is ever part of a release. Installs for the current user, so
it refuses to run outside GitHub Actions unless --allow-local is given. Needs Windows, Inno
Setup, network access to PyPI and free ports 8420 and 8765. Windows'
"Open File - Security Warning" prompt is answered as a user would: first Cancel, then Run.
Not covered: SmartScreen (off on the runner) and clicking through the setup wizard.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from backend import update_check  # noqa: E402
from backend.version import APP_VERSION  # noqa: E402
from release import build_installer, desktop_probe, smoke_test_artifact as smoke, smoke_test_installer as installer  # noqa: E402
from release.build_windows import APP_DIR_NAME, DIST, sha256  # noqa: E402

OLD_VERSION = "0.0.1"
APP_EXE = "MySQL-DBA-Validator.exe"
check = smoke.check

STAND_IN_CHECK = '''

def _open(request):  # test build only (release/smoke_test_update.py)
    import io
    answer = io.BytesIO(Path(os.environ["MDV_TEST_RELEASE"]).read_bytes())
    answer.status = 200
    return answer
'''

STAND_IN_DOWNLOAD = '''

def _open(request):  # test build only (release/smoke_test_update.py)
    import io, json
    release = json.loads(Path(os.environ["MDV_TEST_RELEASE"]).read_text(encoding="utf-8"))
    data = Path(release["test_files"][request.full_url]).read_bytes()
    answer = io.BytesIO(data)
    answer.status = 200
    answer.headers = {"Content-Length": str(len(data))}
    return answer
'''


def stand_in_release(path: Path, files: list[Path]) -> None:
    """The newer release, in the shape of GitHub's answer, pointing at local files."""
    assets, sources = [], {}
    for file in files:
        url = f"{update_check.DOWNLOAD_BASE}v{APP_VERSION}/{file.name}"
        assets.append({"name": file.name, "state": "uploaded", "size": file.stat().st_size,
                       "digest": "sha256:" + sha256(file), "browser_download_url": url})
        sources[url] = str(file)
    path.write_text(json.dumps({
        "tag_name": f"v{APP_VERSION}", "html_url": f"{update_check.RELEASE_PAGE}v{APP_VERSION}",
        "draft": False, "prerelease": False, "body": "- Test release", "assets": assets,
        "test_files": sources}), encoding="utf-8")


def build_old(work: Path) -> Path:
    """Build version OLD_VERSION from a copy of the source; returns its dist folder."""
    source = work / "old-source"
    shutil.copytree(ROOT, source, ignore=shutil.ignore_patterns(
        ".git", "node_modules", "dist", "build", "__pycache__", ".pytest_cache", ".venv"))
    version = source / "backend" / "version.py"
    text = version.read_text(encoding="utf-8")
    version.write_text(text.replace(f'APP_VERSION = "{APP_VERSION}"', f'APP_VERSION = "{OLD_VERSION}"'), encoding="utf-8")
    for name, addition in (("update_check.py", STAND_IN_CHECK), ("update_download.py", STAND_IN_DOWNLOAD)):
        with open(source / "backend" / name, "a", encoding="utf-8") as out:
            out.write(addition)
    for script in ("build_windows.py", "build_installer.py"):
        subprocess.run([sys.executable, str(source / "release" / script)], cwd=source, check=True)
    return source / "dist"


def processes_under(folder: Path) -> list[int]:
    """Processes started from this test's own folder."""
    script = ("Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and "
              "$_.ExecutablePath.StartsWith($env:MDV_TEST_FOLDER, [StringComparison]::OrdinalIgnoreCase) } "
              "| ForEach-Object { $_.ProcessId }")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True,
                         env={**os.environ, "MDV_TEST_FOLDER": str(folder)}, timeout=60)
    return [int(line) for line in out.stdout.split()]


def stop_under(folder: Path) -> None:
    for pid in processes_under(folder):
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    smoke.wait_until(lambda: not processes_under(folder), 30)


PROMPT = "Open File - Security Warning"  # Windows asks before running an unsigned download
BM_CLICK = 0x00F5


def answer_prompt(button: str) -> bool:
    """Press `button` on the Windows security prompt, as the user would. True when it was there."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    pressed: list[bool] = []

    def text(handle) -> str:
        buffer = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(handle, buffer, 256)
        return buffer.value

    def child(handle, _):
        if text(handle).replace("&", "") == button:
            user32.PostMessageW(handle, BM_CLICK, 0, 0)
            pressed.append(True)
        return True

    def each(handle, _):
        if user32.IsWindowVisible(handle) and text(handle) == PROMPT:
            user32.SetForegroundWindow(handle)
            user32.EnumChildWindows(handle, proto(child), 0)
        return True

    user32.EnumWindows(proto(each), 0)
    return bool(pressed)


def apply_answering(window: desktop_probe.Window, button: str) -> tuple[int, dict, bool]:
    """Ask the app to apply and answer Windows' prompt: (status, answer, prompt seen)."""
    result: list[tuple[int, dict]] = []

    def ask():
        try:
            result.append(window.fetch("POST", "/api/update-apply", timeout=180))
        except OSError as error:
            result.append((0, {"error": str(error)}))

    worker = threading.Thread(target=ask, daemon=True)
    worker.start()
    seen = False
    while worker.is_alive():
        worker.join(2)
        if worker.is_alive():
            seen = answer_prompt(button) or seen
    return (*result[0], seen)


def download_and_apply(exe: Path, env: dict, cwd: Path) -> dict:
    """Start the old desktop app and drive the update as its page and its user would."""
    window = desktop_probe.Window(exe, env, cwd)
    check("old version starts", window.wait_ready() and window.version() == OLD_VERSION, window.proc.poll())
    _, found = window.fetch("POST", "/api/update-status")
    check("the old version finds the update and may install it",
          found.get("state") == "update_available" and found.get("can_apply") is True, found)
    status, answer = window.fetch("POST", "/api/update-download", timeout=120)
    check("download starts", status == 200, answer)
    state: dict = {}
    smoke.wait_until(lambda: (state.update(window.fetch("POST", "/api/update-progress")[1]),
                              state.get("stage") in ("ready", "failed"))[1], 180)
    check("download is verified", state.get("stage") == "ready", state)
    status, answer, seen = apply_answering(window, "Cancel")
    check("Windows asks before running the downloaded file", seen)
    check("declining changes nothing: the old app keeps running and the download stays ready",
          status == 409 and answer.get("stage") == "ready" and window.proc.poll() is None
          and window.version() == OLD_VERSION, (status, answer))
    status, answer, _ = apply_answering(window, "Run")
    check("apply is accepted", status == 200 and answer.get("stage") == "applied", answer)
    check("the old app closes itself", smoke.wait_until(lambda: window.proc.poll() is not None, 60), window.proc.poll())
    window.disconnect()
    return answer


def new_version_running(folder: Path) -> bool:
    """The new copy wrote its version and its backend runs from its folder."""
    return bool(desktop_probe.process_ids(folder, "MySQL-DBA-Validator Console.exe"))


def portable(work: Path, old_dist: Path, new_zip: Path, release: Path) -> None:
    print("Portable copy")
    apps = work / "apps"
    with zipfile.ZipFile(old_dist / f"{APP_DIR_NAME}-v{OLD_VERSION}-windows-x64.zip") as archive:
        archive.extractall(apps)
    old = apps / f"{APP_DIR_NAME}-v{OLD_VERSION}-windows-x64"
    data_root = work / "data-portable"
    data = data_root / "MySQLDBAValidator"
    user_data = installer.seed_user_data(data)
    env = installer.app_environment(data_root)
    del env["MDV_UPDATE_CHECK"]
    env["MDV_TEST_RELEASE"] = str(release)
    before = installer.hashes(old)
    try:
        answer = download_and_apply(old / APP_EXE, env, work)
        check("portable route taken", answer.get("kind") == "portable", answer)
        new = apps / new_zip.name[:-len(".zip")]
        written = data / "desktop-version.txt"
        check("the new version starts after the old one closes",
              smoke.wait_until(lambda: new_version_running(new) and written.read_text() == APP_VERSION, 120))
        check("new version unpacked beside the old one", (new / APP_EXE).is_file(), new)
        check("old folder unchanged", installer.hashes(old) == before)
        now = installer.user_files(data)
        check("user data kept", all(now.get(k) == v for k, v in user_data.items()), sorted(now))
    finally:
        stop_under(work)


def installed(work: Path, old_dist: Path, new_setup: Path, release: Path) -> None:
    print("Installed copy")
    app_dir = work / "installed"
    data_root = work / "data-installed"
    data = data_root / "MySQLDBAValidator"
    user_data = installer.seed_user_data(data)
    env = installer.app_environment(data_root)
    del env["MDV_UPDATE_CHECK"]
    env["MDV_TEST_RELEASE"] = str(release)
    old_setup = old_dist / build_installer.setup_name(OLD_VERSION)
    downloaded = data / "updates" / new_setup.name
    check("old version installs", installer.run_setup(old_setup, app_dir, work / "old.log") == 0)
    try:
        answer = download_and_apply(app_dir / APP_EXE, env, work)
        check("setup route taken", answer.get("kind") == "setup", answer)
        time.sleep(5)  # long enough for the launcher's job to have closed
        check("Setup is still running after the app closed", bool(processes_under(downloaded.parent))
              or new_setup.name[:-4] in subprocess.run(["tasklist", "/V"], capture_output=True, text=True).stdout)
        subprocess.run(["taskkill", "/IM", new_setup.name, "/T", "/F"], capture_output=True)
        stop_under(work)
        check("the downloaded setup file is the released one",
              downloaded.is_file() and sha256(downloaded) == sha256(new_setup))
        code = installer.run_setup(downloaded, app_dir, work / "upgrade.log")
        found = installer.entry()
        check("Setup then upgrades the installation", code == 0 and found is not None
              and found["DisplayVersion"] == APP_VERSION and Path(found["InstallLocation"]) == app_dir, (code, found))
        now = installer.user_files(data)
        check("user data kept", all(now.get(k) == v for k, v in user_data.items()), sorted(now))
        window = desktop_probe.Window(app_dir / APP_EXE, env, work)
        check("upgraded app reports the new version",
              window.wait_ready() and window.version() == APP_VERSION, window.proc.poll())
        window.kill()
    finally:
        stop_under(work)
        found = installer.entry()
        if found:
            uninstaller = found["UninstallString"].strip('"')
            subprocess.run([uninstaller, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], timeout=300)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--allow-local", action="store_true", help="run outside GitHub Actions (installs for the current user)")
    args = parser.parse_args()
    if os.name != "nt":
        sys.exit("Windows only.")
    if os.environ.get("GITHUB_ACTIONS") != "true" and not args.allow_local:
        sys.exit("This installs for the current user. Run it on a CI runner, or pass --allow-local.")
    new_zip = DIST / f"{APP_DIR_NAME}-v{APP_VERSION}-windows-x64.zip"
    new_setup = DIST / build_installer.setup_name(APP_VERSION)
    if not new_zip.is_file() or not new_setup.is_file():
        sys.exit("Run release/build_windows.py and release/build_installer.py first.")
    if smoke.port_open(8420) or installer.entry() is not None:
        sys.exit("Port 8420 is in use, or the application is already installed for this user.")
    work = Path(tempfile.mkdtemp(prefix="mdv-update-")).resolve()
    release = work / "release.json"
    stand_in_release(release, [new_zip, new_setup])
    old_dist = build_old(work)
    portable(work, old_dist, new_zip, release)
    installed(work, old_dist, new_setup, release)
    shutil.rmtree(work, ignore_errors=True)
    failures = [label for label, ok in smoke.results if not ok]
    print(f"\n{len(failures)} failure(s): {failures}" if failures else "\nAll update checks passed.")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
