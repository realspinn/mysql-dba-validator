"""The public website built by site/build.py for Cloudflare Pages.

Verification level: the build run into a temporary folder, static checks on its output.
Nothing here contacts Cloudflare or Render.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
URL = "https://mysql-dba-validator.pages.dev/"
DEMO = "https://mysql-dba-validator-demo.onrender.com/demo"

spec = importlib.util.spec_from_file_location("site_build", ROOT / "site" / "build.py")
site_build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(site_build)


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    out = tmp_path_factory.mktemp("site") / "dist"
    return out, site_build.build(out)


def test_the_site_holds_the_homepage_and_not_the_application(site):
    out, files = site
    assert (out / "index.html").read_bytes() == (ROOT / "frontend" / "app" / "home.html").read_bytes()
    built = [name for name in files if name.startswith("static/app/assets/")]
    assert built and all(name.startswith("static/app/assets/home-") for name in built), built
    assert not any(name.endswith((".py", ".md", ".yaml")) for name in files), files


def test_every_file_the_page_asks_for_is_there(site):
    out, files = site
    page = (out / "index.html").read_text(encoding="utf-8")
    for name in re.findall(r"(?:href|src)=\"/(static/[^\"#?]+)", page):
        assert name in files, name
    assert "static/assets/inter-LICENSE.txt" in files  # published with the font it covers
    for name in ("404.html", "_headers", "_redirects", "robots.txt", "sitemap.xml", "social.png"):
        assert name in files, name


def test_the_public_address_is_the_same_everywhere(site):
    out, _ = site
    page = (out / "index.html").read_text(encoding="utf-8")
    assert f'<link rel="canonical" href="{URL}"' in page
    assert f'<meta property="og:url" content="{URL}"' in page
    assert f'content="{URL}social.png"' in page
    assert f"<loc>{URL}</loc>" in (out / "sitemap.xml").read_text(encoding="utf-8")
    assert f"Sitemap: {URL}sitemap.xml" in (out / "robots.txt").read_text(encoding="utf-8")


def test_demo_links_reach_the_hosted_demo(site):
    out, _ = site
    rules = [line.split() for line in (out / "_redirects").read_text(encoding="utf-8").splitlines()
             if line and not line.startswith("#")]
    assert ["/demo", DEMO, "302"] in rules
    assert all(rule[1] == DEMO for rule in rules), rules


def test_the_inline_script_is_allowed_by_its_hash_only(site):
    out, _ = site
    page = (out / "index.html").read_text(encoding="utf-8").replace("\r\n", "\n")
    headers = (out / "_headers").read_text(encoding="utf-8")
    policy = next(line for line in headers.splitlines() if "Content-Security-Policy:" in line)
    scripts = policy.split("script-src", 1)[1].split(";", 1)[0]
    assert "unsafe-inline" not in scripts and "__SCRIPT_HASHES__" not in headers
    # Split on the literal tags the built page uses, independently of the build's parser.
    inline = [part.split("</script>", 1)[0] for part in page.split("<script>")[1:]]
    assert inline
    for body in inline:
        digest = base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode()
        assert f"'sha256-{digest}'" in scripts
