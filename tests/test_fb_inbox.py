"""The Facebook inbox: reading Facebook's payloads, recording them once, and turning them into leads on request."""
import json
from datetime import datetime, timezone

import pytest

import config
import facebook_poster
import fb_inbox
import leads
import store

PAGE = "111"
COMMENT_TIME = 1758500000            # 2025-09-22 00:53:20 UTC


def change(field, value):
    return {"field": field, "value": value}


def comment(comment_id="222_c1", sender="9", name="Ahmed Ali", post="111_222", text="Is this still available?", **extra):
    return change("feed", {"item": "comment", "verb": "add", "from": {"id": sender, "name": name}, "post_id": post,
                           "comment_id": comment_id, "message": text, "created_time": COMMENT_TIME, **extra})


def leadgen(lead_id="444455556666"):
    return change("leadgen", {"leadgen_id": lead_id, "form_id": "77", "ad_id": "88", "page_id": PAGE,
                              "created_time": COMMENT_TIME})


def message(mid="m1", sender="55", text="Do you have a studio to rent?", **extra):
    return {"sender": {"id": sender}, "recipient": {"id": PAGE}, "timestamp": COMMENT_TIME * 1000,
            "message": {"mid": mid, "text": text, **extra}}


def envelope(changes=(), messaging=(), page=PAGE, obj="page"):
    entry = {"id": page, "time": COMMENT_TIME}
    if changes:
        entry["changes"] = list(changes)
    if messaging:
        entry["messaging"] = list(messaging)
    return {"object": obj, "entry": [entry]}


def received(*changes, messaging=()):
    """Parse a delivery and record what it holds, as the receiver does."""
    return fb_inbox.record(fb_inbox.parse(envelope(changes, messaging), PAGE))


def log_post(item_id="tip-1", fb_post_id="111_222"):
    store.append_log({"timestamp_utc": store.now_iso(), "id": item_id, "type": "tip", "fb_post_id": fb_post_id})


# ---------------------------------------------------------------- reading a delivery

def test_a_new_comment_is_read_with_who_wrote_what_and_on_which_post():
    (event,) = fb_inbox.parse(envelope([comment()]), PAGE)
    assert event == {"kind": "comment", "ext_id": "222_c1", "from_id": "9", "from_name": "Ahmed Ali",
                     "text": "Is this still available?", "fb_post_id": "111_222",
                     "at": datetime.fromtimestamp(COMMENT_TIME, timezone.utc).isoformat()}


def test_a_message_is_read_and_its_millisecond_timestamp_converted():
    (event,) = fb_inbox.parse(envelope(messaging=[message()]), PAGE)
    assert event["kind"] == "message" and event["ext_id"] == "m1" and event["from_id"] == "55"
    assert event["from_name"] == "" and event["text"] == "Do you have a studio to rent?" and event["fb_post_id"] == ""
    assert event["at"] == datetime.fromtimestamp(COMMENT_TIME, timezone.utc).isoformat()


def test_a_message_with_only_an_attachment_gets_a_placeholder():
    (event,) = fb_inbox.parse(envelope(messaging=[message(text=None, attachments=[{"type": "image"}])]), PAGE)
    assert event["text"] == "(sent a photo, video or file)"


def test_a_lead_form_is_read_as_an_id_to_fetch_the_answers_for():
    (event,) = fb_inbox.parse(envelope([leadgen()]), PAGE)
    assert (event["kind"], event["ext_id"], event["text"], event["from_name"]) == ("leadform", "444455556666", "", "")


@pytest.mark.parametrize("what", [
    comment(verb="edited"), comment(verb="remove"), comment(verb="hide"), comment(item="reaction"),
    comment(item="post"), comment(item="status"), comment(comment_id=""), comment(sender=PAGE),
    change("mention", {"item": "comment", "verb": "add", "from": {"id": "9"}, "comment_id": "x"}),
    change("ratings", {}), change("feed", "not a dict"), change("feed", None), "not a change", None, 5,
    leadgen("not-a-number"), leadgen("12"), leadgen("1234; DROP"), leadgen("../../me"), leadgen("١٢٣٤٥٦٧"),
])
def test_things_that_are_not_a_new_comment_or_lead_form_are_ignored(what):
    assert fb_inbox.parse(envelope([what]), PAGE) == []


