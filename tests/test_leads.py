"""The marketing CRM data layer (leads.py): validation, the pipeline, follow-ups, import and the counts."""
import json
from datetime import date, datetime, timedelta

import pytest

import config
import leads
import store

D = date(2026, 9, 21)  # a fixed "today" for the follow-up rules


def lead(name="Ahmed", **extra):
    return leads.add_lead({"name": name, **extra})


# ---------------------------------------------------------------- phone numbers, emails, dates

@pytest.mark.parametrize("given, expected", [
    ("", ""), (None, ""), ("   ", ""),
    ("+971 55 187 2442", "+971551872442"),
    ("+971-55-187-2442", "+971551872442"),
    ("(+971) 55 187 2442", "+971551872442"),
    ("055 187 2442", "+971551872442"),        # a UAE mobile written locally
    ("0551872442", "+971551872442"),
    ("551872442", "+971551872442"),           # without the leading 0
    ("00971551872442", "+971551872442"),
    ("971551872442", "+971551872442"),
    ("+44 7911 123456", "+447911123456"),      # other countries work with a +
    ("00447911123456", "+447911123456"),
])
def test_phone_numbers_are_normalised(given, expected):
    assert leads.normalize_phone(given) == expected


@pytest.mark.parametrize("bad", ["123", "abc", "+0551872442", "07911123456", "+971", "12345678901234567", "+1 (0)", "++971551872442x"])
def test_phone_numbers_that_cannot_be_right_are_refused(bad):
    with pytest.raises(ValueError, match="phone number"):
        leads.normalize_phone(bad)


def test_emails():
    assert leads.clean_email("  Ahmed@Example.COM ") == "ahmed@example.com" and leads.clean_email("") == ""
    for bad in ("nope", "a@b", "a b@c.com", "<x@y.com>", "a@b.com,c@d.com", "x" * 120 + "@a.com"):
        with pytest.raises(ValueError, match="email"):
            leads.clean_email(bad)


def test_dates():
    assert leads.parse_date("2026-09-21") == "2026-09-21" and leads.parse_date("") == "" and leads.parse_date(None) == ""
    for bad in ("21/09/2026", "2026-13-01", "2026-02-30", "tomorrow"):
        with pytest.raises(ValueError, match="real date"):
            leads.parse_date(bad)


# ---------------------------------------------------------------- fields

def test_fields_are_cleaned_and_defaulted():
    clean = leads.clean_fields({"name": "  Ahmed \t Al   Rashid \n", "phone": "0551872442", "details": "  2BR \r\n\r\n\r\n\r\n near the sea  "})
    assert clean["name"] == "Ahmed Al Rashid" and clean["phone"] == "+971551872442"
    assert clean["details"] == "2BR\n\n near the sea"      # blank runs collapse, ends trimmed, newlines kept
    assert (clean["source"], clean["interest"], clean["language"], clean["consent"]) == ("other", "rent", "", False)
    assert clean["post_id"] == "" and clean["follow_up"] == "" and clean["email"] == ""


def test_control_characters_are_removed():
    assert leads.clean_fields({"name": "A\x00B\x07\x1bC", "details": "x\x00y"})["name"] == "A B C"
    assert leads.clean_fields({"name": "A", "details": "x\x00y\x07"})["details"] == "xy"


@pytest.mark.parametrize("fields, message", [
    ({"name": ""}, "Give the lead a name"), ({"name": "   "}, "Give the lead a name"),
    ({"name": "x" * 81}, "80 characters"),
    ({"name": "A", "source": "tv"}, "source"), ({"name": "A", "interest": "nope"}, "interest"),
    ({"name": "A", "language": "fr"}, "language"), ({"name": "A", "details": "d" * 501}, "500 characters"),
    ({"name": "A", "post_id": "../etc"}, "post isn't valid"), ({"name": "A", "follow_up": "soon"}, "real date"),
])
def test_bad_fields_are_refused(fields, message):
    with pytest.raises(ValueError, match=message):
        leads.clean_fields(fields)


@pytest.mark.parametrize("value, expected", [(True, True), ("on", True), ("1", True), ("YES", True), ("true", True),
                                             (False, False), ("", False), ("off", False), (None, False), ("0", False)])
def test_consent_understands_checkboxes_and_spreadsheet_cells(value, expected):
    assert leads.clean_fields({"name": "A", "consent": value})["consent"] is expected


# ---------------------------------------------------------------- adding

