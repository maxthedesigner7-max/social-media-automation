"""WhatsApp group sharing ("assisted": the dashboard keeps the list and the record, a person presses Send)."""
import html as htmllib
import re

import pytest
from PIL import Image

import config
import dashboard_app
import store
import whatsapp

INVITE = "https://chat.whatsapp.com/AbCdEfGhIjKlMn"
COPY = {"headline": "Ejari explained", "body": "b", "caption": "Register your contract.",
        "caption_ar": "سجّل عقدك.", "hashtags": ["ejari", "ajman"]}


@pytest.fixture
def client():
    dashboard_app.core._FAILED_LOGINS.clear()
    dashboard_app.app.config["TESTING"] = True
    return dashboard_app.app.test_client()


def csrf(client):
    client.get("/")
    with client.session_transaction() as s:
        return s["csrf"]


def post(client, url, **data):
    return client.post(url, data={"csrf_token": csrf(client), **data})


def notices(response):
    found = re.findall(r'data-notice>.*?<div class="notice-body">(.*?)</div>', response.get_data(as_text=True), re.S)
    return [htmllib.unescape(t) for t in found]


def poster_for(item_id):
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (8, 8), "white").save(config.OUTPUT_DIR / f"20260101-120000_{item_id}.png")


def ready_post(queue_file, item_id="tip-1", status="pending", **extra):
    """A post with saved copy and a poster on disk: the only kind that can be shared."""
    queue_file.write([{"id": item_id, "type": "tip", "status": status, "topic": "Ejari", "copy_override": COPY, **extra}])
    poster_for(item_id)


# ---------------------------------------------------------------- invite links

@pytest.mark.parametrize("given, expected", [
    ("", ""), ("   ", ""), (None, ""),
    (INVITE, INVITE),
    ("chat.whatsapp.com/AbCdEfGhIjKlMn", INVITE),                         # scheme is optional
    ("https://chat.whatsapp.com/AbCdEfGhIjKlMn?mode=ems_copy_c#x", INVITE),  # share-sheet tracking is dropped
    ("  https://CHAT.whatsapp.com/AbCdEfGhIjKlMn/  ", INVITE),
])
def test_invite_links_are_normalised(given, expected):
    assert whatsapp.clean_invite(given) == expected


@pytest.mark.parametrize("bad", [
    "https://evil.com/AbCdEfGhIjKlMn",
    "https://chat.whatsapp.com.evil.com/AbCdEfGhIjKlMn",
    "https://chat.whatsapp.com@evil.com/AbCdEfGhIjKlMn",
    "https://user@chat.whatsapp.com/AbCdEfGhIjKlMn",
    "https://chat.whatsapp.com:8443/AbCdEfGhIjKlMn",
    "http://chat.whatsapp.com/AbCdEfGhIjKlMn",
    "javascript:alert(1)",
    "https://chat.whatsapp.com/short",
    "https://chat.whatsapp.com/AbCd/EfGhIjKlMn",
    "https://chat.whatsapp.com/",
    "https://wa.me/971551872442",
    "not a link at all",
])
def test_anything_but_a_whatsapp_invite_is_refused(bad):
    with pytest.raises(ValueError, match="WhatsApp group invite link"):
        whatsapp.clean_invite(bad)


# ---------------------------------------------------------------- groups

def test_add_group_saves_a_clean_record_with_a_valid_id():
    group = whatsapp.add_group("  Ajman \t Tenants \n", INVITE, "ar", " weekly  tips ")
    assert group["name"] == "Ajman Tenants" and group["notes"] == "weekly tips" and group["language"] == "ar"
    assert group["invite"] == INVITE and store.ID_PATTERN.match(group["id"])
    assert whatsapp.load()["groups"] == [group]


def test_group_defaults_and_control_characters():
    group = whatsapp.add_group("A\x00B\x07")
    assert group["name"] == "A B" and group["language"] == "both" and group["invite"] == ""


@pytest.mark.parametrize("kwargs, message", [
    ({"name": ""}, "Give the group a name"),
    ({"name": "   "}, "Give the group a name"),
    ({"name": "x" * 81}, "80 characters"),
    ({"name": "ok", "language": "fr"}, "caption language"),
    ({"name": "ok", "notes": "n" * 201}, "200 characters"),
    ({"name": "ok", "invite": "https://evil.com/AbCdEfGhIjKlMn"}, "invite link"),
])
def test_add_group_validates(kwargs, message):
    with pytest.raises(ValueError, match=message):
        whatsapp.add_group(**kwargs)
    assert whatsapp.load()["groups"] == []


