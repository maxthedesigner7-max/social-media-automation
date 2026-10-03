"""Pulls real vacant-unit listings from Swiss-Property_Management_System so
listings are never hand-typed or stale. Fully optional - no-ops if
PMS_API_URL / PMS_API_KEY aren't set in .env.

Facts (price, location, size) always come from the PMS, never invented here.
Photos aren't part of the feed (see that project's route docstring for why) -
attach one manually via the dashboard if you want a real photo instead of the
gradient placeholder.

How a unit maps to queue items:
- First time a vacant unit is seen -> a new pending "listing-pms-<unitId>" item.
- Still vacant, not posted yet -> its facts are refreshed. If a fact changed
  and you had already saved/approved copy for it, that copy is discarded (it
  would quote the old price) and gets regenerated.
- Posted, then rented and vacated again later (new `vacantSince`) -> a fresh
  item, so the new vacancy gets advertised too.
- No longer vacant/listed -> a pending item is parked as a draft (flagged
  `auto_withdrawn`); it re-activates by itself if the unit comes back.
Anything already posted, in flight, or that you parked by hand is never
overwritten.
"""
from __future__ import annotations

import contextlib
import copy as _copy
import json

import requests

import config
import store

PREFIX = "listing-pms-"
FACT_FIELDS = ("title", "price", "location", "bedrooms", "highlights", "vacant_since")
COPY_FACTS = ("title", "price", "location", "bedrooms", "highlights")  # what saved copy depends on


def fetch_units() -> list[dict]:
    url = f"{config.PMS_API_URL}/api/marketing/vacant-units"
    try:
        response = requests.get(url, headers={"Authorization": f"Bearer {config.PMS_API_KEY}"}, timeout=15)
    except requests.exceptions.RequestException as e:
        raise RuntimeError(f"Could not reach the PMS at {url}: {e}") from e
    if response.status_code != 200:
        raise RuntimeError(f"PMS returned {response.status_code}: {response.text[:200]}")
    try:
        data = response.json()
    except ValueError as e:
        raise RuntimeError("PMS response was not valid JSON.") from e
    if not isinstance(data, list):
        raise RuntimeError("PMS response had an unexpected shape (expected a list of units).")
    return data


def _to_facts(unit: dict) -> dict | None:
    """The marketing facts of one PMS unit, or None if it's too incomplete to advertise."""
    if not isinstance(unit, dict):
        return None
    if not all(str(unit.get(k) or "").strip() for k in ("id", "title", "price", "location")):
        return None

    highlights = []
    try:
        if unit.get("sizeSqm"):
            highlights.append(f"{float(unit['sizeSqm']):.0f} sqm")
    except (TypeError, ValueError):
        pass
    if unit.get("bedrooms") is None and unit.get("type"):
        highlights.append(str(unit["type"]))
    if unit.get("notes"):
        highlights.append(str(unit["notes"]))

    facts = {
        "title": str(unit["title"]),
        "price": str(unit["price"]),
        "location": str(unit["location"]),
        "highlights": highlights,
        "vacant_since": unit.get("vacantSince"),
    }
    if unit.get("bedrooms") is not None:
        facts["bedrooms"] = unit["bedrooms"]
    return facts


def _new_item(unit_id: str, item_id: str, facts: dict) -> dict:
    item: dict = {"id": item_id, "type": "listing", "status": "pending", "source": "pms", "pms_unit_id": unit_id}
    item.update(_copy.deepcopy(facts))
    item["pms_facts"] = _copy.deepcopy(facts)  # what the PMS last said - see _refresh
    return item


def _refresh(item: dict, facts: dict) -> bool:
    """Bring an unposted item up to date with the PMS. Returns True if a fact
    that the caption depends on changed.

    Compares against what the PMS said LAST time (`pms_facts`), not against the
    item itself - so highlights you tweaked by hand aren't overwritten (and
    approved copy isn't thrown away) on every sync, only when the PMS itself changes.
    """
    last = item.get("pms_facts")
    if last == facts:
        return False
    for key in FACT_FIELDS:
        if facts.get(key) is None:
            item.pop(key, None)
        else:
            item[key] = _copy.deepcopy(facts[key])
    item["pms_facts"] = _copy.deepcopy(facts)

    changed = last is not None and any(last.get(k) != facts.get(k) for k in COPY_FACTS)
    if changed and item.get("copy_override"):
        del item["copy_override"]
        item["note"] = "Facts changed in the PMS - the saved copy was discarded and will be regenerated."
    return changed


