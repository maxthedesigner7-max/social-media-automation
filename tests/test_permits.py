"""Ad permits for property ads: the rules (permits.py), the queue pick, the poster footer and the captions."""
import importlib
from datetime import date, datetime, timezone

import pytest
from PIL import ImageChops

import permits
import poster_generator
import run_cycle
import store
import whatsapp

D = date(2026, 9, 21)
COPY = {"headline": "Two bedrooms in Al Rashidiya", "body": "b", "caption": "A lovely flat.", "caption_ar": "شقة جميلة.",
        "hashtags": ["ajman"]}


def ad(kind="listing", **extra):
    base = {"id": f"{kind}-1", "type": kind, "status": "pending", "title": "T", "price": "AED 40,000/year",
            "location": "Ajman", **extra}
    return base


def with_permit(kind="listing", expires="2999-01-01", number="AJ-2026/1234", **extra):
    return ad(kind, permit_number=number, permit_expires=expires, **extra)


# ---------------------------------------------------------------- the setting

def test_the_real_default_is_to_hold_back_ads_without_a_permit():
    assert importlib.import_module("permits").DEFAULT_RULE == "require"   # the safe default; conftest doesn't change it
    assert permits.rule() == "require" and permits.print_on_ads() is True


def test_the_rule_can_be_changed_and_junk_falls_back_to_the_safe_default():
    for value in ("warn", "off", "require"):
        store.set_setting("permit_rule", value)
        assert permits.rule() == value
    for junk in ("allow", "", None, 5, ["off"]):
        store.set_setting("permit_rule", junk)
        assert permits.rule() == "require", junk


def test_a_hand_edited_settings_file_with_odd_values_cannot_crash_a_page():
    """Settings are plain JSON a person can edit; a list or a number where text belongs must fall back, not raise."""
    for junk in (["off"], {"a": 1}, 5, True, None):
        store.set_setting("permit_rule", junk)
        store.set_setting("poster_style", junk)
        assert permits.rule() == "require" and poster_generator.style_mode() in poster_generator.STYLE_MODES


def test_printing_is_on_unless_switched_off():
    store.set_setting("permit_print", False)
    assert permits.print_on_ads() is False
    for other in (True, "no", None, 0):
        store.set_setting("permit_print", other)
        assert permits.print_on_ads() is True


# ---------------------------------------------------------------- input

@pytest.mark.parametrize("given, expected", [
    ("", ""), (None, ""), ("   ", ""), ("AJ-2026/1234", "AJ-2026/1234"), ("  12  345  ", "12 345"), ("A.b_c-1/2", "A.b_c-1/2"),
    ("ab", "ab"), ("x" * 40, "x" * 40),
])
def test_permit_numbers_are_tidied(given, expected):
    assert permits.clean_number(given) == expected


@pytest.mark.parametrize("bad", ["1", "-abc", "<script>", "12 34; drop", "x" * 41, "a​b", "ab#1", "ab\\cd"])
def test_permit_numbers_that_cannot_be_right_are_refused(bad):
    with pytest.raises(ValueError, match="permit number"):
        permits.clean_number(bad)


def test_expiry_dates():
    assert permits.clean_expiry("2026-12-31") == "2026-12-31" and permits.clean_expiry("") == "" and permits.clean_expiry(None) == ""
    for bad in ("31/12/2026", "2026-13-01", "soon"):
        with pytest.raises(ValueError, match="real date"):
            permits.clean_expiry(bad)


# ---------------------------------------------------------------- what a permit says

@pytest.mark.parametrize("kind", ["tip", "awareness", "video"])
def test_only_property_ads_are_ever_affected(kind):
    item = {"id": "x", "type": kind, "status": "pending", "topic": "t", "title": "t"}
    assert permits.status(item, D)["state"] == "not_needed" and permits.problem(item, D) is None
    assert permits.flag(item, D) is None and permits.number_to_print({**item, "permit_number": "AJ-1"}) == ""


