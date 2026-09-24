"""The setup check: what it reports, that it never shows a secret, and that one broken check can't hide the rest."""
import json
import os
import subprocess
from datetime import datetime, timedelta

import pytest
from PIL import Image

import config
import facebook_poster
import fb_inbox
import llm_utils
import poster_generator
import schedule
import setup_check
import store
import wa_link
import whatsapp

REAL_CRONTAB = setup_check._crontab          # the autouse fixture below replaces it; this one reads the real thing

COPY = {"headline": "Get your deposit back", "body": "Document it.", "caption": "A caption.", "caption_ar": "",
        "hashtags": ["ajman"]}
GOOD_PERMIT = {"permit_number": "AJ-1", "permit_expires": "2999-01-01"}


@pytest.fixture(autouse=True)
def quiet_machine(monkeypatch):
    """No cron, nothing listening, no WhatsApp helper: the tests turn on what they need."""
    monkeypatch.setattr(setup_check, "_crontab", lambda: [])
    monkeypatch.setattr(setup_check, "_port_open", lambda host, port: False)


def by_key(rows=None):
    return {r["key"]: r for r in (rows if rows is not None else setup_check.run_all())}


def poster_for(item_id):
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (8, 8)).save(config.OUTPUT_DIR / f"20260101-120000_{item_id}.png")


def tip(item_id="t1", saved=True, poster=True, **extra):
    if poster and saved:
        poster_for(item_id)
    return {"id": item_id, "type": "tip", "status": "pending", "topic": f"Topic {item_id}",
            **({"copy_override": dict(COPY)} if saved else {}), **extra}


def ad(item_id="l1", **extra):
    return {"id": item_id, "type": "listing", "status": "pending", "title": f"Flat {item_id}", "price": "AED 1",
            "location": "Ajman", "copy_override": dict(COPY), **extra}


# ---------------------------------------------------------------- never showing a secret

def test_redact_replaces_every_configured_secret_wherever_it_appears(monkeypatch):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-ant-secret-1")
    monkeypatch.setattr(config, "FB_PAGE_ACCESS_TOKEN", "EAAB-token-2")
    monkeypatch.setattr(config, "FB_APP_SECRET", "app-secret-3")
    text = "bad key sk-ant-secret-1 and token EAAB-token-2, twice: EAAB-token-2 / app-secret-3"
    assert setup_check.redact(text) == "bad key [hidden] and token [hidden], twice: [hidden] / [hidden]"


def test_redact_leaves_short_or_missing_secrets_alone_and_accepts_any_input(monkeypatch):
    monkeypatch.setattr(config, "FB_APP_SECRET", "abc")               # too short to be worth matching ("a" everywhere)
    monkeypatch.setattr(config, "PMS_API_KEY", None)
    assert setup_check.redact("abc is fine") == "abc is fine"
    assert setup_check.redact(ValueError("boom")) == "boom" and setup_check.redact(None) == "None"


def test_the_checks_name_what_is_missing_and_never_print_a_value(monkeypatch):
    values = {"ANTHROPIC_API_KEY": "sk-ant-should-not-appear", "FB_PAGE_ID": "1234567890",
              "FB_PAGE_ACCESS_TOKEN": "EAAB-should-not-appear", "FB_APP_SECRET": "app-secret-should-not-appear",
              "FB_WEBHOOK_VERIFY_TOKEN": "verify-should-not-appear", "PMS_API_URL": "https://pms.example",
              "PMS_API_KEY": "pms-should-not-appear", "DASHBOARD_USERNAME": "boss",
              "DASHBOARD_PASSWORD": "password-should-not-appear"}
    for name, value in values.items():
        monkeypatch.setattr(config, name, value)
    monkeypatch.setattr(setup_check, "_port_open", lambda host, port: True)
    dump = json.dumps(setup_check.run_all())
    assert not any(value in dump for name, value in values.items() if name != "FB_PAGE_ID")


# ---------------------------------------------------------------- posting

def test_the_claude_key_is_only_a_to_do_when_a_pending_post_needs_it(queue_file):
    queue_file.write([tip("a", saved=False), tip("b", saved=False), tip("c")])
    row = by_key()["anthropic_key"]
    assert row["state"] == "todo" and "2 pending posts have no saved text" in row["detail"]
    assert "ANTHROPIC_API_KEY to .env" in row["fix"]
    queue_file.write([tip("a", saved=False)])
    assert "1 pending post has no saved text" in by_key()["anthropic_key"]["detail"]


def test_a_pending_video_needs_claude_only_if_it_has_no_saved_caption(queue_file):
    queue_file.write([{"id": "v1", "type": "video", "status": "pending", "title": "Tour"}])
    assert by_key()["anthropic_key"]["state"] == "todo"                    # its caption is written when it posts
    queue_file.write([{"id": "v1", "type": "video", "status": "pending", "title": "Tour",
                       "copy_override": {"caption": "A saved caption."}}])
    assert by_key()["anthropic_key"]["state"] == "optional"


def test_without_a_claude_key_it_is_optional_when_every_pending_post_has_saved_text(queue_file):
    for posts in ([tip("a"), tip("b")], []):
        queue_file.write(posts)
        row = by_key()["anthropic_key"]
        assert row["state"] == "optional" and "can go out without it" in row["detail"]


def test_a_set_claude_key_is_done_and_the_value_is_not_in_the_row(monkeypatch):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-ant-abcdef123456")
    row = by_key()["anthropic_key"]
    assert row["state"] == "done" and "sk-ant" not in json.dumps(row)


