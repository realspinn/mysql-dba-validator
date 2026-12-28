"""After publishing: the really published previous release updates itself to this one.

    python release/published_update_check.py <old setup.exe> <old portable.zip>

Unlike release/smoke_test_update.py nothing here is built or stood in: the old release's
own binaries ask GitHub, download the published setup file and start it. The setup
wizard it opens is closed and the downloaded file is then run silently. Run it on a CI
runner (it installs for the current user). Exit code 2: GitHub could not be asked, so
nothing was verified.
"""

from __future__ import annotations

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
from backend.version import APP_VERSION  # noqa: E402
from release import build_installer, desktop_probe, smoke_test_artifact as smoke, smoke_test_installer as installer  # noqa: E402
from release.smoke_test_update import APP_EXE, answer_prompt, processes_under, stop_under  # noqa: E402

check = smoke.check
OWN = {"Origin": smoke.PAGE}


def post(action: str, timeout: float = 60) -> tuple[int, dict]:
    status, _, body = smoke.request("POST", f"{smoke.PAGE}/api/update-{action}", headers=OWN, timeout=timeout)
    return status, smoke.as_json(body) or {}


def start(folder: Path, env: dict) -> None:
    subprocess.Popen([str(folder / APP_EXE), "--no-browser"], cwd=str(folder.parent), env=env,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    check("the published old version starts", smoke.wait_until(lambda: smoke.port_open(8420), 90))


def offered() -> dict:
    """The old app's own answer. GitHub limits unsigned requests from shared runners."""
    found: dict = {}
    for attempt in range(5):
        _, found = post("check" if attempt else "status")
        if found.get("state") != "unavailable":
            return found
        time.sleep(90)
    print("INCONCLUSIVE: the app could not reach GitHub; the update was not verified", flush=True)
    sys.exit(2)


def apply() -> tuple[int, dict]:
    result: list[tuple[int, dict]] = []
    worker = threading.Thread(target=lambda: result.append(post("apply", timeout=180)), daemon=True)
    worker.start()
    while worker.is_alive():
        worker.join(2)
        if worker.is_alive():
            answer_prompt("Run")
    return result[0] if result else (0, {})


def installed(work: Path, old_setup: Path) -> None:
    print("Installed copy")
    app_dir, data_root = work / "installed", work / "data-installed"
    data = data_root / "MySQLDBAValidator"
    user_data = installer.seed_user_data(data)
    env = installer.app_environment(data_root)
    del env["MDV_UPDATE_CHECK"]
    check("the published old setup installs", installer.run_setup(old_setup, app_dir, work / "old.log") == 0)
    try:
        start(app_dir, env)
        found = offered()
        check("it finds the new release and offers to install it",
              found.get("state") == "update_available" and found.get("version") == APP_VERSION
              and found.get("can_apply") is True, found)
        status, answer = post("download", timeout=120)
        check("download starts", status == 200, answer)
        state: dict = {}
        smoke.wait_until(lambda: (state.update(post("progress")[1]),
                                  state.get("stage") in ("ready", "failed"))[1], 600)
        check("the published setup file is downloaded and verified", state.get("stage") == "ready", state)
        status, answer = apply()
        check("apply is accepted", status == 200 and answer.get("stage") == "applied", answer)
        check("the old app closes itself", smoke.wait_until(lambda: not smoke.port_open(8420), 90))
        downloaded = data / "updates" / build_installer.setup_name(APP_VERSION)
        time.sleep(5)
        check("Setup was started and is still running", bool(processes_under(downloaded.parent))
              or downloaded.name[:-4] in subprocess.run(["tasklist", "/V"], capture_output=True, text=True).stdout)
        subprocess.run(["taskkill", "/IM", downloaded.name, "/T", "/F"], capture_output=True)
        stop_under(work)
        code = installer.run_setup(downloaded, app_dir, work / "upgrade.log")
        entry = installer.entry()
        check("the downloaded setup upgrades the installation (run silently here)",
              code == 0 and entry is not None and entry["DisplayVersion"] == APP_VERSION, (code, entry))
        now = installer.user_files(data)
        check("user data kept", all(now.get(k) == v for k, v in user_data.items()), sorted(now)[:20])
        window = desktop_probe.Window(app_dir / APP_EXE, env, work)
        try:
            check("the updated application opens in its own window with the new version",
                  window.wait_ready() and window.version() == APP_VERSION and not smoke.port_open(8420),
                  window.proc.poll())
        finally:
            window.close()
            window.kill()
    finally:
        stop_under(work)
        entry = installer.entry()
        if entry:
            subprocess.run([entry["UninstallString"].strip('"'), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"],
                           timeout=300)


def portable(work: Path, old_zip: Path) -> None:
    print("Portable copy")
    apps, data_root = work / "apps", work / "data-portable"
    with zipfile.ZipFile(old_zip) as archive:
        archive.extractall(apps)
    folder = next(apps.iterdir())
    env = installer.app_environment(data_root)
    del env["MDV_UPDATE_CHECK"]
    try:
        start(folder, env)
        found = offered()
        check("a portable copy is told of the new release, with its page and no file to download",
              found.get("state") == "update_available" and found.get("version") == APP_VERSION
              and str(found.get("url", "")).endswith(f"v{APP_VERSION}") and "download" not in found, found)
    finally:
        stop_under(work)


def main() -> int:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    if os.name != "nt" or os.environ.get("GITHUB_ACTIONS") != "true":
        sys.exit("Runs on a Windows CI runner: it installs for the current user.")
    if smoke.port_open(8420) or installer.entry() is not None:
        sys.exit("Port 8420 is in use, or the application is already installed for this user.")
    old_setup, old_zip = (Path(a).resolve() for a in sys.argv[1:])
    work = Path(tempfile.mkdtemp(prefix="mdv-published-")).resolve()
    portable(work, old_zip)
    smoke.wait_until(lambda: not smoke.port_open(8420), 60)
    installed(work, old_setup)
    shutil.rmtree(work, ignore_errors=True)
    failures = [label for label, ok in smoke.results if not ok]
    print(f"\n{len(failures)} failure(s): {failures}" if failures else "\nThe published update works.")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