def test_a_new_lead_is_saved_with_a_history_and_starts_in_new():
    saved = lead("أحمد", phone="055 187 2442", source="facebook_post", post_id="tip-002", interest="owner", consent="on")
    assert store.ID_PATTERN.match(saved["id"]) and saved["stage"] == "new" and saved["lost_reason"] == ""
    assert saved["history"] == [{"at": saved["created_at"], "kind": "created", "text": "Added from Facebook post"}]
    on_disk = json.loads(config.LEADS_PATH.read_text(encoding="utf-8"))["leads"][0]
    assert on_disk["name"] == "أحمد" and on_disk["post_id"] == "tip-002"       # Arabic is stored as itself
    assert "أحمد" in config.LEADS_PATH.read_text(encoding="utf-8")
    assert leads.get(saved["id"])["phone"] == "+971551872442"


def test_the_same_phone_number_cannot_be_added_twice():
    first = lead("Ahmed", phone="0551872442")
    with pytest.raises(leads.DuplicateLead) as duplicate:
        lead("Someone else", phone="+971 55 187 2442")
    assert duplicate.value.lead_id == first["id"] and "Ahmed is already in your leads" in str(duplicate.value)
    assert len(leads.load()) == 1


def test_the_same_email_is_the_same_person_on_add_edit_and_import():
    first = lead("Ahmed", email="A@x.com")
    with pytest.raises(leads.DuplicateLead) as duplicate:
        lead("Someone else", email="a@X.com")
    assert duplicate.value.lead_id == first["id"] and "that email address" in str(duplicate.value)
    other = lead("Other", email="o@x.com")
    with pytest.raises(leads.DuplicateLead, match="email address"):
        leads.update_lead(other["id"], {"name": "Other", "email": "a@x.com"})
    assert leads.update_lead(first["id"], {"name": "Ahmed", "email": "a@x.com"})["email"] == "a@x.com"   # its own is fine
    result = leads.import_rows([{"name": "Copy", "email": "A@X.COM"}, {"name": "New", "email": "n@x.com"}])
    assert result == {"added": 1, "skipped": [(2, "already a lead: Ahmed")]}


def test_leads_without_a_phone_can_share_a_blank():
    lead("Messenger one")
    lead("Messenger two")
    assert len(leads.load()) == 2


def test_the_list_has_a_size_limit(monkeypatch):
    monkeypatch.setattr(leads, "MAX_LEADS", 2)
    lead("A")
    lead("B")
    with pytest.raises(ValueError, match="up to 2 leads"):
        lead("C")


def test_a_bad_lead_saves_nothing():
    with pytest.raises(ValueError):
        lead("A", phone="123")
    assert not config.LEADS_PATH.exists()


# ---------------------------------------------------------------- editing

def test_editing_keeps_the_stage_and_history_and_says_so():
    saved = lead("Ahmed", phone="0551872442")
    leads.set_stage(saved["id"], "viewing")
    edited = leads.update_lead(saved["id"], {"name": "Ahmed Ali", "phone": "0551872442", "source": "portal"})
    assert edited["name"] == "Ahmed Ali" and edited["source"] == "portal" and edited["stage"] == "viewing"
    assert [e["kind"] for e in edited["history"]] == ["created", "stage", "edit"]


def test_saving_without_changes_adds_no_history():
    saved = lead("Ahmed", phone="0551872442")
    again = leads.update_lead(saved["id"], {"name": "Ahmed", "phone": "+971551872442"})
    assert len(again["history"]) == 1


def test_editing_cannot_steal_another_leads_phone_but_may_keep_its_own():
    a, b = lead("A", phone="0551872442"), lead("B", phone="0501112222")
    with pytest.raises(leads.DuplicateLead):
        leads.update_lead(b["id"], {"name": "B", "phone": "0551872442"})
    assert leads.update_lead(a["id"], {"name": "A", "phone": "0551872442"})["phone"] == "+971551872442"
    with pytest.raises(leads.NoSuchLead):
        leads.update_lead("nope", {"name": "x"})


def test_a_closed_lead_keeps_no_follow_up_even_if_the_form_sends_one():
    saved = lead("A")
    leads.set_stage(saved["id"], "won")
    assert leads.update_lead(saved["id"], {"name": "A", "follow_up": "2026-10-01"})["follow_up"] == ""


# ---------------------------------------------------------------- the pipeline