def test_group_names_are_unique_ignoring_case():
    whatsapp.add_group("Owners")
    with pytest.raises(ValueError, match="already have a group"):
        whatsapp.add_group("  OWNERS ")


def test_the_list_has_a_size_limit(monkeypatch):
    monkeypatch.setattr(whatsapp, "MAX_GROUPS", 2)
    whatsapp.add_group("One")
    whatsapp.add_group("Two")
    with pytest.raises(ValueError, match="up to 2 groups"):
        whatsapp.add_group("Three")


def test_update_group_changes_it_and_allows_keeping_its_own_name():
    group = whatsapp.add_group("Owners", language="en")
    other = whatsapp.add_group("Tenants")
    updated = whatsapp.update_group(group["id"], "Owners", INVITE, "both", "note")
    assert updated["invite"] == INVITE and updated["language"] == "both" and updated["notes"] == "note"
    with pytest.raises(ValueError, match="already have a group"):
        whatsapp.update_group(other["id"], "owners")
    with pytest.raises(whatsapp.NoSuchGroup):
        whatsapp.update_group("nope", "x")
    assert [g["name"] for g in whatsapp.load()["groups"]] == ["Owners", "Tenants"]


def test_deleting_a_group_forgets_what_was_sent_to_it_and_only_it():
    keep, drop = whatsapp.add_group("Keep"), whatsapp.add_group("Drop")
    whatsapp.mark_sent("tip-1", keep["id"])
    whatsapp.mark_sent("tip-1", drop["id"])
    assert whatsapp.delete_group(drop["id"]) == "Drop"
    data = whatsapp.load()
    assert [g["id"] for g in data["groups"]] == [keep["id"]]
    assert [s["group_id"] for s in data["sent"]] == [keep["id"]]
    with pytest.raises(whatsapp.NoSuchGroup):
        whatsapp.delete_group(drop["id"])


# ---------------------------------------------------------------- what was sent where

def test_marking_sent_is_idempotent_and_can_be_undone():
    group = whatsapp.add_group("Owners")
    whatsapp.mark_sent("tip-1", group["id"])
    whatsapp.mark_sent("tip-1", group["id"])
    sent = whatsapp.load()["sent"]
    assert len(sent) == 1 and sent[0]["item_id"] == "tip-1" and sent[0]["at"]
    whatsapp.mark_sent("tip-1", group["id"], sent=False)
    assert whatsapp.load()["sent"] == []
    with pytest.raises(whatsapp.NoSuchGroup):
        whatsapp.mark_sent("tip-1", "nope")


def test_send_records_are_capped_dropping_the_oldest(monkeypatch):
    monkeypatch.setattr(whatsapp, "MAX_SENT", 3)
    group = whatsapp.add_group("Owners")
    for n in range(5):
        whatsapp.mark_sent(f"tip-{n}", group["id"])
    assert [s["item_id"] for s in whatsapp.load()["sent"]] == ["tip-2", "tip-3", "tip-4"]


def test_summaries_of_what_was_sent():
    sent = [{"item_id": "a", "group_id": "g1", "at": "2026-01-01T10:00:00+00:00"},
            {"item_id": "b", "group_id": "g1", "at": "2026-02-01T10:00:00+00:00"},
            {"item_id": "a", "group_id": "g2", "at": "2026-01-05T10:00:00+00:00"}]
    assert whatsapp.last_sent_by_group(sent) == {"g1": "2026-02-01T10:00:00+00:00", "g2": "2026-01-05T10:00:00+00:00"}
    assert whatsapp.sent_for_item(sent, "a") == {"g1": "2026-01-01T10:00:00+00:00", "g2": "2026-01-05T10:00:00+00:00"}
    assert whatsapp.sent_counts(sent) == {"a": 2, "b": 1}


# ---------------------------------------------------------------- captions

def test_caption_language_per_group():
    both = whatsapp.caption_for(COPY, "both")
    assert both == "Register your contract.\n\nسجّل عقدك.\n\n#ejari #ajman"
    assert whatsapp.caption_for(COPY, "en") == "Register your contract.\n\n#ejari #ajman"
    assert whatsapp.caption_for(COPY, "ar") == "سجّل عقدك.\n\n#ejari #ajman"


