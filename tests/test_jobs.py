"""The background job runner (jobs.py) with real worker threads: lanes, starting the same job twice, failing,
cancelling, progress lines, what is saved, and what a restart does with a job it cut off."""
import json
import threading
import time

import pytest

import config
import jobs


@pytest.fixture(autouse=True)
def threaded():
    jobs.INLINE = False              # these tests are about the worker threads (conftest resets everything after)


def until(condition, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("timed out waiting")


def blocked(gate, lines=("working",)):
    """Work that reports `lines`, then waits until the test opens `gate`."""
    def work(log):
        for line in lines:
            log(line)
        assert gate.wait(10), "the test never released the job"
        return jobs.Outcome("finished")
    return work


def status(job_id):
    return jobs.get(job_id)["status"]


def test_a_job_runs_on_its_lanes_thread_and_reports_its_outcome():
    seen = {}

    def work(log):
        seen["thread"] = threading.current_thread().name
        log("step 1")
        return jobs.Outcome("all done")
    record, new = jobs.submit("demo", work, label="Demo", lane="sync")
    done = jobs.wait(record["id"], 10)
    assert new and seen["thread"].startswith("job-sync") and seen["thread"] != threading.current_thread().name
    assert (done["status"], done["level"], done["message"], done["lines"]) == ("done", "success", "all done", ["step 1"])
    assert done["started_at"] and done["finished_at"] and done["label"] == "Demo" and done["lane"] == "sync"


def test_a_plain_message_or_nothing_is_success_and_an_error_outcome_is_a_failure():
    plain = jobs.wait(jobs.submit("a", lambda log: "Synced 3 units.", label="Sync", lane="x")[0]["id"], 10)
    silent = jobs.wait(jobs.submit("b", lambda log: None, label="Sync", lane="x")[0]["id"], 10)
    refused = jobs.wait(jobs.submit("c", lambda log: jobs.Outcome("No token.", "error"), label="Test", lane="x")[0]["id"],
                        10)
    assert (plain["status"], plain["message"]) == ("done", "Synced 3 units.")
    assert (silent["status"], silent["message"]) == ("done", "Sync: done.")
    assert (refused["status"], refused["level"], refused["message"]) == ("failed", "error", "No token.")


def test_an_exception_fails_the_job_with_its_message_and_keeps_the_lines_so_far():
    def work(log):
        log("Selected: tip-1 (tip)")
        raise RuntimeError("Facebook API error (190): expired")
    done = jobs.wait(jobs.submit("live_run", work, label="Live run", lane="publish")[0]["id"], 10)
    assert (done["status"], done["level"]) == ("failed", "error")
    assert done["message"] == "Live run failed: Facebook API error (190): expired"
    assert done["lines"] == ["Selected: tip-1 (tip)"]


def test_starting_a_job_again_while_it_is_going_returns_the_same_job():
    gate = threading.Event()
    calls = []
    try:
        first, first_new = jobs.submit("live_run", blocked(gate), label="Live run", lane="publish")
        second, second_new = jobs.submit("live_run", lambda log: calls.append(1), label="Live run", lane="publish")
        assert first_new and not second_new and second["id"] == first["id"]
    finally:
        gate.set()
    assert jobs.wait(first["id"], 10)["status"] == "done" and calls == []
    third, third_new = jobs.submit("live_run", lambda log: "again", label="Live run", lane="publish")
    assert third_new and third["id"] != first["id"]                 # once it is over, it can be started again


def test_one_lane_runs_one_job_at_a_time_in_order_while_other_lanes_carry_on():
    gate = threading.Event()
    order = []
    try:
        first, _ = jobs.submit("first", blocked(gate), label="First", lane="publish")
        second, _ = jobs.submit("second", lambda log: order.append("second"), label="Second", lane="publish")
        other, _ = jobs.submit("other", lambda log: order.append("other"), label="Other", lane="sync")
        assert jobs.wait(other["id"], 10)["status"] == "done"       # a different lane isn't held up...
        until(lambda: status(first["id"]) == "running")
        assert status(second["id"]) == "queued"                     # ...but the same lane waits its turn
    finally:
        gate.set()
    assert jobs.wait(second["id"], 10)["status"] == "done" and order == ["other", "second"]


def test_only_a_job_that_has_not_started_can_be_cancelled_and_it_then_never_runs():
    gate = threading.Event()
    ran = []
    try:
        running, _ = jobs.submit("first", blocked(gate), label="Live run", lane="publish")
        waiting, _ = jobs.submit("second", lambda log: ran.append(1), label="Dry run", lane="publish")
        until(lambda: status(running["id"]) == "running")
        assert not jobs.cancel(running["id"])                        # a post may already be on its way
        assert jobs.cancel(waiting["id"]) and not jobs.cancel(waiting["id"])
        cancelled = jobs.get(waiting["id"])
        assert (cancelled["status"], cancelled["level"]) == ("cancelled", "info")
        assert cancelled["message"] == "Dry run was cancelled before it started."
    finally:
        gate.set()
    jobs.wait(running["id"], 10)
    time.sleep(0.05)
    assert ran == [] and status(waiting["id"]) == "cancelled"
    assert not jobs.cancel("0123456789abcdef")


def test_progress_lines_keep_the_newest_and_count_the_ones_dropped(monkeypatch):
    monkeypatch.setattr(jobs, "MAX_LINES", 3)
    done = jobs.wait(jobs.submit("long", lambda log: [log(f"line {i}") for i in range(5)] and "ok",
                                 label="Long", lane="x")[0]["id"], 10)
    assert done["lines"] == ["line 2", "line 3", "line 4"] and done["dropped"] == 2


def test_no_configured_secret_reaches_the_record_or_the_saved_file(monkeypatch):
    monkeypatch.setattr(config, "FB_PAGE_ACCESS_TOKEN", "EAAB-secret-token-123")

    def work(log):
        log("calling Facebook with EAAB-secret-token-123")
        raise RuntimeError("refused EAAB-secret-token-123")
    done = jobs.wait(jobs.submit("live_run", work, label="Live run", lane="publish")[0]["id"], 10)
    assert "EAAB-secret-token-123" not in json.dumps(done)
    assert "EAAB-secret-token-123" not in config.JOBS_PATH.read_text(encoding="utf-8")
    assert done["message"] == "Live run failed: refused [hidden]" and done["lines"] == ["calling Facebook with [hidden]"]


def test_the_browser_is_only_ever_sent_to_a_path_on_this_site():
    def finish(path):
        return jobs.wait(jobs.submit(path, lambda log: jobs.Outcome("ok", redirect=path),
                                     label="Preview", lane="x")[0]["id"], 10)["redirect"]
    assert finish("/queue/tip-1/preview") == "/queue/tip-1/preview"
    assert finish("https://evil.example/") == "" and finish("//evil.example/") == ""
    assert finish("/\\evil.example/") == "" and finish("/queue\n/x") == ""      # read as "//host" / a split line


def test_a_job_cut_off_by_a_restart_is_marked_interrupted_and_never_run_again():
    gate = threading.Event()
    try:
        record, _ = jobs.submit("live_run", blocked(gate), label="Live run", lane="publish")
        until(lambda: status(record["id"]) == "running")
        on_disk = config.JOBS_PATH.read_text(encoding="utf-8")       # the file as it is when the process dies
        assert json.loads(on_disk)[-1]["status"] == "running"
    finally:
        gate.set()
    jobs.wait(record["id"], 10)
    jobs.reset()                                                     # a new process: nothing in memory
    config.JOBS_PATH.write_text(on_disk, encoding="utf-8")
    after = jobs.get(record["id"])
    assert (after["status"], after["level"]) == ("interrupted", "error")
    assert after["message"].startswith("Live run was cut off: the dashboard stopped before it finished.")
    assert json.loads(config.JOBS_PATH.read_text(encoding="utf-8"))[-1]["status"] == "interrupted"  # written back
    assert jobs.submit("live_run", lambda log: "ok", label="Live run", lane="publish")[1]           # not "running"


def test_stopping_lets_the_running_job_finish_and_never_starts_the_waiting_ones():
    gate = threading.Event()
    ran = []
    try:
        running, _ = jobs.submit("live_run", blocked(gate), label="Live run", lane="publish")
        waiting, _ = jobs.submit("dry_run", lambda log: ran.append(1), label="Dry run", lane="publish")
        until(lambda: status(running["id"]) == "running")
        assert jobs.stop() == ["Live run"]                          # what the console says it is waiting for
        stopped = jobs.get(waiting["id"])
        assert stopped["status"] == "interrupted" and stopped["message"] == "Dry run didn't start: the dashboard was stopping."
    finally:
        gate.set()
    assert jobs.wait(running["id"], 10)["status"] == "done"          # not cut off half way
    time.sleep(0.05)
    assert ran == [] and status(waiting["id"]) == "interrupted"


def test_only_the_newest_records_are_kept(monkeypatch):
    monkeypatch.setattr(jobs, "HISTORY", 3)
    ids = [jobs.wait(jobs.submit(f"k{i}", lambda log: "ok", label=f"Job {i}", lane="x")[0]["id"], 10)["id"]
           for i in range(5)]
    assert [r["id"] for r in jobs.recent()] == [ids[4], ids[3], ids[2]]           # newest first
    assert [r["id"] for r in json.loads(config.JOBS_PATH.read_text(encoding="utf-8"))] == ids[2:]


def test_a_damaged_file_is_set_aside_not_fatal():
    config.JOBS_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.JOBS_PATH.write_text("{not json", encoding="utf-8")
    assert jobs.recent() == []
    assert jobs.wait(jobs.submit("k", lambda log: "ok", label="K", lane="x")[0]["id"], 10)["status"] == "done"


def test_damaged_entries_are_left_out_and_the_rest_still_read():
    good = {"id": "0123456789abcdef", "kind": "dry_run", "key": "dry_run", "label": "Dry run", "lane": "publish",
            "status": "done", "message": "Dry run finished:", "lines": "not a list"}
    config.JOBS_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.JOBS_PATH.write_text(json.dumps([{"id": "no-other-fields"}, "junk", {**good, "key": 5}, good]),
                                encoding="utf-8")
    assert [r["id"] for r in jobs.recent()] == ["0123456789abcdef"] and jobs.recent()[0]["lines"] == []
    assert jobs.submit("dry_run", lambda log: "ok", label="Dry run", lane="publish")[1]   # buttons still work


def test_a_job_submitted_after_stopping_is_interrupted_not_left_waiting():
    jobs.stop()
    record, _ = jobs.submit("late", lambda log: "ran", label="Late job", lane="x")
    assert jobs.wait(record["id"], 10)["status"] == "interrupted"


def test_inline_mode_runs_the_job_before_submit_returns():
    jobs.INLINE = True
    record, new = jobs.submit("k", lambda log: (log("one"), "fine")[1], label="K", lane="x")
    assert new and record["status"] == "done" and record["lines"] == ["one"] and record["message"] == "fine"


def test_last_line_and_seconds():
    record = {"lines": ["Selected: tip-1", "Caption would be:\nline one\nline two\n"],
              "started_at": "2026-01-01T10:00:00+00:00", "finished_at": "2026-01-01T10:00:05+00:00"}
    assert jobs.last_line(record) == "line two" and jobs.last_line({"lines": []}) == ""
    assert jobs.seconds(record) == 5.0 and jobs.seconds({"started_at": ""}) is None