def test_moving_through_the_stages_is_logged():
    saved = lead("A", follow_up="2026-09-25")
    moved = leads.set_stage(saved["id"], "contacted")
    assert moved["stage"] == "contacted" and moved["follow_up"] == "2026-09-25"
    assert moved["history"][-1]["kind"] == "stage" and moved["history"][-1]["text"] == "New to Contacted"


def test_setting_the_same_stage_again_is_a_no_op():
    saved = lead("A")
    leads.set_stage(saved["id"], "contacted")
    assert len(leads.set_stage(saved["id"], "contacted")["history"]) == 2


def test_losing_a_lead_needs_one_of_the_listed_reasons_and_closing_clears_the_follow_up():
    saved = lead("A", follow_up="2026-09-25")
    for reason in ("", "just because", None):
        with pytest.raises(ValueError, match="why it was lost"):
            leads.set_stage(saved["id"], "lost", reason)
    lost = leads.set_stage(saved["id"], "lost", "Budget too low")
    assert lost["stage"] == "lost" and lost["lost_reason"] == "Budget too low" and lost["follow_up"] == ""
    assert lost["history"][-1]["text"] == "New to Lost: Budget too low"
    won = lead("B", follow_up="2026-09-25")
    assert leads.set_stage(won["id"], "won")["follow_up"] == ""


def test_reopening_a_lost_lead_forgets_the_reason():
    saved = lead("A")
    leads.set_stage(saved["id"], "lost", "No response")
    reopened = leads.set_stage(saved["id"], "contacted")
    assert reopened["stage"] == "contacted" and reopened["lost_reason"] == ""


def test_an_unknown_stage_or_lead_is_refused():
    saved = lead("A")
    with pytest.raises(ValueError, match="stage"):
        leads.set_stage(saved["id"], "sold")
    with pytest.raises(leads.NoSuchLead):
        leads.set_stage("nope", "won")


def test_advance_walks_the_pipeline_in_order_then_stops():
    saved = lead("A")
    seen = []
    while leads.next_stage(leads.get(saved["id"])) is not None:
        seen.append(leads.advance(saved["id"])["stage"])
    assert seen == ["contacted", "viewing", "negotiating", "won"]
    with pytest.raises(ValueError, match="already closed"):
        leads.advance(saved["id"])
    lost = lead("B")
    leads.set_stage(lost["id"], "lost", "Other")
    assert leads.next_stage(leads.get(lost["id"])) is None


# ---------------------------------------------------------------- follow-ups and notes

def test_follow_ups_can_be_set_changed_and_cleared_with_a_trail():
    saved = lead("A")
    assert leads.set_follow_up(saved["id"], "2026-09-25")["follow_up"] == "2026-09-25"
    assert leads.set_follow_up(saved["id"], date(2026, 9, 30))["follow_up"] == "2026-09-30"
    cleared = leads.set_follow_up(saved["id"], "")
    assert cleared["follow_up"] == "" and [e["text"] for e in cleared["history"] if e["kind"] == "follow_up"] == [
        "Follow-up set for 2026-09-25", "Follow-up set for 2026-09-30", "Follow-up cleared"]
    assert len(leads.set_follow_up(saved["id"], None)["history"]) == len(cleared["history"])  # already clear: no noise
    with pytest.raises(ValueError, match="real date"):
        leads.set_follow_up(saved["id"], "later")


def test_a_closed_lead_cannot_be_given_a_follow_up():
    saved = lead("A")
    leads.set_stage(saved["id"], "won")
    with pytest.raises(ValueError, match="closed lead has no follow-up"):
        leads.set_follow_up(saved["id"], "2026-10-01")


def test_a_note_is_logged_and_needs_text():
    saved = lead("A")
    noted = leads.add_note(saved["id"], "note", "  Prefers a sea view \n and parking ")
    assert noted["history"][-1] == {"at": noted["history"][-1]["at"], "kind": "note", "text": "Prefers a sea view\n and parking"}
    assert noted["stage"] == "new"                       # a plain note never moves the lead
    for kind, text, message in (("note", "  ", "Write what happened"), ("letter", "x", "kind of note"),
                                ("note", "x" * 1001, "1000 characters")):
        with pytest.raises(ValueError, match=message):
            leads.add_note(saved["id"], kind, text)