@pytest.mark.parametrize("page, token, expected", [
    ("1", "t", ("done", "")), (None, "t", ("todo", "FB_PAGE_ID is not set")),
    ("1", None, ("todo", "FB_PAGE_ACCESS_TOKEN is not set")),
    (None, None, ("todo", "FB_PAGE_ID and FB_PAGE_ACCESS_TOKEN are not set")), ("", "", ("todo", "are not set"))])
def test_the_facebook_row_says_exactly_which_setting_is_missing(monkeypatch, page, token, expected):
    monkeypatch.setattr(config, "FB_PAGE_ID", page)
    monkeypatch.setattr(config, "FB_PAGE_ACCESS_TOKEN", token)
    row = by_key()["facebook_page"]
    assert row["state"] == expected[0] and expected[1] in row["detail"]


@pytest.mark.skipif(os.name != "posix", reason="file permissions")
@pytest.mark.parametrize("mode, state", [(0o600, "done"), (0o400, "done"), (0o644, "attention"), (0o640, "attention"),
                                         (0o604, "attention"), (0o700, "done")])
def test_env_file_permissions_are_checked_and_the_fix_is_a_command(isolated_project, mode, state):
    env = isolated_project / ".env"
    env.write_text("KEY=value\n")
    env.chmod(mode)
    row = by_key()["env_private"]
    assert row["state"] == state and (row["command"] == "chmod 600 .env") is (state == "attention")


def test_no_env_file_is_fine_when_settings_come_from_the_environment(isolated_project):
    row = by_key()["env_private"]
    assert row["state"] == "optional" and "no .env file" in row["detail"]


def test_the_env_file_is_never_read_only_its_permissions(isolated_project, monkeypatch):
    env = isolated_project / ".env"
    env.write_text("SECRET=topsecretvalue\n")
    env.chmod(0o600)
    real_open = open

    def guarded(file, *args, **kwargs):
        assert os.fspath(file) != os.fspath(env), ".env must not be opened"
        return real_open(file, *args, **kwargs)
    monkeypatch.setattr("builtins.open", guarded)
    assert "topsecretvalue" not in json.dumps(setup_check.run_all())


def test_the_font_row_follows_whether_arial_was_found(monkeypatch):
    monkeypatch.setattr(poster_generator, "FONT_PAIRS", {"arial": {"regular": "/x/a.ttf", "bold": "/x/ab.ttf"}})
    assert by_key()["fonts"]["state"] == "done"
    monkeypatch.setattr(poster_generator, "FONT_PAIRS", {"arial": {"regular": "", "bold": "/x/ab.ttf"}})
    assert by_key()["fonts"]["state"] == "attention"
    monkeypatch.setattr(poster_generator, "FONT_PAIRS", {})
    assert by_key()["fonts"]["state"] == "attention"


# ---------------------------------------------------------------- connection rows and tests

def test_connection_rows_wait_for_their_setting_then_for_a_test(monkeypatch):
    rows = by_key()
    assert all(rows[k]["state"] == "unknown" and "first" in rows[k]["detail"] for k in setup_check.CONNECTION_KEYS)
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-ant-abcdef123456")
    monkeypatch.setattr(config, "FB_PAGE_ID", "1")
    monkeypatch.setattr(config, "FB_PAGE_ACCESS_TOKEN", "EAAB-abcdef123456")
    rows = by_key()
    assert all(rows[k]["state"] == "unknown" and rows[k]["detail"] == "Not tested yet." for k in
               setup_check.CONNECTION_KEYS)
    assert "Test connections" in rows["facebook_connection"]["fix"]


def configure(monkeypatch):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-ant-abcdef123456")
    monkeypatch.setattr(config, "FB_PAGE_ID", "1")
    monkeypatch.setattr(config, "FB_PAGE_ACCESS_TOKEN", "EAAB-abcdef123456")


class Models:
    def __init__(self, error=None):
        self.error, self.asked = error, []

    def retrieve(self, model):
        self.asked.append(model)
        if self.error:
            raise self.error
        return {"id": model}


def fake_claude(monkeypatch, error=None):
    models = Models(error)
    monkeypatch.setattr(llm_utils, "make_client", lambda: type("Client", (), {"models": models})())
    return models


def test_the_tests_ask_each_service_one_read_only_question_and_save_the_answers(monkeypatch):
    configure(monkeypatch)
    models = fake_claude(monkeypatch)
    monkeypatch.setattr(facebook_poster, "get_page_name", lambda: "Swiss Properties")
    monkeypatch.setattr(facebook_poster, "get_instagram_account_id", lambda: "17841400000000000")
    saved = setup_check.run_connection_tests()
    assert models.asked == [config.CAPTION_MODEL]
    assert saved["results"] == {
        "claude_connection": {"state": "done", "detail": f"The key is accepted and {config.CAPTION_MODEL} is available."},
        "facebook_connection": {"state": "done", "detail": 'Connected to the Page "Swiss Properties".'},
        "instagram_connection": {"state": "done", "detail": "An Instagram professional account is linked, so photo "
                                                            "posts also go there."}}
    rows = by_key()
    assert [rows[k]["state"] for k in setup_check.CONNECTION_KEYS] == ["done"] * 3
    assert "(tested just now)" in rows["facebook_connection"]["detail"]
    assert "17841400000000000" not in json.dumps(saved)                     # ids are not echoed either