@pytest.mark.parametrize("kind", ["listing", "promotion"])
def test_a_property_ad_without_a_number_is_missing_one(kind):
    for blank in ({}, {"permit_number": ""}, {"permit_number": "   "}, {"permit_number": None}):
        found = permits.status(ad(kind, **blank), D)
        assert found["applies"] and found["state"] == "missing" and found["message"] == "No ad permit number."


@pytest.mark.parametrize("expires, state, days, message", [
    ("2026-09-20", "expired", -1, "The permit expired on 2026-09-20."),
    ("2026-01-01", "expired", -263, "The permit expired on 2026-01-01."),
    ("2026-09-21", "expiring", 0, "The permit expires today (2026-09-21)."),
    ("2026-09-22", "expiring", 1, "The permit expires in 1 day (2026-09-22)."),
    ("2026-09-28", "expiring", 7, "The permit expires in 7 days (2026-09-28)."),
    ("2026-09-29", "valid", 8, "The permit is valid until 2026-09-29."),
    ("2999-01-01", "valid", None, "The permit is valid until 2999-01-01."),
    ("", "no_expiry", None, "The permit has no expiry date recorded."),
    ("garbage", "no_expiry", None, "The permit has no expiry date recorded."),
])
def test_a_permit_is_expired_expiring_valid_or_has_no_end_date(expires, state, days, message):
    found = permits.status(ad(permit_number="AJ-1", permit_expires=expires), D)
    assert (found["state"], found["message"]) == (state, message)
    if days is not None:
        assert found["days_left"] == days


def test_the_last_day_still_counts_as_valid():
    assert permits.problem(with_permit(expires="2026-09-21"), D) is None
    assert permits.problem(with_permit(expires="2026-09-20"), D) == "The permit expired on 2026-09-20."


