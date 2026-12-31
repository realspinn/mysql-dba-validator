"""Short-lived database tokens from the cloud vendor's own command line tool.

The AWS CLI and Azure CLI already handle profiles, single sign-on, assumed roles and
managed identities, so the application keeps no cloud credentials and ships no cloud SDK.
A token is made for one connection, used as the MySQL password over verified TLS and
dropped. It is never stored or logged.

The command and its arguments are fixed here. Nothing from a request reaches a shell.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from connector.access import AUTH_AWS_IAM, AUTH_AZURE_ENTRA, Profile

CLI_TIMEOUT_SECONDS = 30
MAX_TOKEN_BYTES = 8192


class TokenError(Exception):
    """The message is a stable error code. The tool's own output is never passed on."""


def find_executable(name: str, path: str | None = None) -> str | None:
    """Look only in the absolute folders on PATH. The current folder is never searched,
    which shutil.which does on Windows."""
    suffixes = (".exe", ".cmd") if os.name == "nt" else ("",)
    here = os.path.normcase(os.getcwd())
    for entry in (os.environ.get("PATH", "") if path is None else path).split(os.pathsep):
        folder = entry.strip('"')
        if not os.path.isabs(folder) or folder.startswith(("\\\\", "//")) or os.path.normcase(folder) == here:
            continue
        for suffix in suffixes:
            candidate = Path(folder, name + suffix)
            if candidate.is_file() and (os.name == "nt" or os.access(candidate, os.X_OK)):
                return str(candidate)
    return None


def command(profile: Profile, host: str, port: int) -> list[str]:
    """The tool (by bare name) and arguments. Profile values were checked when saved and
    are checked again by the caller."""
    if profile.auth == AUTH_AWS_IAM:
        args = ["aws", "rds", "generate-db-auth-token", "--hostname", host, "--port", str(port),
                "--region", profile.aws_region, "--username", profile.username]
        return args + (["--profile", profile.aws_profile] if profile.aws_profile else [])
    if profile.auth == AUTH_AZURE_ENTRA:
        return ["az", "account", "get-access-token", "--resource-type", "oss-rdbms",
                "--query", "accessToken", "--output", "tsv"]
    raise TokenError("token_unavailable")


def _kill_tree(process: subprocess.Popen) -> None:
    # A .cmd tool runs under cmd.exe; killing that alone would leave its child running.
    if os.name == "nt":
        taskkill = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe")
        subprocess.run([taskkill, "/T", "/F", "/PID", str(process.pid)], capture_output=True, check=False)
    process.kill()


def fetch_token(profile: Profile, host: str, port: int) -> str:
    args = command(profile, host, port)
    executable = find_executable(args[0])
    if executable is None:
        raise TokenError("aws_cli_not_found" if profile.auth == AUTH_AWS_IAM else "azure_cli_not_found")
    try:
        process = subprocess.Popen(
            [executable, *args[1:]], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, cwd=os.path.dirname(executable),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError:
        raise TokenError("token_unavailable") from None
    try:
        output, _ = process.communicate(timeout=CLI_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        _kill_tree(process)
        process.communicate()
        raise TokenError("token_timeout") from None
    if process.returncode != 0:
        raise TokenError("cloud_login_required")
    token = output.strip()
    if not token or len(token) > MAX_TOKEN_BYTES or any(not 33 <= byte <= 126 for byte in token):
        raise TokenError("token_unavailable")
    return token.decode("ascii")