@pytest.mark.parametrize("what", [
    message(mid=""), message(sender=PAGE), message(sender=""), message(is_echo=True),
    {"sender": {"id": "5"}, "delivery": {"mids": ["m"]}}, {"sender": {"id": "5"}, "read": {"watermark": 1}},
    {"sender": {"id": "5"}, "postback": {"payload": "GET_STARTED"}}, {"message": "text", "sender": {"id": "5"}},
    "not a dict", None,
])
def test_receipts_echoes_and_the_pages_own_messages_are_ignored(what):
    assert fb_inbox.parse(envelope(messaging=[what]), PAGE) == []


@pytest.mark.parametrize("payload", [None, [], "x", 5, {}, {"object": "page"}, {"object": "page", "entry": None},
                                     {"object": "page", "entry": "x"}, {"object": "page", "entry": [None, 3, "x"]},
                                     {"object": "instagram", "entry": [{"id": PAGE, "changes": [comment()]}]},
                                     {"object": "user", "entry": [{"id": PAGE, "changes": [comment()]}]}])
def test_a_delivery_of_the_wrong_shape_or_kind_yields_nothing_and_never_raises(payload):
    assert fb_inbox.parse(payload, PAGE) == []


def test_only_the_configured_page_counts_and_any_page_does_when_none_is_configured():
    other = envelope([comment()], page="999")
    assert fb_inbox.parse(other, PAGE) == []
    assert len(fb_inbox.parse(other, None)) == 1
    assert fb_inbox.parse(envelope([comment(sender="999")], page="999"), None) == []   # the page's own comment, by id


def test_text_is_cleaned_and_capped_before_it_is_kept():
    nasty = "Hi\x00 there\x07\r\n\r\n\r\n\r\nline​" + "x" * 5000
    (event,) = fb_inbox.parse(envelope([comment(text=nasty, name="Ahmed\n\x00 <b>Ali</b>" + "n" * 500)]), PAGE)
    assert "\x00" not in event["text"] and "\x07" not in event["text"] and "\r" not in event["text"]
    assert "\n\n\n" not in event["text"] and len(event["text"]) == fb_inbox.TEXT_MAX
    assert "\n" not in event["from_name"] and len(event["from_name"]) == fb_inbox.NAME_MAX
    assert event["from_name"].startswith("Ahmed <b>Ali</b>")    # kept as text; the page escapes it when shown


def test_a_missing_or_absurd_time_falls_back_to_now():
    before = datetime.now(timezone.utc)
    for bad in (None, "soon", 10 ** 30, -10 ** 30, "", [1]):
        (event,) = fb_inbox.parse(envelope([comment(created_time=bad)]), PAGE)
        assert before <= datetime.fromisoformat(event["at"]) <= datetime.now(timezone.utc), bad


def test_one_delivery_never_yields_more_than_the_cap():
    changes = [comment(comment_id=f"c{n}") for n in range(fb_inbox.MAX_EVENTS + 50)]
    assert len(fb_inbox.parse(envelope(changes), PAGE)) == fb_inbox.MAX_EVENTS


def test_a_comment_message_and_lead_form_in_one_delivery_are_all_read_in_order():
    kinds = [e["kind"] for e in fb_inbox.parse(envelope([comment(), leadgen()], [message()]), PAGE)]
    assert kinds == ["comment", "leadform", "message"]


# ---------------------------------------------------------------- recording

def test_recording_keeps_each_event_once_however_often_facebook_delivers_it():
    events = fb_inbox.parse(envelope([comment(), comment(), leadgen()], [message()]), PAGE)
    added = fb_inbox.record(events)
    assert [i["kind"] for i in added] == ["comment", "leadform", "message"]
    assert fb_inbox.record(events) == [] and len(fb_inbox.load()) == 3
    same_id_other_kind = fb_inbox.parse(envelope(messaging=[message(mid="222_c1")]), PAGE)
    assert len(fb_inbox.record(same_id_other_kind)) == 1                    # the key is (kind, id), not id alone


def test_a_recorded_item_starts_new_and_says_whether_it_still_needs_its_answers():
    comment_item, form_item = received(comment(), leadgen())
    assert comment_item["status"] == "new" and comment_item["lead_id"] == "" and comment_item["needs_details"] is False
    assert form_item["needs_details"] is True and form_item["fields"] == {}
    assert fb_inbox.ID_PATTERN.match(comment_item["id"]) and comment_item["id"] != form_item["id"]
    assert json.loads(config.FB_INBOX_PATH.read_text())["items"][0]["text"] == "Is this still available?"


