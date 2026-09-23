"""Failure alerts: who gets told, what they are told, how often, and that an alert can never break a run.
The WhatsApp helper is replaced by a fake, so nothing here touches WhatsApp or the network."""
from datetime import datetime, timedelta

import pytest

import alerts
import config
import run_cycle
import setup_check
import wa_link
import whatsapp
from schedule import UAE

JID = "120363000000000001@g.us"
NOW = datetime(2026, 9, 23, 16, 0, tzinfo=UAE)


class FakeLink:
    def __init__(self):
        self.state, self.sent, self.fail = "connected", [], None

    def start(self):
        return "running"

    def wait(self, seconds, sleep=None):
        return {"state": self.state}

    def send(self, jid, text, image_path=None):
        if self.fail:
            raise self.fail
        self.sent.append((jid, text))
        return {"ok": True}


@pytest.fixture
def link(monkeypatch):
    fake = FakeLink()
    monkeypatch.setattr(wa_link, "enabled", lambda: True)
    monkeypatch.setattr(wa_link, "start", fake.start)
    monkeypatch.setattr(wa_link, "wait_until_connected", fake.wait)
    monkeypatch.setattr(wa_link, "send", fake.send)
    return fake


@pytest.fixture
def team():
    group = whatsapp.add_group("Office team", jid=JID)
    whatsapp.set_alert_group(group["id"])
    return group


def notify(error="Facebook rejected the token.", now=NOW):
    return alerts.notify_failure(error, now=now, log=lambda _message: None, sleep=lambda _s: None)


# ---------------------------------------------------------------- sending

def test_nothing_is_sent_until_a_group_is_chosen(link):
    assert notify() == "not_set_up" and link.sent == []


def test_a_failure_is_posted_in_the_chosen_group_with_what_went_wrong(link, team):
    assert notify() == "sent"
    ((jid, text),) = link.sent
    assert jid == JID and "Facebook rejected the token." in text and "Wed 23 Sep, 16:00" in text
    last = whatsapp.alert_settings()["last"]
    assert last["status"] == "sent" and last["error"] == "Facebook rejected the token."


def test_the_same_problem_is_reported_once_a_day_and_a_new_one_straight_away(link, team):
    assert notify() == "sent"
    assert notify(now=NOW + timedelta(hours=5)) == "repeat"
    assert notify("Instagram token expired.", now=NOW + timedelta(hours=6)) == "sent"
    assert notify("Instagram token expired.", now=NOW + timedelta(hours=31)) == "sent"  # a day later: again
    assert len(link.sent) == 3


def test_an_alert_that_could_not_be_sent_is_tried_again_next_time(link, team):
    link.fail = wa_link.BridgeError("not in the group any more")
    assert notify() == "failed"
    assert whatsapp.alert_settings()["last"]["detail"] == "not in the group any more"
    link.fail = None
    assert notify(now=NOW + timedelta(minutes=15)) == "sent"


def test_an_unclear_send_counts_as_sent_so_it_is_not_repeated(link, team):
    link.fail = wa_link.BridgeUncertain("connection dropped")
    assert notify() == "unclear"
    link.fail = None
    assert notify(now=NOW + timedelta(hours=1)) == "repeat" and link.sent == []


@pytest.mark.parametrize("state, expected", [("qr", "Waiting for the QR scan"), ("stopped", "Not started")])
def test_an_unlinked_whatsapp_is_recorded_not_raised(link, team, state, expected):
    link.state = state
    assert notify() == "failed" and link.sent == []
    assert whatsapp.alert_settings()["last"]["detail"] == f"WhatsApp is not connected ({expected})."


def test_whatsapp_switched_off_on_this_computer(link, team, monkeypatch):
    monkeypatch.setattr(wa_link, "enabled", lambda: False)
    assert notify() == "failed" and "switched off" in whatsapp.alert_settings()["last"]["detail"]


def test_secrets_never_leave_in_an_alert(link, team, monkeypatch):
    monkeypatch.setattr(config, "FB_PAGE_ACCESS_TOKEN", "EAAB-super-secret-token")
    assert notify("Facebook said: invalid token EAAB-super-secret-token") == "sent"
    assert "EAAB-super-secret-token" not in link.sent[0][1] and "[hidden]" in link.sent[0][1]


def test_an_alert_never_raises(link, team, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("disk full")
    monkeypatch.setattr(whatsapp, "alert_settings", broken)
    assert notify() == "failed"


def test_the_test_message(link, team):
    assert alerts.send_test(sleep=lambda _s: None) == ("sent", 'Sent to "Office team".')
    assert "Test from the Swiss Properties automation" in link.sent[0][1]


def test_the_test_message_needs_a_group(link):
    assert alerts.send_test()[0] == "not_set_up"


# ---------------------------------------------------------------- the setting

def test_only_a_group_from_the_linked_number_can_receive_alerts():
    by_hand = whatsapp.add_group("Typed in", invite="https://chat.whatsapp.com/AbCdEfGhIjKlMn")
    with pytest.raises(ValueError, match="added by hand"):
        whatsapp.set_alert_group(by_hand["id"])
    with pytest.raises(whatsapp.NoSuchGroup):
        whatsapp.set_alert_group("no-such-group")


def test_the_alert_group_survives_other_changes_and_can_be_switched_off(team):
    whatsapp.add_group("Another", jid="120363000000000002@g.us")  # rewrites whatsapp.json
    whatsapp.save_auto({"per_day": 2})
    assert whatsapp.alert_settings()["group"]["name"] == "Office team"
    assert whatsapp.set_alert_group("") is None and whatsapp.alert_settings()["group"] is None


def test_a_deleted_alert_group_is_reported_missing(team):
    whatsapp.delete_group(team["id"])
    settings = whatsapp.alert_settings()
    assert settings["group"] is None and settings["missing"]


# ---------------------------------------------------------------- the setup check

def row():
    return {r["key"]: r for r in setup_check.run_all()}["alerts"]


def test_the_setup_check_says_whether_failures_reach_anyone(link):
    assert row()["state"] == "optional"
    group = whatsapp.add_group("Office team", jid=JID)
    whatsapp.set_alert_group(group["id"])
    assert row()["state"] == "done" and "Office team" in row()["detail"]
    link.fail = wa_link.BridgeError("not in the group any more")
    notify()
    assert row()["state"] == "attention" and "not in the group any more" in row()["detail"]
    whatsapp.delete_group(group["id"])
    assert row()["state"] == "attention" and "no longer in the list" in row()["detail"]


# ---------------------------------------------------------------- posting runs

def test_a_failed_scheduled_run_sends_an_alert_and_the_dashboard_run_does_not(monkeypatch):
    told = []
    monkeypatch.setattr(run_cycle, "_notify_macos", lambda *args: None)
    monkeypatch.setattr(alerts, "notify_failure", lambda error, log=print: told.append(error))

    def boom(**kwargs):
        raise RuntimeError("Facebook is down")
    monkeypatch.setattr(run_cycle, "run", boom)
    with pytest.raises(RuntimeError):
        run_cycle.run_and_record(notify=True, log=lambda _m: None)      # cron / command line
    with pytest.raises(RuntimeError):
        run_cycle.run_and_record(log=lambda _m: None)                   # the dashboard's Run live now
    with pytest.raises(RuntimeError):
        run_cycle.run_and_record(dry_run=True, notify=True, log=lambda _m: None)
    assert told == ["Facebook is down"]
