"""Build the public website (Cloudflare Pages) into site/dist/.

    python site/build.py

It publishes the product homepage only: frontend/app/home.html (already built from web/
and checked by CI) as index.html, the files that page asks for, and the files in this
folder. The workspace, the API and the demo are not part of it; /demo redirects to the
hosted demo. Standard library only, so the build needs nothing installed.
"""

from __future__ import annotations

import base64
import hashlib
import re
import shutil
from html.parser import HTMLParser
from pathlib import Path

SITE = Path(__file__).resolve().parent
FRONTEND = SITE.parent / "frontend"
OUT = SITE / "dist"
STATIC_REFERENCE = re.compile(r"/static/([\w./-]+\.\w+)")
# Copied as they are. _headers is written separately (it carries the script's hash).
OWN_FILES = ("404.html", "_redirects", "robots.txt", "sitemap.xml", "social.png")


class InlineScripts(HTMLParser):
    """The text of each <script> without a src."""

    def __init__(self, page: str):
        super().__init__()
        self.bodies: list[str] = []
        self._inside = False
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        if tag == "script" and "src" not in dict(attrs):
            self._inside = True
            self.bodies.append("")

    def handle_data(self, data):
        if self._inside:
            self.bodies[-1] += data

    def handle_endtag(self, tag):
        if tag == "script":
            self._inside = False


def inline_script_hashes(page: str) -> str:
    """CSP sources for the page's inline scripts, so no 'unsafe-inline' is needed."""
    hashes = []
    for body in InlineScripts(page).bodies:
        # The browser hashes the script with line endings already normalised to LF.
        digest = hashlib.sha256(body.replace("\r\n", "\n").encode("utf-8")).digest()
        hashes.append(f"'sha256-{base64.b64encode(digest).decode()}'")
    return " ".join(hashes)


def build(out: Path = OUT) -> list[str]:
    """Write the website to `out` and return the files it holds."""
    page = (FRONTEND / "app" / "home.html").read_bytes()
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    (out / "index.html").write_bytes(page)

    # Exactly what the page, and then its stylesheet and script, ask for.
    wanted = set(STATIC_REFERENCE.findall(page.decode("utf-8")))
    for name in [name for name in wanted if name.endswith((".css", ".js"))]:
        wanted |= set(STATIC_REFERENCE.findall((FRONTEND / name).read_text(encoding="utf-8")))
    # The font's licence must travel with the font, though no page asks for it.
    wanted.add("assets/inter-LICENSE.txt")
    for name in sorted(wanted):
        target = out / "static" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(FRONTEND / name, target)  # a missing file fails the build

    for name in OWN_FILES:
        shutil.copyfile(SITE / name, out / name)
    headers = (SITE / "_headers").read_text(encoding="utf-8")
    headers = headers.replace("__SCRIPT_HASHES__", inline_script_hashes(page.decode("utf-8")))
    (out / "_headers").write_bytes(headers.encode("utf-8"))
    return sorted(path.relative_to(out).as_posix() for path in out.rglob("*") if path.is_file())


if __name__ == "__main__":
    for file in build():
        print(file)
