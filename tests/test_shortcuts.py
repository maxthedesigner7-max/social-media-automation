"""Keyboard shortcuts: "?" lists them on every page, j/k move between posts, g then a letter goes to a tab."""
import re
from pathlib import Path

import pytest

import dashboard_app

JS = (Path(dashboard_app.__file__).parent / "static" / "js" / "app.js").read_text()


@pytest.fixture
def client():
    dashboard_app.core._FAILED_LOGINS.clear()
    dashboard_app.app.config["TESTING"] = True
    return dashboard_app.app.test_client()


def dialog(html):
    return re.search(r'<dialog id="keys-dialog".*?</dialog>', html, re.S).group(0)


@pytest.mark.parametrize("path", ["/", "/queue", "/schedule", "/leads", "/settings/display", "/search?q=rent"])
def test_every_page_has_the_list_and_a_button_that_opens_it(client, queue_file, path):
    queue_file.write([])
    html = client.get(path).get_data(as_text=True)
    found = dialog(html)
    assert 'aria-labelledby="keys-title"' in found and '<h2 id="keys-title"' in found
    for key in ("?", "/", "n", "j", "k", "Enter", "Esc"):
        assert f"<kbd>{key}</kbd>" in found, key
    footer = html.split('<footer class="footer">', 1)[1].split("</footer>", 1)[0]
    assert '<button type="button" class="footer-keys kbd-hint" data-open-dialog="keys-dialog">' in footer


def test_the_go_to_keys_are_listed_with_where_they_go(client, queue_file):
    queue_file.write([])
    rows = dict(re.findall(r'<div data-go="([a-z])" data-href="([^"]+)">', dialog(client.get("/").get_data(as_text=True))))
    assert rows == {"h": "/", "q": "/queue", "c": "/schedule", "l": "/leads", "i": "/leads/inbox",
                    "p": "/analytics", "s": "/setup"}


def test_the_hints_point_at_the_full_list(client, queue_file):
    queue_file.write([{"id": "t1", "type": "tip", "status": "pending", "topic": "A"}])
    assert "<kbd>?</kbd> for all shortcuts" in client.get("/queue").get_data(as_text=True)
    assert "Press <kbd>?</kbd> for the full list." in client.get("/settings/display").get_data(as_text=True)


def test_the_script_handles_every_listed_key_and_respects_off():
    for hook in ("event.key === '?'", "event.key === 'j' || event.key === 'k'", "event.key === 'g'", "[data-go=",
                 "prefs().shortcuts === 'off'", "openPost(next.href, false, true)", "dialog[open]"):
        assert hook in JS, hook