def test_every_delivery_is_noted_even_an_empty_one():
    assert fb_inbox.last_delivery() is None
    fb_inbox.record([], now="2026-09-22T10:00:00+00:00")
    assert fb_inbox.last_delivery() == "2026-09-22T10:00:00+00:00" and fb_inbox.load() == []
    fb_inbox.record([], now="2026-09-22T11:00:00+00:00")
    assert fb_inbox.last_delivery() == "2026-09-22T11:00:00+00:00"


def test_a_comment_is_tied_to_the_post_we_made_and_left_alone_when_it_is_not_ours():
    log_post("tip-1", "111_222")
    ours, theirs = received(comment("c1", post="111_222"), comment("c2", post="111_999"))
    assert ours["post_item"] == "tip-1" and theirs["post_item"] == ""


def test_a_post_is_found_by_its_full_id_or_by_the_part_after_the_underscore():
    log_post("tip-1", "111_222")
    assert fb_inbox.resolve_post("111_222") == "tip-1" and fb_inbox.resolve_post("999_222") == "tip-1"
    assert fb_inbox.resolve_post("") == "" and fb_inbox.resolve_post("111_333") == ""


def test_a_post_taken_down_with_undo_no_longer_collects_credit():
    log_post("tip-1", "111_222")
    store.update_log_row("111_222", {"deleted_at": store.now_iso()})
    assert fb_inbox.resolve_post("111_222") == ""


def test_the_inbox_is_capped_and_handled_items_go_before_new_ones(monkeypatch):
    monkeypatch.setattr(fb_inbox, "MAX_ITEMS", 4)
    first = received(comment("c1"), comment("c2"), comment("c3"))
    fb_inbox.dismiss([first[0]["id"]])
    fb_inbox.record(fb_inbox.parse(envelope([comment("c4"), comment("c5")]), PAGE))
    assert [i["ext_id"] for i in fb_inbox.load()] == ["c2", "c3", "c4", "c5"]        # the dismissed c1 went
    fb_inbox.record(fb_inbox.parse(envelope([comment("c6")]), PAGE))
    assert [i["ext_id"] for i in fb_inbox.load()] == ["c3", "c4", "c5", "c6"]        # all new: the oldest goes


def test_a_damaged_file_is_reported_not_silently_replaced():
    config.FB_INBOX_PATH.parent.mkdir(parents=True, exist_ok=True)
    for content in ("not json", "[]"):
        config.FB_INBOX_PATH.write_text(content, encoding="utf-8")
        with pytest.raises(fb_inbox.DamagedInbox):
            fb_inbox.load()
        with pytest.raises(fb_inbox.DamagedInbox):
            fb_inbox.record(fb_inbox.parse(envelope([comment()]), PAGE))
        assert config.FB_INBOX_PATH.read_text() == content


def test_hand_edited_junk_items_are_skipped_when_reading():
    good = {"id": "fabcdef01", "kind": "comment", "status": "new", "ext_id": "a"}
    bad = [None, 5, {"id": "nope", "kind": "comment", "status": "new"}, {**good, "id": "fabcdef02", "kind": "reel"},
           {**good, "id": "fabcdef03", "status": "archived"}]
    config.FB_INBOX_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.FB_INBOX_PATH.write_text(json.dumps({"items": [good, *bad], "last_delivery_at": 5}))
    assert fb_inbox.load() == [good] and fb_inbox.last_delivery() is None


# ---------------------------------------------------------------- lead-form answers and names

def lead_answers(**fields):
    return {"created_time": "2026-09-22T01:00:00+0000",
            "fields": {"full_name": "Fatima Noor", "phone_number": "+971551234567", "email": "F@Example.com", **fields}}


def test_fetching_a_lead_forms_answers_fills_in_the_name_and_marks_it_ready(monkeypatch):
    (form,) = received(leadgen())
    asked = []
    monkeypatch.setattr(facebook_poster, "get_lead", lambda lead_id: (asked.append(lead_id), lead_answers(Budget="45,000"))[1])
    item = fb_inbox.fetch_details(form["id"])
    assert asked == ["444455556666"] and item["needs_details"] is False and item["from_name"] == "Fatima Noor"
    assert item["fields"]["budget"] == "45,000"                       # question names are lower-cased
    assert fb_inbox.load()[0]["fields"]["email"] == "F@Example.com"


