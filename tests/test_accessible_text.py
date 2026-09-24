"""Text that reads right for everyone: Arabic marked as Arabic, posters described by what is on them, and slow
buttons that say they are working."""
import re

import pytest
from PIL import Image

import arabic
import config
import dashboard_app
import leads
import poster_generator
import store
from web.core import BUSY, busy_attrs, text_attrs

COPY = {"headline": "Ejari explained", "body": "What to register and when", "caption": "Register your contract.",
        "caption_ar": "سجّل عقدك في إيجاري.", "headline_ar": "شرح إيجاري", "body_ar": "ماذا تسجل ومتى",
        "hashtags": ["ejari"]}


@pytest.fixture
def client():
    dashboard_app.core._FAILED_LOGINS.clear()
    dashboard_app.app.config["TESTING"] = True
    return dashboard_app.app.test_client()


def page(client, path):
    return client.get(path).get_data(as_text=True)


def poster_for(item_id):
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (8, 8), "white").save(config.OUTPUT_DIR / f"20260101-120000_{item_id}.png")


# ---------------------------------------------------------------- Arabic marked as Arabic

@pytest.mark.parametrize("text, expected", [
    ("سجّل عقدك", True), ("أحمد Ali", True), ("Ahmed", False), ("Ahmed أ", False), ("", False), (None, False),
    ("AED 40,000 شقة", True), ("12345", False)])
def test_text_is_arabic_when_at_least_half_its_letters_are(text, expected):
    assert arabic.mostly_arabic(text) is expected


def test_text_attrs_always_let_the_browser_find_the_direction_and_name_arabic():
    assert text_attrs("Hello") == ' dir="auto"'
    assert text_attrs("مرحبا") == ' dir="auto" lang="ar"'
    assert text_attrs(None) == ' dir="auto"'


def test_the_inspector_shows_the_arabic_caption_that_goes_out_marked_as_arabic(client, queue_file, tip):
    queue_file.write([tip("tip-1", copy_override=COPY)])
    html = page(client, "/queue?item=tip-1")
    assert re.search(r'id="caption-text" [^>]*dir="auto">Register your contract\.</div>', html)
    assert re.search(r'id="caption-ar-text" [^>]*dir="rtl" lang="ar">سجّل عقدك في إيجاري\.</div>', html)
    assert "Copy<span class=\"sr-only\"> the caption</span>" in html              # two Copy buttons, told apart
    assert "Copy<span class=\"sr-only\"> the Arabic caption</span>" in html
    queue_file.write([tip("tip-1", copy_override={**COPY, "caption_ar": ""})])
    assert 'id="caption-ar-text"' not in page(client, "/queue?item=tip-1")           # nothing to show, no box


def test_arabic_names_titles_and_notes_are_marked_wherever_they_show(client, queue_file, tip):
    queue_file.write([tip("tip-1", topic="نصائح الإيجار")])
    lead = leads.add_lead({"name": "فاطمة", "details": "شقة في عجمان"})
    leads.add_note(lead["id"], "note", "اتصلت بها")
    queue = page(client, "/queue")
    assert '<h3 dir="auto" lang="ar">نصائح الإيجار</h3>' in queue
    board = page(client, "/leads")
    assert 'dir="auto" lang="ar">فاطمة</a>' in board and '<span dir="auto" lang="ar">شقة في عجمان</span>' in board
    detail = page(client, f"/leads/{lead['id']}")
    assert '<h1 dir="auto" lang="ar">فاطمة</h1>' in detail
    assert re.search(r'<span class="tl-text" dir="auto" lang="ar">[^<]*اتصلت بها', detail)
    assert 'id="lead-name" type="text" name="name"' in detail and 'dir="auto">' in detail   # typing Arabic works too


def test_english_text_gets_a_direction_but_no_arabic_language(client, queue_file, tip):
    queue_file.write([tip("tip-1", topic="Rent tips")])
    html = page(client, "/queue")
    assert '<h3 dir="auto">Rent tips</h3>' in html and 'lang="ar">Rent tips' not in html


# ---------------------------------------------------------------- posters described by what is on them

def test_a_text_poster_is_described_by_its_label_headline_and_supporting_line(monkeypatch):
    monkeypatch.setattr(poster_generator, "language_for", lambda item, copy=None: "en")
    found = poster_generator.describe({"id": "t", "type": "tip"}, COPY)
    assert found == {"text": "Poster: Property Tip. Ejari explained. What to register and when.", "lang": "en"}
    ended = poster_generator.describe({"id": "a", "type": "awareness"}, {**COPY, "headline": "Is it legal?"})
    assert ended["text"] == "Poster: Did You Know. Is it legal? What to register and when."   # no "?." pile-up


def test_an_arabic_poster_is_described_in_arabic_and_says_so(monkeypatch):
    monkeypatch.setattr(poster_generator, "language_for", lambda item, copy=None: "ar")
    found = poster_generator.describe({"id": "t", "type": "tip"}, COPY)
    assert found == {"text": "نصيحة عقارية. شرح إيجاري. ماذا تسجل ومتى.", "lang": "ar"}
    awareness = poster_generator.describe({"id": "a", "type": "awareness"}, COPY)
    assert awareness["text"].startswith("هل تعلم؟ ")                        # its own question mark, kept
    # The posting log's language wins: a poster drawn in English stays described in English.
    assert poster_generator.describe({"id": "t", "type": "tip"}, COPY, "en")["lang"] == "en"


