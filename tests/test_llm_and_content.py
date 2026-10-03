import anthropic
import pytest

try:  # anthropic 1.x ships its own httpx fork; 0.x uses plain httpx
    import httpx2 as httpx
except ImportError:
    import httpx

import config
import content_generator
import llm_utils
import topic_refill

GOOD = {"headline": "Renting in Ajman", "body": "A short line", "caption": "Call us on +971 55 187 2442.",
        "caption_ar": "اتصل بنا", "hashtags": ["#Ajman", "Real Estate", "ajman"]}


# ---- extract_json ----------------------------------------------------------

@pytest.mark.parametrize("text", [
    '{"a": 1}',
    '```json\n{"a": 1}\n```',
    'Sure! Here is the JSON:\n{"a": 1}\nHope that helps.',
    '{"broken": \n {"a": 1}',
])
def test_extract_json_object_variants(text):
    assert llm_utils.extract_json(text) in ({"a": 1}, {"a": 1})


def test_extract_json_array_and_failure():
    assert llm_utils.extract_json('topics: ["x", "y"]', list) == ["x", "y"]
    with pytest.raises(ValueError):
        llm_utils.extract_json("no json here")


# ---- ask() error translation ------------------------------------------------

def _fake_client(create):
    return type("C", (), {"messages": type("M", (), {"create": staticmethod(create)})()})()


def _status_error(cls, status):
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls("nope", response=httpx.Response(status, request=request), body=None)


@pytest.mark.parametrize("error_cls,status,expected", [
    (anthropic.AuthenticationError, 401, "key is invalid"),
    (anthropic.PermissionDeniedError, 403, "lacks permission"),
    (anthropic.RateLimitError, 429, "Rate limited"),
    (anthropic.InternalServerError, 500, r"Anthropic API error \(500\)"),
])
def test_ask_translates_api_errors(monkeypatch, error_cls, status, expected):
    def create(**kwargs):
        raise _status_error(error_cls, status)
    monkeypatch.setattr(llm_utils, "make_client", lambda: _fake_client(create))
    with pytest.raises(RuntimeError, match=expected):
        llm_utils.ask("s", "u")


def test_ask_handles_truncation_refusal_and_empty(monkeypatch):
    def reply(stop_reason, text="x"):
        block = anthropic.types.TextBlock(type="text", text=text)        # the SDK's own type, as the API returns
        thinking = anthropic.types.ThinkingBlock(type="thinking", thinking="hmm", signature="sig")  # never quoted
        return lambda **kw: type("R", (), {"stop_reason": stop_reason, "content": [thinking, block]})()

    cases = [("max_tokens", "{", "cut off"), ("refusal", "x", "declined"), ("end_turn", "  ", "empty")]
    for stop_reason, text, message in cases:
        create = reply(stop_reason, text)
        monkeypatch.setattr(llm_utils, "make_client", lambda create=create: _fake_client(create))  # noqa: B023
        with pytest.raises(RuntimeError, match=message):
            llm_utils.ask("s", "u")


def test_make_client_requires_key_and_sets_timeout(monkeypatch):
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        llm_utils.make_client()
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-test")
    client = llm_utils.make_client()
    assert client.timeout == config.ANTHROPIC_TIMEOUT_SECONDS


# ---- generate_copy ----------------------------------------------------------

def _script(monkeypatch, *replies):
    import json
    seen = []
    it = iter(replies)
    def fake_ask(system, user, **kw):
        seen.append(user)
        reply = next(it)
        return reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
    monkeypatch.setattr(llm_utils, "ask", fake_ask)
    return seen


TIP = {"type": "tip", "topic": "Ejari"}
LISTING = {"type": "listing", "title": "2BHK in Al Rashidiya", "price": "AED 45,000/year", "bedrooms": 2,
           "location": "Al Rashidiya, Ajman", "highlights": ["Covered parking"]}


def test_generate_copy_normalises_the_reply(monkeypatch):
    _script(monkeypatch, {**GOOD, "headline": "x " * 80})
    copy = content_generator.generate_copy(TIP)
    assert copy["hashtags"] == ["ajman", "realestate"]                    # cleaned, deduped, no '#'/spaces
    assert len(copy["headline"]) <= content_generator.MAX_HEADLINE_CHARS and copy["headline"].endswith("…")


