"""WhatsApp groups: the list, what was sent where, and the settings for automatic sending.

Two ways a poster reaches a group. "Assisted": a person copies it and presses Send in WhatsApp (this module
only records that it happened). "Automatic": whatsapp_auto.py posts it through the linked number (wa_link.py),
for groups switched on here. Automatic sending breaks WhatsApp's terms and can get the linked number banned,
which is why it is off until switched on, capped per day, and stops at the first unclear result.

Data lives in content/whatsapp.json, which is git-ignored because an invite link lets anyone join the group.
"""
from __future__ import annotations

import json
import re
import secrets
from urllib.parse import urlparse

import config
import permits
import run_cycle
import store

LANGUAGES = {"both": "English + Arabic", "en": "English", "ar": "Arabic"}
MAX_GROUPS = 100
MAX_SENT = 2000  # send records kept; the oldest are dropped first
NAME_MAX = 80
NOTES_MAX = 200

JID = re.compile(r"^\d{8,30}(-\d{8,30})?@g\.us$")  # a WhatsApp group's chat id
AUTO_DEFAULTS = {"enabled": False, "per_day": 1, "hour_from": 9, "hour_to": 20, "pause_min": 45, "pause_max": 90}
AUTO_LIMITS = {"per_day": (1, 5), "hour_from": (0, 23), "hour_to": (1, 24),
               "pause_min": (10, 900), "pause_max": (10, 900)}