def test_lead_form_answers_are_cleaned_and_capped(monkeypatch):
    (form,) = received(leadgen())
    many = {f"question {n}": "a" * 1000 for n in range(60)}
    monkeypatch.setattr(facebook_poster, "get_lead", lambda lead_id: {"fields": {"full_name": "X\x00", **many}})
    item = fb_inbox.fetch_details(form["id"])
    assert len(item["fields"]) == fb_inbox.FIELDS_MAX and all(len(v) <= fb_inbox.FIELD_MAX for v in item["fields"].values())
    assert item["from_name"] == "X"


def test_fetching_says_why_when_facebook_will_not_give_the_answers(monkeypatch):
    (form,) = received(leadgen())

    def refuse(lead_id):
        raise facebook_poster.GraphError("Permission denied (code 200)")
    real = facebook_poster.get_lead
    monkeypatch.setattr(facebook_poster, "get_lead", refuse)
    with pytest.raises(fb_inbox.InboxError, match="wouldn't give the lead's answers yet: Permission denied"):
        fb_inbox.fetch_details(form["id"])
    assert fb_inbox.load()[0]["needs_details"] is True
    monkeypatch.setattr(facebook_poster, "get_lead", real)
    with pytest.raises(fb_inbox.InboxError, match="Missing required environment variable"):
        fb_inbox.fetch_details(form["id"])                              # no Page token in this environment


def test_only_lead_forms_have_answers_to_fetch_and_the_item_must_exist():
    (item,) = received(comment())
    with pytest.raises(fb_inbox.InboxError, match="Only lead forms"):
        fb_inbox.fetch_details(item["id"])
    with pytest.raises(fb_inbox.InboxError, match="no longer in the inbox"):
        fb_inbox.fetch_details("f0000000a")


def test_enriching_fetches_answers_and_names_a_few_senders_and_never_raises(monkeypatch):
    form, *messages = received(leadgen(), messaging=[message(f"m{n}", sender=f"50{n}") for n in range(7)])
    names = {}

    def sender_name(psid):
        names[psid] = True
        if psid == "501":
            raise facebook_poster.GraphError("no permission")
        return "" if psid == "502" else f"Person {psid}"
    monkeypatch.setattr(facebook_poster, "get_lead", lambda lead_id: lead_answers())
    monkeypatch.setattr(facebook_poster, "get_sender_name", sender_name)
    fb_inbox.enrich([form, *messages])
    by_ext = {i["ext_id"]: i for i in fb_inbox.load()}
    assert by_ext["444455556666"]["needs_details"] is False
    assert len(names) == fb_inbox.NAME_LOOKUPS                                           # the rest wait for later
    assert by_ext["m0"]["from_name"] == "Person 500" and by_ext["m1"]["from_name"] == "" and by_ext["m2"]["from_name"] == ""
    assert by_ext["m3"]["from_name"] == "Person 503" and by_ext["m5"]["from_name"] == ""


def test_enriching_survives_every_kind_of_failure(monkeypatch):
    form, msg = received(leadgen(), messaging=[message()])
    monkeypatch.setattr(facebook_poster, "get_lead", lambda lead_id: 1 / 0)
    monkeypatch.setattr(facebook_poster, "get_sender_name", lambda psid: 1 / 0)
    fb_inbox.enrich([form, msg])
    assert [i["needs_details"] for i in fb_inbox.load() if i["kind"] == "leadform"] == [True]


def test_a_name_that_is_already_known_is_not_overwritten_by_a_lookup(monkeypatch):
    (msg,) = received(messaging=[message()])
    fb_inbox._set_name(msg["id"], "Typed name")
    fb_inbox._set_name(msg["id"], "Other")
    assert fb_inbox.load()[0]["from_name"] == "Typed name"


# ---------------------------------------------------------------- adding as a lead

def only_lead():
    (lead,) = leads.load()
    return lead


def test_a_comment_becomes_a_lead_credited_to_the_post_that_brought_it(queue_file):
    log_post("tip-1", "111_222")
    (item,) = received(comment())
    lead, created = fb_inbox.add_as_lead(item["id"])
    assert created is True
    assert (lead["name"], lead["source"], lead["post_id"], lead["stage"]) == ("Ahmed Ali", "facebook_post", "tip-1", "new")
    assert lead["details"] == 'Commented on a post: "Is this still available?"' and lead["phone"] == ""
    assert lead["language"] == "" and lead["interest"] == "rent"
    stored = fb_inbox.load()[0]
    assert stored["status"] == "added" and stored["lead_id"] == lead["id"] and stored["handled_at"]