def test_a_failed_test_says_why_and_never_repeats_a_secret(monkeypatch):
    configure(monkeypatch)
    fake_claude(monkeypatch, error=RuntimeError("401 invalid x-api-key sk-ant-abcdef123456"))

    def refused():
        raise facebook_poster.GraphError("(190): Invalid OAuth access token EAAB-abcdef123456")
    monkeypatch.setattr(facebook_poster, "get_page_name", refused)
    monkeypatch.setattr(facebook_poster, "get_instagram_account_id",
                        lambda: (_ for _ in ()).throw(RuntimeError("No Instagram professional account is linked")))
    saved = setup_check.run_connection_tests()
    dump = json.dumps(saved) + config.SETUP_CHECK_PATH.read_text()
    assert "sk-ant-abcdef123456" not in dump and "EAAB-abcdef123456" not in dump and "[hidden]" in dump
    rows = by_key()
    assert [rows[k]["state"] for k in setup_check.CONNECTION_KEYS] == ["attention"] * 3
    assert "Invalid OAuth access token [hidden]" in rows["facebook_connection"]["detail"]
    assert "No Instagram professional account is linked" in rows["instagram_connection"]["detail"]
    assert rows["facebook_connection"]["fix"] == "Fix it, then test again."


def test_only_what_is_configured_is_tested(monkeypatch):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-ant-abcdef123456")
    models = fake_claude(monkeypatch)
    monkeypatch.setattr(facebook_poster, "get_page_name", lambda: 1 / 0)          # would blow up if it were asked
    assert list(setup_check.run_connection_tests()["results"]) == ["claude_connection"] and models.asked
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", None)
    assert setup_check.run_connection_tests()["results"] == {}


def test_the_last_test_is_remembered_with_when_and_survives_junk(monkeypatch):
    long_ago = datetime.now().astimezone() - timedelta(hours=3)
    setup_check.run_connection_tests(now=long_ago)
    assert setup_check.last_connection_test()["ago"] == "3 hours ago"
    config.SETUP_CHECK_PATH.write_text(json.dumps({"at": datetime.now().astimezone().isoformat(), "results": {
        "facebook_connection": {"state": "done", "detail": "ok"}, "evil": {"state": "done", "detail": "x"},
        "claude_connection": {"state": "exploded", "detail": "x"}, "instagram_connection": "text"}}))
    assert list(setup_check.last_connection_test()["results"]) == ["facebook_connection"]
    for junk in ("", "not json", "[]", "null", '{"at": "yesterday", "results": {}}', '{"at": "2026-01-01T00:00:00"}',
                 '{"at": 5, "results": 5}'):
        config.SETUP_CHECK_PATH.write_text(junk)
        assert setup_check.last_connection_test() is None, junk


def test_a_secret_that_was_saved_by_mistake_is_scrubbed_when_the_result_is_read(monkeypatch):
    configure(monkeypatch)
    config.SETUP_CHECK_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.SETUP_CHECK_PATH.write_text(json.dumps({"at": datetime.now().astimezone().isoformat(), "results": {
        "facebook_connection": {"state": "attention", "detail": "token EAAB-abcdef123456 was refused"}}}))
    assert "EAAB-abcdef123456" not in json.dumps(by_key()["facebook_connection"])


def test_running_the_offline_checks_makes_no_network_call(monkeypatch):
    configure(monkeypatch)
    for name in ("get_page_name", "get_instagram_account_id", "_graph"):
        monkeypatch.setattr(facebook_poster, name, lambda *a, **k: pytest.fail("network used by an offline check"))
    monkeypatch.setattr(llm_utils, "make_client", lambda: pytest.fail("network used by an offline check"))
    setup_check.run_all()


# ---------------------------------------------------------------- what would post

def test_nothing_pending_is_a_to_do(queue_file):
    queue_file.write([])
    row = by_key()["content_next"]
    assert row["state"] == "todo" and row["detail"] == "Nothing is pending."


def test_the_next_post_and_how_many_are_ready_are_named(queue_file):
    queue_file.write([tip("a"), tip("b", poster=False, saved=False)])
    row = by_key()["content_next"]
    assert row["state"] == "done"
    assert row["detail"] == "2 pending, 1 with saved text and a poster. Next to post: Topic a"


def test_when_every_pending_post_is_held_it_says_each_reason(queue_file):
    store.set_setting("approval_mode", "ads")
    later = (schedule.now() + timedelta(days=1)).isoformat(timespec="minutes")
    queue_file.write([ad("no-permit"), ad("needs-ok", **GOOD_PERMIT), {**tip("later"), "scheduled_for": later}])
    row = by_key()["content_next"]
    assert row["state"] == "attention"
    assert row["detail"] == ("3 pending, but none can go out right now: 1 ad waiting for a valid permit, "
                             "1 post waiting for approval, 1 post not due yet.")


def test_ads_without_a_permit_get_their_own_row_with_the_first_few_names(queue_file):
    queue_file.write([ad(f"f{n}") for n in range(5)])
    row = by_key()["content_permits"]
    assert row["state"] == "attention" and "5 pending ads can't post without one" in row["detail"]
    assert "Flat f0, Flat f1, Flat f2…" in row["detail"] and "Settings" in row["fix"]
    queue_file.write([ad("only")])
    assert "1 pending ad can't post" in by_key()["content_permits"]["detail"]
    queue_file.write([ad("fine", **GOOD_PERMIT)])
    assert "content_permits" not in by_key()