def test_generate_copy_retries_once_with_feedback_then_succeeds(monkeypatch):
    seen = _script(monkeypatch, "sorry, no json", GOOD)
    assert content_generator.generate_copy(TIP)["caption"]
    assert len(seen) == 2 and "previous reply was rejected" in seen[1]


def test_generate_copy_fails_closed_after_two_bad_replies(monkeypatch):
    _script(monkeypatch, {"headline": "only"}, {"headline": "only"})
    with pytest.raises(RuntimeError, match="did not produce usable copy"):
        content_generator.generate_copy(TIP)


def test_listing_copy_with_an_invented_figure_is_rejected(monkeypatch):
    bad = {**GOOD, "caption": "Only AED 39,000 a year, 5 minutes from the beach! Call +971 55 187 2442."}
    seen = _script(monkeypatch, bad, bad)
    with pytest.raises(RuntimeError, match="not in the provided facts"):
        content_generator.generate_copy(LISTING)
    assert len(seen) == 2


def test_listing_copy_using_only_given_facts_passes(monkeypatch):
    ok = {**GOOD, "caption": "2 bedrooms in Al Rashidiya for AED 45,000/year - call +971 55 187 2442.",
          "caption_ar": "غرفتان في الراشدية بسعر ٤٥٬٠٠٠ درهم سنويا"}       # Arabic-Indic digits of the same price
    _script(monkeypatch, ok)
    assert content_generator.generate_copy(LISTING)["caption"].startswith("2 bedrooms")


def test_tip_with_a_statistic_or_price_is_rejected(monkeypatch):
    for bad_caption in ("87% of tenants never read the contract", "Deposits are usually AED 5,000", "يبلغ التأمين 5000 درهم"):
        _script(monkeypatch, {**GOOD, "caption": bad_caption}, {**GOOD, "caption": bad_caption})
        with pytest.raises(RuntimeError):
            content_generator.generate_copy(TIP)


def test_tip_with_structural_numbers_is_fine(monkeypatch):
    _script(monkeypatch, {**GOOD, "headline": "5 things to check", "caption": "Here are 3 quick checks. Call +971 55 187 2442"})
    assert content_generator.generate_copy(TIP)["headline"] == "5 things to check"


def test_video_may_have_an_empty_headline(monkeypatch):
    _script(monkeypatch, {**GOOD, "headline": "", "body": ""})
    assert content_generator.generate_copy({"type": "video", "title": "Tour"})["headline"] == ""


# ---- topic refill ------------------------------------------------------------

def test_clean_topics_drops_duplicates_junk_and_overlong():
    existing = ["How Ejari registration works and why it matters"]
    raw = ["How Ejari registration works & why it matters!", "  Checking a landlord's title deed ", "Checking a landlord's title deed",
           42, "", "x" * 300, "What a maintenance request should include"]
    assert topic_refill._clean_topics(raw, existing) == ["Checking a landlord's title deed", "What a maintenance request should include"]


def test_refill_only_when_pending_evergreen_is_low(monkeypatch):
    queue = [{"id": f"t{i}", "type": "tip", "status": "pending", "topic": f"Topic number {i} here"} for i in range(3)]
    assert not topic_refill.needs_refill(queue)
    monkeypatch.setattr(llm_utils, "ask", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not call Claude")))
    assert topic_refill.refill_if_low(queue) == (queue, 0)


def test_refill_adds_alternating_auto_items(monkeypatch):
    _script(monkeypatch, '["Renewing a tenancy contract step by step", "Why a pre-move-in inspection matters", "Comparing chiller charges fairly"]')
    queue = [{"id": "t1", "type": "tip", "status": "pending", "topic": "Something else entirely"}]
    queue, added = topic_refill.refill_if_low(queue)
    new = queue[1:]
    assert added == 3 and [i["type"] for i in new] == ["tip", "awareness", "tip"]
    assert all(i["source"] == "auto" and i["status"] == "pending" for i in new)


def test_refill_reports_unparseable_reply(monkeypatch):
    _script(monkeypatch, "I could not think of any topics")
    with pytest.raises(RuntimeError, match="wasn't valid JSON"):
        topic_refill.refill_if_low([])


def test_add_topics_skips_ones_added_by_a_concurrent_run():
    queue = [{"id": "x", "type": "tip", "status": "pending", "topic": "Renewing a tenancy contract step by step"}]
    assert topic_refill.add_topics(queue, ["Renewing a tenancy contract step-by-step", "A brand new subject"]) == 1
