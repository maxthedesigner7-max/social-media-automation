"""Browser tests: the real dashboard, served by Waitress on a free port, driven by Chromium through Playwright.

Each test gets its own server on the throwaway project of tests/conftest.py (so a test can seed the queue before
opening a page, and check what a click saved), and its own browser tab. A test fails if the page logs an error,
throws, breaks the Content-Security-Policy or fails to load one of its files, unless the test says it expects that.

Chromium comes from `python -m playwright install chromium` (or E2E_CHROMIUM=/path/to/chrome). Without it these tests
are skipped with a note, so the rest of the suite still runs anywhere; CI sets E2E_REQUIRED=1 to make that a failure.
"""
from __future__ import annotations

import logging
import os
import re
import threading
from pathlib import Path

import pytest

REQUIRED = os.environ.get("E2E_REQUIRED") == "1"
DESKTOP = {"width": 1280, "height": 900}


def pytest_collection_modifyitems(items):
    """Mark every test in this folder `browser`: pytest -m browser runs only these, -m "not browser" the rest."""
    here = Path(__file__).parent
    for item in items:
        if here in item.path.parents:
            item.add_marker(pytest.mark.browser)


def _unavailable(reason: str):
    message = f"browser tests need Chromium ({reason}). Run: python -m playwright install chromium"
    if REQUIRED:
        pytest.fail(message)
    pytest.skip(message)


@pytest.fixture(scope="session")
def browser():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        _unavailable("the playwright package isn't installed")
    playwright = sync_playwright().start()
    try:
        chromium = playwright.chromium.launch(executable_path=os.environ.get("E2E_CHROMIUM") or None)
    except Exception as error:                        # not downloaded, or this machine can't start it
        playwright.stop()
        _unavailable(str(error).strip().splitlines()[0])
    yield chromium
    chromium.close()
    playwright.stop()


@pytest.fixture
def server(isolated_project):
    """The dashboard on 127.0.0.1 at a free port, for this test only. Returns its address."""
    from waitress.server import create_server

    import dashboard_app
    dashboard_app.core._FAILED_LOGINS.clear()
    logging.getLogger("waitress.queue").setLevel(logging.ERROR)     # as dashboard_app.main(): requests wait their turn
    served = create_server(dashboard_app.app, host="127.0.0.1", port=0, threads=4, ident="dashboard-test")
    runner = threading.Thread(target=served.run, name="test-dashboard", daemon=True)
    runner.start()
    yield f"http://127.0.0.1:{served.effective_port}"
    served.task_dispatcher.shutdown(timeout=5)
    for channel in list(served._map.values()):      # the listening socket and any open connection: the loop ends
        channel.close()
    runner.join(10)


class Problems(list):
    """What went wrong in the page: console errors, uncaught exceptions, CSP refusals, files that didn't load."""

    def expect(self, pattern: str) -> None:
        """Drop the problems a test caused on purpose (e.g. opening a missing page), and insist there was one."""
        matching = [p for p in self if re.search(pattern, p)]
        assert matching, f"expected a problem matching {pattern!r}, got {list(self)}"
        self[:] = [p for p in self if p not in matching]


@pytest.fixture
def problems():
    return Problems()


@pytest.fixture
def open_tab(browser, server, problems):
    """A new browser tab on the dashboard: open_tab() for a desktop window, open_tab(viewport={"width": 390,
    "height": 844}, color_scheme="dark") for a phone in dark mode; other options go to Playwright's new_context
    (java_script_enabled=False, ...). Whatever goes wrong in it is collected in `problems`."""
    contexts = []

    def open_one(*, viewport=DESKTOP, color_scheme="light", **options):
        context = browser.new_context(base_url=server, viewport=viewport, color_scheme=color_scheme,
                                      reduced_motion="reduce", **options)
        context.set_default_timeout(10_000)
        contexts.append(context)
        tab = context.new_page()
        tab.on("console", lambda m: m.type == "error" and problems.append(f"console: {m.text}"))
        tab.on("pageerror", lambda error: problems.append(f"script error: {error}"))
        tab.on("response", lambda r: r.status >= 400 and r.request.resource_type != "document"
               and problems.append(f"{r.status} for {r.url}"))
        return tab

    yield open_one
    for context in contexts:
        context.close()
    assert list(problems) == [], "the page reported problems"


@pytest.fixture
def page(open_tab):
    return open_tab()


@pytest.fixture
def visit(page):
    """Open a dashboard page and check it answered as expected: visit("/queue"), visit("/nope", status=404).
    visit(path, tab=other) opens it in another tab from open_tab."""
    def go(path: str, *, status: int = 200, tab=None):
        response = (tab or page).goto(path)
        assert response is not None and response.status == status, f"{path}: {response and response.status}"
        return response
    return go
