"""Every page of the dashboard, opened in a real browser, on a desktop and on a phone in dark mode: nothing on it
fails (no script errors, nothing refused by the Content-Security-Policy, no file missing) and it fits the screen."""
import importlib.util
from pathlib import Path

import pytest

import dashboard_app

TOOL_PATH = Path(dashboard_app.__file__).parent / "tools" / "axe_audit.py"
spec = importlib.util.spec_from_file_location("axe_audit_pages", TOOL_PATH)
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)

PHONE = {"width": 390, "height": 844}

# How far apart the tops of the header's items may be and still count as one row (they are centred, and differ in
# height by a few pixels).
ONE_ROW = 16


@pytest.fixture
def every_page(queue_file):
    """The pages the accessibility audit covers (all of them), with its sample post, lead, messages and job."""
    queue_file.write([])
    return audit.audit_pages(*audit.seed())


def status_of(path):
    return 404 if path == "/no-such-page" else 200


def header_rows_apart(tab) -> float:
    return tab.evaluate("""() => {
        const items = [...document.querySelectorAll('.ptop > *')]
            .filter(e => !e.matches('.psub') && e.getClientRects().length);
        const tops = items.map(e => e.getBoundingClientRect().top);
        return Math.max(...tops) - Math.min(...tops);
    }""")


def test_every_page_works_on_a_desktop(page, visit, problems, every_page):
    for path in every_page:
        visit(path, status=status_of(path))
        assert page.locator("main#main").count() == 1, path
        assert header_rows_apart(page) <= ONE_ROW, f"{path}: the header wraps onto a second row"
    problems.expect(r"404 \(NOT FOUND\)")                # /no-such-page, on purpose


def tabs_cut_off(tab) -> int:
    """How many pixels of the main tabs are scrolled out of sight (they scroll when there is no room)."""
    return tab.evaluate("(n => n.scrollWidth - n.clientWidth)(document.querySelector('.ptabs'))")


@pytest.mark.parametrize("width", [1440, 1280, 1100])
def test_on_a_laptop_the_header_is_one_row_with_every_tab_in_full(open_tab, visit, width):
    tab = open_tab(viewport={"width": width, "height": 800})
    visit("/queue", tab=tab)
    assert header_rows_apart(tab) <= ONE_ROW
    assert tabs_cut_off(tab) <= 1


def test_the_red_attention_chip_fits_too(open_tab, visit, queue_file):
    queue_file.write([{"id": "tip-1", "type": "tip", "status": "failed", "topic": "Renting in Ajman"}])
    tab = open_tab(viewport={"width": 1280, "height": 800})
    visit("/queue", tab=tab)
    assert tab.locator(".ptop .chip-danger").is_visible()
    assert header_rows_apart(tab) <= ONE_ROW and tabs_cut_off(tab) <= 1


def test_on_a_small_tablet_the_header_is_still_one_row(open_tab, visit):
    tab = open_tab(viewport={"width": 920, "height": 800})
    visit("/queue", tab=tab)
    assert header_rows_apart(tab) <= ONE_ROW          # the tabs may scroll here, behind a faded edge


def test_every_page_works_on_a_phone_in_dark_mode(open_tab, visit, problems, every_page):
    tab = open_tab(viewport=PHONE, color_scheme="dark")
    for path in every_page:
        visit(path, status=status_of(path), tab=tab)
        overflow = tab.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        assert overflow <= 0, f"{path}: the page is {overflow}px wider than the phone"
    problems.expect(r"404 \(NOT FOUND\)")
