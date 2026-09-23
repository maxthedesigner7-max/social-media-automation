"""Keeps the tip/awareness queue from running dry.

Tip/awareness items get consumed permanently once posted (unlike listings,
they can't be re-added by hand from real inventory), so without this the
"runs 24/7 without intervention" queue would quietly exhaust itself. When
the pending count drops below MIN_PENDING, this asks Claude for more
evergreen topics - never a specific claim or statistic, same constraint as
content_generator - and appends them as new pending items.
"""
from __future__ import annotations

import re
import uuid
from difflib import SequenceMatcher

import config
import llm_utils
import store

MIN_PENDING = 3
REFILL_BATCH_SIZE = 6
MAX_TOPIC_CHARS = 120
DUPLICATE_SIMILARITY = 0.8

SYSTEM_PROMPT = f"""You generate social media content topic ideas for {config.BRAND_NAME}, a real \
estate agency in Ajman, UAE. Topics must be general, safe, evergreen knowledge about renting or \
property in the UAE - never a specific statistic, price, or claim that would need verifying. Never \
repeat or closely paraphrase a topic that's already been used.

Respond with ONLY a JSON array of strings, no markdown fences, no commentary. Each string is one \
topic phrased as a short post title, under 90 characters. Alternate between practical "tip" topics \
(checklists, how-to, advice) and "awareness" topics (why something matters, trends, comparisons).
"""


def _existing_topics(queue: list[dict]) -> list[str]:
    return [i["topic"] for i in queue if i.get("type") in ("tip", "awareness") and i.get("topic")]


def _normalize(topic: str) -> str:
    return re.sub(r"[^\w\s]", "", topic.lower()).strip()


def _is_duplicate(topic: str, known: list[str]) -> bool:
    norm = _normalize(topic)
    return any(SequenceMatcher(None, norm, _normalize(k)).ratio() >= DUPLICATE_SIMILARITY for k in known)


def _clean_topics(raw: list, existing: list[str]) -> list[str]:
    """Keep well-formed, non-duplicate topics only (against history AND each other)."""
    known = list(existing)
    kept: list[str] = []
    for topic in raw:
        if not isinstance(topic, str):
            continue
        topic = " ".join(topic.split())
        if not topic or len(topic) > MAX_TOPIC_CHARS or _is_duplicate(topic, known):
            continue
        kept.append(topic)
        known.append(topic)
    return kept[:REFILL_BATCH_SIZE]


def needs_refill(queue: list[dict]) -> bool:
    pending_evergreen = [
        i for i in queue if i.get("type") in ("tip", "awareness") and i.get("status") == "pending"
    ]
    return len(pending_evergreen) < MIN_PENDING


def generate_topics(queue: list[dict]) -> list[str]:
    """Ask Claude for fresh topics (network call - don't hold the queue lock around this)."""
    existing = _existing_topics(queue)
    recent = existing[-40:]  # recent history is enough to steer the model away from repeats
    text = llm_utils.ask(
        SYSTEM_PROMPT,
        f"Generate {REFILL_BATCH_SIZE} new topics. Already used - do not repeat or closely "
        "paraphrase any of these:\n" + "\n".join(f"- {t}" for t in recent),
    )
    try:
        raw = llm_utils.extract_json(text, list)
    except ValueError as e:
        raise RuntimeError(f"Claude's topic list wasn't valid JSON: {e}") from e
    return _clean_topics(raw, existing)  # dedupe against ALL history, not just the recent slice


def add_topics(queue: list[dict], topics: list[str]) -> int:
    """Append topics as new pending items. Mutates queue; returns how many were added."""
    known = _existing_topics(queue)
    added = 0
    for topic in topics:
        if _is_duplicate(topic, known):  # another run may have refilled while we were waiting on Claude
            continue
        item_type = "tip" if added % 2 == 0 else "awareness"
        queue.append({
            "id": f"{item_type}-auto-{uuid.uuid4().hex[:8]}",
            "type": item_type,
            "status": "pending",
            "topic": topic,
            "source": "auto",
        })
        known.append(topic)
        added += 1
    return added


def refill_if_low(queue: list[dict]) -> tuple[list[dict], int]:
    """Convenience wrapper: mutates and returns (queue, number_added). No-ops if there's enough pending."""
    if not needs_refill(queue):
        return queue, 0
    return queue, add_topics(queue, generate_topics(queue))


if __name__ == "__main__":
    with store.transaction() as q:
        _, added = refill_if_low(q)
    print(f"Added {added} new topic(s).")