def test_expiry_is_judged_in_uae_time_not_the_servers(monkeypatch):
    """21:00 UTC on 30 Sept is already 1 October in the UAE: a permit that ended on 30 Sept is over."""
    class NearMidnight(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 9, 30, 21, 0, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(permits, "datetime", NearMidnight)
    assert permits.today() == date(2026, 10, 1)
    assert permits.status(with_permit(expires="2026-09-30"))["state"] == "expired"
    assert permits.status(with_permit(expires="2026-10-01"))["state"] == "expiring"


def test_today_is_the_uae_date_whatever_this_computers_clock_says():
    from zoneinfo import ZoneInfo
    assert permits.today() == datetime.now(ZoneInfo("Asia/Dubai")).date()


# ---------------------------------------------------------------- the rule decides what is held back

@pytest.mark.parametrize("rule, blocks", [("require", True), ("warn", False), ("off", False)])
def test_only_the_require_rule_holds_an_ad_back(rule, blocks):
    store.set_setting("permit_rule", rule)
    missing, expired = ad(), with_permit(expires="2020-01-01")
    assert (permits.problem(missing, D) is not None) is blocks and (permits.eligible(missing) is not True) is blocks
    assert (permits.problem(expired, D) is not None) is blocks
    assert permits.problem(with_permit(), D) is None and permits.eligible(with_permit()) is True


def test_a_missing_expiry_or_a_soon_ending_permit_never_holds_an_ad_back():
    assert permits.problem(with_permit(expires=""), D) is None
    assert permits.problem(with_permit(expires="2026-09-22"), D) is None


def test_blocked_lists_pending_ads_only():
    queue = [ad("listing", id="a"), {**ad("promotion", id="b"), "status": "draft"}, {**ad("listing", id="c"), "status": "posted"},
             with_permit("listing", id="d"), {"id": "e", "type": "tip", "status": "pending", "topic": "t"}]
    assert [i["id"] for i in permits.blocked(queue, D)] == ["a"]
    store.set_setting("permit_rule", "warn")
    assert permits.blocked(queue, D) == []


def test_what_the_dashboard_flags():
    missing = permits.flag(ad(), D)
    assert missing == {"state": "missing", "message": "No ad permit number.", "blocked": True, "level": "danger"}
    expiring = permits.flag(with_permit(expires="2026-09-24"), D)
    assert (expiring["state"], expiring["level"], expiring["blocked"]) == ("expiring", "warning", False)
    assert permits.flag(with_permit(expires=""), D)["state"] == "no_expiry"
    assert permits.flag(with_permit(), D) is None and permits.flag({"type": "tip"}, D) is None
    store.set_setting("permit_rule", "warn")
    assert permits.flag(ad(), D) == {"state": "missing", "message": "No ad permit number.", "blocked": False, "level": "danger"}
    store.set_setting("permit_rule", "off")
    assert permits.flag(ad(), D) is None


# ---------------------------------------------------------------- printing

def test_the_number_is_printed_when_there_is_one_and_printing_is_on():
    assert permits.number_to_print(with_permit(number=" AJ-9 ")) == "AJ-9" and permits.poster_line(with_permit()) == "Ad permit no. AJ-2026/1234"
    assert permits.number_to_print(ad()) == "" and permits.poster_line(ad()) == ""
    store.set_setting("permit_print", False)
    assert permits.number_to_print(with_permit()) == "" and permits.poster_line(with_permit()) == ""


def test_caption_lines_follow_the_captions_language():
    assert permits.caption_lines("AJ-1", "en") == "Ad permit no. AJ-1"
    assert permits.caption_lines("AJ-1", "ar") == "رقم تصريح الإعلان: AJ-1"
    assert permits.caption_lines("AJ-1", "both") == "Ad permit no. AJ-1\nرقم تصريح الإعلان: AJ-1"
    assert permits.caption_lines("", "both") == "" and permits.caption_lines("AJ-1", "??") == "Ad permit no. AJ-1"


def test_the_final_caption_puts_the_permit_after_the_text_and_before_the_hashtags():
    text = run_cycle.build_final_caption(COPY, permits.caption_lines("AJ-1", "both"))
    assert text == "A lovely flat.\n\nشقة جميلة.\n\nAd permit no. AJ-1\nرقم تصريح الإعلان: AJ-1\n\n#ajman"
    assert run_cycle.build_final_caption(COPY) == "A lovely flat.\n\nشقة جميلة.\n\n#ajman"      # unchanged without one


@pytest.mark.parametrize("language, expected", [
    ("both", "A lovely flat.\n\nشقة جميلة.\n\nAd permit no. AJ-1\nرقم تصريح الإعلان: AJ-1\n\n#ajman"),
    ("en", "A lovely flat.\n\nAd permit no. AJ-1\n\n#ajman"),
    ("ar", "شقة جميلة.\n\nرقم تصريح الإعلان: AJ-1\n\n#ajman"),
])
def test_whatsapp_captions_carry_the_permit_in_the_groups_language(language, expected):
    assert whatsapp.caption_for(COPY, language, "AJ-1") == expected
    assert "permit" not in whatsapp.caption_for(COPY, language, "")                                # none: as before


def test_a_group_wanting_arabic_gets_the_english_line_when_there_is_no_arabic_caption():
    english_only = {**COPY, "caption_ar": ""}
    assert whatsapp.caption_for(english_only, "ar", "AJ-1") == "A lovely flat.\n\nAd permit no. AJ-1\n\n#ajman"
    assert whatsapp.caption_for(english_only, "both", "AJ-1") == "A lovely flat.\n\nAd permit no. AJ-1\n\n#ajman"


# ---------------------------------------------------------------- the queue pick

def test_the_pick_skips_posts_that_are_not_eligible_and_only_those():
    queue = [ad("listing", id="blocked"), {"id": "tip", "type": "tip", "status": "pending", "topic": "t"}, with_permit(id="ok")]
    assert store._pick_next(queue)["id"] == "blocked"                       # no rule given: the old behaviour
    assert store._pick_next(queue, eligible=permits.eligible)["id"] == "tip"
    assert store._pick_next([queue[0]], eligible=permits.eligible) is None


def test_claiming_takes_the_next_eligible_post_and_leaves_the_held_one_pending(queue_file):
    queue_file.write([ad("listing", id="blocked"), {"id": "tip", "type": "tip", "status": "pending", "topic": "t"}])
    claimed = store.claim(eligible=permits.eligible)
    assert claimed["id"] == "tip"
    assert {i["id"]: i["status"] for i in queue_file.read()} == {"blocked": "pending", "tip": "posting"}
    assert store.claim(eligible=permits.eligible) is None                   # nothing else eligible
    assert queue_file.read()[0]["status"] == "pending" and "attempts" not in queue_file.read()[0]


def test_peeking_agrees_with_claiming(queue_file):
    queue_file.write([ad("listing", id="blocked"), with_permit(id="ok")])
    assert store.peek_next(eligible=permits.eligible)["id"] == "ok"
    assert store.peek_next()["id"] == "blocked"


# ---------------------------------------------------------------- the poster

def listing_poster(**extra):
    item = {"id": "l1", "type": "listing", "status": "pending", "title": "T", "price": "AED 40,000/year",
            "location": "Al Rashidiya, Ajman", "bedrooms": 2, "bathrooms": 2, "highlights": ["Parking"], **extra}
    return poster_generator.render_poster_image(item, {"headline": "Two bedrooms in Al Rashidiya"}).convert("RGB")


def footer(image):
    return image.crop((0, image.height - 150, image.width, image.height))


def test_the_permit_is_printed_in_the_footer_and_nowhere_else():
    plain = listing_poster()
    permitted = listing_poster(permit_number="AJ-2026/1234", permit_expires="2999-01-01")
    assert ImageChops.difference(plain, permitted).getbbox() is not None
    top = ImageChops.difference(plain.crop((0, 0, plain.width, plain.height - 150)),
                                permitted.crop((0, 0, permitted.width, permitted.height - 150)))
    assert top.getbbox() is None                                                # the rest of the poster is untouched
    box = ImageChops.difference(footer(plain), footer(permitted)).getbbox()
    assert box is not None and box[3] > 100                                     # the new line sits low in the strip


def test_the_permit_does_not_leak_into_the_next_poster_and_is_off_when_printing_is_off(monkeypatch):
    plain = listing_poster()
    listing_poster(permit_number="AJ-1")
    assert ImageChops.difference(plain, listing_poster()).getbbox() is None     # nothing carried over
    store.set_setting("permit_print", False)
    assert ImageChops.difference(plain, listing_poster(permit_number="AJ-1")).getbbox() is None


def test_a_failing_renderer_still_clears_the_permit(monkeypatch):
    def boom(item, copy, theme, fonts):
        raise RuntimeError("draw failed")

    monkeypatch.setitem(poster_generator.LISTING_RENDERERS, "glass", boom)
    monkeypatch.setattr(poster_generator, "style_for",
                        lambda item, language="en": {"template": "glass", "theme": "orange", "font": "arial"})
    with pytest.raises(RuntimeError):
        listing_poster(permit_number="AJ-1")
    assert poster_generator._permit_line.get() == ""


def test_text_posters_get_the_line_too_for_promotions_but_never_for_tips():
    def text_poster(kind, **extra):
        item = {"id": "p", "type": kind, "status": "pending", "title": "Offer", "topic": "Topic", **extra}
        return poster_generator.render_poster_image(item, {"headline": "Zero commission", "body": "This month"}).convert("RGB")

    assert ImageChops.difference(text_poster("promotion"), text_poster("promotion", permit_number="AJ-1")).getbbox() is not None
    assert ImageChops.difference(text_poster("tip"), text_poster("tip", permit_number="AJ-1")).getbbox() is None


def test_even_the_longest_permit_stays_clear_of_the_logo_and_inside_the_poster():
    plain = listing_poster()
    longest = listing_poster(permit_number="AJ-2026/1234-ABCD-EFGH-12345678")           # 32 of the 40 characters allowed
    assert longest.size == (1080, 1080)
    changed = ImageChops.difference(footer(plain), footer(longest)).getbbox()
    assert changed is not None and changed[0] > 330, "the logo sits in the left 300px and must not be touched"
    assert changed[2] <= 1080 - 30 and changed[3] <= 150 - 5                                # right and bottom margins kept