def test_a_missed_scheduled_time_is_flagged(queue_file):
    old = (schedule.now() - timedelta(hours=30)).isoformat(timespec="minutes")
    queue_file.write([{**tip("a"), "scheduled_for": old}, tip("b")])
    row = by_key()["content_schedule"]
    assert row["state"] == "attention" and "1 scheduled post missed its time" in row["detail"]
    queue_file.write([tip("b")])
    assert "content_schedule" not in by_key()


def test_the_arabic_review_is_a_manual_item_that_only_appears_when_there_is_arabic_text(queue_file):
    queue_file.write([tip("a")])
    assert "arabic_reviewed" not in by_key()
    queue_file.write([{**tip("a"), "copy_override": {**COPY, "caption_ar": "مرحبا"}}, tip("b"),
                      {**tip("c"), "copy_override": {**COPY, "headline_ar": "عنوان"}}])
    row = by_key()["arabic_reviewed"]
    assert row["state"] == "todo" and row["manual"] == "arabic_reviewed" and "2 posts have Arabic text" in row["detail"]
    setup_check.set_tick("arabic_reviewed", True)
    assert by_key()["arabic_reviewed"]["state"] == "done"
    setup_check.set_tick("arabic_reviewed", False)
    assert by_key()["arabic_reviewed"]["state"] == "todo"


def test_a_tick_can_only_be_set_for_a_known_item_and_a_damaged_setting_reads_as_not_done():
    with pytest.raises(ValueError, match="Unknown setup item"):
        setup_check.set_tick("something_else", True)
    for junk in ("yes", 5, ["arabic_reviewed"], {"arabic_reviewed": "yes"}, {"arabic_reviewed": 1}):
        store.set_setting("setup_ticks", junk)
        assert setup_check.ticks() == {"arabic_reviewed": False}, junk
    store.set_setting("setup_ticks", {"arabic_reviewed": True})
    assert setup_check.ticks() == {"arabic_reviewed": True}


# ---------------------------------------------------------------- cron

CRON_NORMAL = '0 11,16 * * * cd "{base}" && .venv/bin/python run_cycle.py >> logs/cron.log 2>&1'
CRON_FREQUENT = '*/15 * * * * cd "{base}" && .venv/bin/python run_cycle.py --scheduled-only >> logs/x.log 2>&1'


def cron_says(monkeypatch, *lines):
    monkeypatch.setattr(setup_check, "_crontab", lambda: [ln.format(base=config.BASE_DIR) for ln in lines])


def test_no_cron_entry_is_a_to_do_that_says_github_actions_is_the_alternative(monkeypatch):
    for lines in ((), ("# 0 11 * * * run_cycle.py",), ("", "  ", "0 9 * * * backup.sh")):
        cron_says(monkeypatch, *lines)
        row = by_key()["cron"]
        assert row["state"] == "todo" and "GitHub Actions" in row["detail"], lines


def test_a_posting_job_for_this_folder_is_done_and_shows_when_it_runs(monkeypatch):
    cron_says(monkeypatch, "# my jobs", CRON_NORMAL)
    row = by_key()["cron"]
    assert row["state"] == "done" and "schedule: 0 11,16 * * *" in row["detail"]


def test_a_job_that_has_never_written_its_log_says_what_to_check(monkeypatch):
    cron_says(monkeypatch, CRON_NORMAL)
    detail = by_key()["cron"]["detail"]
    assert "hasn't run yet" in detail and "logs/cron.log" in detail and "local mailbox" in detail


@pytest.mark.parametrize("seconds, expected", [(5, "just now"), (90, "1 minute ago"), (600, "10 minutes ago"),
                                               (3700, "1 hour ago"), (3 * 3600, "3 hours ago"),
                                               (90000, "1 day ago"), (2 * 86400, "2 days ago")])
def test_a_job_that_has_run_says_when(monkeypatch, isolated_project, seconds, expected):
    import time
    cron_says(monkeypatch, CRON_NORMAL)
    log = config.BASE_DIR / "logs" / "cron.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("ok")
    os.utime(log, (time.time() - seconds, time.time() - seconds))
    detail = by_key()["cron"]["detail"]
    assert f"It last ran {expected}." in detail and "hasn't run yet" not in detail


# a run that was slept through (macOS cron doesn't make it up)

def last_run_was(monkeypatch, isolated_project, when):
    """Pretend the posting job last wrote its log at `when` (an aware datetime)."""
    log = config.BASE_DIR / "logs" / "cron.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("ok")
    os.utime(log, (when.timestamp(), when.timestamp()))


def clock_is(monkeypatch, when):
    monkeypatch.setattr(schedule, "now", lambda: when)
    monkeypatch.setattr(schedule, "local_tz", lambda: schedule.UAE)


def test_runs_that_were_slept_through_are_named_and_say_why_the_post_was_not_made(monkeypatch, isolated_project):
    cron_says(monkeypatch, CRON_NORMAL)
    clock_is(monkeypatch, datetime(2026, 9, 24, 15, 20, tzinfo=schedule.UAE))
    last_run_was(monkeypatch, isolated_project, datetime(2026, 9, 23, 11, 0, 3, tzinfo=schedule.UAE))
    rows = by_key()
    assert rows["cron"]["state"] == "done"                              # the job itself is set up correctly
    row = rows["cron_missed"]
    assert row["state"] == "attention" and row["group"] == "automation"
    assert "The posting job didn't run at 16:00 yesterday and 11:00 today" in row["detail"]
    assert "asleep or off" in row["detail"] and "not made up later" in row["detail"]
    assert "those posts were not made" in row["detail"]
    assert "Prevent automatic sleeping" in row["fix"] and "GitHub Actions" in row["fix"]


