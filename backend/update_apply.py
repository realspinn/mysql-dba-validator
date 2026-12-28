"""Applies a downloaded, verified update in the Windows desktop app, when the user asks.

Nothing is silent and no Windows check is skipped: the file is started with
os.startfile (ShellExecute), so its Mark of the Web and SmartScreen apply, and the app
closes only after Windows has accepted the start.

* A copy installed with Setup starts the setup file. Setup shows its usual wizard,
  replaces the installed files and offers to open the app again.
* A portable copy extracts the ZIP into a new folder beside the current one and starts
  the app there. The current folder is not touched, so it remains the way back.

Only the windowed app does this (backend.main): the Console app may hold a company
connector session, so there the user closes it and opens the file themselves.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sys
import uuid
import zipfile
from pathlib import Path
from typing import Iterable

from . import update_download
from .update_check import installed_edition
from .update_download import APP_EXE, FREE_SPACE_MARGIN_BYTES, UpdateFailure

MARKED_SUFFIXES = (".exe", ".dll", ".pyd")
# The launcher's own settings for this run, which the new process must not inherit.
OWN_ENVIRONMENT = ("MDV_IDLE_SHUTDOWN_SECONDS", "MDV_PARENT_PIPE", "MDV_DESKTOP_TOKEN")

MESSAGES = {
    "not_ready": "There is no verified download to install. Download the update again.",
    "digest": "The downloaded file changed after it was verified, so nothing was started. Download it again.",
    "exists": "A folder for the new version already exists beside this one. Open the app from it, or remove it and try again.",
    "folder": "The new version could not be written beside this folder. Use Show in folder and extract the ZIP yourself.",
    "disk_space": "There is not enough free disk space to unpack the update.",
    "archive": "The downloaded file is not a valid release package. Download it again.",
    "start": "Windows did not start the update. Nothing was changed.",
}


BAD_FILE = ("digest", "archive")  # the file is deleted and has to be downloaded again


class ApplyFailure(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def apply(private_environment: Iterable[str] = ()) -> str:
    """Start the verified update. Returns "setup" or "portable" once Windows has accepted
    it, and the caller then stops the app. `private_environment` names variables that must
    not reach the new process (the ones read from the app's .env file)."""
    ready = update_download.claim_ready()
    if ready is None:
        raise ApplyFailure("not_ready")
    try:
        path = Path(ready["path"])
        hidden = (*private_environment, *OWN_ENVIRONMENT)
        if ready["name"].endswith("-setup.exe"):
            if not installed_edition():
                raise ApplyFailure("not_ready")
            with open(path, "rb") as handle:
                _check_digest(handle, ready["sha256"])
            _launch(path, "", path.parent, hidden)
            return "setup"
        if installed_edition():
            raise ApplyFailure("not_ready")
        folder = _unpack(path, ready)
        try:
            _launch(folder / APP_EXE, "--after-update", folder, hidden)
        except ApplyFailure:
            shutil.rmtree(folder, ignore_errors=True)  # created by this attempt
            raise
        return "portable"
    except ApplyFailure as failure:
        if failure.code in BAD_FILE:
            update_download.discard_claim(failure.code, MESSAGES[failure.code])
        else:
            update_download.release_claim()
        raise
    except Exception:  # anything unexpected: the running app and the download stay usable
        update_download.release_claim()
        raise ApplyFailure("folder")


def _check_digest(handle, expected: str) -> None:
    digest = hashlib.sha256()
    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
        digest.update(chunk)
    if digest.hexdigest() != expected:
        raise ApplyFailure("digest")


def app_folder() -> Path:
    return Path(sys.executable).resolve().parent


def _unpack(path: Path, ready: dict) -> Path:
    """Extract the release folder beside this one, under a temporary name until complete."""
    top = ready["name"][:-len(".zip")]
    parent = app_folder().parent
    target = parent / top
    if target.exists():
        raise ApplyFailure("exists")
    temporary = parent / f".{top}.{uuid.uuid4().hex[:8]}"
    with open(path, "rb") as handle:  # hashed, checked and extracted through one handle
        _check_digest(handle, ready["sha256"])
        try:
            update_download.check_archive(handle, top)
        except UpdateFailure:
            raise ApplyFailure("archive")
        with zipfile.ZipFile(handle) as archive:
            needed = sum(entry.file_size for entry in archive.infolist())
            if shutil.disk_usage(parent).free < needed + FREE_SPACE_MARGIN_BYTES:
                raise ApplyFailure("disk_space")
            try:
                temporary.mkdir()
                archive.extractall(temporary)  # entry paths were checked above
                for file in (temporary / top).rglob("*"):
                    if file.suffix.lower() in MARKED_SUFFIXES:
                        update_download.mark_from_internet(file, "about:internet")
                os.rename(temporary / top, target)
            except UpdateFailure:
                raise ApplyFailure("folder")
            finally:
                shutil.rmtree(temporary, ignore_errors=True)
    return target


def _dll_directory(path) -> None:
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.kernel32.SetDllDirectoryW(path)


def _launch(program: Path, arguments: str, folder: Path, hidden: Iterable[str]) -> None:
    """ShellExecute `program` with a clean environment: without the app's private settings,
    and without this PyInstaller process's library folder."""
    saved = {name: os.environ.pop(name) for name in set(hidden) if name in os.environ}
    os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    _dll_directory(None)
    try:
        os.startfile(str(program), "open", arguments=arguments, cwd=str(folder))
    except OSError:
        os.environ.pop("PYINSTALLER_RESET_ENVIRONMENT", None)
        os.environ.update(saved)
        _dll_directory(getattr(sys, "_MEIPASS", None))
        raise ApplyFailure("start")
