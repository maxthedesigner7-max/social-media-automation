"""The accessibility audit tool (tools/axe_audit.py): it covers every page, and every page it audits loads."""
import importlib.util
from pathlib import Path
from urllib.parse import urlsplit

import flask
import pytest
from werkzeug.exceptions import NotFound

import dashboard_app

TOOL_PATH = Path(dashboard_app.__file__).parent / "tools" / "axe_audit.py"
spec = importlib.util.spec_from_file_location("axe_audit", TOOL_PATH)
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


def endpoint_of(path: str) -> str | None:
    try:
        return dashboard_app.app.url_map.bind("localhost").match(urlsplit(path).path, method="GET")[0]
    except NotFound:
        return None


def test_every_page_is_audited_or_said_not_to_be_a_page():
    get_endpoints = {r.endpoint for r in dashboard_app.app.url_map.iter_rules() if "GET" in r.methods}
    audited = {endpoint_of(p) for p in tool.audit_pages("tip-1", "l0000000a", "0123456789abcdef")} - {None}
    assert get_endpoints - audited - set(tool.NOT_PAGES) == set(), "a new page needs adding to the audit"
    assert set(tool.NOT_PAGES) <= get_endpoints, "NOT_PAGES names a page that no longer exists"


def test_every_audited_page_loads_with_the_sample_data(queue_file):
    queue_file.write([])
    post_id, lead_id, job_id = tool.seed()
    client = dashboard_app.app.test_client()
    for path in tool.audit_pages(post_id, lead_id, job_id):
        expected = 404 if path == "/no-such-page" else 200
        assert client.get(path).status_code == expected, path


def test_the_audit_page_serves_axe_its_script_and_the_page_list(tmp_path):
    axe = tmp_path / "axe.min.js"
    axe.write_text("window.axe = {};")
    app = flask.Flask("audit-test")
    tool.add_audit_routes(app, axe, ["/", "/queue"])
    client = app.test_client()
    assert client.get("/__axe.js").get_data(as_text=True) == "window.axe = {};"
    assert client.get("/__audit/pages.json").get_json() == ["/", "/queue"]
    page = client.get("/__audit").get_data(as_text=True)
    assert '<script src="/__audit.js"></script>' in page and 'role="status"' in page and 'lang="en"' in page
    assert "axe.run" in client.get("/__audit.js").get_data(as_text=True)


def test_axe_is_looked_for_where_it_is_said_to_be(tmp_path, monkeypatch):
    monkeypatch.delenv("AXE_CORE", raising=False)
    monkeypatch.setattr(tool, "PROJECT", tmp_path)
    assert tool.find_axe(None) is None
    axe = tmp_path / "axe.min.js"
    axe.write_text("")
    assert tool.find_axe(str(axe)) == axe
    monkeypatch.setenv("AXE_CORE", str(axe))
    assert tool.find_axe(None) == axe


@pytest.mark.parametrize("hook", ["transition:none!important", "'dark'", "375", "result.incomplete",
                                  "Items to look at by eye"])
def test_the_audit_script_turns_off_transitions_and_checks_every_variant(hook):
    assert hook in (TOOL_PATH.parent / "axe_audit.js").read_text()
