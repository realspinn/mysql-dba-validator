"""The homepage's "New" line comes from the latest release (backend.announcement)."""

import io
import json
import threading

import pytest
from fastapi.testclient import TestClient

from backend import announcement, main, update_check

PAGE = (main.PAGES_DIR / "home.html").read_text(encoding="utf-8")


def release(body, **changes):
    fields = {"draft": False, "prerelease": False, "tag_name": "v9.1.0",
              "html_url": update_check.RELEASE_PAGE + "v9.1.0", "body": body}
    fields.update(changes)
    return fields


class Answer(io.BytesIO):
    status = 200


@pytest.fixture(autouse=True)
def github(monkeypatch):
    """No network: what GitHub would answer, and every request made for it."""
    state = {"release": release("Notes\r\nNew: SSH tunnels\r\n- more"), "older": [], "requests": [], "error": None, "answering": threading.Event()}
    state["answering"].set()

    def opened(request):
        state["requests"].append(request.full_url)
        state["answering"].wait(5)
        if state["error"]:
            raise state["error"]
        return Answer(json.dumps([state["release"], *state["older"]]).encode())

    monkeypatch.setattr(update_check, "_open", opened)
    monkeypatch.delenv(update_check.OFF_SWITCH, raising=False)
    monkeypatch.setattr(announcement, "_found", None)
    monkeypatch.setattr(announcement, "_asked_at", None)
    return state


def settled():
    for thread in threading.enumerate():
        if thread.name == "announcement":
            thread.join(5)


def shown(page=PAGE):
    announcement.apply(page)
    settled()
    return announcement.apply(page)


def test_the_first_request_does_not_wait_and_the_next_shows_the_release(github):
    github["answering"].clear()  # GitHub has not answered yet
    assert announcement.apply(PAGE) == PAGE
    github["answering"].set()
    settled()
    page = announcement.apply(PAGE)
    assert f'<a href="{update_check.RELEASE_PAGE}v9.1.0">SSH tunnels »</a>' in page
    assert "see what a change reaches" not in page
    assert github["requests"] == [announcement.RELEASES_API]  # once an hour, not per visit


@pytest.mark.parametrize("changes", [
    {"body": "no announcement line"}, {"body": None}, {"draft": True}, {"prerelease": True},
    {"html_url": "https://example.com/"}, {"tag_name": "latest"},
])
def test_an_unusable_release_leaves_the_page_alone(github, changes):
    github["release"] = release(**{"body": "New: something", **changes})
    assert shown() == PAGE


def test_a_release_without_a_line_keeps_the_last_one(github):
    github["older"] = [github["release"]]
    github["release"] = release("A patch: no line", tag_name="v9.1.1",
                                html_url=update_check.RELEASE_PAGE + "v9.1.1")
    assert "v9.1.0\">SSH tunnels" in shown()


def test_the_website_asks_at_startup_and_the_app_does_not(github, monkeypatch):
    with TestClient(main.app):
        settled()
    assert github["requests"] == []
    monkeypatch.setattr(main, "PUBLIC_DEMO", True)
    with TestClient(main.app):
        settled()
    assert github["requests"] == [announcement.RELEASES_API]


def test_release_text_cannot_add_markup_and_is_kept_short(github):
    github["release"] = release('New: <script>alert("x")</script> \\1 ' + "word " * 40)
    page = shown()
    assert "<script>alert" not in page and "&lt;script&gt;" in page and "\\1" in page
    assert "..." in page


def test_a_failure_keeps_what_was_known(github, monkeypatch):
    first = shown()
    github["error"] = OSError("offline")
    monkeypatch.setattr(announcement, "_asked_at", None)
    assert shown() == first


def test_switched_off_nothing_is_asked(github, monkeypatch):
    monkeypatch.setenv(update_check.OFF_SWITCH, "off")
    assert shown() == PAGE
    assert github["requests"] == []


def test_only_the_homepage_asks(github, monkeypatch):
    client = TestClient(main.app, base_url="http://127.0.0.1")
    client.get("/")
    client.get("/demo")
    assert github["requests"] == []  # the desktop app's page at "/" is the validator
    monkeypatch.setenv(main.HOMEPAGE_PREVIEW_ENV, "1")
    client.get("/")
    settled()
    assert "SSH tunnels" in client.get("/").text