def test_an_arabic_group_falls_back_to_english_when_there_is_no_arabic_caption():
    copy = {**COPY, "caption_ar": ""}
    assert whatsapp.caption_for(copy, "ar") == "Register your contract.\n\n#ejari #ajman"


# ---------------------------------------------------------------- the file

def test_a_corrupt_group_file_is_reported_not_swallowed_or_overwritten(client):
    config.WHATSAPP_PATH.parent.mkdir(parents=True)
    config.WHATSAPP_PATH.write_text("{oops")
    with pytest.raises(whatsapp.WhatsAppError, match="not valid JSON"):
        whatsapp.load()
    with pytest.raises(whatsapp.WhatsAppError):
        whatsapp.add_group("Owners")
    assert config.WHATSAPP_PATH.read_text() == "{oops"  # the user's file is left for them to fix
    response = client.get("/whatsapp")
    assert response.status_code == 500 and "not valid JSON" in response.get_data(as_text=True)


def test_malformed_entries_are_ignored():
    config.WHATSAPP_PATH.parent.mkdir(parents=True)
    config.WHATSAPP_PATH.write_text('{"groups": [{"id": "g1", "name": "Ok"}, {"id": "bad id!"}, 5, {"name": "no id"}], '
                                    '"sent": [{"item_id": "a", "group_id": "g1"}, {"item_id": "a"}, "x"]}')
    data = whatsapp.load()
    assert [g["id"] for g in data["groups"]] == ["g1"] and len(data["sent"]) == 1


# ---------------------------------------------------------------- the WhatsApp page

@pytest.mark.usefixtures("studio_design")
def test_page_explains_the_connection_and_starts_empty(client, queue_file):
    queue_file.write([])
    html = client.get("/whatsapp").get_data(as_text=True)
    assert "<h1>WhatsApp</h1>" in html and "assisted" in html and "No groups yet" in html
    assert re.search(r'href="https://web\.whatsapp\.com/" target="_blank" rel="noopener noreferrer"', html)
    assert "No posters to share yet" in html
    assert re.search(r'aria-current="page"><svg[^>]*>.*?</svg><span>WhatsApp</span>', html, re.S)


def test_adding_a_group_needs_the_security_token_and_a_same_site_request(client, queue_file):
    queue_file.write([])
    client.get("/")
    assert client.post("/whatsapp/groups/add", data={"name": "Owners"}).status_code == 403
    token = csrf(client)
    cross = client.post("/whatsapp/groups/add", data={"csrf_token": token, "name": "Owners"},
                        headers={"Origin": "https://evil.example"})
    assert cross.status_code == 403 and whatsapp.load()["groups"] == []


def test_adding_a_group_lists_it_with_its_caption_language_and_open_link(client, queue_file):
    queue_file.write([])
    response = post(client, "/whatsapp/groups/add", name="Ajman Tenants", invite=INVITE, language="ar", notes="Weekly")
    assert response.status_code == 302 and response.headers["Location"].endswith("/whatsapp#groups")
    page = client.get("/whatsapp")
    html = page.get_data(as_text=True)
    assert 'Added the group "Ajman Tenants".' in notices(page)[0]
    assert "Ajman Tenants" in html and "Weekly" in html and "Not sent yet" in html
    assert f'href="{INVITE}" target="_blank" rel="noopener noreferrer"' in html
    assert '<span class="badge">Arabic</span>' in html


def test_a_bad_group_shows_the_reason_and_keeps_what_was_typed(client, queue_file):
    queue_file.write([])
    response = post(client, "/whatsapp/groups/add", name="Owners", invite="https://evil.com/x", notes="keep me")
    html = response.get_data(as_text=True)
    assert response.status_code == 400 and "WhatsApp group invite link" in html
    assert 'value="Owners"' in html and 'value="https://evil.com/x"' in html and 'value="keep me"' in html
    assert whatsapp.load()["groups"] == []


def test_group_names_cannot_inject_markup(client, queue_file):
    queue_file.write([])
    post(client, "/whatsapp/groups/add", name='<script>alert(1)</script> "x"')
    html = client.get("/whatsapp").get_data(as_text=True)
    assert "<script>alert(1)" not in html and "&lt;script&gt;alert(1)" in html


