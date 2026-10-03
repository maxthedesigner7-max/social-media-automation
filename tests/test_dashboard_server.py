"""How the dashboard is served: Waitress normally, Flask's development server only when asked for, and a running
background job is always allowed to finish when it stops."""
import logging
import threading
import time

import pytest
import waitress

import config
import dashboard_app
import jobs


@pytest.fixture
def served(monkeypatch):
    calls = []
    monkeypatch.setattr(waitress, "serve", lambda app, **kw: calls.append(("waitress", app, kw)))
    monkeypatch.setattr(dashboard_app.app, "run", lambda **kw: calls.append(("flask", None, kw)))
    return calls


def test_it_is_served_by_waitress_on_the_configured_address(served, monkeypatch, capsys):
    monkeypatch.setattr(config, "DASHBOARD_DEBUG", False)
    dashboard_app.main()
    [(server, app, options)] = served
    assert server == "waitress" and app is dashboard_app.app
    assert options == {"host": config.DASHBOARD_HOST, "port": config.DASHBOARD_PORT,
                       "threads": dashboard_app.SERVER_THREADS, "ident": "dashboard"}
    assert f"Dashboard: http://{config.DASHBOARD_HOST}:{config.DASHBOARD_PORT}" in capsys.readouterr().out
    assert logging.getLogger("waitress.queue").getEffectiveLevel() == logging.ERROR   # thumbnails queue up; fine


def test_flasks_development_server_only_runs_when_debugging_is_asked_for(served, monkeypatch):
    monkeypatch.setattr(config, "DASHBOARD_DEBUG", True)
    dashboard_app.main()
    assert [(s, kw) for s, _, kw in served] == [("flask", {"host": config.DASHBOARD_HOST,
                                                            "port": config.DASHBOARD_PORT, "debug": True})]


def test_stopping_lets_a_running_job_finish_and_drops_the_waiting_ones(monkeypatch, capsys):
    jobs.INLINE = False
    gate = threading.Event()
    running, _ = jobs.submit("live_run", lambda log: gate.wait(10) and "posted", label="Live run", lane="publish")
    waiting, _ = jobs.submit("dry_run", lambda log: "ran", label="Dry run", lane="publish")
    for _ in range(500):
        if jobs.get(running["id"])["status"] == "running":
            break
        time.sleep(0.01)

    def server_stops(app, **kw):        # Ctrl+C: Waitress returns, and main() tidies up
        return None
    monkeypatch.setattr(waitress, "serve", server_stops)
    monkeypatch.setattr(config, "DASHBOARD_DEBUG", False)
    try:
        dashboard_app.main()
        assert "Waiting for Live run to finish before stopping" in capsys.readouterr().out
        assert jobs.get(waiting["id"])["status"] == "interrupted"
    finally:
        gate.set()
    assert jobs.wait(running["id"], 10)["status"] == "done"


def test_the_server_is_tidied_up_even_if_it_fails_to_start(monkeypatch):
    def port_taken(app, **kw):
        raise OSError("address already in use")
    monkeypatch.setattr(waitress, "serve", port_taken)
    monkeypatch.setattr(config, "DASHBOARD_DEBUG", False)
    stopped = []
    monkeypatch.setattr(jobs, "stop", lambda: stopped.append(True) or [])
    with pytest.raises(OSError, match="already in use"):
        dashboard_app.main()
    assert stopped == [True]
