"""The Facebook inbox: comments, messages and lead forms waiting to become leads (or be dismissed)."""
from __future__ import annotations

import re

from flask import abort, flash, redirect, render_template, request, url_for

import arabic
import config
import fb_inbox
import leads
import replies
import store

from web.core import app
from web.common import _ago
from web.leads_pages import _post_choices


# --- Facebook inbox ------------------------------------------------------------------------------

INBOX_TABS = (("new", "New"), ("added", "Added as leads"), ("dismissed", "Dismissed"))
INBOX_LIMIT = 100  # items shown at a time (newest first)


def _inbox_view(item: dict, titles: dict, lead_by_id: dict, queue: dict | None = None) -> dict:
    """An inbox item plus the display-only fields (underscore-prefixed) the template uses."""
    ext = str(item.get("ext_id") or "")
    post_id = item.get("post_item") or ""
    fields = item.get("fields") if isinstance(item.get("fields"), dict) else {}
    post = (queue or {}).get(post_id)
    name = item.get("from_name") or fields.get("full_name") or ""
    try:
        phone = leads.normalize_phone(fields.get("phone_number") or fields.get("phone") or "")
    except ValueError:
        phone = ""          # not a number WhatsApp can open: the reply can still be copied
    return {
        **item, "_kind_label": fb_inbox.KINDS[item["kind"]],
        "_name": item.get("from_name") or ("Facebook user" if item["kind"] != "leadform" else "Unnamed lead form"),
        "_when": _ago(item.get("at") or item.get("received_at")),
        "_post_title": titles.get(post_id, f"{post_id} (removed)") if post_id else "",
        "_lead": lead_by_id.get(item.get("lead_id") or ""),
        "_fb_url": (f"https://www.facebook.com/{ext}"
                    if item["kind"] == "comment" and re.fullmatch(r"[0-9_]+", ext) else ""),
        "_fields": [(str(k).replace("_", " ").capitalize(), v) for k, v in fields.items() if v],
        # Ready-made replies: about the listing they wrote on, in the language they wrote in.
        "_replies": replies.options(name, post if post and post.get("type") == "listing" else None),
        "_reply_phone": phone, "_reply_language": "ar" if arabic.mostly_arabic(item.get("text") or name) else "en",
    }


@app.route("/leads/inbox")
def leads_inbox():
    every = fb_inbox.load()
    status = request.args.get("status", "new")
    status = status if status in fb_inbox.STATUSES else "new"
    kind = request.args.get("kind", "")
    kind = kind if kind in fb_inbox.KINDS else ""
    titles = {p["id"]: p["title"] for p in _post_choices()}
    queue = {i.get("id"): i for i in store.load_queue()}
    try:
        lead_by_id = {lead["id"]: lead for lead in leads.load()}
    except store.QueueError:
        lead_by_id = {}
    shown = fb_inbox.listing(every, status, kind)
    last = fb_inbox.last_delivery()
    return render_template(
        "leads_inbox.html", cards=[_inbox_view(i, titles, lead_by_id, queue) for i in shown[:INBOX_LIMIT]],
        total_shown=len(shown), limit=INBOX_LIMIT, counts=fb_inbox.counts(every), status=status, kind=kind,
        tabs=INBOX_TABS, kinds=fb_inbox.KINDS, last_delivery=_ago(last) if last else "",
        missing=[n for n in ("FB_APP_SECRET", "FB_WEBHOOK_VERIFY_TOKEN") if not getattr(config, n)],
        token_missing=[n for n in ("FB_PAGE_ID", "FB_PAGE_ACCESS_TOKEN") if not getattr(config, n)],
    )


def _inbox_item_id(item_id: str) -> str:
    if not fb_inbox.ID_PATTERN.match(item_id):
        abort(404, "Unknown item.")
    return item_id


def _inbox_back():
    """Back to the same tab and filter the person was on."""
    status, kind = request.form.get("status", ""), request.form.get("kind", "")
    args = {}
    if status in fb_inbox.STATUSES and status != "new":
        args["status"] = status
    if kind in fb_inbox.KINDS:
        args["kind"] = kind
    return redirect(url_for("leads_inbox", **args))


@app.route("/leads/inbox/<item_id>/add", methods=["POST"])
def inbox_add(item_id):
    try:
        lead, created = fb_inbox.add_as_lead(_inbox_item_id(item_id))
    except fb_inbox.InboxError as e:
        flash(str(e), "error")
    else:
        flash(f'Added {lead["name"]} as a lead.' if created else
              f'{lead["name"]} was already one of your leads, so this was added to their history instead.', "success")
    return _inbox_back()


@app.route("/leads/inbox/<item_id>/dismiss", methods=["POST"])
def inbox_dismiss(item_id):
    if fb_inbox.dismiss([_inbox_item_id(item_id)]):
        flash("Dismissed. It stays under Dismissed if you change your mind.", "success")
    else:
        flash("That item was already handled.", "error")
    return _inbox_back()


@app.route("/leads/inbox/<item_id>/reopen", methods=["POST"])
def inbox_reopen(item_id):
    try:
        fb_inbox.reopen(_inbox_item_id(item_id))
    except fb_inbox.InboxError as e:
        flash(str(e), "error")
    else:
        flash("Put back among the new items.", "success")
    return _inbox_back()


@app.route("/leads/inbox/<item_id>/fetch", methods=["POST"])
def inbox_fetch(item_id):
    try:
        item = fb_inbox.fetch_details(_inbox_item_id(item_id))
    except fb_inbox.InboxError as e:
        flash(str(e), "error")
    else:
        flash(f"Got the answers from {item.get('from_name') or 'the lead form'}.", "success")
    return _inbox_back()


@app.route("/leads/inbox/dismiss-comments", methods=["POST"])
def inbox_dismiss_comments():
    done = fb_inbox.dismiss_new_comments()
    flash(f"Dismissed {done} new comment{'' if done == 1 else 's'}. Messages and lead forms were left alone."
          if done else "There were no new comments.", "success" if done else "error")
    return _inbox_back()