def test_an_arabic_comment_marks_the_lead_as_arabic_speaking():
    (item,) = received(comment(text="هل الشقة متاحة؟"))
    assert fb_inbox.add_as_lead(item["id"])[0]["language"] == "ar"


def test_a_message_becomes_a_facebook_message_lead():
    (item,) = received(messaging=[message()])
    fb_inbox._set_name(item["id"], "Omar K")
    lead, _ = fb_inbox.add_as_lead(item["id"])
    assert (lead["name"], lead["source"], lead["post_id"]) == ("Omar K", "facebook_message", "")
    assert lead["details"] == 'Messaged the Page: "Do you have a studio to rent?"'


def test_a_person_with_no_name_is_still_added():
    (msg,) = received(messaging=[message()])
    assert fb_inbox.add_as_lead(msg["id"])[0]["name"] == "Facebook user"


def test_a_lead_form_becomes_a_lead_with_its_phone_email_and_other_answers(monkeypatch):
    (form,) = received(leadgen())
    monkeypatch.setattr(facebook_poster, "get_lead", lambda i: lead_answers(preferred_area="Al Rashidiya", budget="45,000"))
    fb_inbox.fetch_details(form["id"])
    lead, created = fb_inbox.add_as_lead(form["id"])
    assert created
    assert (lead["name"], lead["phone"], lead["email"], lead["source"]) == (
        "Fatima Noor", "+971551234567", "f@example.com", "facebook_lead_form")
    assert lead["details"] == "preferred area: Al Rashidiya\nbudget: 45,000"


def test_a_lead_form_without_its_answers_cannot_be_added_yet():
    (form,) = received(leadgen())
    with pytest.raises(fb_inbox.InboxError, match="answers haven't been fetched yet"):
        fb_inbox.add_as_lead(form["id"])
    assert leads.load() == [] and fb_inbox.load()[0]["status"] == "new"


def test_a_phone_or_email_that_does_not_validate_is_kept_in_the_details_not_lost(monkeypatch):
    (form,) = received(leadgen())
    monkeypatch.setattr(facebook_poster, "get_lead", lambda i: lead_answers(phone_number="call after 5", email="not-an-email"))
    fb_inbox.fetch_details(form["id"])
    lead, _ = fb_inbox.add_as_lead(form["id"])
    assert lead["phone"] == "" and lead["email"] == ""
    assert "Phone given: call after 5" in lead["details"] and "Email given: not-an-email" in lead["details"]


def test_someone_who_is_already_a_lead_by_phone_gets_a_note_not_a_second_lead(monkeypatch):
    existing = leads.add_lead({"name": "Fatima", "phone": "0551234567", "source": "call"})
    (form,) = received(leadgen())
    monkeypatch.setattr(facebook_poster, "get_lead", lambda i: lead_answers(preferred_area="Ajman"))
    fb_inbox.fetch_details(form["id"])
    lead, created = fb_inbox.add_as_lead(form["id"])
    assert created is False and lead["id"] == existing["id"] and len(leads.load()) == 1
    assert only_lead()["history"][-1]["text"] == "Also on Facebook (lead form)."
    assert fb_inbox.load()[0]["status"] == "added" and fb_inbox.load()[0]["lead_id"] == existing["id"]


def test_the_same_facebook_user_writing_twice_stays_one_lead_with_a_note_each_time():
    first, second, third = received(comment("c1", text="Price?"), comment("c2", text="Is it furnished?"),
                                    comment("c3", sender="10", name="Someone Else", text="Hi"))
    lead_a, made_a = fb_inbox.add_as_lead(first["id"])
    lead_b, made_b = fb_inbox.add_as_lead(second["id"])
    lead_c, made_c = fb_inbox.add_as_lead(third["id"])
    assert (made_a, made_b, made_c) == (True, False, True) and lead_a["id"] == lead_b["id"] != lead_c["id"]
    notes = [e["text"] for e in leads.get(lead_a["id"])["history"] if e["kind"] == "note"]
    assert notes == ['Also on Facebook (comment): "Is it furnished?"']
    assert len(leads.load()) == 2