def test_a_job_that_ran_on_time_has_no_missed_row(monkeypatch, isolated_project):
    cron_says(monkeypatch, CRON_NORMAL)
    clock_is(monkeypatch, datetime(2026, 9, 24, 15, 20, tzinfo=schedule.UAE))
    last_run_was(monkeypatch, isolated_project, datetime(2026, 9, 24, 11, 0, 3, tzinfo=schedule.UAE))
    assert "cron_missed" not in by_key()


def test_a_run_recorded_only_in_last_run_json_counts_too(monkeypatch, isolated_project):
    cron_says(monkeypatch, CRON_NORMAL)
    clock_is(monkeypatch, datetime(2026, 9, 24, 15, 20, tzinfo=schedule.UAE))
    config.LAST_RUN_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.LAST_RUN_PATH.write_text('{"status": "success", "message": "x", "at": "2026-09-24T07:00:02+00:00"}')
    assert "cron_missed" not in by_key()                                # 07:00 UTC is 11:00 in the UAE
    config.LAST_RUN_PATH.write_text('{"status": "success", "message": "x", "at": "2026-09-23T07:00:02+00:00"}')
    assert "16:00 yesterday and 11:00 today" in by_key()["cron_missed"]["detail"]


def test_a_hand_run_that_failed_does_not_hide_a_missed_run(monkeypatch, isolated_project):
    """The real case: keys not set, someone pressed Run live now at 15:29 - it stopped before doing anything."""
    cron_says(monkeypatch, CRON_NORMAL)
    clock_is(monkeypatch, datetime(2026, 9, 24, 15, 40, tzinfo=schedule.UAE))
    last_run_was(monkeypatch, isolated_project, datetime(2026, 9, 23, 11, 0, 3, tzinfo=schedule.UAE))
    config.LAST_RUN_PATH.write_text('{"status": "error", "message": "Missing keys", "at": "2026-09-24T11:29:16+00:00"}')
    assert "16:00 yesterday and 11:00 today" in by_key()["cron_missed"]["detail"]
    config.LAST_RUN_PATH.write_text('{"status": "success", "message": "Posted", "at": "2026-09-24T11:29:16+00:00"}')
    assert "cron_missed" not in by_key()                       # the same hand run, had it posted, makes up for it


def test_nothing_is_called_missed_when_no_run_was_ever_recorded(monkeypatch):
    cron_says(monkeypatch, CRON_NORMAL)
    clock_is(monkeypatch, datetime(2026, 9, 24, 15, 20, tzinfo=schedule.UAE))
    assert "cron_missed" not in by_key()                                # the "hasn't run yet" text covers this case


def test_a_damaged_last_run_file_is_ignored_not_a_crash(monkeypatch, isolated_project):
    cron_says(monkeypatch, CRON_NORMAL)
    clock_is(monkeypatch, datetime(2026, 9, 24, 15, 20, tzinfo=schedule.UAE))
    config.LAST_RUN_PATH.parent.mkdir(parents=True, exist_ok=True)
    for text in ("not json", "[]", '{"status": "success", "at": "yesterday"}',
                 '{"status": "success", "at": "2026-09-23T07:00:02"}'):                # the last has no time zone
        config.LAST_RUN_PATH.write_text(text)
        assert "cron_missed" not in by_key(), text


def test_a_project_in_a_folder_macos_protects_is_flagged_even_with_a_job(monkeypatch, tmp_path):
    home = tmp_path / "home"
    for folder in ("Desktop", "Documents", "Downloads"):
        project = home / folder / "Swiss-Properties-Social-Automation"
        project.mkdir(parents=True)
        assert setup_check.protected_folder(project, home) == folder
    elsewhere = home / "Projects" / "Swiss-Properties-Social-Automation"
    elsewhere.mkdir(parents=True)
    assert setup_check.protected_folder(elsewhere, home) is None
    shortcut = home / "Desktop" / "shortcut"
    shortcut.symlink_to(elsewhere)                  # a Desktop shortcut to the real folder is fine
    assert setup_check.protected_folder(shortcut, home) is None
    fake_home = config.BASE_DIR.parent
    monkeypatch.setattr(setup_check.Path, "home", staticmethod(lambda: fake_home))
    monkeypatch.setattr(config, "BASE_DIR", fake_home / "Desktop" / "project")
    config.BASE_DIR.mkdir(parents=True)
    cron_says(monkeypatch, CRON_NORMAL)
    row = by_key()["cron"]
    assert row["state"] == "attention" and "Desktop folder" in row["detail"] and "~/Projects" in row["fix"]


def test_a_job_that_points_at_another_folder_is_flagged(monkeypatch):
    monkeypatch.setattr(setup_check, "_crontab",
                        lambda: ['0 11 * * * cd "/somewhere/else" && .venv/bin/python run_cycle.py'])
    assert by_key()["cron"]["state"] == "attention"


def test_an_unreadable_crontab_is_unknown_not_a_to_do(monkeypatch):
    monkeypatch.setattr(setup_check, "_crontab", lambda: None)
    assert by_key()["cron"]["state"] == "unknown"


