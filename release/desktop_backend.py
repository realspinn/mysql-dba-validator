"""The backend of the Windows desktop window (desktop/), run by the Console executable.

It listens on a loopback port it picks itself, prints that port as its first line, and
answers only requests that carry the token the window created for this run. The token
keeps out web pages and other users of the computer. It is not protection against
programs running as the same user, which can read this process.
"""

from __future__ import annotations

import hmac
import os
import socket
import sys
from pathlib import Path
from typing import Sequence

FLAG = "--desktop-backend"
TOKEN_ENV = "MDV_DESKTOP_TOKEN"
TOKEN_HEADER = b"x-mdv-token"
# Settings that would change what the server is or who may call it; none belongs here,
# whether it came from the environment or from the data folder's .env file.
NOT_FOR_DESKTOP = ("CORS_ALLOW_ORIGINS", "MDV_PUBLIC_DEMO", "MDV_HOMEPAGE_PREVIEW", "MDV_ALLOWED_HOSTS")
SHUTDOWN_TIMEOUT_SECONDS = 10


class TokenGuard:
    """Outermost ASGI layer: without this run's token nothing reaches the application."""

    def __init__(self, app, token: str):
        self.app = app
        self.token = token.encode("ascii")

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1008})
            return
        given = [value for name, value in scope["headers"] if name == TOKEN_HEADER]
        if len(given) != 1 or not hmac.compare_digest(given[0], self.token):
            await send({"type": "http.response.start", "status": 401,
                        "headers": [(b"content-type", b"text/plain"), (b"content-length", b"12")]})
            await send({"type": "http.response.body", "body": b"Unauthorized"})
            return
        await self.app(scope, receive, send)


def listening_socket() -> socket.socket:
    """A free loopback port that no other program can also bind."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    return sock


def redirect_output(log_path: Path):
    """Send everything written from now on to the log, and return the original standard
    output: the window reads one line from it and nothing else may fill that pipe."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    original = os.fdopen(os.dup(1), "w", encoding="ascii")
    log = open(log_path, "w", encoding="utf-8", buffering=1)
    os.dup2(log.fileno(), 1)
    os.dup2(log.fileno(), 2)
    sys.stdout = sys.stderr = log
    return original


def run(token: str, app_data: Path, private_environment: Sequence[str] = ()) -> int:
    if len(token) < 32:
        return 2  # fail closed: never serve without this run's token
    for name in NOT_FOR_DESKTOP:
        os.environ.pop(name, None)
    window = redirect_output(app_data / "logs" / "desktop.log")
    # Read by backend.main at import: this page has no separate connector port to call.
    os.environ["MDV_DESKTOP"] = "1"

    import uvicorn

    from backend import update_check, update_download
    from backend.main import app
    from release.desktop_connector import DesktopConnector

    sock = listening_socket()
    guarded = DesktopConnector(app, origin=f"http://127.0.0.1:{sock.getsockname()[1]}")
    # Local only. The update check does this too, but it can be switched off in Settings.
    if update_check.in_app_download_supported():
        update_download.remove_installed_downloads()
    server = uvicorn.Server(uvicorn.Config(TokenGuard(guarded, token), log_level="info", proxy_headers=False,
                                           timeout_graceful_shutdown=SHUTDOWN_TIMEOUT_SECONDS))
    # The window can install an update: the backend then stops so files can be replaced.
    app.state.private_environment = tuple(private_environment)
    app.state.request_shutdown = lambda: setattr(server, "should_exit", True)
    window.write(f"MDV_PORT={sock.getsockname()[1]}\n")
    window.close()
    try:
        server.run(sockets=[sock])
    finally:
        guarded.close()
    return 0