@pytest.mark.parametrize("kind, start, expected", [
    ("call", "new", "contacted"), ("whatsapp", "new", "contacted"), ("email", "new", "contacted"),
    ("call", "contacted", "contacted"), ("call", "viewing", "viewing"), ("whatsapp", "negotiating", "negotiating"),
    ("viewing", "new", "viewing"), ("viewing", "contacted", "viewing"), ("viewing", "negotiating", "negotiating"),
    ("note", "new", "new"),
])
def test_logging_a_contact_moves_a_lead_only_forward_and_only_from_the_start(kind, start, expected):
    saved = lead("A")
    if start != "new":
        leads.set_stage(saved["id"], start)
    assert leads.add_note(saved["id"], kind, "spoke")["stage"] == expected


def test_a_contact_never_reopens_a_closed_lead():
    saved = lead("A")
    leads.set_stage(saved["id"], "won")
    assert leads.add_note(saved["id"], "call", "thanks call")["stage"] == "won"


def test_a_note_can_set_clear_or_leave_the_follow_up():
    saved = lead("A", follow_up="2026-09-25")
    assert leads.add_note(saved["id"], "note", "x")["follow_up"] == "2026-09-25"                       # left alone
    assert leads.add_note(saved["id"], "call", "x", follow_up="2026-10-02")["follow_up"] == "2026-10-02"  # set
    assert leads.add_note(saved["id"], "note", "x", follow_up="")["follow_up"] == ""                    # cleared
    closed = lead("B")
    leads.set_stage(closed["id"], "lost", "Other")
    assert leads.add_note(closed["id"], "note", "x", follow_up="2026-10-02")["follow_up"] == ""       # closed: ignored


def test_history_keeps_only_the_latest_events(monkeypatch):
    monkeypatch.setattr(leads, "MAX_HISTORY", 5)
    saved = lead("A")
    for n in range(8):
        leads.add_note(saved["id"], "note", f"note {n}")
    history = leads.get(saved["id"])["history"]
    assert len(history) == 5 and history[-1]["text"] == "note 7" and history[0]["text"] == "note 3"


def test_deleting_removes_everything_about_a_lead():
    keep, drop = lead("Keep", phone="0501112222"), lead("Drop", phone="0551872442")
    assert leads.delete_lead(drop["id"]) == "Drop"
    assert [item["id"] for item in leads.load()] == [keep["id"]]
    assert "Drop" not in config.LEADS_PATH.read_text() and "551872442" not in config.LEADS_PATH.read_text()
    with pytest.raises(leads.NoSuchLead):
        leads.delete_lead(drop["id"])
    lead("Again", phone="0551872442")  # the number is free to use again


# ---------------------------------------------------------------- reading the pipeline

def test_what_counts_as_open_due_and_needing_attention():
    contacted = {"stage": "contacted", "follow_up": "2026-09-21"}
    assert leads.is_open(contacted) and leads.is_due(contacted, D) and leads.needs_attention(contacted, D)
    assert not leads.is_due({"stage": "contacted", "follow_up": "2026-09-22"}, D)     # tomorrow is not due yet
    assert leads.is_due({"stage": "viewing", "follow_up": "2026-01-01"}, D)            # overdue counts
    assert not leads.is_due({"stage": "contacted"}, D)
    fresh = {"stage": "new"}
    assert leads.needs_attention(fresh, D) and not leads.is_due(fresh, D)              # unanswered = needs attention
    for closed in ("won", "lost"):
        done = {"stage": closed, "follow_up": "2026-01-01"}
        assert not leads.is_open(done) and not leads.is_due(done, D) and not leads.needs_attention(done, D)
    assert leads.is_open({}) and leads.needs_attention({}, D)                          # a record with no stage is new


@pytest.mark.parametrize("follow_up, stage, expected", [
    ("2026-09-18", "contacted", ("overdue", "Overdue by 3 days")), ("2026-09-20", "new", ("overdue", "Overdue by 1 day")),
    ("2026-09-21", "contacted", ("today", "Follow up today")), ("2026-09-22", "viewing", ("upcoming", "Follow up tomorrow")),
    ("2026-09-28", "viewing", ("upcoming", "Follow up in 7 days")), ("", "contacted", ("", "")),
    ("2026-09-18", "won", ("", "")), ("garbage", "contacted", ("", "")),
])
def test_the_follow_up_chip(follow_up, stage, expected):
    assert leads.follow_up_state({"stage": stage, "follow_up": follow_up}, D) == expected