def test_the_frequent_job_is_only_asked_for_when_posts_have_a_time(monkeypatch, queue_file):
    later = (schedule.now() + timedelta(days=1)).isoformat(timespec="minutes")
    cron_says(monkeypatch, CRON_NORMAL)
    queue_file.write([tip("a")])
    assert "cron_scheduled" not in by_key()
    queue_file.write([{**tip("a"), "scheduled_for": later}, {**tip("b"), "scheduled_for": later}])
    row = by_key()["cron_scheduled"]
    assert row["state"] == "attention" and "2 posts have a time, but nothing checks every few minutes" in row["detail"]
    cron_says(monkeypatch, CRON_NORMAL, CRON_FREQUENT)
    assert by_key()["cron_scheduled"]["state"] == "done"
    queue_file.write([tip("a")])
    assert by_key()["cron_scheduled"]["state"] == "done"       # it is there, whether or not anything needs it yet


def test_a_frequent_job_alone_does_not_count_as_the_normal_posting_job(monkeypatch):
    cron_says(monkeypatch, CRON_FREQUENT)
    assert by_key()["cron"]["state"] == "todo"


class Done:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


@pytest.mark.parametrize("outcome, expected", [
    (Done(0, "0 11 * * * a\n# b\n"), ["0 11 * * * a", "# b"]), (Done(1, "", "crontab: no crontab for max"), []),
    (Done(1, "", "crontab: permission denied"), None), (FileNotFoundError(), None),
    (subprocess.TimeoutExpired("crontab", 3), None), (PermissionError(), None)])
def test_reading_the_crontab_is_read_only_and_never_raises(monkeypatch, outcome, expected):
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert REAL_CRONTAB() == expected and calls == [["crontab", "-l"]]


# ---------------------------------------------------------------- WhatsApp

def wa(monkeypatch, state="connected", enabled=True, problem=None):
    monkeypatch.setattr(wa_link, "enabled", lambda: enabled)
    monkeypatch.setattr(wa_link, "status", lambda timeout=2: {"running": state not in ("stopped", "off"),
                                                             "state": state, "me": "971551872442", "qr": None})
    monkeypatch.setattr(wa_link, "install_problem", lambda: problem)


def test_whatsapp_is_optional_and_says_what_it_is_doing(monkeypatch):
    assert by_key()["whatsapp"]["state"] == "optional" and "Switched off" in by_key()["whatsapp"]["detail"]
    wa(monkeypatch, "connected")
    whatsapp.add_group("Tenants", jid="120363000000000001@g.us", auto=True)
    whatsapp.add_group("Owners", jid="120363000000000002@g.us", auto=False)
    row = by_key()["whatsapp"]
    assert row["state"] == "done" and row["detail"] == "Linked. Automatic sending is off."
    whatsapp.set_auto_enabled(True)
    assert by_key()["whatsapp"]["detail"] == "Linked. Automatic sending is ON for 1 group."
    assert "971551872442" not in json.dumps(by_key()["whatsapp"])            # the number is not repeated here


def test_a_waiting_qr_code_needs_attention_and_an_uninstalled_helper_is_still_only_optional(monkeypatch):
    wa(monkeypatch, "qr")
    assert by_key()["whatsapp"]["state"] == "attention" and "scan the QR code" in by_key()["whatsapp"]["detail"]
    wa(monkeypatch, "stopped", problem="The WhatsApp helper isn't installed yet.")
    row = by_key()["whatsapp"]
    assert row["state"] == "optional" and "isn't installed yet" in row["detail"]
    wa(monkeypatch, "stopped")
    assert "Not linked. Sharing posts by hand works without it." in by_key()["whatsapp"]["detail"]


# ---------------------------------------------------------------- Facebook lead capture

def test_lead_capture_walks_through_its_stages(monkeypatch):
    row = by_key()["lead_capture"]
    assert row["state"] == "optional" and "FB_APP_SECRET and FB_WEBHOOK_VERIFY_TOKEN not set" in row["detail"]
    monkeypatch.setattr(config, "FB_APP_SECRET", "app-secret-value")
    assert "FB_WEBHOOK_VERIFY_TOKEN not set" in by_key()["lead_capture"]["detail"]
    monkeypatch.setattr(config, "FB_WEBHOOK_VERIFY_TOKEN", "verify-token-value")
    row = by_key()["lead_capture"]
    assert row["state"] == "attention" and row["command"] == "python fb_webhook.py"
    monkeypatch.setattr(setup_check, "_port_open", lambda host, port: True)
    row = by_key()["lead_capture"]
    assert row["state"] == "attention" and "hasn't sent anything yet" in row["detail"]
    fb_inbox.record([], now=store.now_iso())
    assert by_key()["lead_capture"]["state"] == "done"


def test_a_damaged_inbox_file_does_not_break_the_check(monkeypatch):
    monkeypatch.setattr(config, "FB_APP_SECRET", "app-secret-value")
    monkeypatch.setattr(config, "FB_WEBHOOK_VERIFY_TOKEN", "verify-token-value")
    monkeypatch.setattr(setup_check, "_port_open", lambda host, port: True)
    config.FB_INBOX_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.FB_INBOX_PATH.write_text("not json")
    assert by_key()["lead_capture"]["state"] == "attention"


def test_the_optional_extras_report_whether_they_are_on(monkeypatch):
    rows = by_key()
    assert rows["pms"]["state"] == "optional" and rows["dashboard_login"]["state"] == "optional"
    monkeypatch.setattr(config, "PMS_API_URL", "https://pms.example")
    monkeypatch.setattr(config, "PMS_API_KEY", "pms-key-value")
    monkeypatch.setattr(config, "DASHBOARD_USERNAME", "boss")
    monkeypatch.setattr(config, "DASHBOARD_PASSWORD", "hunter2-password")
    rows = by_key()
    # Set up but never synced: having both values proves nothing about whether the PMS answers.
    assert rows["pms"]["state"] == "unknown" and rows["dashboard_login"]["state"] == "done"


