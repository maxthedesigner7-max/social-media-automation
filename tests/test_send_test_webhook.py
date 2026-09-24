"""The local Facebook webhook tester (tools/send_test_webhook.py): builds deliveries the real receiver accepts,
without needing Facebook, ngrok or App Review."""
import importlib.util
from pathlib import Path

import pytest
import requests

import config
import fb_inbox
import fb_webhook

TOOL_PATH = Path(fb_webhook.__file__).parent / "tools" / "send_test_webhook.py"
spec = importlib.util.spec_from_file_location("send_test_webhook", TOOL_PATH)
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

SECRET = "app-secret-for-tests"
PAGE = "111"


def stored():
    return fb_inbox.load()


# ---------------------------------------------------------------- the payloads are shaped like Facebook's own

@pytest.mark.parametrize("kind, expected_text", [
    ("comment", "Is this still available? (test webhook)"),
    ("message", "Do you have a studio? (test webhook)"),
    ("leadform", ""),
])
def test_each_kind_parses_into_exactly_one_event_of_that_kind(kind, expected_text):
    payload = tool.payload_for(kind, PAGE, seed=1758500000123)
    (event,) = fb_inbox.parse(payload, PAGE)
    assert event["kind"] == kind and event["text"] == expected_text


def test_two_seeds_make_two_deliveries_not_one_repeated():
    first = fb_inbox.parse(tool.payload_for("comment", PAGE, seed=1), PAGE)[0]
    second = fb_inbox.parse(tool.payload_for("comment", PAGE, seed=2), PAGE)[0]
    assert first["ext_id"] != second["ext_id"]


def test_an_unknown_kind_is_refused_plainly():
    with pytest.raises(ValueError, match="bogus"):
        tool.payload_for("bogus", PAGE)


# ---------------------------------------------------------------- the signed request the real receiver accepts

@pytest.mark.parametrize("kind", tool.KINDS)
def test_the_signed_request_is_accepted_and_recorded_by_the_real_receiver(monkeypatch, kind):
    monkeypatch.setattr(config, "FB_APP_SECRET", SECRET)
    monkeypatch.setattr(config, "FB_WEBHOOK_VERIFY_TOKEN", "verify-token")
    monkeypatch.setattr(config, "FB_PAGE_ID", PAGE)
    monkeypatch.setattr(fb_webhook, "_run_later", lambda function, *args: None)   # skip the background Facebook call
    client = fb_webhook.create_app().test_client()

    body, headers = tool.build_signed_request(kind, PAGE, SECRET, seed=1758500000456)
    response = client.post("/webhook", data=body, headers=headers)

    assert response.status_code == 200 and response.get_json() == {"received": 1, "new": 1}
    assert stored()[0]["kind"] == kind


def test_a_request_signed_with_the_wrong_secret_is_refused_like_any_forged_delivery(monkeypatch):
    monkeypatch.setattr(config, "FB_APP_SECRET", SECRET)
    monkeypatch.setattr(config, "FB_WEBHOOK_VERIFY_TOKEN", "verify-token")
    client = fb_webhook.create_app().test_client()
    body, headers = tool.build_signed_request("comment", PAGE, "wrong-secret")
    assert client.post("/webhook", data=body, headers=headers).status_code == 403
    assert stored() == []


# ---------------------------------------------------------------- the CLI

def test_it_refuses_to_run_without_a_configured_app_secret(monkeypatch, capsys):
    monkeypatch.setattr(config, "FB_APP_SECRET", None)

    def fail(*a, **k):
        raise AssertionError("should never try to send anything without a secret")
    monkeypatch.setattr(tool, "send", fail)
    assert tool.main([]) == 1
    assert "FB_APP_SECRET" in capsys.readouterr().err


def test_a_successful_send_reports_the_response_and_the_next_step(monkeypatch, capsys):
    monkeypatch.setattr(config, "FB_APP_SECRET", SECRET)
    sent = []

    class FakeResponse:
        status_code = 200
        text = '{"received": 1, "new": 1}'

    def fake_send(url, kind, page_id, secret):
        sent.append(kind)
        return FakeResponse()
    monkeypatch.setattr(tool, "send", fake_send)

    assert tool.main(["comment"]) == 0
    out = capsys.readouterr().out
    assert sent == ["comment"] and "comment: 200" in out and "Facebook inbox" in out


def test_all_sends_one_of_every_kind_in_order(monkeypatch):
    monkeypatch.setattr(config, "FB_APP_SECRET", SECRET)
    sent = []

    class FakeResponse:
        status_code = 200
        text = "ok"
    monkeypatch.setattr(tool, "send", lambda url, kind, page_id, secret: sent.append(kind) or FakeResponse())

    assert tool.main(["--all"]) == 0
    assert sent == list(tool.KINDS)


def test_it_stops_at_the_first_failure_instead_of_sending_the_rest(monkeypatch):
    monkeypatch.setattr(config, "FB_APP_SECRET", SECRET)
    sent = []

    class FakeResponse:
        status_code = 403
        text = "Forbidden"
    monkeypatch.setattr(tool, "send", lambda url, kind, page_id, secret: sent.append(kind) or FakeResponse())

    assert tool.main(["--all"]) == 1
    assert sent == ["comment"]           # never tried message or leadform once comment failed


def test_a_receiver_that_is_not_running_gets_a_plain_explanation(monkeypatch, capsys):
    monkeypatch.setattr(config, "FB_APP_SECRET", SECRET)

    def refuse(url, kind, page_id, secret):
        raise requests.exceptions.ConnectionError("refused")
    monkeypatch.setattr(tool, "send", refuse)

    assert tool.main(["comment"]) == 1
    err = capsys.readouterr().err
    assert "fb_webhook.py" in err and "running" in err