def test_summary_counts():
    data = [{"stage": "new"}, {"stage": "new", "follow_up": "2026-09-01"}, {"stage": "contacted", "follow_up": "2026-09-21"},
            {"stage": "contacted", "follow_up": "2026-09-30"}, {"stage": "viewing"}, {"stage": "won"}, {"stage": "lost"},
            {"stage": "lost", "follow_up": "2026-01-01"}, {"stage": "mystery"}]
    counts = leads.summary(data, D)
    assert counts["by_stage"] == {"new": 3, "contacted": 2, "viewing": 1, "negotiating": 0, "won": 1, "lost": 2}  # mystery = new
    assert counts["total"] == 9 and counts["open"] == 6 and counts["won"] == 1 and counts["lost"] == 2
    assert counts["new"] == 3 and counts["due"] == 2
    assert counts["attention"] == 4   # three new + one contacted due today (the overdue new one is counted once)
    assert leads.summary([], D) == {"total": 0, "by_stage": {k: 0 for k in leads.STAGES}, "open": 0, "new": 0,
                                    "due": 0, "attention": 0, "won": 0, "lost": 0}


def test_attribution_by_source_and_by_post():
    data = [{"source": "facebook_post", "post_id": "tip-1", "stage": "won"}, {"source": "facebook_post", "post_id": "tip-1"},
            {"source": "facebook_post", "post_id": "tip-2", "stage": "won"}, {"source": "portal"}, {"source": "weird"},
            {"source": "portal", "stage": "won"}, {"post_id": "tip-3"}]
    sources = leads.by_source(data)
    assert [(r["key"], r["total"], r["won"]) for r in sources] == [("facebook_post", 3, 2), ("portal", 2, 1), ("other", 2, 0)]
    assert sources[0]["label"] == "Facebook post"
    posts = leads.by_post(data)
    assert [(r["post_id"], r["total"], r["won"]) for r in posts] == [("tip-1", 2, 1), ("tip-2", 1, 1), ("tip-3", 1, 0)]
    assert leads.by_source([]) == [] and leads.by_post([{"source": "portal"}]) == []


def test_last_contact_ignores_notes_and_stage_changes():
    saved = lead("A")
    assert leads.last_contact(saved) is None
    leads.add_note(saved["id"], "note", "just a note")
    assert leads.last_contact(leads.get(saved["id"])) is None
    leads.add_note(saved["id"], "call", "called")
    assert leads.last_contact(leads.get(saved["id"])) == leads.get(saved["id"])["history"][-2]["at"]


def test_filtering_and_searching():
    data = [
        {"id": "1", "name": "Ahmed Ali", "phone": "+971551872442", "email": "a@x.com", "details": "2BR Al Rashidiya",
         "stage": "new", "source": "portal", "post_id": "tip-1"},
        {"id": "2", "name": "Fatima", "phone": "+971501112222", "stage": "contacted", "source": "facebook_post",
         "follow_up": "2026-09-01"},
        {"id": "3", "name": "Omar", "stage": "won", "source": "portal", "post_id": "tip-1"},
    ]
    def ids(**kw):
        return [item["id"] for item in leads.filter_leads(data, on=D, **kw)]
    assert ids() == ["1", "2", "3"]
    assert ids(q="ahmed") == ["1"] and ids(q="AL RASHIDIYA") == ["1"] and ids(q="a@x.com") == ["1"]
    assert ids(q="551872442") == ["1"] and ids(q="055 187") == ["1"] and ids(q="+971 50 111") == ["2"]
    assert ids(q="12") == []                                    # too short to be a phone search, not in any text
    assert ids(stage="contacted") == ["2"] and ids(source="portal") == ["1", "3"] and ids(post="tip-1") == ["1", "3"]
    assert ids(attention=True) == ["1", "2"]                    # new, and due; the won one is not
    assert ids(source="portal", stage="won") == ["3"] and ids(q="nobody") == []


def test_sorting_puts_due_follow_ups_first_then_newest():
    data = [
        {"id": "old", "created_at": "2026-01-01T00:00:00+00:00", "stage": "new"},
        {"id": "new", "created_at": "2026-09-01T00:00:00+00:00", "stage": "new"},
        {"id": "due-late", "created_at": "2026-02-01T00:00:00+00:00", "stage": "contacted", "follow_up": "2026-09-20"},
        {"id": "due-early", "created_at": "2026-03-01T00:00:00+00:00", "stage": "contacted", "follow_up": "2026-09-01"},
        {"id": "later", "created_at": "2026-04-01T00:00:00+00:00", "stage": "contacted", "follow_up": "2026-12-01"},
    ]
    assert [item["id"] for item in leads.sort_leads(data, D)] == ["due-early", "due-late", "new", "later", "old"]


