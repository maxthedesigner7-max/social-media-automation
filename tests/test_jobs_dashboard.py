"""Slow buttons run as background jobs: the page comes straight back and shows the job's progress, then its result
once. Also the Activity page, a job's own page, the JSON the page polls, cancelling, and what a restart leaves."""
import html as htmllib
import json
import re
import threading

import pytest

import config
import dashboard_app
import facebook_poster
import jobs
import run_cycle


@pytest.fixture
def client(queue_file, tip):
    queue_file.write([tip()])
    dashboard_app.core._FAILED_LOGINS.clear()
    dashboard_app.app.config["TESTING"] = True
    return dashboard_app.app.test_client()


def csrf(client):
    client.get("/")
    with client.session_transaction() as s:
        return s["csrf"]


def notices(html):
    """The messages at the top of the page (flash messages and finished jobs alike)."""
    found = re.findall(r'data-notice>.*?<div class="notice-body">(.*?)</div>', html, re.S)
    return [htmllib.unescape(t) for t in found]


def page(client, path="/"):
    return client.get(path).get_data(as_text=True)


def job_in(html):
    found = re.search(r'data-job="/jobs/([0-9a-f]{16})/status"', html)
    return found.group(1) if found else None


def slow_cycle(gate, started, calls=None):
    """Stands in for run_cycle.run: reports a line, then waits until the test opens `gate`."""
    def run(dry_run=False, log=print, scheduled_only=False):
        if calls is not None:
            calls.append(dry_run)
        log("Selected: tip-1 (tip)")
        started.set()
        assert gate.wait(10), "the test never released the run"
        log("Posted to Facebook: P1")
        return 0
    return run


# ---------------------------------------------------------------- the real thing: a request that doesn't wait

def test_a_live_run_answers_at_once_shows_progress_then_its_result_once(client, monkeypatch):
    jobs.INLINE = False
    gate, started = threading.Event(), threading.Event()
    monkeypatch.setattr(run_cycle, "run", slow_cycle(gate, started))
    try:
        response = client.post("/run/live", data={"csrf_token": csrf(client)})
        assert response.status_code == 302 and response.headers["Location"].endswith("/")  # before the post is done
        assert started.wait(10)
        home = page(client)
        job_id = job_in(home)
        assert job_id and 'class="notice notice-info notice-job"' in home
        assert "<strong>Live run</strong>" in home and ">is running</span>" in home
        assert "Selected: tip-1 (tip)" in home and notices(home) == []          # its newest line; no result yet
        status = client.get(f"/jobs/{job_id}/status").get_json()
        assert status["active"] and status["status"] == "running" and status["lines"] == ["Selected: tip-1 (tip)"]
        assert status["total"] == 1 and client.get(f"/jobs/{job_id}/status?since=1").get_json()["lines"] == []
    finally:
        gate.set()
    assert jobs.wait(job_id, 10)["status"] == "done"
    after = page(client)
    assert notices(after) == ["Run finished:\nSelected: tip-1 (tip)\nPosted to Facebook: P1"]
    assert "notice-job" not in after and f'href="/jobs/{job_id}">Details' in after
    assert notices(page(client)) == []                                          # shown once, like any message
    assert json.loads(config.LAST_RUN_PATH.read_text())["status"] == "success"  # bookkeeping still happens


def test_pressing_the_button_again_while_it_runs_does_not_post_twice(client, monkeypatch):
    jobs.INLINE = False
    gate, started, calls = threading.Event(), threading.Event(), []
    monkeypatch.setattr(run_cycle, "run", slow_cycle(gate, started, calls))
    token = csrf(client)
    try:
        client.post("/run/live", data={"csrf_token": token})
        assert started.wait(10)
        again = client.post("/run/live", data={"csrf_token": token}, follow_redirects=True).get_data(as_text=True)
        assert "Live run is already running, so it wasn&#39;t started a second time." in again
        assert again.count('class="notice notice-info notice-job"') == 1
    finally:
        gate.set()
    job_id = jobs.recent()[0]["id"]
    jobs.wait(job_id, 10)
    assert calls == [False] and len(jobs.recent()) == 1