def test_a_listing_poster_is_described_by_the_facts_printed_on_it():
    item = {"id": "l", "type": "listing", "price": "AED 45,000/year", "location": "Corniche, Ajman",
            "bedrooms": 2, "bathrooms": 2, "highlights": ["Sea view", "Covered parking"]}
    found = poster_generator.describe(item, {"headline": "2 Bedroom apartment"})
    assert found == {"text": "Poster: 2 Bedroom apartment. AED 45,000/year. Corniche, Ajman. 2 Bed, 2 Bath. "
                             "Sea view. Covered parking.", "lang": "en"}


def test_without_saved_copy_there_is_nothing_to_describe():
    assert poster_generator.describe({"id": "t", "type": "tip"}, None) == {"text": "", "lang": "en"}


def test_the_full_size_poster_says_what_is_on_it_and_a_cards_thumbnail_stays_quiet(client, queue_file, tip):
    queue_file.write([tip("tip-1", copy_override=COPY)])
    poster_for("tip-1")
    html = page(client, "/queue?item=tip-1")
    assert re.search(r'<img class="poster" [^>]*alt="Poster: Property Tip\. Ejari explained\. What to register and '
                     r'when\."', html)
    card = re.search(r'<a class="card-link".*?</a>', html, re.S).group(0)
    assert 'alt=""' in card and "Topic for tip-1" in card                    # the title beside it names the card
    assert 'alt="Poster: Property Tip.' in page(client, "/whatsapp/send/tip-1")


def test_an_arabic_poster_image_is_marked_as_arabic(client, queue_file, tip, monkeypatch):
    monkeypatch.setattr(poster_generator, "language_for", lambda item, copy=None: "ar")
    queue_file.write([tip("tip-1", copy_override=COPY)])
    poster_for("tip-1")
    assert re.search(r'<img class="poster" [^>]*alt="نصيحة عقارية\.[^"]*" lang="ar"', page(client, "/queue?item=tip-1"))


def test_a_posted_poster_is_described_from_its_post_in_the_language_it_was_drawn_in(client, queue_file, tip):
    queue_file.write([tip("tip-1", status="posted", copy_override=COPY)])
    poster_for("tip-1")
    store.append_log({"id": "tip-1", "type": "tip", "fb_post_id": "P_1", "caption": "Register your contract.",
                      "timestamp_utc": "2026-01-01T10:00:00+00:00",
                      "poster_path": str(config.OUTPUT_DIR / "20260101-120000_tip-1.png"), "poster_language": "ar"})
    html = page(client, "/history")
    assert re.search(r'alt="نصيحة عقارية\. شرح إيجاري\. ماذا تسجل ومتى\." lang="ar"', html)
    assert "Poster for tip-1" not in html


# ---------------------------------------------------------------- slow buttons say they are working

def test_busy_attrs_only_for_slow_actions():
    assert busy_attrs("run_live") == (' data-busy="Posting…" data-busy-note="Posting to Facebook and Instagram. '
                                      'This can take up to a minute."')
    assert busy_attrs("queue_delete") == ""
    assert all(label.endswith("…") and note.endswith(".") for label, note in BUSY.values())


def test_every_slow_button_says_it_is_working_and_quick_ones_do_not(client, queue_file, tip, monkeypatch):
    monkeypatch.setattr(config, "PMS_API_URL", "http://pms.invalid")
    monkeypatch.setattr(config, "PMS_API_KEY", "k")
    queue_file.write([tip("tip-1", copy_override=COPY)])
    poster_for("tip-1")
    home = page(client, "/")
    for action, label in (("/run/dry-run", "Running…"), ("/run/live", "Posting…"), ("/run/undo", "Deleting…"),
                          ("/run/sync-listings", "Syncing…")):
        form = re.search(rf'<form method="post" action="{action}".*?</form>', home, re.S)
        assert form and f'data-busy="{label}"' in form.group(0), action
    inspector = page(client, "/queue?item=tip-1")
    assert re.search(r'action="/queue/tip-1/post-now".*?data-busy="Posting…"', inspector, re.S)
    assert 'href="/queue/tip-1/preview"' in inspector                         # a page now: nothing to wait for
    delete = re.search(r'<form method="post" action="/queue/tip-1/delete".*?</form>', inspector, re.S).group(0)
    assert "data-busy" not in delete                                            # quick: nothing to wait for
    assert 'data-busy="Testing…"' in page(client, "/setup")
    assert 'data-busy="Drawing…"' in page(client, "/queue/tip-1/design")


def test_every_page_can_announce_that_it_is_working(client, queue_file):
    queue_file.write([])
    html = page(client, "/")
    assert '<p class="sr-only" role="status" data-busy-status></p>' in html
    assert re.search(r'<div class="busy-toast" data-busy-toast aria-hidden="true" hidden>', html)