def test_the_whatsapp_link_greets_in_the_leads_language():
    english = leads.whatsapp_url({"name": "Ahmed Ali", "phone": "+971551872442", "language": "en"})
    assert english.startswith("https://wa.me/971551872442?text=") and "Hello%20Ahmed%2C" in english
    arabic = leads.whatsapp_url({"name": "أحمد علي", "phone": "+971551872442", "language": "ar"})
    assert "%D9%85%D8%B1%D8%AD%D8%A8%D9%8B%D8%A7%20%D8%A3%D8%AD%D9%85%D8%AF" in arabic and "Swiss%20Properties" in arabic
    assert leads.whatsapp_url({"name": "No phone"}) is None
    assert "<" not in leads.whatsapp_url({"name": "<b>x", "phone": "+971551872442"})  # the name is percent-encoded


# ---------------------------------------------------------------- import

def test_importing_rows_with_lenient_headers_and_values():
    result = leads.import_rows([
        {"Name": "Ahmed", "Phone": "0551872442", "Email": "A@X.com", "Source": "Property portal", "Interest": "Buy",
         "Language": "Arabic", "Details": "3BR", "Post": "tip-1", "Follow-up": "2026-10-01", "Consent": "yes", "Stage": "Contacted"},
        {"name": "Fatima", "source": "tv", "interest": "???"},                     # unknown values fall back
        {"name": "Omar", "stage": "won", "follow_up": "2026-10-01"},
    ])
    assert result == {"added": 3, "skipped": []}
    ahmed, fatima, omar = leads.load()
    assert (ahmed["source"], ahmed["interest"], ahmed["language"], ahmed["stage"]) == ("portal", "buy", "ar", "contacted")
    assert (ahmed["post_id"], ahmed["follow_up"], ahmed["consent"], ahmed["email"]) == ("tip-1", "2026-10-01", True, "a@x.com")
    assert (fatima["source"], fatima["interest"], fatima["stage"]) == ("other", "rent", "new")
    assert omar["stage"] == "won" and omar["follow_up"] == ""                        # closed: no follow-up


def test_import_skips_bad_rows_and_says_which_and_why():
    result = leads.import_rows([
        {"name": "Good", "phone": "0551872442"},
        {"name": "", "phone": "0501112222"},                                         # line 3
        {"name": "Bad phone", "phone": "12"},                                        # line 4
        {"name": "Same phone", "phone": "+971 55 187 2442"},                         # line 5: duplicate of line 2, in this file
        {"name": "Bad date", "follow_up": "soon"},                                   # line 6
        {"name": "Bad email", "email": "nope"},                                      # line 7
        {"name": "Fine too"},
    ])
    assert result["added"] == 2
    reasons = dict(result["skipped"])
    assert list(reasons) == [3, 4, 5, 6, 7]
    assert "Give the lead a name" in reasons[3] and "phone number" in reasons[4]
    assert reasons[5] == "already a lead: Good" and "real date" in reasons[6] and "email" in reasons[7]


def test_import_skips_numbers_that_are_already_leads():
    lead("Existing", phone="0551872442")
    result = leads.import_rows([{"name": "Copy", "phone": "0551872442"}])
    assert result == {"added": 0, "skipped": [(2, "already a lead: Existing")]} and len(leads.load()) == 1


def test_import_has_a_row_limit_and_writes_nothing_when_nothing_is_added(monkeypatch):
    with pytest.raises(ValueError, match="500 leads at a time"):
        leads.import_rows([{"name": f"L{n}"} for n in range(501)])
    assert leads.import_rows([{"name": ""}]) == {"added": 0, "skipped": [(2, "Give the lead a name.")]}
    assert not config.LEADS_PATH.exists()


# ---------------------------------------------------------------- the file

def test_a_corrupt_file_is_reported_not_overwritten():
    config.LEADS_PATH.parent.mkdir(parents=True)
    config.LEADS_PATH.write_text("{oops")
    for action in (leads.load, lambda: lead("A"), lambda: leads.get("x")):
        with pytest.raises(leads.LeadsError, match="not valid JSON"):
            action()
    assert config.LEADS_PATH.read_text() == "{oops"
    config.LEADS_PATH.write_text("[1, 2]")
    with pytest.raises(leads.LeadsError, match="expected an object"):
        leads.load()