def test_a_post_now_waits_behind_a_live_run_in_the_posting_lane(client, monkeypatch):
    jobs.INLINE = False
    gate, started = threading.Event(), threading.Event()
    monkeypatch.setattr(run_cycle, "run", slow_cycle(gate, started))
    posted = []
    monkeypatch.setattr(run_cycle, "post_item_now",
                        lambda item_id, dry_run=False, log=print: posted.append(item_id) or {"fb_post_id": "P2"})
    token = csrf(client)
    try:
        client.post("/run/live", data={"csrf_token": token})
        assert started.wait(10)
        client.post("/queue/tip-1/post-now", data={"csrf_token": token})
        waiting = next(j for j in jobs.recent() if j["kind"] == "post_now")
        assert waiting["status"] == "queued" and posted == []
        assert "is waiting its turn" in page(client)
    finally:
        gate.set()
    assert jobs.wait(waiting["id"], 10)["message"] == "Posted tip-1 to Facebook: P2" and posted == ["tip-1"]


# ---------------------------------------------------------------- the JSON the page polls

def test_the_status_answer_is_never_cached_and_an_unknown_job_is_a_404(client, monkeypatch):
    monkeypatch.setattr(run_cycle, "run", lambda dry_run=False, log=print, scheduled_only=False: log("one") or 0)
    client.post("/run/dry-run", data={"csrf_token": csrf(client)})
    job_id = jobs.recent()[0]["id"]
    response = client.get(f"/jobs/{job_id}/status")
    body = response.get_json()
    assert response.headers["Cache-Control"] == "no-store" and body["active"] is False
    assert (body["status"], body["level"], body["url"]) == ("done", "success", f"/jobs/{job_id}")
    assert body["message"] == "Dry run finished:\none" and body["lines"] == ["one"]
    for unknown in ("0123456789abcdef", "not-a-job-id", "0123456789ABCDEF"):
        missing = client.get(f"/jobs/{unknown}/status")
        assert missing.status_code == 404 and missing.get_json() == {"error": "unknown job"}


def test_seen_means_the_page_showed_the_result_and_it_is_not_shown_again(client, monkeypatch):
    monkeypatch.setattr(run_cycle, "run", lambda dry_run=False, log=print, scheduled_only=False: 0)
    client.post("/run/dry-run", data={"csrf_token": csrf(client)})
    job_id = jobs.recent()[0]["id"]
    client.get(f"/jobs/{job_id}/status")                     # polling alone doesn't count as seeing it...
    client.get(f"/jobs/{job_id}/status?seen=1")              # ...the page saying it showed the result does
    assert notices(page(client)) == []


def test_job_pages_are_behind_sign_in_like_every_page(client, monkeypatch):
    monkeypatch.setattr(config, "DASHBOARD_USERNAME", "owner")
    monkeypatch.setattr(config, "DASHBOARD_PASSWORD", "a-long-password")
    for path in ("/jobs", "/jobs/0123456789abcdef", "/jobs/0123456789abcdef/status"):
        assert client.get(path).status_code in (302, 401), path
    assert client.post("/jobs/0123456789abcdef/cancel").status_code == 401


# ---------------------------------------------------------------- a job's own page, Activity, cancelling

def test_a_finished_jobs_page_shows_its_result_and_every_line_and_counts_as_seen(client, monkeypatch):
    def run(dry_run=False, log=print, scheduled_only=False):
        log("Selected: tip-1 (tip)")
        log("Caption would be:\nHello <there>")
        return 0
    monkeypatch.setattr(run_cycle, "run", run)
    client.post("/run/dry-run", data={"csrf_token": csrf(client)})
    job_id = jobs.recent()[0]["id"]
    html = page(client, f"/jobs/{job_id}")
    assert "<h1>Dry run</h1>" in html and "Done" in html and "data-job=" not in html      # nothing to watch
    log = re.search(r"<pre [^>]*data-job-log>(.*?)</pre>", html, re.S).group(1)
    assert htmllib.unescape(log) == "Selected: tip-1 (tip)\nCaption would be:\nHello <there>"
    assert "&lt;there&gt;" in log                                                        # escaped, not markup
    assert notices(page(client)) == []                       # its result was on its own page: not again


def test_a_waiting_job_can_be_cancelled_and_a_running_one_cannot(client, monkeypatch):
    jobs.INLINE = False
    gate, started = threading.Event(), threading.Event()
    monkeypatch.setattr(run_cycle, "run", slow_cycle(gate, started))
    token = csrf(client)
    try:
        client.post("/run/live", data={"csrf_token": token})
        assert started.wait(10)
        client.post("/run/undo", data={"csrf_token": token})            # same lane: waits behind the live run
        running, waiting = sorted(jobs.recent(), key=lambda j: j["kind"] == "undo")
        html = page(client, f"/jobs/{waiting['id']}")
        assert f'data-job="/jobs/{waiting["id"]}/status" data-job-follow="0"' in html and "Cancel this job" in html
        assert "Cancel this job" not in page(client, f"/jobs/{running['id']}")
        assert client.post(f"/jobs/{waiting['id']}/cancel").status_code == 403           # needs the CSRF token
        done = client.post(f"/jobs/{waiting['id']}/cancel", data={"csrf_token": token, "next": "job"})
        assert done.headers["Location"].endswith(f"/jobs/{waiting['id']}")
        assert jobs.get(waiting["id"])["status"] == "cancelled"
        refused = client.post(f"/jobs/{running['id']}/cancel", data={"csrf_token": token}, follow_redirects=True)
        assert "Live run has already started, so it can&#39;t be cancelled" in refused.get_data(as_text=True)
    finally:
        gate.set()
    jobs.wait(running["id"], 10)


