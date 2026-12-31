# PyInstaller spec for the Windows portable ("onedir") build.
# Run through release/build_windows.py, which sets MDV_CONSOLE_VERSION_FILE.
import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules, copy_metadata

ROOT = Path(SPECPATH).parent
sys.path.insert(0, str(ROOT))
from release.frontend_files import packaged_frontend_files  # noqa: E402

# uvicorn picks its loop/protocol implementations by import string, and sqlglot
# loads dialect modules lazily, so static analysis alone misses them.
hiddenimports = (
    collect_submodules("uvicorn")
    + collect_submodules("sqlglot")
    + ["backend.main", "connector.launcher", "release.desktop_backend", "release.desktop_connector"]
)

# Paramiko is LGPL-2.1: its metadata folder carries the licence text into the build.
a = Analysis(
    [str(ROOT / "release" / "launcher.py")],
    pathex=[str(ROOT)],
    binaries=[],
    # Only the validator page ("index.html", built in frontend/app/), the script and
    # stylesheet it loads, and the favicon (release/frontend_files.py). Not the homepage.
    datas=[(str(source), str(Path("frontend", path).parent)) for source, path in packaged_frontend_files(ROOT)] + copy_metadata("paramiko"),
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "pytest", "_pytest", "httpx", "httpx2", "IPython"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

# Committed multi-size icon (16-256 px) made from frontend/assets/favicon.svg;
# used as-is, so the build needs no image-conversion dependency.
ICON = str(ROOT / "release" / "mysql-dba-validator.ico")

# The app users double-click, MySQL-DBA-Validator.exe, is the desktop window (desktop/),
# which release/build_windows.py builds with Cargo and puts beside this one. This
# executable is the engine it runs, and the Console edition with the connector.
console_exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="MySQL-DBA-Validator Console",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,  # the connector prints pairing codes and takes operator commands here
    version=os.environ.get("MDV_CONSOLE_VERSION_FILE") or None,
    icon=ICON,
)
coll = COLLECT(
    console_exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="MySQL-DBA-Validator",
)