def test_damaged_entries_are_ignored_and_a_missing_file_is_just_empty():
    assert leads.load() == []
    config.LEADS_PATH.parent.mkdir(parents=True)
    config.LEADS_PATH.write_text(json.dumps({"leads": [{"id": "l1", "name": "Ok"}, {"id": "bad id!"}, 5, {"name": "no id"}]}))
    assert [item["id"] for item in leads.load()] == ["l1"]


def test_the_file_is_git_ignored_because_it_holds_personal_details():
    from pathlib import Path
    ignored = (Path(__file__).resolve().parent.parent / ".gitignore").read_text().splitlines()
    assert "content/leads.json" in ignored


# ---------------------------------------------------------------- when a lead was won

def test_won_at_reads_the_move_to_won_from_the_history_and_is_none_for_anything_else():
    lead = leads.add_lead({"name": "Ahmed"}, now="2026-09-01T09:00:00+00:00")
    assert leads.won_at(lead) is None
    leads.set_stage(lead["id"], "contacted")
    won = leads.set_stage(lead["id"], "won")
    moved = [e for e in won["history"] if e["kind"] == "stage" and e["text"].endswith("to Won")]
    assert leads.won_at(won) == moved[-1]["at"] and leads.won_at(won) != won["created_at"]
    lost = leads.set_stage(leads.add_lead({"name": "Sara"})["id"], "lost", "No response")
    assert leads.won_at(lost) is None and leads.won_at({"stage": "junk"}) is None


def test_a_lead_added_already_won_counts_from_when_it_was_added_and_the_latest_win_counts():
    imported = {"stage": "won", "created_at": "2026-08-01T00:00:00+00:00", "history": [
        {"kind": "created", "at": "2026-08-01T00:00:00+00:00", "text": "Added from Other"}]}
    assert leads.won_at(imported) == "2026-08-01T00:00:00+00:00"
    reopened = {"stage": "won", "created_at": "2026-08-01T00:00:00+00:00", "history": [
        {"kind": "stage", "at": "2026-08-02T00:00:00+00:00", "text": "Viewing to Won"},
        {"kind": "stage", "at": "2026-08-03T00:00:00+00:00", "text": "Won to Viewing"},
        {"kind": "stage", "at": "2026-08-09T00:00:00+00:00", "text": "Viewing to Won"}]}
    assert leads.won_at(reopened) == "2026-08-09T00:00:00+00:00"
    assert leads.won_at({"stage": "won", "history": ["junk", None, {"kind": "stage"}]}) is None


# ---------------------------------------------------------------- when a lead was lost, and first contacted

def test_lost_at_reads_the_move_to_lost_including_its_reason_text():
    won = leads.set_stage(leads.add_lead({"name": "Ahmed"}, now="2026-09-01T09:00:00+00:00")["id"], "won")
    assert leads.lost_at(won) is None                                      # won, not lost
    lead = leads.add_lead({"name": "Sara"}, now="2026-09-01T09:00:00+00:00")
    lost = leads.set_stage(lead["id"], "lost", "No response")
    moved = [e for e in lost["history"] if e["kind"] == "stage" and e["text"].startswith("New to Lost")]
    assert len(moved) == 1 and moved[0]["text"] == "New to Lost: No response"
    assert leads.lost_at(lost) == moved[0]["at"] and leads.lost_at(lost) != lost["created_at"]
    assert leads.lost_at({"stage": "junk"}) is None


def test_a_lead_added_already_lost_counts_from_when_it_was_added_and_the_latest_loss_counts():
    imported = {"stage": "lost", "created_at": "2026-08-01T00:00:00+00:00", "history": [
        {"kind": "created", "at": "2026-08-01T00:00:00+00:00", "text": "Added from Other"}]}
    assert leads.lost_at(imported) == "2026-08-01T00:00:00+00:00"
    reopened = {"stage": "lost", "created_at": "2026-08-01T00:00:00+00:00", "history": [
        {"kind": "stage", "at": "2026-08-02T00:00:00+00:00", "text": "New to Lost: No response"},
        {"kind": "stage", "at": "2026-08-03T00:00:00+00:00", "text": "Lost to New"},
        {"kind": "stage", "at": "2026-08-09T00:00:00+00:00", "text": "New to Lost: Budget too low"}]}
    assert leads.lost_at(reopened) == "2026-08-09T00:00:00+00:00"