def _pms_synced(**record):
    config.PMS_SYNC_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.PMS_SYNC_PATH.write_text(json.dumps({"at": store.now_iso(), "url": "https://pms.example", "ok": True,
                                                "seen": 0, "skipped_invalid": 0, "error": "", **record}))


@pytest.fixture
def pms_configured(monkeypatch):
    monkeypatch.setattr(config, "PMS_API_URL", "https://pms.example")
    monkeypatch.setattr(config, "PMS_API_KEY", "pms-key-value")


def test_the_pms_row_reports_what_the_last_sync_found(pms_configured):
    _pms_synced(seen=3)
    row = by_key()["pms"]
    assert row["state"] == "done" and "found 3 vacant units to advertise" in row["detail"]
    _pms_synced(seen=2, skipped_invalid=1)
    assert "1 had too little information" in by_key()["pms"]["detail"]
    _pms_synced(seen=0)
    assert "listing price" in by_key()["pms"]["detail"]


@pytest.mark.parametrize("error, detail, fix", [
    ('PMS returned 404: {"message":"Route GET:/api/marketing/vacant-units not found"}', '"not found"',
     "Check PMS_API_URL"),
    ("PMS returned 401: Unauthorized", "didn't accept the key", "MARKETING_API_KEY"),
    ("PMS returned 406: <html>Mod Security</html>", "firewall", "ModSecurity"),
    ("Could not reach the PMS at https://pms.example/api/marketing/vacant-units: refused", "nothing answered",
     "Is the PMS running"),
    ("PMS returned 500: boom", "PMS returned 500: boom", "PMS_API_KEY"),
])
def test_a_failed_pms_sync_says_what_went_wrong_and_what_to_do(pms_configured, error, detail, fix):
    _pms_synced(ok=False, error=error)
    row = by_key()["pms"]
    assert row["state"] == "attention" and detail in row["detail"] and fix in row["fix"]


def test_a_sync_of_another_address_or_a_damaged_record_counts_as_not_synced(pms_configured):
    _pms_synced(url="http://localhost:3000", ok=False, error="PMS returned 404: that was another app")
    assert by_key()["pms"]["state"] == "unknown"
    config.PMS_SYNC_PATH.write_text("not json")
    assert by_key()["pms"]["state"] == "unknown"


def test_the_pms_row_never_shows_the_key(pms_configured):
    _pms_synced(ok=False, error="PMS returned 500: it echoed pms-key-value back")
    row = by_key()["pms"]
    assert "pms-key-value" not in row["detail"] + row["fix"] and "[hidden]" in row["detail"]


# ---------------------------------------------------------------- the whole picture

def test_the_checks_come_in_a_fixed_order_and_group_up(queue_file):
    queue_file.write([tip("a")])
    rows = setup_check.run_all()
    keys = [r["key"] for r in rows]
    assert keys[:3] == ["anthropic_key", "facebook_page", "claude_connection"]
    groups = setup_check.grouped(rows)
    assert [g["key"] for g in groups] == ["posting", "content", "automation", "extras"]
    assert sum(len(g["rows"]) for g in groups) == len(rows)
    assert all(r["group"] == g["key"] for g in groups for r in g["rows"])
    assert setup_check.grouped([r for r in rows if r["group"] == "extras"])[0]["key"] == "extras"
    assert len(setup_check.grouped([r for r in rows if r["group"] == "extras"])) == 1


def test_each_group_carries_its_own_done_and_total_counts():
    made = [{"key": f"k{n}", "group": "posting", "state": s, "title": f"t{n}", "detail": "", "fix": "", "command": "",
             "manual": "", "label": s} for n, s in enumerate(["done", "done", "todo", "attention"])]
    group = setup_check.grouped(made)[0]
    assert (group["done"], group["total"]) == (2, 4)


def test_summarys_total_is_every_row_whatever_its_state():
    rows = setup_check.run_all()
    result = setup_check.summary(rows)
    assert result["total"] == len(rows)
    assert result["total"] == sum(result[state] for state in setup_check.STATES)


def test_one_check_that_breaks_cannot_hide_the_others(monkeypatch, queue_file):
    queue_file.write([tip("a")])
    monkeypatch.setattr(setup_check, "_fonts", lambda: 1 / 0)
    monkeypatch.setattr(config, "FB_APP_SECRET", "app-secret-value")
    rows = setup_check.run_all()
    broken = [r for r in rows if r["title"] == "A check couldn't run"]
    assert len(broken) == 1 and broken[0]["state"] == "unknown" and "ZeroDivisionError" in broken[0]["detail"]
    assert "content_next" in by_key(rows) and "facebook_page" in by_key(rows)


def test_a_damaged_queue_file_is_reported_not_mistaken_for_an_empty_queue(isolated_project):
    config.CONTENT_QUEUE_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.CONTENT_QUEUE_PATH.write_text("not json")
    rows = by_key()
    assert rows["queue_file"]["state"] == "attention" and "not valid JSON" in rows["queue_file"]["detail"]
    assert "content_next" not in rows and "content_permits" not in rows
    assert setup_check.summary(list(rows.values()))["ready"] is False


