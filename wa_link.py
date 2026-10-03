"""The dashboard's side of the WhatsApp link: talks to the local helper in wa_bridge/ (Node + Baileys).

The helper holds the WhatsApp login (linked by QR code) and can post into groups. It listens on this computer
only, and every call here carries a shared secret kept in .wa_bridge_token (readable by you alone).

Failure handling matters more than the happy path, because a message is public and can't be unsent:
  BridgeError      the helper said no or isn't reachable - nothing was sent, safe to try again later
  BridgeUncertain  a send got no clear answer (timeout, dropped connection, helper error) - it MAY have gone
                   out, so callers must never retry it automatically
"""
from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import time
from collections.abc import Callable
from urllib.parse import urlparse

import requests
import segno

import config

STATE_LABELS = {
    "off": "Switched off",
    "stopped": "Not started",
    "disconnected": "Not linked",
    "connecting": "Connecting",
    "qr": "Waiting for the QR scan",
    "connected": "Connected",
    "error": "Not reachable",
}
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
SEND_TIMEOUT = 90  # seconds: media uploads can be slow


class BridgeError(RuntimeError):
    """The helper refused or couldn't be reached; nothing was sent."""


class BridgeDown(BridgeError):
    """The helper isn't running."""


class BridgeUncertain(BridgeError):
    """A send got no clear answer: it may or may not have gone out."""


# --- connection details ---------------------------------------------------------------------------

def enabled() -> bool:
    return bool((config.WA_BRIDGE_URL or "").strip())


def _base_url() -> str:
    url = (config.WA_BRIDGE_URL or "").strip().rstrip("/")
    if not url:
        raise BridgeError("The WhatsApp link is switched off (WA_BRIDGE_URL is blank).")
    parsed = urlparse(url)
    if parsed.scheme != "http" or parsed.hostname not in _LOCAL_HOSTS or not parsed.port:
        raise BridgeError("WA_BRIDGE_URL must look like http://127.0.0.1:5057 (the helper only runs on this computer).")
    return url