def test_editing_a_group_prefills_the_form_and_saves(client, queue_file):
    queue_file.write([])
    group = whatsapp.add_group("Owners", INVITE, "en", "old")
    html = client.get(f"/whatsapp?edit={group['id']}").get_data(as_text=True)
    assert "Edit group" in html and 'value="Owners"' in html and f'value="{INVITE}"' in html and "Cancel" in html
    assert f'action="/whatsapp/groups/{group["id"]}/edit"' in html
    response = post(client, f"/whatsapp/groups/{group['id']}/edit", name="Owners UAE", invite="", language="both", notes="")
    assert response.status_code == 302
    saved = whatsapp.load()["groups"][0]
    assert saved["name"] == "Owners UAE" and saved["invite"] == "" and saved["language"] == "both"


def test_edit_errors_and_missing_groups(client, queue_file):
    queue_file.write([])
    group = whatsapp.add_group("Owners")
    bad = post(client, f"/whatsapp/groups/{group['id']}/edit", name="")
    assert bad.status_code == 400 and "Give the group a name" in bad.get_data(as_text=True)
    assert "Edit group" in bad.get_data(as_text=True)
    gone = post(client, "/whatsapp/groups/nope/edit", name="x")
    assert gone.status_code == 302
    assert "no longer in the list" in notices(client.get("/whatsapp"))[0]


def test_removing_a_group(client, queue_file):
    queue_file.write([])
    group = whatsapp.add_group("Owners")
    assert client.post(f"/whatsapp/groups/{group['id']}/delete").status_code == 403
    assert post(client, f"/whatsapp/groups/{group['id']}/delete").status_code == 302
    assert whatsapp.load()["groups"] == []
    assert 'Removed "Owners". Nothing was changed in WhatsApp itself.' in notices(client.get("/whatsapp"))[0]
    post(client, "/whatsapp/groups/nope/delete")
    assert "no longer in the list" in notices(client.get("/whatsapp"))[0]


@pytest.mark.usefixtures("studio_design")
def test_only_posters_that_are_ready_are_offered_pending_first(client, queue_file):
    copy = {"copy_override": COPY}
    queue_file.write([
        {"id": "posted-1", "type": "tip", "status": "posted", "topic": "Old", **copy},
        {"id": "pend-1", "type": "tip", "status": "pending", "topic": "Fresh", **copy},
        {"id": "nocopy", "type": "tip", "status": "pending", "topic": "No copy"},
        {"id": "noposter", "type": "tip", "status": "pending", "topic": "No poster", **copy},
        {"id": "vid-1", "type": "video", "status": "pending", "title": "Tour", **copy},
    ])
    for item_id in ("posted-1", "pend-1", "nocopy", "vid-1"):
        poster_for(item_id)
    group = whatsapp.add_group("Owners")
    whatsapp.mark_sent("pend-1", group["id"])
    html = client.get("/whatsapp").get_data(as_text=True)
    assert html.index("Fresh") < html.index("Old")
    assert "No copy" not in html and "No poster" not in html and "Tour" not in html
    assert "2 posters ready to share" in html and "1 group" in html
    assert '/whatsapp/send/pend-1"' in html


def test_the_queue_inspector_links_to_whatsapp_only_when_there_is_something_to_share(client, queue_file):
    ready_post(queue_file)
    assert 'href="/whatsapp/send/tip-1"' in client.get("/queue?item=tip-1").get_data(as_text=True)
    queue_file.write([{"id": "tip-1", "type": "tip", "status": "pending", "topic": "No copy yet"}])
    assert "/whatsapp/send/" not in client.get("/queue?item=tip-1").get_data(as_text=True)


# ---------------------------------------------------------------- sharing one poster

def test_send_page_gives_the_poster_the_captions_and_every_group(client, queue_file):
    ready_post(queue_file)
    whatsapp.add_group("Tenants", INVITE, "both")
    whatsapp.add_group("Owners", language="ar")
    html = client.get("/whatsapp/send/tip-1").get_data(as_text=True)
    assert 'data-copy-image="/posters/20260101-120000_tip-1.png"' in html and "download" in html
    assert 'id="cap-both"' in html and 'id="cap-ar"' in html and 'id="cap-en"' not in html
    assert 'dir="rtl" lang="ar"' in html
    assert "Register your contract.\n\nسجّل عقدك.\n\n#ejari #ajman" in htmllib.unescape(html)
    assert f'href="{INVITE}" target="_blank" rel="noopener noreferrer"' in html          # group with a link
    assert 'href="https://web.whatsapp.com/"' in html and "No invite link saved" in html  # group without one
    assert html.count("Mark as sent") == 2 and "Not sent yet" in html