def sync(queue: list[dict], units: list[dict] | None = None) -> tuple[list[dict], dict]:
    """Mutates and returns (queue, summary). summary["configured"] is False (no-op) if unset.

    Pass `units` (from fetch_units()) to keep the network call outside a queue lock.
    """
    if not (config.PMS_API_URL and config.PMS_API_KEY):
        return queue, {"configured": False}

    if units is None:
        units = fetch_units()

    summary = {"configured": True, "seen": len(units), "added": 0, "updated": 0,
               "withdrawn": 0, "reactivated": 0, "skipped_invalid": 0}
    live_unit_ids: set[str] = set()

    for unit in units:
        facts = _to_facts(unit)
        if facts is None:
            summary["skipped_invalid"] += 1
            continue
        unit_id = str(unit["id"])
        live_unit_ids.add(unit_id)

        mine = [i for i in queue if i.get("source") == "pms" and i.get("pms_unit_id") == unit_id]
        current = mine[-1] if mine else None
        status = current.get("status") if current else None

        if current is None:
            queue.append(_new_item(unit_id, f"{PREFIX}{unit_id}", facts))
            summary["added"] += 1
        elif status == "posted":
            new_vacancy = facts["vacant_since"] and facts["vacant_since"] != current.get("vacant_since")
            if new_vacancy:  # rented out and vacated again since we advertised it
                queue.append(_new_item(unit_id, f"{PREFIX}{unit_id}-{len(mine) + 1}", facts))
                summary["added"] += 1
        elif status == "posting":
            pass  # in flight right now - hands off
        else:  # pending / draft / failed
            if status == "draft" and current.pop("auto_withdrawn", False):
                current["status"] = "pending"
                current.pop("note", None)
                summary["reactivated"] += 1
            if _refresh(current, facts):
                summary["updated"] += 1

    for item in queue:
        if (item.get("source") == "pms" and item.get("status") == "pending"
                and item.get("pms_unit_id") not in live_unit_ids):
            item["status"] = "draft"
            item["auto_withdrawn"] = True
            item["note"] = "Withdrawn - unit is no longer vacant/listed in the PMS as of the last sync."
            summary["withdrawn"] += 1

    return queue, summary


def pull() -> dict:
    """Fetch the feed and apply it to the queue - the one way a posting run, the dashboard button and this
    script sync. Each attempt is recorded for the setup check (config.PMS_SYNC_PATH); a failure is recorded,
    then raised."""
    try:
        units = fetch_units()  # network first, lock second
        with store.transaction() as queue:
            _, summary = sync(queue, units)
    except Exception as e:
        _record(error=str(e) or type(e).__name__)
        raise
    _record(seen=summary["seen"], skipped=summary["skipped_invalid"])
    return summary


def _record(error: str = "", seen: int = 0, skipped: int = 0) -> None:
    """How the last sync went: when, against which address, what came back. Never the key - it is scrubbed in
    case a server echoed the request back."""
    key = config.PMS_API_KEY or ""
    if len(key) >= 6:
        error = error.replace(key, "[hidden]")
    record = {"at": store.now_iso(), "url": config.PMS_API_URL, "ok": not error, "seen": seen,
              "skipped_invalid": skipped, "error": error.strip()[:300]}
    with contextlib.suppress(OSError):  # bookkeeping only: it must never stop a sync or a posting run
        store.atomic_write(config.PMS_SYNC_PATH, json.dumps(record, indent=2) + "\n")


if __name__ == "__main__":
    if not (config.PMS_API_URL and config.PMS_API_KEY):
        print({"configured": False})
    else:
        print(pull())