def token() -> str:
    """The shared secret, created on first use with owner-only permissions."""
    path = config.WA_TOKEN_PATH
    try:
        value = path.read_text(encoding="utf-8").strip()
        if len(value) >= 16:
            return value
    except FileNotFoundError:
        pass
    value = secrets.token_urlsafe(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(value + "\n")
    os.replace(tmp, path)
    return value


def _request(method: str, path: str, *, payload: dict | None = None, timeout: float = 10,
             sending: bool = False) -> dict:
    """One call to the helper. With `sending`, anything short of a clear "no" counts as uncertain."""
    url = _base_url() + path
    try:
        response = requests.request(method, url, json=payload, headers={"X-Bridge-Token": token()}, timeout=timeout)
    except requests.exceptions.RequestException as e:
        if sending:
            raise BridgeUncertain(f"no clear answer from the WhatsApp helper ({type(e).__name__})") from e
        if isinstance(e, requests.exceptions.ConnectionError) and not isinstance(e, requests.exceptions.ReadTimeout):
            raise BridgeDown("The WhatsApp helper isn't running.") from e
        raise BridgeError(f"The WhatsApp helper didn't answer ({type(e).__name__}).") from e
    try:
        body = response.json()
    except ValueError:
        body = None
    if response.ok and isinstance(body, dict):
        return body
    message = (body or {}).get("error") if isinstance(body, dict) else None
    if response.status_code == 401:
        message = "The WhatsApp helper rejected the shared secret. Stop it and start it again from the dashboard."
    if sending and response.status_code >= 500:
        raise BridgeUncertain(message or f"the WhatsApp helper failed (HTTP {response.status_code})")
    raise BridgeError(message or f"The WhatsApp helper answered HTTP {response.status_code}.")


# --- what the dashboard asks --------------------------------------------------------------------

def status(timeout: float = 2) -> dict:
    """{"running", "state", "me", "qr", "error"?}: never raises, so pages can always draw."""
    idle = {"running": False, "me": None, "qr": None}
    if not enabled():
        return {**idle, "state": "off"}
    try:
        data = _request("GET", "/status", timeout=timeout)
    except BridgeDown:
        return {**idle, "state": "stopped"}
    except BridgeError as e:
        return {**idle, "state": "error", "error": str(e)}
    return {"running": True, "state": data.get("state") or "error", "me": data.get("me"), "qr": data.get("qr")}


def groups() -> list[dict]:
    """The groups the linked number belongs to: [{"jid", "name", "size"}]."""
    return list(_request("GET", "/groups", timeout=30).get("groups") or [])


def send(jid: str, text: str, image_path=None) -> dict:
    """Post into one group. Raises BridgeError (nothing sent) or BridgeUncertain (may have been sent)."""
    payload: dict = {"jid": jid, "text": text}
    if image_path:
        payload["image_path"] = str(image_path)
    return _request("POST", "/send", payload=payload, timeout=SEND_TIMEOUT, sending=True)


def logout() -> None:
    """Unlink the number and forget the login."""
    _request("POST", "/logout", timeout=20)


def qr_data_uri(qr: str | None) -> str | None:
    """The pairing code as an image the page can show (an SVG data URI: dark on white in every theme)."""
    if not qr:
        return None
    return segno.make(qr, error="m").svg_data_uri(scale=6, border=2, dark="#000000", light="#ffffff")


# --- starting the helper --------------------------------------------------------------------------

def _bridge_dir():
    return config.BASE_DIR / "wa_bridge"


NO_NODE = "Node.js isn't installed on this computer (the WhatsApp link needs it)."


def install_problem() -> str | None:
    """Why the helper can't be started (None if it can)."""
    if not shutil.which("node"):
        return NO_NODE
    if not (_bridge_dir() / "node_modules").is_dir():
        return "The WhatsApp helper isn't installed yet. In a terminal: cd wa_bridge && npm ci --ignore-scripts"
    return None


def start() -> str:
    """Start the helper in the background unless it's already running. Returns "running" or "started"."""
    if status()["running"]:
        return "running"
    problem = install_problem()
    if problem:
        raise BridgeError(problem)
    node = shutil.which("node")
    if node is None:                                       # gone since the check above
        raise BridgeError(NO_NODE)
    port = urlparse(_base_url()).port
    token()  # the helper reads the secret from this file on start
    # A minimal environment on purpose: the helper runs third-party code, so it must not see your API keys.
    env = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR", "LANG", "TZ") if k in os.environ}
    env.update({
        "WA_BRIDGE_PORT": str(port),
        "WA_BRIDGE_TOKEN_FILE": str(config.WA_TOKEN_PATH),
        "WA_BRIDGE_POSTERS_DIR": str(config.OUTPUT_DIR),
        "WA_BRIDGE_AUTH_DIR": str(_bridge_dir() / "auth"),
    })
    log_path = config.BASE_DIR / "logs" / "wa_bridge.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    # Private to you: it holds the linked number, group ids and connection details (keys are filtered in the helper).
    fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.chmod(log_path, 0o600)                              # a log made before this may still be readable by others
    with os.fdopen(fd, "ab") as log:
        subprocess.Popen(
            [node, "bridge.mjs"], cwd=_bridge_dir(), env=env,
            stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
        )
    return "started"


def wait_until_connected(seconds: float = 45, sleep: Callable[[float], None] = time.sleep, every: float = 2) -> dict:
    """Poll until linked and connected (or the time is up). Returns the last status."""
    waited = 0.0
    current = status()
    while current["state"] != "connected" and waited < seconds:
        if current["state"] in ("qr", "off"):
            break  # a person has to act (scan the code); waiting won't help
        sleep(every)
        waited += every
        current = status()
    return current