def test_adding_twice_does_not_make_a_second_lead():
    (item,) = received(comment())
    first, made = fb_inbox.add_as_lead(item["id"])
    again, made_again = fb_inbox.add_as_lead(item["id"])
    assert made and not made_again and again["id"] == first["id"] and len(leads.load()) == 1


def test_if_the_lead_was_deleted_the_item_can_be_added_again():
    (item,) = received(comment())
    first, _ = fb_inbox.add_as_lead(item["id"])
    leads.delete_lead(first["id"])
    second, made = fb_inbox.add_as_lead(item["id"])
    assert made and second["id"] != first["id"] and len(leads.load()) == 1


def test_a_comment_whose_post_is_logged_later_still_credits_the_post_when_added():
    (item,) = received(comment())
    assert item["post_item"] == ""
    log_post("tip-9", "111_222")
    assert fb_inbox.add_as_lead(item["id"])[0]["post_id"] == "tip-9"


def test_very_long_text_is_shortened_to_fit_a_lead_rather_than_refused():
    (item,) = received(comment(text="word " * 400, name="N" * 200))
    lead, _ = fb_inbox.add_as_lead(item["id"])
    assert len(lead["details"]) <= leads.DETAILS_MAX and len(lead["name"]) <= leads.NAME_MAX


def test_the_lead_limit_is_reported_not_swallowed(monkeypatch):
    monkeypatch.setattr(leads, "MAX_LEADS", 0)
    (item,) = received(comment())
    with pytest.raises(fb_inbox.InboxError, match="up to 0 leads"):
        fb_inbox.add_as_lead(item["id"])
    assert fb_inbox.load()[0]["status"] == "new"


def test_adding_an_unknown_item_says_so():
    with pytest.raises(fb_inbox.InboxError, match="no longer in the inbox"):
        fb_inbox.add_as_lead("f0000000a")


# ---------------------------------------------------------------- dismissing and counting

def test_dismissing_only_touches_new_items_and_reports_how_many():
    a, b = received(comment("c1"), comment("c2", sender="10"))
    fb_inbox.add_as_lead(b["id"])
    assert fb_inbox.dismiss([a["id"], b["id"], "f0000000a"]) == 1
    assert {i["ext_id"]: i["status"] for i in fb_inbox.load()} == {"c1": "dismissed", "c2": "added"}
    assert fb_inbox.dismiss([a["id"]]) == 0


def test_dismiss_all_new_comments_leaves_messages_and_lead_forms(monkeypatch):
    received(comment("c1"), comment("c2", sender="10"), leadgen(), messaging=[message()])
    assert fb_inbox.dismiss_new_comments() == 2
    assert {i["kind"]: i["status"] for i in fb_inbox.load() if i["kind"] != "comment"} == {
        "leadform": "new", "message": "new"}
    assert fb_inbox.dismiss_new_comments() == 0


def test_a_dismissed_item_can_be_put_back():
    (item,) = received(comment())
    fb_inbox.dismiss([item["id"]])
    fb_inbox.reopen(item["id"])
    stored = fb_inbox.load()[0]
    assert stored["status"] == "new" and "handled_at" not in stored
    with pytest.raises(fb_inbox.InboxError, match="Only dismissed items"):
        fb_inbox.reopen(item["id"])


def test_counts_and_listing_follow_status_and_kind_newest_first():
    a, b, c, d = received(comment("c1"), comment("c2", sender="10"), leadgen(), messaging=[message()])
    fb_inbox.dismiss([a["id"]])
    fb_inbox.add_as_lead(b["id"])
    counts = fb_inbox.counts()
    assert counts == {"new": 2, "added": 1, "dismissed": 1, "new_by_kind": {"comment": 0, "message": 1, "leadform": 1}}
    items = fb_inbox.load()
    assert [i["kind"] for i in fb_inbox.listing(items, "new")] == ["message", "leadform"]
    assert [i["kind"] for i in fb_inbox.listing(items, "new", "leadform")] == ["leadform"]
    assert [i["ext_id"] for i in fb_inbox.listing(items, "dismissed")] == ["c1"]
    assert (c["kind"], d["kind"]) == ("leadform", "message")
    assert fb_inbox.counts([]) == {"new": 0, "added": 0, "dismissed": 0,
                                   "new_by_kind": {"comment": 0, "message": 0, "leadform": 0}}
