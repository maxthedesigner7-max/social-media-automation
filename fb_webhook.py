"""Receiver for Facebook's webhooks: comments on your posts, Messenger messages and lead-form submissions.

This is the ONE part of the project that is meant to be reachable from the internet, so it is deliberately tiny and
separate from the dashboard (which must never be exposed). It has a single route, /webhook, and:

- answers Facebook's one-time handshake only when the verify token matches (a secret you choose);
- accepts a delivery only when its X-Hub-Signature-256 matches an HMAC-SHA256 of the exact bytes received, keyed with
  your Meta app's secret. Anything else is refused before it is even parsed;
- limits the body to 1 MB, records only new comments, people's messages and lead forms for your Page (see fb_inbox.py),
  and answers 200 quickly so Facebook doesn't retry (it dedupes on our side if it does);
- writes to the triage inbox only. It never posts, sends, replies or creates a lead: the worst a forged delivery
  could do, if the app secret ever leaked, is add junk to an inbox that a person reads.

It listens on 127.0.0.1 only and refuses to start without FB_APP_SECRET and FB_WEBHOOK_VERIFY_TOKEN in .env. Getting
HTTPS from Facebook to that local port (a tunnel) is your choice; see README, "Facebook lead capture".

Run:  .venv/bin/python fb_webhook.py
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor

from flask import Flask, Response, jsonify, request

import config
import fb_inbox

MAX_BODY = 1_000_000
LOOPBACK = ("127.0.0.1", "localhost", "::1")
_CHALLENGE = re.compile(r"^[0-9A-Za-z_.-]{1,200}$")
_background = ThreadPoolExecutor(max_workers=2, thread_name_prefix="fb-enrich")


def _run_later(function, *args) -> None:
    """Do slow follow-up work (asking Facebook for a lead form's answers) after the reply, so Facebook isn't kept
    waiting. Replaced by a direct call in tests."""
    _background.submit(function, *args)


def signature_ok(body: bytes, header: str | None, secret: str) -> bool:
    """Whether `header` ("sha256=<hex>") is the HMAC-SHA256 of exactly these bytes under `secret`."""
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest().encode("ascii")
    return hmac.compare_digest(expected, header[len("sha256="):].strip().lower().encode("utf-8", "replace"))


def _plain(text: str, status: int) -> Response:
    return Response(text, status=status, mimetype="text/plain")


def create_app() -> Flask:
    app = Flask(__name__, static_folder=None)     # no /static: this serves /webhook and nothing else
    app.config["MAX_CONTENT_LENGTH"] = MAX_BODY

    @app.after_request
    def headers(response: Response) -> Response:
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "default-src 'none'"
        return response

    @app.errorhandler(404)
    @app.errorhandler(405)
    @app.errorhandler(413)
    def refuse(error):
        return _plain("", error.code)

    @app.route("/webhook", methods=["GET", "POST"])
    def webhook():
        secret, token = config.FB_APP_SECRET, config.FB_WEBHOOK_VERIFY_TOKEN
        if not secret or not token:
            return _plain("Not configured.", 503)     # fail closed: never accept anything unverified
        if request.method == "GET":
            return handshake(token)
        return delivery(secret)

    def handshake(token: str) -> Response:
        supplied = request.args.get("hub.verify_token", "")
        challenge = request.args.get("hub.challenge", "")
        if request.args.get("hub.mode") != "subscribe" or not hmac.compare_digest(
                supplied.encode("utf-8", "replace"), token.encode("utf-8")):
            return _plain("Forbidden", 403)
        if not _CHALLENGE.match(challenge):
            return _plain("Bad request", 400)
        return _plain(challenge, 200)

    def delivery(secret: str) -> Response:
        body = request.get_data(cache=False)
        if not signature_ok(body, request.headers.get("X-Hub-Signature-256"), secret):
            return _plain("Forbidden", 403)
        try:
            payload = json.loads(body)
        except ValueError:
            return _plain("Bad request", 400)
        events = fb_inbox.parse(payload, config.FB_PAGE_ID)
        try:
            added = fb_inbox.record(events)
        except Exception as e:  # noqa: BLE001 - say 500 so Facebook retries; log the kind of error, never the content
            print(f"webhook: could not save {len(events)} event(s): {type(e).__name__}", file=sys.stderr, flush=True)
            return _plain("Try again later.", 500)
        if added:
            _run_later(fb_inbox.enrich, added)
        print(f"webhook: {len(events)} event(s), {len(added)} new", flush=True)
        return jsonify(received=len(events), new=len(added))

    return app


def main() -> int:
    missing = [name for name in ("FB_APP_SECRET", "FB_WEBHOOK_VERIFY_TOKEN") if not getattr(config, name)]
    if missing:
        print(f"ERROR: set {' and '.join(missing)} in .env first (README, Facebook lead capture). "
              "Nothing is served without them.", file=sys.stderr)
        return 1
    if config.FB_WEBHOOK_HOST not in LOOPBACK:
        print("ERROR: FB_WEBHOOK_HOST must be 127.0.0.1 (or localhost). This receiver has no HTTPS of its own; "
              "publish it through a tunnel instead of binding it to the network.", file=sys.stderr)
        return 1
    app = create_app()
    print(f"Facebook webhook receiver on http://{config.FB_WEBHOOK_HOST}:{config.FB_WEBHOOK_PORT}/webhook "
          "(local only; publish it over HTTPS with a tunnel)", flush=True)
    try:
        from waitress import serve
    except ImportError:
        print("WARNING: waitress isn't installed (pip install -r requirements.txt); using Flask's development "
              "server, which is not meant for the internet.", file=sys.stderr, flush=True)
        app.run(host=config.FB_WEBHOOK_HOST, port=config.FB_WEBHOOK_PORT, threaded=True)
        return 0
    serve(app, host=config.FB_WEBHOOK_HOST, port=config.FB_WEBHOOK_PORT, threads=4, ident="webhook",
          max_request_body_size=MAX_BODY, channel_timeout=30)
    return 0


if __name__ == "__main__":
    sys.exit(main())
