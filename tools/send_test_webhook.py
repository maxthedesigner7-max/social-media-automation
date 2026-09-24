"""Sends a fake, correctly-signed Facebook webhook delivery to a locally running fb_webhook.py, so you can see the
whole receiving path work - signature check, parsing, and the item landing in Leads, Facebook inbox - without
waiting for a real comment, message or lead form (and without ngrok or Meta App Review).

Talks to the receiver exactly like Facebook would: a real HTTP request over loopback, signed with your own
FB_APP_SECRET. Nothing is sent to Facebook or posted anywhere; only your local content/fb_inbox.json changes,
the same as a real delivery would.

Run this after `.venv/bin/python fb_webhook.py` is already running, in another terminal:

    .venv/bin/python tools/send_test_webhook.py            # sends one test comment
    .venv/bin/python tools/send_test_webhook.py leadform    # or: comment, message, leadform
    .venv/bin/python tools/send_test_webhook.py --all       # sends one of each

A lead form or message test also triggers the receiver's usual follow-up (fetching the lead's answers, or the
sender's name) in the background, against a made-up id - that call is expected to fail (there's no such lead or
sender on Facebook), and the item is left exactly as a real fetch failure would leave it: still there, marked as
needing another look. That's the same "best effort, retry from the dashboard" path a real failure takes.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import sys
import time

import requests

import config

KINDS = ("comment", "message", "leadform")


def payload_for(kind: str, page_id: str, seed: int | None = None) -> dict:
    """A delivery shaped like Facebook's own, for one event kind. `seed` (default: now) makes ids unique so
    two test sends in a row aren't treated as the same delivery repeated."""
    stamp = seed if seed is not None else int(time.time() * 1000)
    if kind == "comment":
        change = {"field": "feed", "value": {
            "item": "comment", "verb": "add", "from": {"id": "test-user-1", "name": "Test Commenter"},
            "post_id": f"{page_id}_1", "comment_id": f"test-comment-{stamp}",
            "message": "Is this still available? (test webhook)", "created_time": stamp // 1000}}
        return {"object": "page", "entry": [{"id": page_id, "time": stamp // 1000, "changes": [change]}]}
    if kind == "leadform":
        change = {"field": "leadgen", "value": {
            "leadgen_id": str(stamp), "form_id": "1", "page_id": page_id, "created_time": stamp // 1000}}
        return {"object": "page", "entry": [{"id": page_id, "time": stamp // 1000, "changes": [change]}]}
    if kind == "message":
        event = {"sender": {"id": "test-user-1"}, "recipient": {"id": page_id}, "timestamp": stamp,
                 "message": {"mid": f"test-message-{stamp}", "text": "Do you have a studio? (test webhook)"}}
        return {"object": "page", "entry": [{"id": page_id, "time": stamp // 1000, "messaging": [event]}]}
    raise ValueError(f"Unknown kind: {kind!r} (want one of {KINDS})")


def build_signed_request(kind: str, page_id: str, secret: str, seed: int | None = None) -> tuple[bytes, dict]:
    """The exact bytes and headers fb_webhook.py's /webhook expects for one test delivery."""
    body = json.dumps(payload_for(kind, page_id, seed)).encode()
    signature = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return body, {"Content-Type": "application/json", "X-Hub-Signature-256": signature}


def send(url: str, kind: str, page_id: str, secret: str) -> requests.Response:
    body, headers = build_signed_request(kind, page_id, secret)
    return requests.post(url, data=body, headers=headers, timeout=10)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("kind", choices=KINDS, nargs="?", default="comment",
                         help="Which kind of event to send (default: comment).")
    parser.add_argument("--all", action="store_true", help="Send one of every kind instead of just one.")
    args = parser.parse_args(argv)

    if not config.FB_APP_SECRET:
        print("ERROR: FB_APP_SECRET isn't set in .env - the receiver would refuse this (and everything else) "
              "with a 403 anyway.", file=sys.stderr)
        return 1

    page_id = config.FB_PAGE_ID or "000000000000000"
    url = f"http://{config.FB_WEBHOOK_HOST}:{config.FB_WEBHOOK_PORT}/webhook"
    for kind in KINDS if args.all else (args.kind,):
        try:
            response = send(url, kind, page_id, config.FB_APP_SECRET)
        except requests.exceptions.ConnectionError:
            print(f"Couldn't reach {url} - is fb_webhook.py running? (.venv/bin/python fb_webhook.py)",
                  file=sys.stderr)
            return 1
        print(f"{kind}: {response.status_code} {response.text}")
        if response.status_code != 200:
            return 1
        if kind in ("leadform", "message"):
            print(f"  ({kind} triggers a background Facebook lookup that will fail - that's expected, see above.)")

    print("\nCheck the dashboard's Leads, Facebook inbox - the test item(s) should be there now.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