def test_ready_means_nothing_left_to_do_under_posting_and_content(monkeypatch, queue_file):
    queue_file.write([tip("a")])
    monkeypatch.setattr(config, "FB_PAGE_ID", "1")
    monkeypatch.setattr(config, "FB_PAGE_ACCESS_TOKEN", "EAAB-abcdef123456")
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-ant-abcdef123456")
    monkeypatch.setattr(poster_generator, "FONT_PAIRS", {"arial": {"regular": "/x/a.ttf", "bold": "/x/ab.ttf"}})
    result = setup_check.summary(setup_check.run_all())
    assert result["ready"] is True and result["blocking"] == []
    assert result["todo"] == 1 and result["done"] >= 4          # the cron job is still a to do: not needed to be "ready"
    monkeypatch.setattr(config, "FB_PAGE_ACCESS_TOKEN", None)
    result = setup_check.summary(setup_check.run_all())
    assert result["ready"] is False and result["blocking"] == ["The Facebook Page is connected"]


def test_things_worth_doing_but_not_needed_to_post_do_not_stop_it_being_ready(monkeypatch, queue_file, isolated_project):
    """A missing cron job, an .env anyone can read, one ad without a permit, unchecked Arabic, no Instagram."""
    env = isolated_project / ".env"
    env.write_text("KEY=value\n")
    env.chmod(0o644)
    queue_file.write([tip("a"), ad("no-permit"), {**tip("b"), "copy_override": {**COPY, "caption_ar": "مرحبا"}}])
    monkeypatch.setattr(config, "FB_PAGE_ID", "1")
    monkeypatch.setattr(config, "FB_PAGE_ACCESS_TOKEN", "EAAB-abcdef123456")
    rows = by_key()
    assert [rows[k]["state"] for k in ("cron", "content_permits", "arabic_reviewed")] == ["todo", "attention", "todo"]
    assert rows["env_private"]["state"] == "attention"
    result = setup_check.summary(list(rows.values()))
    assert result["ready"] is True and result["blocking"] == [] and result["todo"] >= 2 and result["attention"] >= 2


def test_a_connection_test_that_failed_does_block_but_an_instagram_one_does_not(monkeypatch, queue_file):
    queue_file.write([tip("a")])
    configure(monkeypatch)
    fake_claude(monkeypatch)
    monkeypatch.setattr(facebook_poster, "get_page_name", lambda: 1 / 0)
    monkeypatch.setattr(facebook_poster, "get_instagram_account_id", lambda: 1 / 0)
    setup_check.run_connection_tests()
    result = setup_check.summary(setup_check.run_all())
    assert result["ready"] is False and result["blocking"] == ["Facebook accepts the token for this Page"]


def test_a_long_post_title_is_cut_with_an_ellipsis_not_mid_word(queue_file):
    queue_file.write([tip("a", topic="How WhatsApp made property viewings faster for tenants in the UAE this year")])
    detail = by_key()["content_next"]["detail"]
    assert detail.endswith("Next to post: How WhatsApp made property viewings faster for tenants in…")
    assert setup_check._title({"title": "x" * 100}) == "x" * 59 + "…"          # one long word: nothing to back up to
    assert setup_check._title({"title": "a" * 59 + " bcd " * 5}) == "a" * 59 + "…"      # cut falls exactly on a space
    assert setup_check._title({"topic": "Short"}) == "Short" and setup_check._title({}) == "a post"


def test_the_offline_check_creates_no_files(isolated_project, queue_file):
    queue_file.write([tip("a")])
    before = sorted(p.relative_to(isolated_project) for p in isolated_project.rglob("*") if p.name != ".store.lock")
    setup_check.run_all()
    after = sorted(p.relative_to(isolated_project) for p in isolated_project.rglob("*") if p.name != ".store.lock")
    assert before == after


# ---------------------------------------------------------------- the command line

def test_the_command_line_prints_each_group_and_exits_1_until_it_is_ready(capsys, queue_file):
    queue_file.write([tip("a")])
    assert setup_check.main([]) == 1
    out = capsys.readouterr().out
    assert "To post at all" in out and "What would post" in out and "[TODO]" in out
    assert "The Facebook Page is connected" in out and "Not ready yet: The Facebook Page is connected." in out


def test_the_command_line_says_ready_and_exits_0_when_it_is(capsys, monkeypatch, queue_file):
    queue_file.write([tip("a")])
    monkeypatch.setattr(config, "FB_PAGE_ID", "1")
    monkeypatch.setattr(config, "FB_PAGE_ACCESS_TOKEN", "EAAB-abcdef123456")
    assert setup_check.main([]) == 0 and "Ready to post." in capsys.readouterr().out


def test_the_command_line_only_tests_connections_when_asked(monkeypatch, capsys, queue_file):
    queue_file.write([tip("a")])
    ran = []
    monkeypatch.setattr(setup_check, "run_connection_tests", lambda: ran.append(1))
    setup_check.main([])
    assert ran == []
    setup_check.main(["--connect"])
    assert ran == [1]
    assert setup_check.main(["--nonsense"]) == 2 and "Usage" in capsys.readouterr().err


def test_the_command_line_shows_fix_commands_and_no_secrets(capsys, monkeypatch, isolated_project):
    monkeypatch.setattr(config, "FB_APP_SECRET", "app-secret-value")
    monkeypatch.setattr(config, "FB_WEBHOOK_VERIFY_TOKEN", "verify-token-value")
    setup_check.main([])
    out = capsys.readouterr().out
    assert "$ python fb_webhook.py" in out and "app-secret-value" not in out and "verify-token-value" not in out