_INVITE_HOST = "chat.whatsapp.com"
_INVITE_CODE = re.compile(r"^[A-Za-z0-9]{10,40}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class WhatsAppError(store.QueueError):
    """content/whatsapp.json is unreadable (shown on the dashboard's error page)."""


class NoSuchGroup(LookupError):
    """A group id that isn't in the list (deleted in another tab, or a made-up URL)."""


# --- storage --------------------------------------------------------------------------------------

def _read() -> dict:
    try:
        with open(config.WHATSAPP_PATH, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {"groups": [], "sent": [], "auto": {}, "alerts": {}}
    except (json.JSONDecodeError, OSError) as e:
        raise WhatsAppError(f"{config.WHATSAPP_PATH.name} is not valid JSON ({e}). Fix or delete the file.") from e
    if not isinstance(data, dict):
        raise WhatsAppError(f"{config.WHATSAPP_PATH.name} is not valid JSON: expected an object at the top level.")
    groups = [g for g in data.get("groups", []) if isinstance(g, dict) and store.ID_PATTERN.match(str(g.get("id", "")))]
    sent = [s for s in data.get("sent", []) if isinstance(s, dict) and s.get("item_id") and s.get("group_id")]
    auto = data.get("auto") if isinstance(data.get("auto"), dict) else {}
    alerts = data.get("alerts") if isinstance(data.get("alerts"), dict) else {}
    return {"groups": groups, "sent": sent, "auto": auto, "alerts": alerts}


def _write(data: dict) -> None:
    store.atomic_write(config.WHATSAPP_PATH, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def load() -> dict:
    """{"groups": [...], "sent": [{"item_id", "group_id", "at", "via"}, ...], "auto": {saved settings and last run},
    "alerts": {"group_id", "last"} (see alert_settings)}"""
    return _read()


# --- validation -----------------------------------------------------------------------------------

def clean_invite(text: str | None) -> str:
    """"" for none, else the normalised https://chat.whatsapp.com/<code>. Anything else is refused: the link is
    rendered as a clickable href, so it must be a WhatsApp invite and nothing that could point elsewhere."""
    text = (text or "").strip()
    if not text:
        return ""
    bad = ValueError("That doesn't look like a WhatsApp group invite link. It should look like "
                     "https://chat.whatsapp.com/AbCdEfGh... (in WhatsApp: group info, then Invite via link).")
    try:
        parsed = urlparse(text if "://" in text else "https://" + text)
        code = parsed.path.strip("/")
        ok = (parsed.scheme == "https" and (parsed.hostname or "").lower() == _INVITE_HOST
              and not parsed.username and parsed.port is None and bool(_INVITE_CODE.match(code)))
    except ValueError:
        ok = False
    if not ok:
        raise bad
    return f"https://{_INVITE_HOST}/{code}"


def _single_line(text: str | None) -> str:
    return " ".join(_CONTROL.sub(" ", text or "").split())


def _clean_jid(jid) -> str:
    jid = (jid or "").strip()
    if jid and not JID.match(jid):
        raise ValueError("That isn't a WhatsApp group id. Import the group from WhatsApp instead of typing it.")
    return jid


def _clean(name, invite, language, notes, groups: list[dict], own_id: str | None = None) -> dict:
    name = _single_line(name)
    if not name:
        raise ValueError("Give the group a name (the same name you see in WhatsApp).")
    if len(name) > NAME_MAX:
        raise ValueError(f"Keep the group name to {NAME_MAX} characters or fewer.")
    if any(g["id"] != own_id and str(g.get("name", "")).casefold() == name.casefold() for g in groups):
        raise ValueError(f'You already have a group called "{name}".')
    language = (language or "both").strip() or "both"
    if language not in LANGUAGES:
        raise ValueError("Choose which caption language this group gets.")
    notes = _single_line(notes)
    if len(notes) > NOTES_MAX:
        raise ValueError(f"Keep the note to {NOTES_MAX} characters or fewer.")
    return {"name": name, "invite": clean_invite(invite), "language": language, "notes": notes}


# --- groups ---------------------------------------------------------------------------------------

def add_group(name, invite="", language="both", notes="", jid="", auto=False) -> dict:
    with store.file_lock():
        data = _read()
        if len(data["groups"]) >= MAX_GROUPS:
            raise ValueError(f"You can keep up to {MAX_GROUPS} groups. Remove one you no longer use first.")
        jid = _clean_jid(jid)
        if auto and not jid:
            raise ValueError("Automatic sending needs the group's WhatsApp id: import the group from WhatsApp.")
        group = {"id": "g" + secrets.token_hex(4), **_clean(name, invite, language, notes, data["groups"]),
                 "jid": jid, "auto": bool(auto), "added_at": store.now_iso()}
        data["groups"].append(group)
        _write(data)
        return group


def update_group(group_id: str, name, invite="", language="both", notes="") -> dict:
    with store.file_lock():
        data = _read()
        group = next((g for g in data["groups"] if g["id"] == group_id), None)
        if group is None:
            raise NoSuchGroup(group_id)
        group.update(_clean(name, invite, language, notes, data["groups"], own_id=group_id))
        _write(data)
        return group


def set_group_auto(group_id: str, auto: bool) -> dict:
    """Switch automatic sending on or off for one group. On needs the group's WhatsApp id (from an import)."""
    with store.file_lock():
        data = _read()
        group = next((g for g in data["groups"] if g["id"] == group_id), None)
        if group is None:
            raise NoSuchGroup(group_id)
        if auto and not group.get("jid"):
            raise ValueError("Import this group from WhatsApp first, so the dashboard knows which chat it is.")
        group["auto"] = bool(auto)
        _write(data)
        return group


def import_groups(chosen: list[dict]) -> dict:
    """Add each WhatsApp group ({"jid", "name"}), switched on for automatic sending. A group already in the list
    (same id, or same name with no id yet) is linked instead of duplicated. Returns {"added", "linked", "skipped"}."""
    counts = {"added": 0, "linked": 0, "skipped": 0}
    with store.file_lock():
        data = _read()
        groups = data["groups"]
        for entry in chosen:
            jid = str((entry or {}).get("jid", "")).strip()
            if not JID.match(jid):
                counts["skipped"] += 1
                continue
            name = _single_line((entry or {}).get("name"))[:NAME_MAX] or jid
            same_id = next((g for g in groups if g.get("jid") == jid), None)
            same_name = next((g for g in groups if str(g.get("name", "")).casefold() == name.casefold()), None)
            target = same_id or (same_name if same_name and not same_name.get("jid") else None)
            if target:
                target.update(jid=jid, auto=True)
                counts["linked"] += 1
            elif len(groups) >= MAX_GROUPS:
                counts["skipped"] += 1
            else:
                unique, n = name, 1
                while any(str(g.get("name", "")).casefold() == unique.casefold() for g in groups):  # same name twice
                    n += 1
                    suffix = f" ({n})"
                    unique = name[: NAME_MAX - len(suffix)] + suffix
                groups.append({"id": "g" + secrets.token_hex(4), "name": unique, "invite": "", "language": "both",
                               "notes": "", "jid": jid, "auto": True, "added_at": store.now_iso()})
                counts["added"] += 1
        _write(data)
    return counts


def delete_group(group_id: str) -> str:
    """Remove a group and its send records. Returns the group's name."""
    with store.file_lock():
        data = _read()
        group = next((g for g in data["groups"] if g["id"] == group_id), None)
        if group is None:
            raise NoSuchGroup(group_id)
        data["groups"] = [g for g in data["groups"] if g["id"] != group_id]
        data["sent"] = [s for s in data["sent"] if s["group_id"] != group_id]
        _write(data)
        return str(group.get("name", ""))


# --- what was sent where --------------------------------------------------------------------------

def mark_sent(item_id: str, group_id: str, sent: bool = True, via: str = "manual") -> None:
    """Record (or take back) that a post's poster was shared to a group. via: "manual" or "auto"."""
    with store.file_lock():
        data = _read()
        if not any(g["id"] == group_id for g in data["groups"]):
            raise NoSuchGroup(group_id)
        data["sent"] = [s for s in data["sent"] if not (s["item_id"] == item_id and s["group_id"] == group_id)]
        if sent:
            data["sent"].append({"item_id": item_id, "group_id": group_id, "at": store.now_iso(), "via": via})
        data["sent"] = data["sent"][-MAX_SENT:]
        _write(data)


def last_sent_by_group(sent: list[dict]) -> dict[str, str]:
    """{group id: when a poster last went there}"""
    last: dict[str, str] = {}
    for record in sent:
        if record["group_id"] not in last or str(record.get("at", "")) > last[record["group_id"]]:
            last[record["group_id"]] = str(record.get("at", ""))
    return last


def sent_for_item(sent: list[dict], item_id: str) -> dict[str, str]:
    """{group id: when} for one post"""
    return {s["group_id"]: str(s.get("at", "")) for s in sent if s["item_id"] == item_id}


def sent_counts(sent: list[dict]) -> dict[str, int]:
    """{post id: number of groups it went to}"""
    counts: dict[str, int] = {}
    for record in sent:
        counts[record["item_id"]] = counts.get(record["item_id"], 0) + 1
    return counts


# --- automatic sending: settings and the last run ---------------------------------------------------

def auto_settings(data: dict | None = None) -> dict:
    """The saved settings over the safe defaults (a hand-edited or damaged value falls back to the default)."""
    saved = (data if data is not None else _read()).get("auto") or {}
    out = dict(AUTO_DEFAULTS)
    out["enabled"] = saved.get("enabled") is True
    for key, (low, high) in AUTO_LIMITS.items():
        value = saved.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and low <= value <= high:
            out[key] = value
    if out["hour_from"] >= out["hour_to"]:
        out["hour_from"], out["hour_to"] = AUTO_DEFAULTS["hour_from"], AUTO_DEFAULTS["hour_to"]
    if out["pause_min"] > out["pause_max"]:
        out["pause_min"], out["pause_max"] = AUTO_DEFAULTS["pause_min"], AUTO_DEFAULTS["pause_max"]
    out["note"] = str(saved.get("note") or "")
    out["last_run"] = saved.get("last_run") if isinstance(saved.get("last_run"), dict) else None
    return out


def save_auto(changes: dict) -> dict:
    """Validate and save settings ("enabled", "per_day", "hour_from", "hour_to", "pause_min", "pause_max")."""
    values = {}
    for key, (low, high) in AUTO_LIMITS.items():
        if key in changes:
            try:
                values[key] = int(str(changes[key]).strip())
            except ValueError:
                raise ValueError("Use whole numbers for the sending limits.") from None
            if not low <= values[key] <= high:
                raise ValueError(f"{key.replace('_', ' ')} must be between {low} and {high}.")
    with store.file_lock():
        data = _read()
        merged = {**auto_settings(data), **values}
        if merged["hour_from"] >= merged["hour_to"]:
            raise ValueError("The sending window must end after it starts.")
        if merged["pause_min"] > merged["pause_max"]:
            raise ValueError("The shortest pause can't be longer than the longest.")
        saved = data["auto"]
        saved.update(values)
        if "enabled" in changes:
            saved["enabled"] = bool(changes["enabled"])
            saved["note"] = ""
        data["auto"] = saved
        _write(data)
        return auto_settings(data)


def set_auto_enabled(enabled: bool, note: str = "") -> None:
    """The master switch. `note` says why when the system turns it off itself."""
    with store.file_lock():
        data = _read()
        data["auto"]["enabled"] = bool(enabled)
        data["auto"]["note"] = note[:300]
        _write(data)


def record_run(status: str, message: str, sent: list[dict]) -> None:
    """Remember the outcome of the last automatic run, for the dashboard."""
    with store.file_lock():
        data = _read()
        data["auto"]["last_run"] = {"at": store.now_iso(), "status": status, "message": message[:500],
                                    "sent": sent[:50]}
        _write(data)


# --- failure alerts (sent by alerts.py) ------------------------------------------------------------

def alert_settings(data: dict | None = None) -> dict:
    """{"group": the chosen group or None, "missing": a group was chosen but is no longer in the list,
    "last": {"at", "status", "error", "detail"} of the last alert attempt or None}."""
    data = data if data is not None else _read()
    saved = data.get("alerts") or {}
    chosen = saved.get("group_id")
    group = next((g for g in data["groups"] if g["id"] == chosen and g.get("jid")), None) if chosen else None
    last = saved.get("last") if isinstance(saved.get("last"), dict) else None
    return {"group": group, "missing": bool(chosen) and group is None, "last": last}


def set_alert_group(group_id: str) -> dict | None:
    """Choose the group failure alerts go to ("" switches alerts off). Only a group with a WhatsApp id (one chosen
    from the linked number's groups) can receive them."""
    with store.file_lock():
        data = _read()
        if group_id:
            group = next((g for g in data["groups"] if g["id"] == group_id), None)
            if group is None:
                raise NoSuchGroup(group_id)
            if not group.get("jid"):
                raise ValueError(f'"{group["name"]}" was added by hand, so the linked number can\'t post in it. '
                                 "Choose groups from the linked number first (Choose groups).")
        data["alerts"] = {**data["alerts"], "group_id": group_id or None}
        _write(data)
        return alert_settings(data)["group"]


def record_alert(status: str, error: str, detail: str = "") -> None:
    """Remember the last alert attempt: what it was about, and whether it went out."""
    with store.file_lock():
        data = _read()
        data["alerts"] = {**data["alerts"], "last": {"at": store.now_iso(), "status": status, "error": error[:600],
                                                     "detail": detail[:300]}}
        _write(data)


def caption_for(copy: dict, language: str, permit_number: str = "") -> str:
    """The post text for one group: English, Arabic (falls back to English if there's no Arabic), or both,
    always with the hashtags - the same text layout Facebook gets. A property ad's permit number goes in too,
    in the same language(s) as the caption."""
    has_arabic = bool(copy.get("caption_ar"))
    shown = language if has_arabic and language in ("ar", "both") else "en"  # which language(s) the caption ends up in
    if language == "ar" and copy.get("caption_ar"):
        copy = {**copy, "caption": copy["caption_ar"], "caption_ar": ""}
    elif language in ("en", "ar"):
        copy = {**copy, "caption_ar": ""}
    return run_cycle.build_final_caption(copy, permits.caption_lines(permit_number, shown))