def test_activity_lists_jobs_newest_first_and_says_so_when_there_are_none(client, monkeypatch):
    assert "Nothing has run yet" in page(client, "/jobs")
    monkeypatch.setattr(run_cycle, "run", lambda dry_run=False, log=print, scheduled_only=False:
                        log("Selected: tip-1 (tip)") or log("Caption would be:\nA caption") or 0)
    monkeypatch.setattr(facebook_poster, "get_instagram_account_id", lambda: "IG42")
    token = csrf(client)
    client.post("/run/dry-run", data={"csrf_token": token})
    client.post("/run/test-instagram", data={"csrf_token": token})
    html = page(client, "/jobs")
    assert "<h1>Activity</h1>" in html
    assert re.findall(r'<a href="/jobs/[0-9a-f]{16}"><strong>([^<]+)</strong>', html) == ["Instagram test", "Dry run"]
    assert "Instagram is connected — account id IG42." in html
    assert "Dry run - Selected: tip-1 (tip)" in html          # what the run did, not just "Dry run finished:"


def test_activity_and_a_jobs_page_sit_under_home(client):
    html = page(client, "/jobs")
    nav = re.search(r'<nav class="ptabs".*?</nav>', html, re.S).group(0)
    assert re.findall(r'aria-current="([a-z]+)">([^<]+)', nav) == [("true", "Home")]     # a page under Home
    home_nav = re.search(r'<nav class="ptabs".*?</nav>', page(client), re.S).group(0)
    assert re.findall(r'aria-current="([a-z]+)">([^<]+)', home_nav) == [("page", "Home")]  # Home itself
    assert 'href="/jobs">See all activity</a>' in page(client)


def test_an_unknown_jobs_page_is_a_404(client):
    assert client.get("/jobs/0123456789abcdef").status_code == 404
    assert client.get("/jobs/nope").status_code == 404


# ---------------------------------------------------------------- the other buttons, and restarts

def test_the_preview_job_sends_the_browser_to_the_preview_once_it_is_ready(client, monkeypatch):
    monkeypatch.setattr(run_cycle, "post_item_now", lambda item_id, dry_run=False, log=print: {})
    response = client.post("/queue/tip-1/preview", data={"csrf_token": csrf(client)})
    assert response.headers["Location"].endswith("/queue/tip-1/preview")
    body = client.get(f"/jobs/{jobs.recent()[0]['id']}/status").get_json()
    assert body["redirect"] == "/queue/tip-1/preview" and "is ready" in body["message"]


def test_sync_says_at_once_when_it_is_not_set_up_and_starts_no_job(client):
    html = client.post("/run/sync-listings", data={"csrf_token": csrf(client)}, follow_redirects=True)
    assert "isn&#39;t configured" in html.get_data(as_text=True) and jobs.recent() == []


def test_a_job_cut_off_by_a_restart_is_reported_once_as_interrupted(client, monkeypatch):
    monkeypatch.setattr(run_cycle, "run", lambda dry_run=False, log=print, scheduled_only=False: 0)
    client.post("/run/dry-run", data={"csrf_token": csrf(client)})        # this browser now follows the job
    saved = json.loads(config.JOBS_PATH.read_text(encoding="utf-8"))
    saved[-1].update(status="running", finished_at="", message="")       # as if the dashboard died mid-run
    config.JOBS_PATH.write_text(json.dumps(saved), encoding="utf-8")
    jobs.reset()                                                          # the restart
    shown = notices(page(client))
    assert len(shown) == 1 and shown[0].startswith("Dry run was cut off: the dashboard stopped before it finished.")
    assert notices(page(client)) == []


def test_a_page_that_came_from_a_form_is_marked_so_it_is_never_reloaded_by_itself(client):
    response = client.post("/queue/add", data={"csrf_token": csrf(client)})   # no type: the form comes back
    assert response.status_code == 400
    assert '<body class="d-planner" data-from-post>' in response.get_data(as_text=True)
    assert '<body class="d-planner">' in page(client)
