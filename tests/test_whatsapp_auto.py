"""Automatic WhatsApp sending: the link to the helper (wa_link), its settings (whatsapp) and the sender (whatsapp_auto).

Nothing here touches WhatsApp or the network: the helper is replaced by a recorder, and the conftest guard
would fail any real outbound request.
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import requests
from PIL import Image

import config
import store
import wa_link
import whatsapp
import whatsapp_auto

JID_A = "120363000000000001@g.us"
JID_B = "120363000000000002@g.us"
COPY = {"headline": "Ejari explained", "body": "b", "caption": "Register your contract.",
        "caption_ar": "سجّل عقدك.", "hashtags": ["ejari"]}


# ---------------------------------------------------------------- fakes

class FakeResponse:
    def __init__(self, status=200, body=None, text=None):
        self.status_code = status
        self.ok = status < 400
        self._body = body
        self._text = text

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


@pytest.fixture
def bridge_url(monkeypatch):
    monkeypatch.setattr(config, "WA_BRIDGE_URL", "http://127.0.0.1:5057")


@pytest.fixture
def http(monkeypatch, bridge_url):
    """Replace requests.request; each test sets .reply (a response, or an exception to raise). Records calls."""
    class Http:
        calls = []
        reply = FakeResponse(200, {"state": "connected", "me": "971551872442", "qr": None})

        def __call__(self, method, url, **kwargs):
            self.calls.append({"method": method, "url": url, **kwargs})
            if isinstance(self.reply, Exception):
                raise self.reply
            return self.reply

    fake = Http()
    fake.calls = []
    monkeypatch.setattr(requests, "request", fake)
    return fake


def poster_for(item_id):
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (8, 8), "white").save(config.OUTPUT_DIR / f"20260101-120000_{item_id}.png")


def post(item_id, status="pending", copy=True, poster=True, **extra):
    if poster:
        poster_for(item_id)
    return {"id": item_id, "type": "tip", "status": status, "topic": f"Topic {item_id}",
            **({"copy_override": {**COPY, "headline": f"Headline {item_id}"}} if copy else {}), **extra}


def noon():
    """Midday today in local time: inside the default 9:00-20:00 window."""
    return datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0)


class Helper:
    """A stand-in for the WhatsApp helper: records sends, can be told to fail."""

    def __init__(self):
        self.sent = []          # (jid, text, image_path)
        self.state = "connected"
        self.fail_on = {}       # send number (1-based) -> exception
        self.after_send = None  # callback run after each successful send

    def status(self, timeout=2):
        return {"running": True, "state": self.state, "me": "971551872442", "qr": None}

    def send(self, jid, text, image_path=None):
        number = len(self.sent) + 1
        if number in self.fail_on:
            raise self.fail_on[number]
        self.sent.append((jid, text, image_path))
        if self.after_send:
            self.after_send(number)
        return {"ok": True, "id": f"M{number}"}


@pytest.fixture
def helper(monkeypatch):
    fake = Helper()
    monkeypatch.setattr(wa_link, "status", fake.status)
    monkeypatch.setattr(wa_link, "send", fake.send)
    monkeypatch.setattr(wa_link, "start", lambda: "running")
    return fake


@pytest.fixture
def world(queue_file):
    """Two automatic groups, a few ready posts, automatic sending switched on, and a recorder for pauses."""
    queue_file.write([post("tip-1"), post("tip-2"), post("tip-3", status="posted")])
    whatsapp.add_group("Tenants", jid=JID_A, auto=True)
    whatsapp.add_group("Owners", jid=JID_B, auto=True, language="ar")
    whatsapp.save_auto({"enabled": True})
    pauses = []
    return {"queue": queue_file, "pauses": pauses}


def run_live(world, **kwargs):
    kwargs.setdefault("now", noon())
    kwargs.setdefault("sleep", lambda s: None)
    kwargs.setdefault("pause", lambda low, high: world["pauses"].append((low, high)) or 0)
    kwargs.setdefault("log", lambda m: None)
    return whatsapp_auto.run(**kwargs)


def auto_sends(group_name=None):
    groups = {g["id"]: g["name"] for g in whatsapp.load()["groups"]}
    return [(groups[s["group_id"]], s["item_id"]) for s in whatsapp.load()["sent"]
            if s.get("via") == "auto" and (group_name is None or groups[s["group_id"]] == group_name)]


# ================================================================ wa_link

def test_the_link_only_ever_talks_to_this_computer(monkeypatch):
    for bad in ("http://evil.example:5057", "https://127.0.0.1:5057", "http://127.0.0.1", "http://10.0.0.5:5057",
                "http://127.0.0.1.evil.example:5057", "ftp://127.0.0.1:5057"):
        monkeypatch.setattr(config, "WA_BRIDGE_URL", bad)
        with pytest.raises(wa_link.BridgeError, match="only runs on this computer"):
            wa_link._base_url()
    monkeypatch.setattr(config, "WA_BRIDGE_URL", "http://localhost:6000/")
    assert wa_link._base_url() == "http://localhost:6000"


def test_switched_off_when_the_url_is_blank():
    assert not wa_link.enabled()
    assert wa_link.status() == {"running": False, "me": None, "qr": None, "state": "off"}


def test_the_shared_secret_is_created_once_and_only_the_owner_can_read_it():
    first = wa_link.token()
    assert len(first) >= 32 and wa_link.token() == first
    assert oct(config.WA_TOKEN_PATH.stat().st_mode & 0o777) == "0o600"
    config.WA_TOKEN_PATH.write_text("short")
    assert wa_link.token() != "short" and len(wa_link.token()) >= 32  # a damaged file is replaced


def test_every_call_carries_the_secret(http):
    wa_link.status()
    assert http.calls[0]["headers"] == {"X-Bridge-Token": wa_link.token()}
    assert http.calls[0]["url"] == "http://127.0.0.1:5057/status"


def test_status_reports_each_state_without_ever_raising(http):
    http.reply = FakeResponse(200, {"state": "qr", "qr": "2@abc", "me": None})
    assert wa_link.status() == {"running": True, "state": "qr", "me": None, "qr": "2@abc"}
    http.reply = requests.exceptions.ConnectionError("refused")
    assert wa_link.status()["state"] == "stopped" and not wa_link.status()["running"]
    http.reply = requests.exceptions.ReadTimeout("slow")
    assert wa_link.status()["state"] == "error"
    http.reply = FakeResponse(401, {"ok": False, "error": "missing or wrong token"})
    assert "rejected the shared secret" in wa_link.status()["error"]
    http.reply = FakeResponse(500, text="<html>")
    assert wa_link.status()["state"] == "error"


def test_groups_and_logout(http):
    http.reply = FakeResponse(200, {"groups": [{"jid": JID_A, "name": "Tenants", "size": 4}]})
    assert wa_link.groups() == [{"jid": JID_A, "name": "Tenants", "size": 4}]
    http.reply = FakeResponse(409, {"ok": False, "error": "WhatsApp is not connected"})
    with pytest.raises(wa_link.BridgeError, match="not connected"):
        wa_link.groups()
    http.reply = FakeResponse(200, {"ok": True})
    wa_link.logout()
    assert http.calls[-1]["method"] == "POST" and http.calls[-1]["url"].endswith("/logout")


def test_a_clear_refusal_is_a_plain_error_but_anything_unclear_is_uncertain(http):
    http.reply = FakeResponse(400, {"ok": False, "error": "jid must be a WhatsApp group id"})
    with pytest.raises(wa_link.BridgeError) as refused:
        wa_link.send("x", "hi")
    assert not isinstance(refused.value, wa_link.BridgeUncertain)
    http.reply = FakeResponse(409, {"ok": False, "error": "WhatsApp is not connected"})
    with pytest.raises(wa_link.BridgeError) as not_linked:
        wa_link.send(JID_A, "hi")
    assert not isinstance(not_linked.value, wa_link.BridgeUncertain)
    for unclear in (FakeResponse(500, {"ok": False, "error": "unexpected error: boom"}), FakeResponse(502),
                    requests.exceptions.ReadTimeout("slow"), requests.exceptions.ConnectionError("reset"),
                    requests.exceptions.ChunkedEncodingError("cut")):
        http.reply = unclear
        with pytest.raises(wa_link.BridgeUncertain):
            wa_link.send(JID_A, "hi")


def test_send_passes_the_group_text_and_poster(http):
    http.reply = FakeResponse(200, {"ok": True, "id": "M1"})
    assert wa_link.send(JID_A, "Hello", image_path=Path("/posters/a.png"))["id"] == "M1"
    assert http.calls[-1]["json"] == {"jid": JID_A, "text": "Hello", "image_path": "/posters/a.png"}
    wa_link.send(JID_A, "Only words")
    assert http.calls[-1]["json"] == {"jid": JID_A, "text": "Only words"}
    assert http.calls[-1]["timeout"] >= 60  # media uploads are slow


def test_qr_code_is_drawn_dark_on_white():
    from urllib.parse import unquote
    uri = wa_link.qr_data_uri("2@abcdefghijklmnop,qrstuv,wxyz")
    svg = unquote(uri)
    assert uri.startswith("data:image/svg+xml") and "fill='#fff'" in svg and "stroke='#000'" in svg  # black on white
    assert wa_link.qr_data_uri(None) is None and wa_link.qr_data_uri("") is None


def test_start_explains_what_is_missing(bridge_url, monkeypatch, tmp_path):
    monkeypatch.setattr(wa_link, "status", lambda timeout=2: {"running": False, "state": "stopped"})
    monkeypatch.setattr("shutil.which", lambda name: None)
    with pytest.raises(wa_link.BridgeError, match="Node.js isn't installed"):
        wa_link.start()
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/node")
    with pytest.raises(wa_link.BridgeError, match="npm ci --ignore-scripts"):
        wa_link.start()


def test_start_launches_the_helper_with_a_minimal_environment(bridge_url, monkeypatch, isolated_project):
    (isolated_project / "wa_bridge" / "node_modules").mkdir(parents=True)
    monkeypatch.setattr(wa_link, "status", lambda timeout=2: {"running": False, "state": "stopped"})
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/node")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret-do-not-leak")
    monkeypatch.setenv("FB_PAGE_ACCESS_TOKEN", "fb-secret-do-not-leak")
    launched = {}
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: launched.update(cmd=cmd, **kw))
    assert wa_link.start() == "started"
    assert launched["cmd"] == ["/usr/bin/node", "bridge.mjs"]
    assert launched["cwd"] == isolated_project / "wa_bridge" and launched["start_new_session"] is True
    env = launched["env"]
    assert "sk-secret-do-not-leak" not in env.values() and "fb-secret-do-not-leak" not in env.values()
    assert not any("API_KEY" in k or "TOKEN" in k and k != "WA_BRIDGE_TOKEN_FILE" for k in env)
    assert env["WA_BRIDGE_PORT"] == "5057" and env["WA_BRIDGE_TOKEN_FILE"] == str(config.WA_TOKEN_PATH)
    assert env["WA_BRIDGE_POSTERS_DIR"] == str(config.OUTPUT_DIR)
    assert env["WA_BRIDGE_AUTH_DIR"] == str(isolated_project / "wa_bridge" / "auth")
    assert config.WA_TOKEN_PATH.exists()
    log = isolated_project / "logs" / "wa_bridge.log"
    assert log.stat().st_mode & 0o777 == 0o600                         # private: it names the number and its groups


def test_an_old_helper_log_readable_by_others_is_made_private(bridge_url, monkeypatch, isolated_project):
    (isolated_project / "wa_bridge" / "node_modules").mkdir(parents=True)
    log = isolated_project / "logs" / "wa_bridge.log"
    log.parent.mkdir(parents=True)
    log.write_text("earlier output\n")
    log.chmod(0o644)
    monkeypatch.setattr(wa_link, "status", lambda timeout=2: {"running": False, "state": "stopped"})
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/node")
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: None)
    wa_link.start()
    assert log.stat().st_mode & 0o777 == 0o600 and log.read_text() == "earlier output\n"


def test_start_does_nothing_when_it_is_already_running(bridge_url, monkeypatch):
    monkeypatch.setattr(wa_link, "status", lambda timeout=2: {"running": True, "state": "connected"})
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("must not start a second helper"))
    assert wa_link.start() == "running"


def test_waiting_for_the_link(monkeypatch):
    states = iter(["stopped", "connecting", "connecting", "connected"])
    monkeypatch.setattr(wa_link, "status", lambda timeout=2: {"state": next(states)})
    slept = []
    assert wa_link.wait_until_connected(30, sleep=slept.append)["state"] == "connected" and len(slept) == 3
    monkeypatch.setattr(wa_link, "status", lambda timeout=2: {"state": "qr"})
    slept.clear()
    assert wa_link.wait_until_connected(30, sleep=slept.append)["state"] == "qr" and slept == []  # a person must act
    monkeypatch.setattr(wa_link, "status", lambda timeout=2: {"state": "connecting"})
    assert wa_link.wait_until_connected(6, sleep=lambda s: None, every=2)["state"] == "connecting"  # gives up


# ================================================================ settings and groups (whatsapp.py)

def test_automatic_sending_starts_off_with_conservative_limits():
    assert whatsapp.auto_settings() == {"enabled": False, "per_day": 1, "hour_from": 9, "hour_to": 20,
                                        "pause_min": 45, "pause_max": 90, "note": "", "last_run": None}


def test_saving_settings_validates_them_and_keeps_the_rest_of_the_file():
    group = whatsapp.add_group("Tenants")
    whatsapp.mark_sent("tip-1", group["id"])
    saved = whatsapp.save_auto({"enabled": True, "per_day": "3", "hour_from": "8", "hour_to": "21",
                                "pause_min": "30", "pause_max": "60"})
    assert saved["enabled"] is True and saved["per_day"] == 3 and saved["hour_from"] == 8 and saved["pause_max"] == 60
    data = whatsapp.load()
    assert len(data["groups"]) == 1 and len(data["sent"]) == 1  # settings never disturb the groups or the record


@pytest.mark.parametrize("changes, message", [
    ({"per_day": "0"}, "between 1 and 5"), ({"per_day": "6"}, "between 1 and 5"), ({"per_day": "many"}, "whole numbers"),
    ({"hour_from": "24"}, "between 0 and 23"), ({"hour_to": "0"}, "between 1 and 24"),
    ({"hour_from": "20", "hour_to": "9"}, "must end after"), ({"pause_min": "5"}, "between 10 and 900"),
    ({"pause_min": "100", "pause_max": "50"}, "shortest pause"),
])
def test_bad_settings_are_refused_and_change_nothing(changes, message):
    with pytest.raises(ValueError, match=message):
        whatsapp.save_auto(changes)
    assert whatsapp.auto_settings()["per_day"] == 1 and not config.WHATSAPP_PATH.exists()


def test_a_hand_damaged_settings_value_falls_back_to_the_safe_default():
    config.WHATSAPP_PATH.parent.mkdir(parents=True)
    config.WHATSAPP_PATH.write_text(json.dumps({"groups": [], "sent": [], "auto": {
        "enabled": "yes", "per_day": 500, "hour_from": 22, "hour_to": 6, "pause_min": True, "pause_max": None}}))
    settings = whatsapp.auto_settings()
    assert settings["enabled"] is False and settings["per_day"] == 1   # "yes" is not true; 500 is out of range
    assert (settings["hour_from"], settings["hour_to"]) == (9, 20)
    assert (settings["pause_min"], settings["pause_max"]) == (45, 90)


def test_the_switch_can_be_flipped_with_a_reason():
    whatsapp.set_auto_enabled(True)
    assert whatsapp.auto_settings()["enabled"] is True
    whatsapp.set_auto_enabled(False, "Unclear result sending X")
    settings = whatsapp.auto_settings()
    assert settings["enabled"] is False and settings["note"] == "Unclear result sending X"
    whatsapp.save_auto({"enabled": True})
    assert whatsapp.auto_settings()["note"] == ""  # turning it back on clears the reason


def test_groups_can_carry_a_whatsapp_id_and_only_real_ids_are_accepted():
    group = whatsapp.add_group("Tenants", jid=JID_A, auto=True)
    assert group["jid"] == JID_A and group["auto"] is True
    assert whatsapp.add_group("Old style", jid="12345678-1234567890@g.us")["jid"]
    for bad in ("971551872442@s.whatsapp.net", "status@broadcast", "abc@g.us", "120363@g.us"):
        with pytest.raises(ValueError, match="WhatsApp group id"):
            whatsapp.add_group("Bad " + bad, jid=bad)
    with pytest.raises(ValueError, match="needs the group's WhatsApp id"):
        whatsapp.add_group("No id", auto=True)


def test_automatic_sending_can_only_be_switched_on_for_a_group_with_an_id():
    plain = whatsapp.add_group("Plain")
    with pytest.raises(ValueError, match="Import this group"):
        whatsapp.set_group_auto(plain["id"], True)
    known = whatsapp.add_group("Known", jid=JID_A)
    assert whatsapp.set_group_auto(known["id"], True)["auto"] is True
    assert whatsapp.set_group_auto(known["id"], False)["auto"] is False
    with pytest.raises(whatsapp.NoSuchGroup):
        whatsapp.set_group_auto("nope", False)


def test_editing_a_group_keeps_its_whatsapp_id_and_automatic_setting():
    group = whatsapp.add_group("Tenants", jid=JID_A, auto=True)
    whatsapp.update_group(group["id"], "Tenants renamed", "", "en", "")
    saved = whatsapp.load()["groups"][0]
    assert saved["name"] == "Tenants renamed" and saved["jid"] == JID_A and saved["auto"] is True


def test_importing_adds_new_groups_links_existing_ones_and_never_duplicates():
    existing = whatsapp.add_group("Tenants", INVITE := "https://chat.whatsapp.com/AbCdEfGhIjKlMn", "ar", "note")
    other = whatsapp.add_group("Owners", jid="120363000000000009@g.us")
    counts = whatsapp.import_groups([
        {"jid": JID_A, "name": "tenants"},          # same name, no id yet: linked
        {"jid": JID_B, "name": "Brand new"},        # added
        {"jid": "120363000000000009@g.us", "name": "Owners"},  # same id: linked
        {"jid": "bad@s.whatsapp.net", "name": "Person"},       # not a group: skipped
        {"jid": "", "name": "No id"},
    ])
    assert counts == {"added": 1, "linked": 2, "skipped": 2}
    groups = {g["name"]: g for g in whatsapp.load()["groups"]}
    assert groups["Tenants"]["id"] == existing["id"] and groups["Tenants"]["jid"] == JID_A and groups["Tenants"]["auto"]
    assert groups["Tenants"]["invite"] == INVITE and groups["Tenants"]["language"] == "ar"  # kept what was set
    assert groups["Owners"]["id"] == other["id"] and groups["Owners"]["auto"]
    assert groups["Brand new"]["jid"] == JID_B and groups["Brand new"]["auto"] and groups["Brand new"]["language"] == "both"
    assert len(groups) == 3
    assert whatsapp.import_groups([{"jid": JID_B, "name": "Brand new"}]) == {"added": 0, "linked": 1, "skipped": 0}


def test_two_whatsapp_chats_with_the_same_name_both_get_imported():
    whatsapp.add_group("Ajman", jid=JID_A)
    whatsapp.import_groups([{"jid": JID_B, "name": "Ajman"}])
    assert sorted(g["name"] for g in whatsapp.load()["groups"]) == ["Ajman", "Ajman (2)"]


def test_importing_respects_the_size_limit(monkeypatch):
    monkeypatch.setattr(whatsapp, "MAX_GROUPS", 1)
    whatsapp.add_group("One")
    assert whatsapp.import_groups([{"jid": JID_A, "name": "Two"}]) == {"added": 0, "linked": 0, "skipped": 1}


def test_send_records_say_how_they_were_sent():
    group = whatsapp.add_group("Tenants")
    whatsapp.mark_sent("tip-1", group["id"])
    whatsapp.mark_sent("tip-2", group["id"], via="auto")
    assert [s["via"] for s in whatsapp.load()["sent"]] == ["manual", "auto"]


# ================================================================ the sender

def test_a_dry_run_shows_the_plan_and_sends_and_records_nothing(world, helper):
    whatsapp.set_auto_enabled(False)  # even switched off, a dry run can show what would happen
    summary = run_live(world, dry=True)
    assert summary["status"] == "dry_run" and helper.sent == [] and auto_sends() == []
    assert [(p["group"], p["item_id"]) for p in summary["planned"]] == [("Tenants", "tip-1"), ("Owners", "tip-1")]
    assert "switched off" in summary["message"] and "would send nothing" in summary["message"]
    assert whatsapp.auto_settings()["last_run"] is None


def test_it_does_nothing_while_switched_off(world, helper):
    whatsapp.set_auto_enabled(False)
    summary = run_live(world)
    assert summary["status"] == "paused" and helper.sent == []


def test_it_only_sends_inside_the_sending_hours(world, helper):
    for hour in (3, 8, 20, 23):
        assert run_live(world, now=noon().replace(hour=hour))["status"] == "outside_hours"
    assert helper.sent == []
    assert run_live(world, now=noon().replace(hour=9))["status"] == "sent"   # the window starts at 9:00 sharp


def test_one_post_per_group_pending_first_with_a_pause_between_groups(world, helper):
    summary = run_live(world)
    assert summary["status"] == "sent" and summary["message"] == "Sent 2 post(s)."
    assert [(jid, text.split("\n")[0]) for jid, text, _ in helper.sent] == [
        (JID_A, "Register your contract."), (JID_B, "سجّل عقدك.")]  # Owners is an Arabic-only group
    assert all(str(image).endswith("_tip-1.png") for _, _, image in helper.sent)
    assert auto_sends() == [("Tenants", "tip-1"), ("Owners", "tip-1")]
    assert world["pauses"] == [(45, 90)]  # one pause, between the two groups - not after the last
    last = whatsapp.auto_settings()["last_run"]
    assert last["status"] == "sent" and last["sent"] == [{"group": "Tenants", "item_id": "tip-1"},
                                                          {"group": "Owners", "item_id": "tip-1"}]


def test_a_post_is_never_sent_to_the_same_group_twice_and_pending_comes_before_posted(world, helper):
    whatsapp.save_auto({"per_day": 5})
    for _ in range(3):
        run_live(world)
    assert auto_sends("Tenants") == [("Tenants", "tip-1"), ("Tenants", "tip-2"), ("Tenants", "tip-3")]
    assert run_live(world)["status"] == "nothing_to_send"  # all three already went to both groups
    assert len(helper.sent) == 6


def test_a_post_shared_by_hand_is_not_sent_again_automatically(world, helper):
    groups = {g["name"]: g["id"] for g in whatsapp.load()["groups"]}
    whatsapp.mark_sent("tip-1", groups["Tenants"])  # someone already pasted it in themselves
    run_live(world)
    assert auto_sends("Tenants") == [("Tenants", "tip-2")]
    assert auto_sends("Owners") == [("Owners", "tip-1")]


def test_the_daily_limit_holds_however_often_it_runs(world, helper):
    assert run_live(world)["status"] == "sent" and len(helper.sent) == 2
    for _ in range(4):
        again = run_live(world)
        assert again["status"] == "nothing_to_send"
    assert len(helper.sent) == 2
    assert any("already got 1 today" in note for note in again["notes"])


def test_yesterdays_sends_do_not_count_towards_today(world, helper):
    groups = {g["name"]: g["id"] for g in whatsapp.load()["groups"]}
    data = json.loads(config.WHATSAPP_PATH.read_text())
    yesterday = (datetime.now().astimezone() - timedelta(days=1)).isoformat()
    data["sent"] = [{"item_id": "tip-9", "group_id": groups["Tenants"], "at": yesterday, "via": "auto"}]
    config.WHATSAPP_PATH.write_text(json.dumps(data))
    run_live(world)
    assert ("Tenants", "tip-1") in auto_sends()


def test_only_approved_posts_with_a_poster_are_ever_sent(world, helper):
    world["queue"].write([
        post("draft-1", status="draft"), post("failed-1", status="failed"), post("posting-1", status="posting"),
        {**post("video-1"), "type": "video"}, post("nocopy-1", copy=False), post("noposter-1", poster=False),
        {"id": "blank", "type": "tip", "status": "pending", "topic": "t", "copy_override": {"headline": "hi", "caption": ""}},
        post("good-1"),
    ])
    run_live(world)
    assert {item for _, item in auto_sends()} == {"good-1"}


def test_groups_without_an_id_or_not_switched_on_are_left_alone(world, helper):
    whatsapp.add_group("Manual only")                       # no id, never automatic
    known = whatsapp.add_group("Known but off", jid="120363000000000003@g.us")
    assert known["auto"] is False
    run_live(world)
    assert sorted(name for name, _ in auto_sends()) == ["Owners", "Tenants"]


def test_each_group_gets_its_own_caption_language(world, helper):
    whatsapp.add_group("English", jid="120363000000000004@g.us", auto=True, language="en")
    whatsapp.add_group("Both", jid="120363000000000005@g.us", auto=True, language="both")
    run_live(world)
    texts = {jid: text for jid, text, _ in helper.sent}
    assert texts["120363000000000004@g.us"] == "Register your contract.\n\n#ejari"
    assert texts["120363000000000005@g.us"] == "Register your contract.\n\nسجّل عقدك.\n\n#ejari"
    assert texts[JID_B] == "سجّل عقدك.\n\n#ejari"


def test_a_caption_too_long_for_whatsapp_goes_as_a_headline_picture_then_the_full_text(world, helper):
    long_copy = {**COPY, "headline": "The headline", "caption": "Word " * 220}
    world["queue"].write([{**post("tip-1"), "copy_override": long_copy}])
    world["pauses"].clear()
    run_live(world)
    (jid1, text1, image1), (jid2, text2, image2) = helper.sent[:2]
    assert text1 == "The headline" and str(image1).endswith("_tip-1.png")
    assert jid2 == JID_A and image2 is None and len(text2) > whatsapp_auto.CAPTION_LIMIT and text2.startswith("Word Word")
    assert ("Tenants", "tip-1") in auto_sends()  # counted once, however many messages it took


def test_a_failed_follow_up_text_still_counts_the_picture_as_sent_and_stops(world, helper):
    world["queue"].write([{**post("tip-1"), "copy_override": {**COPY, "caption": "Word " * 220}}])
    helper.fail_on = {2: wa_link.BridgeError("WhatsApp is not connected")}
    summary = run_live(world)
    assert summary["status"] == "error" and ("Tenants", "tip-1") in auto_sends()
    assert len(helper.sent) == 1  # stopped: Owners got nothing


def test_a_clear_refusal_stops_the_run_records_why_and_keeps_automatic_sending_on(world, helper):
    helper.fail_on = {1: wa_link.BridgeError("WhatsApp is not connected")}
    summary = run_live(world)
    assert summary["status"] == "error" and "not connected" in summary["message"] and helper.sent == []
    assert auto_sends() == []                       # nothing recorded as sent
    assert whatsapp.auto_settings()["enabled"]      # a clear refusal is safe to try again later
    assert whatsapp.auto_settings()["last_run"]["status"] == "error"


def test_an_unclear_result_stops_the_run_and_switches_automatic_sending_off(world, helper):
    helper.fail_on = {1: wa_link.BridgeUncertain("no clear answer from the WhatsApp helper (ReadTimeout)")}
    summary = run_live(world)
    assert summary["status"] == "error" and "switched off" in summary["message"] and helper.sent == []
    settings = whatsapp.auto_settings()
    assert settings["enabled"] is False and "Check the group in WhatsApp" in settings["note"]
    assert auto_sends() == []                        # unknown, so not recorded - a person decides
    assert run_live(world)["status"] == "paused"     # and nothing more goes out until they switch it back on
    assert helper.sent == []


def test_it_never_retries_a_send(world, helper):
    helper.fail_on = {1: wa_link.BridgeError("boom")}
    run_live(world)
    assert len(helper.sent) == 0  # one attempt, then it stops; the fake would have accepted a second try


def test_pausing_in_the_dashboard_takes_effect_before_the_next_send(world, helper):
    helper.after_send = lambda number: whatsapp.set_auto_enabled(False)  # someone presses Pause after the first send
    summary = run_live(world)
    assert summary["status"] == "paused" and len(helper.sent) == 1 and "Paused after 1" in summary["message"]


def test_it_will_not_send_unless_linked_and_says_what_to_do(world, helper):
    helper.state = "qr"
    summary = run_live(world)
    assert summary["status"] == "not_connected" and "scan the QR code" in summary["message"] and helper.sent == []
    assert whatsapp.auto_settings()["last_run"]["status"] == "not_connected"
    helper.state = "connecting"
    summary = run_live(world)
    assert summary["status"] == "not_connected" and "Connecting" in summary["message"]


def test_a_helper_that_cannot_start_is_reported(world, helper, monkeypatch):
    def cannot(): raise wa_link.BridgeError("Node.js isn't installed on this computer (the WhatsApp link needs it).")
    monkeypatch.setattr(wa_link, "start", cannot)
    summary = run_live(world)
    assert summary["status"] == "not_connected" and "Node.js" in summary["message"] and helper.sent == []


def test_it_starts_the_helper_itself_when_it_is_not_running(world, helper, monkeypatch):
    started = []
    monkeypatch.setattr(wa_link, "start", lambda: started.append(1) or "started")
    run_live(world)
    assert started == [1] and len(helper.sent) == 2


def test_two_runs_can_never_overlap(world, helper):
    import fcntl
    config.WA_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(config.WA_LOCK_PATH, "a+") as other_run:
        fcntl.flock(other_run, fcntl.LOCK_EX)
        summary = run_live(world)
    assert summary["status"] == "already_running" and helper.sent == []
    assert run_live(world)["status"] == "sent"  # the lock is released afterwards


def test_with_no_groups_switched_on_there_is_nothing_to_send(queue_file, helper):
    queue_file.write([post("tip-1")])
    whatsapp.save_auto({"enabled": True})
    summary = whatsapp_auto.run(now=noon(), log=lambda m: None)
    assert summary["status"] == "nothing_to_send" and helper.sent == []


def test_the_command_line(world, helper, capsys, monkeypatch):
    assert whatsapp_auto.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "Tenants: Topic tip-1" in out and "characters)" in out and helper.sent == []
    monkeypatch.setattr(whatsapp_auto, "run", lambda **kw: {"status": "error", "message": "x", "planned": [], "notes": []})
    assert whatsapp_auto.main(["--run"]) == 1
    with pytest.raises(SystemExit):
        whatsapp_auto.main([])  # one of --run / --dry-run is required


def test_send_now_starts_a_detached_run(isolated_project, monkeypatch):
    launched = {}
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: launched.update(cmd=cmd, **kw))
    whatsapp_auto.run_in_background()
    assert launched["cmd"][0] == sys.executable and launched["cmd"][-1] == "--run"
    assert launched["cmd"][1].endswith("whatsapp_auto.py") and launched["start_new_session"] is True
    assert launched["cwd"] == isolated_project


def test_the_helpers_own_tests_pass():
    """The Node side (token, group-only sending, poster-folder-only images, no session keys in the log) has its own
    suite."""
    import shutil
    node = shutil.which("node")
    bridge = Path(__file__).resolve().parent.parent / "wa_bridge"
    tests = sorted(str(p.relative_to(bridge)) for p in (bridge / "test").glob("*.test.mjs"))
    if not node or not tests:
        pytest.skip("Node.js or the helper's tests are not available")
    result = subprocess.run([node, "--test", *tests], cwd=bridge, capture_output=True, text=True,
                            timeout=120, env={"PATH": os.environ.get("PATH", "")})
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]


# ================================================================ ad permits

def ad_post(item_id, **extra):
    return {**post(item_id), "type": "listing", "title": f"Flat {item_id}", "price": "AED 1", "location": "Ajman", **extra}


PERMIT = {"permit_number": "AJ-1234", "permit_expires": "2999-01-01"}


def test_property_ads_without_a_valid_permit_are_never_sent_to_groups(world, helper):
    world["queue"].write([ad_post("blocked"), ad_post("expired", permit_number="AJ-1", permit_expires="2020-01-01"),
                          post("tip-1"), ad_post("ok", **PERMIT)])
    run_live(world)
    assert {item for _, item in auto_sends()} == {"tip-1"}                        # one per group per run: the first eligible
    run_live(world, now=noon() + timedelta(days=1))
    sent_items = {item for _, item in auto_sends()}
    assert "blocked" not in sent_items and "expired" not in sent_items
    assert whatsapp_auto.sendable_posts(world["queue"].read(), {"blocked": Path("x")}) == []


def test_only_eligible_ads_appear_in_the_plan_and_the_preview(world, helper):
    world["queue"].write([ad_post("blocked"), ad_post("ok", **PERMIT)])
    summary = run_live(world, dry=True)
    assert {p["item_id"] for p in summary["planned"]} == {"ok"}


def test_a_sent_ad_carries_its_permit_in_each_groups_language(world, helper):
    whatsapp.add_group("English", jid="120363000000000004@g.us", auto=True, language="en")
    world["queue"].write([ad_post("ok", **PERMIT)])
    run_live(world)
    texts = {jid: text for jid, text, _ in helper.sent}
    assert texts[JID_A].endswith("Ad permit no. AJ-1234\nرقم تصريح الإعلان: AJ-1234\n\n#ejari")     # both languages
    assert texts[JID_B].endswith("رقم تصريح الإعلان: AJ-1234\n\n#ejari") and "Ad permit no." not in texts[JID_B]   # Arabic group
    assert texts["120363000000000004@g.us"].endswith("Ad permit no. AJ-1234\n\n#ejari")             # English group


def test_the_permit_line_is_not_added_when_printing_is_off(world, helper):
    store.set_setting("permit_print", False)
    world["queue"].write([ad_post("ok", **PERMIT)])
    run_live(world)
    assert all("permit" not in text.lower() for _, text, _ in helper.sent)


def test_the_warn_and_off_rules_let_ads_through_to_groups(world, helper):
    store.set_setting("permit_rule", "warn")
    world["queue"].write([ad_post("free")])
    run_live(world)
    assert {item for _, item in auto_sends()} == {"free"}


# ================================================================ approval before posting

def test_unapproved_pending_posts_are_not_sent_to_groups_but_posted_ones_are(world, helper):
    import approvals
    store.set_setting("approval_mode", "all")
    world["queue"].write([post("waits"), {**post("ok"), "approved_hash": None}, post("done", status="posted")])
    ok = world["queue"].read()[1]
    world["queue"].write([post("waits"), {**ok, "approved_hash": approvals.fingerprint(ok)}, post("done", status="posted")])
    run_live(world)
    assert {item for _, item in auto_sends()} == {"ok"}                 # pending order: waits (held), ok (approved)
    run_live(world, now=noon() + timedelta(days=1))
    assert {item for _, item in auto_sends()} == {"ok", "done"}          # a posted one was already public: no approval needed
    assert "waits" not in {item for _, item in auto_sends()}


def test_with_approval_off_group_sending_is_unchanged(world, helper):
    world["queue"].write([post("a")])
    run_live(world)
    assert {item for _, item in auto_sends()} == {"a"}