def test_send_page_with_no_groups_yet_shows_the_combined_caption_and_a_way_to_add_one(client, queue_file):
    ready_post(queue_file)
    html = client.get("/whatsapp/send/tip-1").get_data(as_text=True)
    assert 'id="cap-both"' in html and "No groups yet" in html and "/whatsapp#group-form" in html


def test_marking_a_group_sent_and_undoing_it(client, queue_file):
    ready_post(queue_file)
    group = whatsapp.add_group("Owners")
    url = f"/whatsapp/send/tip-1/{group['id']}"
    assert client.post(url, data={"state": "sent"}).status_code == 403  # needs the token
    response = post(client, url, state="sent")
    assert response.status_code == 302 and response.headers["Location"].endswith(f"/whatsapp/send/tip-1#g-{group['id']}")
    html = client.get("/whatsapp/send/tip-1").get_data(as_text=True)
    assert "Sent just now" in html and "is-sent" in html and "Undo" in html and "Mark as sent" not in html
    assert whatsapp.load()["groups"][0]["id"] == group["id"] and len(whatsapp.load()["sent"]) == 1
    post(client, url, state="unsent")
    assert whatsapp.load()["sent"] == []
    assert "Mark as sent" in client.get("/whatsapp/send/tip-1").get_data(as_text=True)


@pytest.mark.usefixtures("studio_design")
def test_sent_marks_show_on_the_group_list_and_the_poster_list(client, queue_file):
    ready_post(queue_file)
    group = whatsapp.add_group("Owners")
    post(client, f"/whatsapp/send/tip-1/{group['id']}", state="sent")
    html = client.get("/whatsapp").get_data(as_text=True)
    assert "just now" in html and "1 group" in html and "Not sent yet" not in html


def test_marking_needs_a_real_post_and_a_real_group(client, queue_file):
    ready_post(queue_file)
    group = whatsapp.add_group("Owners")
    post(client, f"/whatsapp/send/ghost/{group['id']}", state="sent")
    assert "not in the queue" in notices(client.get("/whatsapp"))[0]
    response = post(client, "/whatsapp/send/tip-1/nope", state="sent")
    assert response.status_code == 302 and response.headers["Location"].endswith("/whatsapp/send/tip-1")
    assert "no longer in the list" in notices(client.get("/whatsapp/send/tip-1"))[0]
    assert whatsapp.load()["sent"] == []


def test_a_crafted_group_id_cannot_reach_the_redirect_header(client, queue_file):
    ready_post(queue_file)
    response = post(client, "/whatsapp/send/tip-1/nope%0d%0aSet-Cookie:x=1", state="sent")
    assert response.status_code == 302 and "Set-Cookie" not in response.headers["Location"]
    assert "\n" not in response.headers["Location"]


def test_a_post_that_is_not_ready_says_what_is_missing_instead_of_offering_groups(client, queue_file):
    queue_file.write([{"id": "tip-1", "type": "tip", "status": "pending", "topic": "No copy yet"},
                      {"id": "vid-1", "type": "video", "status": "pending", "title": "Tour"}])
    whatsapp.add_group("Owners")
    html = client.get("/whatsapp/send/tip-1").get_data(as_text=True)
    assert "needs a saved poster and caption" in html and "Mark as sent" not in html and "data-copy-image" not in html
    assert "Videos can't be shared" in client.get("/whatsapp/send/vid-1").get_data(as_text=True)


def test_an_unknown_post_goes_back_to_the_list(client, queue_file):
    queue_file.write([])
    response = client.get("/whatsapp/send/ghost")
    assert response.status_code == 302 and response.headers["Location"].endswith("/whatsapp")
    assert "not in the queue" in notices(client.get("/whatsapp"))[0]


def test_sharing_never_touches_the_queue_or_posts_anything(client, queue_file):
    ready_post(queue_file)
    before = queue_file.read()
    group = whatsapp.add_group("Owners")
    post(client, f"/whatsapp/send/tip-1/{group['id']}", state="sent")
    client.get("/whatsapp/send/tip-1")
    assert queue_file.read() == before  # the no-network guard in conftest would also fail any outbound request


def test_the_group_file_is_git_ignored_because_invite_links_grant_access():
    ignored = (dashboard_app.core.Path(dashboard_app.__file__).parent / ".gitignore").read_text()
    assert "content/whatsapp.json" in ignored.splitlines()
