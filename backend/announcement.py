"""The homepage's "New" line, taken from the latest GitHub release.

A release announces itself with a line in its notes such as
"New: SSH tunnels for company connections". The website's server reads that line with
the same fixed GET as the update check (backend.update_check) and puts it in the page,
so a new release needs no change or redeploy. Visitors' browsers never contact GitHub.

The page never waits: a request serves what is already known and, when that is older
than an hour, refreshes it in the background. Without an answer or a "New:" line the
page keeps the text it was built with. MDV_UPDATE_CHECK=off turns this off too.
"""

from __future__ import annotations

import html
import json
import re
import threading
import time
import urllib.request
from typing import Optional

from . import update_check

REFRESH_SECONDS = 3600  # also the wait after a failure: GitHub allows 60 requests an hour
MAX_TEXT = 90
_LINE = re.compile(r"^New:[ \t]+(\S.*?)[ \t\r]*$", re.MULTILINE)
# The one link in the announcement bar of web/home.html.
_SLOT = re.compile(r'(<span class="new">New</span> )<a href="[^"]*">[^<]*</a>')

_lock = threading.Lock()
_found: Optional[tuple[str, str]] = None  # (text, release page)
_asked_at: Optional[float] = None


def _fetch() -> Optional[tuple[str, str]]:
    """The latest release's line and page, or None when it has no usable line.
    Raises when GitHub cannot be read."""
    request = urllib.request.Request(update_check.LATEST_RELEASE_API,
                                     headers=update_check.REQUEST_HEADERS, method="GET")
    with update_check._open(request) as response:
        if response.status != 200:
            raise OSError("unexpected status")
        body = response.read(update_check.MAX_RESPONSE_BYTES + 1)
    if len(body) > update_check.MAX_RESPONSE_BYTES:
        raise ValueError("response too large")
    release = json.loads(body)
    if not isinstance(release, dict) or release.get("draft") is not False or release.get("prerelease") is not False:
        return None
    tag = release.get("tag_name")
    if not (isinstance(tag, str) and tag.startswith("v") and update_check._version(tag[1:])
            and release.get("html_url") == update_check.RELEASE_PAGE + tag):
        return None
    notes = release.get("body")
    line = _LINE.search(notes) if isinstance(notes, str) else None
    if line is None:
        return None
    text = line.group(1)
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT].rsplit(" ", 1)[0] + "..."
    return text, update_check.RELEASE_PAGE + tag


def _refresh() -> None:
    global _found
    try:
        found = _fetch()
    except Exception:  # offline, TLS, HTTP (including rate limits) or JSON: keep what is known
        return
    with _lock:
        _found = found


def _refresh_if_stale() -> None:
    global _asked_at
    if not update_check.enabled():
        return
    with _lock:
        if _asked_at is not None and time.monotonic() - _asked_at < REFRESH_SECONDS:
            return
        _asked_at = time.monotonic()
    threading.Thread(target=_refresh, name="announcement", daemon=True).start()


def apply(page: str) -> str:
    """The homepage with the latest release announced, or unchanged."""
    _refresh_if_stale()
    with _lock:
        found = _found if update_check.enabled() else None
    if found is None:
        return page
    text, url = found
    link = f'<a href="{html.escape(url)}">{html.escape(text)} »</a>'
    return _SLOT.sub(lambda match: match.group(1) + link, page, count=1)
