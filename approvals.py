"""Approval before posting (optional).

By default posts go out on their own and you review them afterwards (and can undo). Switch approval on in Settings and
a pending post is held until you approve it:

    off   posts go out on their own (the default)
    ads   only property ads (listings and promotions) need approval; tips and awareness posts still go out on their own
    all   every post needs approval

An approval is tied to the exact content that was approved: the saved copy, the poster's design and language, the
facts, photos and permit. Change any of it and the post goes back to "waiting", because what would post is no longer
what you looked at. That is also why a post needs saved copy and a poster before it can be approved: text that is
only written at the moment of posting can't have been reviewed. (Videos are the exception; their caption is written
when they post and the poster editor doesn't cover them.)

"Post now" is itself a decision by a person, so it doesn't need a separate approval. Approval is checked when a post
is picked to go out, not just when it is approved, and it also holds back the WhatsApp automation.
"""
from __future__ import annotations

import hashlib
import json

import content_generator
import permits
import poster_generator
import store

MODES = {
    "off": "Posts go out on their own (I review afterwards)",
    "ads": "Approve property ads first",
    "all": "Approve every post first",
}
DEFAULT_MODE = "off"

# What makes up "the post": change any of these and an earlier approval no longer applies.
CONTENT_FIELDS = ("type", "topic", "title", "price", "location", "bedrooms", "bathrooms", "highlights", "details",
                  "photo", "photos", "background_photo", "video_path", "copy_override", "permit_number",
                  "permit_expires")


class ApprovalError(ValueError):
    """A post can't be approved yet (the message says why)."""


def mode() -> str:
    value = store.get_setting("approval_mode", DEFAULT_MODE)
    # A hand-edited settings file can hold anything: fall back rather than crash a page.
    return value if isinstance(value, str) and value in MODES else DEFAULT_MODE


def needs_approval(item: dict) -> bool:
    """Whether the current mode asks for this post to be approved."""
    current = mode()
    if current == "all":
        return item.get("type") in store.VALID_TYPES
    return current == "ads" and item.get("type") in permits.AD_TYPES


def fingerprint(item: dict) -> str:
    """A short hash of everything that determines what would be posted, including how the poster would be drawn
    right now (so a change in Settings that alters the poster also asks for a fresh look)."""
    copy = item.get("copy_override") or {}
    payload = {field: item.get(field) for field in CONTENT_FIELDS}
    if item.get("type") != "video":
        language = poster_generator.language_for(item, copy)
        payload["_drawn"] = [language, poster_generator.style_for(item, language)]
        payload["_photos"] = poster_generator.photo_signature(item, language)
        payload["_permit_printed"] = permits.number_to_print(item)
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:20]


def state(item: dict) -> str:
    """not_needed | waiting (never approved) | changed (approved, then edited) | approved"""
    if not needs_approval(item):
        return "not_needed"
    saved = item.get("approved_hash")
    if not saved:
        return "waiting"
    return "approved" if saved == fingerprint(item) else "changed"


def review_problem(item: dict) -> str | None:
    """Why this post can't be approved yet (None if it can)."""
    if item.get("status") != "pending":
        return "Only pending posts can be approved. Set it to pending first."
    if item.get("type") == "video":
        return None
    if content_generator.usable_override(item) is None:
        return ("It has no saved headline and caption yet. Make its poster (Make posters, or Design) "
                "so there is something to approve.")
    if not poster_generator.renders_for(str(item.get("id"))):
        return "It has no poster yet. Make its poster first, so you can see what you are approving."
    return None


def problem(item: dict) -> str | None:
    """Why a PENDING post must not go out right now under the approval mode (None if it can)."""
    if item.get("status") != "pending":
        return None
    found = state(item)
    if found == "waiting":
        return "Waiting for your approval."
    if found == "changed":
        return "It was changed after you approved it: approve it again."
    return None


def eligible(item: dict) -> bool:
    return problem(item) is None


def waiting(queue: list[dict]) -> list[dict]:
    """Pending posts held back for want of an approval."""
    return [i for i in queue if problem(i) is not None]


def flag(item: dict) -> dict | None:
    """What to show on a pending post ({"state", "message", "level", "at"}), or None if approval doesn't apply."""
    found = state(item)
    if item.get("status") != "pending" or found == "not_needed":
        return None
    if found == "approved":
        return {"state": found, "message": "Approved.", "level": "ok", "at": item.get("approved_at")}
    message = ("Waiting for your approval." if found == "waiting"
               else "Changed since you approved it: approve it again.")
    return {"state": found, "message": message, "level": "warning", "at": None}


# --- changing approvals ----------------------------------------------------------------------------

def approve_many(item_ids: list[str]) -> tuple[list[str], list[tuple[str, str]]]:
    """Approve each post as it is right now. Returns (approved ids, [(id, why not)]). One save, one lock."""
    approved, skipped = [], []
    with store.transaction() as queue:
        by_id = {i.get("id"): i for i in queue}
        for item_id in dict.fromkeys(item_ids):
            item = by_id.get(item_id)
            if item is None:
                skipped.append((item_id, "not in the queue"))
            elif (why := review_problem(item)) is not None:
                skipped.append((item_id, why))
            else:
                item["approved_hash"] = fingerprint(item)
                item["approved_at"] = store.now_iso()
                approved.append(item_id)
    return approved, skipped


def approve(item_id: str) -> dict:
    """Approve one post. Raises store.QueueError if it isn't in the queue, ApprovalError if it can't be approved yet."""
    approved, skipped = approve_many([item_id])
    if skipped:
        why = skipped[0][1]
        if why == "not in the queue":
            raise store.QueueError(f"{item_id} not found in the queue.")
        raise ApprovalError(why)
    item = store.find_item(store.load_queue(), item_id)
    if item is None:                               # deleted in the moment since: the same answer as above
        raise store.QueueError(f"{item_id} not found in the queue.")
    return item


def revoke_many(item_ids: list[str]) -> list[str]:
    """Take approval back. Returns the ids that had one."""
    revoked = []
    with store.transaction() as queue:
        wanted = set(item_ids)
        for item in queue:
            if item.get("id") in wanted and (item.get("approved_hash") or item.get("approved_at")):
                item.pop("approved_hash", None)
                item.pop("approved_at", None)
                revoked.append(item["id"])
    return revoked