def test_first_contact_is_the_earliest_logged_touch_ignoring_notes_and_stage_changes():
    lead = leads.add_lead({"name": "Ahmed"})
    assert leads.first_contact_at(lead) is None
    leads.add_note(lead["id"], "note", "Looked them up")                   # not a contact
    leads.set_stage(lead["id"], "contacted")                               # not a contact either
    assert leads.first_contact_at(leads.get(lead["id"])) is None
    after_email = leads.add_note(lead["id"], "email", "Sent details")
    after_call = leads.add_note(lead["id"], "call", "Called back")         # later, but logged after email too
    first, latest = leads.first_contact_at(after_call), leads.last_contact(after_call)
    assert first == [e for e in after_email["history"] if e["kind"] == "email"][0]["at"]
    assert latest == [e for e in after_call["history"] if e["kind"] == "call"][-1]["at"]
    assert first != latest


# ---------------------------------------------------------------- response speed and time to close

def contacted_lead(name, created, contact_hours_later, kind="call"):
    """A lead created at `created` with one contact-kind history event logged `contact_hours_later` after that
    (negative to build a hand-edited, impossible history for the edge-case test)."""
    lead = leads.add_lead({"name": name}, now=created)
    at = (datetime.fromisoformat(created) + timedelta(hours=contact_hours_later)).isoformat()
    data = leads._read()
    found = next(row for row in data["leads"] if row["id"] == lead["id"])
    found["history"].append({"kind": kind, "at": at, "text": "Called"})
    leads._write(data)
    return leads.get(lead["id"])


def test_response_speed_with_nothing_logged():
    assert leads.response_speed([]) == {"median_hours": None, "contacted": 0, "waiting": 0}


def test_response_speed_counts_the_median_gap_and_who_is_still_waiting():
    contacted_lead("Ahmed", "2026-09-01T09:00:00+00:00", 1)                # 1 h
    contacted_lead("Sara", "2026-09-01T09:00:00+00:00", 5)                 # 5 h
    contacted_lead("Omar", "2026-09-01T09:00:00+00:00", 9)                 # 9 h
    leads.add_lead({"name": "Fatima"})                                     # open, never contacted: waiting
    lost = leads.set_stage(leads.add_lead({"name": "Layla"})["id"], "lost", "No response")   # closed, never contacted
    result = leads.response_speed(leads.load())
    assert result == {"median_hours": 5.0, "contacted": 3, "waiting": 1}
    assert leads.first_contact_at(lost) is None                            # confirms it really was never contacted


def test_a_contact_logged_before_the_lead_was_created_counts_as_neither_contacted_nor_waiting():
    weird = contacted_lead("Ahmed", "2026-09-01T09:00:00+00:00", -2)       # a hand-edited, impossible history
    assert leads.first_contact_at(weird) is not None                       # it does have a contact on record
    result = leads.response_speed([weird])
    assert result == {"median_hours": None, "contacted": 0, "waiting": 0}  # but the gap can't be trusted either way


def test_closing_speed_with_nothing_closed():
    leads.add_lead({"name": "Ahmed"})
    assert leads.closing_speed(leads.load()) == {"median_hours": None, "won": 0, "lost": 0}


def test_closing_speed_counts_won_and_lost_and_medians_only_the_readable_gaps():
    won = leads.add_lead({"name": "Ahmed"}, now="2026-09-01T00:00:00+00:00")
    leads.set_stage(won["id"], "won")                                      # closes ~immediately: a small, real gap
    lost = leads.add_lead({"name": "Sara"}, now="2026-09-01T00:00:00+00:00")
    leads.set_stage(lost["id"], "lost", "No response")
    leads.add_lead({"name": "Omar"})                                       # still open: not counted at all
    result = leads.closing_speed(leads.load())
    assert result["won"] == 1 and result["lost"] == 1 and result["median_hours"] is not None and result["median_hours"] >= 0


def test_a_meta_row_with_first_and_last_name_and_its_own_source():
    row = leads._from_meta({"first_name": "Sara", "last_name": "Khan", "phone_number": "p:0551872442",
                            "form_id": "9", "source": "website"})
    assert (row["name"], row["phone"], row["source"]) == ("Sara Khan", "0551872442", "website")


def test_a_row_that_is_not_from_meta_is_left_alone():
    row = {"name": "Omar", "phone": "p:1", "notes": "x"}
    assert leads._from_meta(row) is row
