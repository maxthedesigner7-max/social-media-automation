"""The webhook receiver: the only part meant to face the internet, so it is tested as an attacker would test it."""
import hashlib
import hmac
import json
import sys

import flask
import pytest

import config
import facebook_poster
import fb_inbox
import fb_webhook
import leads

SECRET = "app-secret-for-tests"
TOKEN = "verify-token-for-tests"
PAGE = "111"
STAMP = 1758500000


def comment(comment_id="222_c1", sender="9", text="Is this still available?"):
    return {"field": "feed", "value": {"item": "comment", "verb": "add", "from": {"id": sender, "name": "Ahmed"},
                                       "post_id": "111_222", "comment_id": comment_id, "message": text,
                                       "created_time": STAMP}}


def leadgen(lead_id="444455556666"):
    return {"field": "leadgen", "value": {"leadgen_id": lead_id, "form_id": "1", "created_time": STAMP}}


def delivery(*changes, page=PAGE, obj="page"):
    return {"object": obj, "entry": [{"id": page, "time": STAMP, "changes": list(changes)}]}


def sign(body: bytes, secret=SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


@pytest.fixture
def hook(monkeypatch):
    monkeypatch.setattr(config, "FB_APP_SECRET", SECRET)
    monkeypatch.setattr(config, "FB_WEBHOOK_VERIFY_TOKEN", TOKEN)
    monkeypatch.setattr(config, "FB_PAGE_ID", PAGE)
    monkeypatch.setattr(fb_webhook, "_run_later", lambda function, *args: function(*args))   # no background threads
    return fb_webhook.create_app().test_client()


def post(client, payload, header="signed", raw=None):
    body = raw if raw is not None else json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"}
    if header == "signed":
        headers["X-Hub-Signature-256"] = sign(body)
    elif header:
        headers["X-Hub-Signature-256"] = header
    return client.post("/webhook", data=body, headers=headers)


def stored():
    return fb_inbox.load()


# ---------------------------------------------------------------- the handshake

def handshake(client, **params):
    query = {"hub.mode": "subscribe", "hub.verify_token": TOKEN, "hub.challenge": "1158201444", **params}
    return client.get("/webhook", query_string={k: v for k, v in query.items() if v is not None})


def test_the_handshake_echoes_the_challenge_when_the_token_matches(hook):
    response = handshake(hook)
    assert response.status_code == 200 and response.get_data(as_text=True) == "1158201444"
    assert response.mimetype == "text/plain"


@pytest.mark.parametrize("params", [{"hub.verify_token": "wrong"}, {"hub.verify_token": None}, {"hub.verify_token": ""},
                                    {"hub.verify_token": TOKEN + "x"}, {"hub.verify_token": TOKEN[:-1]},
                                    {"hub.mode": "unsubscribe"}, {"hub.mode": None}, {"hub.verify_token": "é" * 20}])
def test_the_handshake_is_refused_without_the_right_token_and_mode(hook, params):
    assert handshake(hook, **params).status_code == 403


@pytest.mark.parametrize("challenge", ["<script>alert(1)</script>", "a b", "x" * 201, "", "1;2", "a\nb", "é"])
def test_a_challenge_that_could_be_used_to_reflect_markup_is_refused(hook, challenge):
    response = handshake(hook, **{"hub.challenge": challenge})
    assert response.status_code == 400
    assert not challenge or challenge not in response.get_data(as_text=True)      # nothing typed by the caller comes back


def test_every_response_says_not_to_sniff_cache_or_load_anything(hook):
    for response in (handshake(hook), handshake(hook, **{"hub.verify_token": "x"}), post(hook, delivery(comment())),
                     hook.get("/nowhere")):
        headers = response.headers
        assert headers["X-Content-Type-Options"] == "nosniff" and headers["Cache-Control"] == "no-store"
        assert headers["Content-Security-Policy"] == "default-src 'none'"


# ---------------------------------------------------------------- refusing to run unconfigured

@pytest.mark.parametrize("secret, token", [(None, TOKEN), (SECRET, None), (None, None), ("", TOKEN)])
def test_it_answers_nothing_until_both_secrets_are_set(monkeypatch, secret, token):
    monkeypatch.setattr(config, "FB_APP_SECRET", secret)
    monkeypatch.setattr(config, "FB_WEBHOOK_VERIFY_TOKEN", token)
    client = fb_webhook.create_app().test_client()
    assert handshake(client).status_code == 503
    body = json.dumps(delivery(comment())).encode()
    assert client.post("/webhook", data=body, headers={"X-Hub-Signature-256": sign(body)}).status_code == 503
    assert client.post("/webhook", data=body).status_code == 503
    assert stored() == []


# ---------------------------------------------------------------- signatures

def test_a_correctly_signed_delivery_is_recorded_and_acknowledged(hook):
    response = post(hook, delivery(comment(), leadgen()))
    assert response.status_code == 200 and response.get_json() == {"received": 2, "new": 2}
    assert [i["kind"] for i in stored()] == ["comment", "leadform"]
    assert stored()[0]["text"] == "Is this still available?" and fb_inbox.last_delivery()


def test_the_acknowledgement_repeats_nothing_personal(hook):
    text = post(hook, delivery(comment(text="my number is 0551234567"))).get_data(as_text=True)
    assert "0551234567" not in text and "Ahmed" not in text


@pytest.mark.parametrize("header", [None, "", "sha256=", "sha256=deadbeef", "sha1=" + "0" * 40, "0" * 64,
                                    "sha256=" + "0" * 64, "SHA256=" + "0" * 64, "sha256=é", " sha256=abc"])
def test_an_unsigned_or_badly_signed_delivery_is_refused_and_nothing_is_kept(hook, header):
    response = post(hook, delivery(comment()), header=header)
    assert response.status_code == 403 and stored() == [] and fb_inbox.last_delivery() is None


def test_a_signature_from_another_secret_or_over_other_bytes_is_refused(hook):
    body = json.dumps(delivery(comment())).encode()
    wrong_secret = post(hook, None, header=sign(body, "another-secret"), raw=body)
    other_body = post(hook, None, header=sign(body + b" "), raw=body)
    assert wrong_secret.status_code == 403 and other_body.status_code == 403 and stored() == []


def test_the_signature_covers_the_exact_bytes_not_the_json_meaning(hook):
    payload = delivery(comment())
    compact, spaced = json.dumps(payload, separators=(",", ":")).encode(), json.dumps(payload, indent=2).encode()
    assert post(hook, None, header=sign(compact), raw=spaced).status_code == 403     # same JSON, different bytes
    assert post(hook, None, header=sign(spaced), raw=spaced).status_code == 200


def test_the_signature_may_be_written_in_upper_case_hex(hook):
    body = json.dumps(delivery(comment())).encode()
    upper = "sha256=" + sign(body)[len("sha256="):].upper()
    assert post(hook, None, header=upper, raw=body).status_code == 200


def test_signature_ok_directly():
    body = b'{"a": 1}'
    assert fb_webhook.signature_ok(body, sign(body), SECRET)
    assert not fb_webhook.signature_ok(body, sign(body), "other")
    assert not fb_webhook.signature_ok(body, None, SECRET) and not fb_webhook.signature_ok(body, "", SECRET)
    assert not fb_webhook.signature_ok(body, "sha256=é", SECRET) and not fb_webhook.signature_ok(b"", sign(body), SECRET)


# ---------------------------------------------------------------- what a signed delivery may contain

def test_a_signed_body_that_is_not_json_is_a_bad_request(hook):
    body = b"this is not json"
    assert post(hook, None, header=sign(body), raw=body).status_code == 400 and stored() == []


@pytest.mark.parametrize("payload", [[], "text", 5, None, {}, {"object": "page"}, {"object": "user", "entry": []}])
def test_a_signed_delivery_of_the_wrong_shape_is_acknowledged_and_records_nothing(hook, payload):
    response = post(hook, payload)
    assert response.status_code == 200 and response.get_json() == {"received": 0, "new": 0} and stored() == []
    assert fb_inbox.last_delivery() is not None          # the connection demonstrably works, even for a test ping


def test_a_body_over_the_limit_is_refused_before_it_is_read(hook):
    body = b'{"object": "page", "pad": "' + b"x" * (fb_webhook.MAX_BODY + 10) + b'"}'
    assert post(hook, None, header=sign(body), raw=body).status_code == 413 and stored() == []


def test_deliveries_for_another_page_are_ignored(hook):
    assert post(hook, delivery(comment(), page="999")).get_json() == {"received": 0, "new": 0}
    assert stored() == []


def test_a_delivery_facebook_repeats_is_recorded_once(hook):
    payload = delivery(comment())
    assert post(hook, payload).get_json() == {"received": 1, "new": 1}
    assert post(hook, payload).get_json() == {"received": 1, "new": 0}
    assert len(stored()) == 1


def test_a_comment_by_the_page_itself_is_not_recorded(hook):
    assert post(hook, delivery(comment(sender=PAGE))).get_json() == {"received": 0, "new": 0}


def test_messages_are_recorded_too(hook):
    payload = {"object": "page", "entry": [{"id": PAGE, "messaging": [{
        "sender": {"id": "55"}, "recipient": {"id": PAGE}, "timestamp": STAMP * 1000,
        "message": {"mid": "m1", "text": "Do you have a studio?"}}]}]}
    assert post(hook, payload).get_json() == {"received": 1, "new": 1}
    assert stored()[0]["kind"] == "message" and stored()[0]["text"] == "Do you have a studio?"


# ---------------------------------------------------------------- after the reply, and when things go wrong

def test_lead_form_answers_are_fetched_after_recording_and_a_failure_does_not_change_the_reply(hook, monkeypatch):
    monkeypatch.setattr(facebook_poster, "get_lead", lambda lead_id: {"fields": {"full_name": "Fatima Noor",
                                                                                 "phone_number": "0551234567"}})
    assert post(hook, delivery(leadgen())).status_code == 200
    item = stored()[0]
    assert item["needs_details"] is False and item["from_name"] == "Fatima Noor"

    def refuse(lead_id):
        raise facebook_poster.GraphError("Permission denied")
    monkeypatch.setattr(facebook_poster, "get_lead", refuse)
    response = post(hook, delivery(leadgen("555566667777")))
    assert response.status_code == 200 and response.get_json() == {"received": 1, "new": 1}
    assert [i["needs_details"] for i in stored()] == [False, True]      # kept, waiting for a retry from the dashboard


def test_follow_up_work_is_only_scheduled_when_something_new_arrived(hook, monkeypatch):
    seen = []
    monkeypatch.setattr(fb_webhook, "_run_later", lambda function, *args: seen.append(args))
    post(hook, delivery(comment()))
    post(hook, delivery(comment()))                      # a repeat
    post(hook, delivery())                               # nothing in it
    assert len(seen) == 1 and [i["kind"] for i in seen[0][0]] == ["comment"]


def test_a_failure_to_save_is_a_500_so_facebook_retries_and_the_log_names_no_content(hook, monkeypatch, capsys):
    def broken(events):
        raise OSError("disk full while writing 'my number is 0551234567'")
    monkeypatch.setattr(fb_inbox, "record", broken)
    response = post(hook, delivery(comment()))
    assert response.status_code == 500
    logged = capsys.readouterr()
    assert "OSError" in logged.err and "0551234567" not in logged.err + logged.out and "disk full" not in logged.err


def test_the_log_line_has_counts_and_no_personal_details(hook, capsys):
    post(hook, delivery(comment(text="call me on 0551234567")))
    out = capsys.readouterr().out
    assert "webhook: 1 event(s), 1 new" in out and "0551234567" not in out and "Ahmed" not in out


def test_nothing_the_receiver_does_can_create_a_lead_or_reach_out(hook):
    post(hook, delivery(comment(), leadgen()))
    assert leads.load() == []


# ---------------------------------------------------------------- the surface

@pytest.mark.parametrize("path", ["/", "/queue", "/leads", "/settings", "/webhook/", "/webhook/x", "/static/js/app.js", "/static/css/studio.css",
                                  "/.env", "/content/leads.json", "/health"])
def test_nothing_else_is_served(hook, path):
    response = hook.get(path)
    assert response.status_code == 404 and response.get_data() == b""


@pytest.mark.parametrize("method", ["put", "delete", "patch"])
def test_only_get_and_post_are_allowed_on_the_webhook(hook, method):
    response = getattr(hook, method)("/webhook")
    assert response.status_code == 405 and response.get_data() == b""


def test_the_dashboard_is_not_part_of_this_app(hook):
    assert {rule.rule for rule in hook.application.url_map.iter_rules()} == {"/webhook"}


# ---------------------------------------------------------------- starting it

def test_it_refuses_to_start_without_both_secrets_and_never_prints_them(monkeypatch, capsys):
    monkeypatch.setattr(config, "FB_APP_SECRET", SECRET)
    monkeypatch.setattr(config, "FB_WEBHOOK_VERIFY_TOKEN", None)
    assert fb_webhook.main() == 1
    err = capsys.readouterr().err
    assert "FB_WEBHOOK_VERIFY_TOKEN" in err and "FB_APP_SECRET" not in err and SECRET not in err
    monkeypatch.setattr(config, "FB_APP_SECRET", None)
    assert fb_webhook.main() == 1 and "FB_APP_SECRET and FB_WEBHOOK_VERIFY_TOKEN" in capsys.readouterr().err


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.5", "example.com", ""])
def test_it_refuses_to_listen_on_anything_but_this_computer(monkeypatch, capsys, host):
    monkeypatch.setattr(config, "FB_APP_SECRET", SECRET)
    monkeypatch.setattr(config, "FB_WEBHOOK_VERIFY_TOKEN", TOKEN)
    monkeypatch.setattr(config, "FB_WEBHOOK_HOST", host)
    assert fb_webhook.main() == 1 and "tunnel" in capsys.readouterr().err


def test_it_serves_with_waitress_on_the_configured_local_port(monkeypatch):
    import waitress
    calls = []
    monkeypatch.setattr(config, "FB_APP_SECRET", SECRET)
    monkeypatch.setattr(config, "FB_WEBHOOK_VERIFY_TOKEN", TOKEN)
    monkeypatch.setattr(config, "FB_WEBHOOK_HOST", "127.0.0.1")
    monkeypatch.setattr(config, "FB_WEBHOOK_PORT", 5060)
    monkeypatch.setattr(waitress, "serve", lambda app, **kwargs: calls.append(kwargs))
    assert fb_webhook.main() == 0
    assert calls == [{"host": "127.0.0.1", "port": 5060, "threads": 4, "ident": "webhook",
                      "max_request_body_size": fb_webhook.MAX_BODY, "channel_timeout": 30}]


def test_without_waitress_it_still_starts_but_says_it_is_not_meant_for_the_internet(monkeypatch, capsys):
    started = []
    monkeypatch.setattr(config, "FB_APP_SECRET", SECRET)
    monkeypatch.setattr(config, "FB_WEBHOOK_VERIFY_TOKEN", TOKEN)
    monkeypatch.setitem(sys.modules, "waitress", None)                       # makes `import waitress` fail
    monkeypatch.setattr(flask.Flask, "run", lambda self, **kwargs: started.append(kwargs))
    assert fb_webhook.main() == 0
    assert started == [{"host": "127.0.0.1", "port": config.FB_WEBHOOK_PORT, "threaded": True}]
    assert "not meant for the internet" in capsys.readouterr().err


def test_the_worker_pool_is_small_and_bounded():
    assert fb_webhook._background._max_workers == 2      # a flood of deliveries can't start unlimited threads
