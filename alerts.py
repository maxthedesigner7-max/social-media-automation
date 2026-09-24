"""Failure alerts: when a scheduled posting run fails, say so in a WhatsApp group you chose (dashboard, WhatsApp,
Failure alerts), so a problem is noticed even when nobody is at this Mac.

It goes through the WhatsApp link that is already set up (wa_link.py, wa_bridge/), which only ever posts into
groups - never to a person - so the alert goes to a small group such as you and your staff. A message the linked
number sends to itself would not ring on its own phone anyway.

Rules, so an alert can never make things worse:

  * it never raises: a run that failed has failed already, and an alert that can't be sent is only recorded;
  * the same problem is sent at most once a day (a missing key would otherwise ring twice a day, every day);
  * configured secrets are scrubbed from the text before it leaves this computer.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timedelta

import schedule
import wa_link
import whatsapp

REPEAT_AFTER = timedelta(hours=24)
CONNECT_WAIT_SECONDS = 45
ERROR_MAX = 600

Log = Callable[[str], None]


def _scrub(text: str) -> str:
    import setup_check  # the one list of secret names; imported here to keep this module light
    return setup_check.redact(text)


def message_for(error: str, now: datetime) -> str:
    when = f"{now:%a} {now.day} {now:%b}, {now:%H:%M}"
    return (f"⚠️ Swiss Properties automation: a posting run failed ({when}, UAE time).\n\n{error}\n\n"
            "Open the dashboard's Overview to see what happened. The same problem is only reported once a day.")


def _recently_sent(last: dict | None, error: str, now: datetime) -> bool:
    if not last or last.get("status") not in ("sent", "unclear") or last.get("error") != error:
        return False
    try:
        at = datetime.fromisoformat(str(last.get("at")))
    except ValueError:
        return False
    return now - at < REPEAT_AFTER


def _send(group: dict, text: str, sleep: Callable[[float], None], wait: float) -> tuple[str, str]:
    """(status, detail): "sent", "unclear" (may have gone out) or "failed"."""
    if not wa_link.enabled():
        return "failed", "WhatsApp is switched off on this computer (WA_BRIDGE_URL is blank)."
    try:
        wa_link.start()
    except wa_link.BridgeError as e:
        return "failed", str(e)
    link = wa_link.wait_until_connected(wait, sleep=sleep)
    if link["state"] != "connected":
        return "failed", f'WhatsApp is not connected ({wa_link.STATE_LABELS.get(link["state"], link["state"])}).'
    try:
        wa_link.send(group["jid"], text)
    except wa_link.BridgeUncertain as e:
        return "unclear", f"It may or may not have arrived: {e}"
    except wa_link.BridgeError as e:
        return "failed", str(e)
    return "sent", f'Sent to "{group["name"]}".'


def notify_failure(error: str, *, now: datetime | None = None, log: Log = print,
                   sleep: Callable[[float], None] = time.sleep, wait: float = CONNECT_WAIT_SECONDS) -> str:
    """Tell the alert group that a run failed. Returns what happened: "not_set_up", "repeat", "sent", "unclear" or
    "failed". Never raises."""
    try:
        now = now or schedule.now()
        settings = whatsapp.alert_settings()
        if settings["group"] is None:
            return "not_set_up"
        error = _scrub(str(error).strip() or "Unknown error")[:ERROR_MAX]
        if _recently_sent(settings["last"], error, now):
            log("Failure alert not repeated: the same problem was reported in the last 24 hours.")
            return "repeat"
        status, detail = _send(settings["group"], message_for(error, now), sleep, wait)
        whatsapp.record_alert(status, error, detail, at=now.isoformat())
    except Exception as e:  # noqa: BLE001 - an alert must never turn one failure into two
        status, detail = "failed", f"{type(e).__name__}: {e}"
        try:
            whatsapp.record_alert(status, str(error)[:ERROR_MAX], _scrub(detail),
                                  at=now.isoformat() if isinstance(now, datetime) else None)
        except Exception:  # noqa: BLE001 - even recording can fail (unreadable whatsapp.json); nothing left to do
            pass
    log(f"Failure alert on WhatsApp: {detail}" if status != "failed" else f"Failure alert not sent: {detail}")
    return status


def send_test(*, sleep: Callable[[float], None] = time.sleep, wait: float = 20) -> tuple[str, str]:
    """Send a test message to the alert group now (from the dashboard). Returns (status, detail); never raises."""
    try:
        group = whatsapp.alert_settings()["group"]
        if group is None:
            return "not_set_up", "Choose a group for failure alerts first."
        return _send(group, "✅ Test from the Swiss Properties automation: failure alerts will come to this group.",
                     sleep, wait)
    except Exception as e:  # noqa: BLE001 - shown on the page, never a crash
        return "failed", f"{type(e).__name__}: {_scrub(str(e))}"
