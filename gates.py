"""Everything that can hold a pending post back from going out, in one place.

Three independent rules can say "not yet": a property ad without a valid ad permit (permits.py), a post that hasn't
been approved (approvals.py) and a post whose scheduled time hasn't come (schedule.py). The posting cycle, the
dashboard's "next up" and the WhatsApp automation all ask here, so they can never disagree about what is allowed out.
"Post now" is a person's own decision, so it only respects the permit rule (see run_cycle.post_item_now).
"""
from __future__ import annotations

import approvals
import permits
import schedule


def problem(item: dict) -> tuple[str, str] | None:
    """("permit" | "approval" | "schedule", why) for the first rule that holds this post back, or None if it can go
    out. The order is the order a person would fix them in: a permit and an approval are things to do, a schedule is
    a thing to wait for."""
    if (why := permits.problem(item)) is not None:
        return "permit", why
    if (why := approvals.problem(item)) is not None:
        return "approval", why
    if (why := schedule.problem(item)) is not None:
        return "schedule", why
    return None


def eligible(item: dict) -> bool:
    return problem(item) is None


def due_scheduled(item: dict) -> bool:
    """A post that may go out AND is going out because its scheduled time has come (what --scheduled-only posts)."""
    return schedule.is_due(item) and eligible(item)


def held(queue: list[dict]) -> dict[str, list[dict]]:
    """Pending posts held back, by reason: {"permit": [...], "approval": [...], "schedule": [...]}. A post appears
    once (the first reason in the order above)."""
    out: dict[str, list[dict]] = {"permit": [], "approval": [], "schedule": []}
    for item in queue:
        if item.get("status") == "pending" and (found := problem(item)) is not None:
            out[found[0]].append(item)
    return out
