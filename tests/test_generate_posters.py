import re

import pytest
from PIL import Image

import config
import content_generator
import dashboard_app
import generate_posters
import poster_generator
import store

COPY = {"headline": "Made by Claude", "body": "Body", "caption": "A caption", "caption_ar": "", "hashtags": ["ajman"]}


@pytest.fixture
def fake_claude(monkeypatch):
    """Claude replaced by a stub that records who it was asked about."""
    calls = []

    def fake(item):
        calls.append(item["id"])
        return {**COPY, "headline": f"Headline for {item['id']}"}

    monkeypatch.setattr(content_generator, "generate_copy", fake)
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-test")
    return calls


def tip(item_id, **extra):
    return {"id": item_id, "type": "tip", "status": "pending", "topic": f"Topic {item_id}", **extra}


def make_poster(item_id):
    return poster_generator.generate_poster({"id": item_id, "type": "tip"}, COPY)


# ---------------------------------------------------------------- what needs doing

def test_work_needed_only_for_pending_non_video_posts_without_reviewed_copy_or_poster(isolated_project):
    approved = {"headline": "H", "caption": "C"}
    make_poster("has-both")
    renders = poster_generator.latest_renders()
    assert generate_posters.work_needed(tip("plain"), renders) == "copy"
    assert generate_posters.work_needed(tip("half", copy_override={"headline": "hi", "caption": ""}), renders) == "copy"
    assert generate_posters.work_needed(tip("approved-no-poster", copy_override=approved), renders) == "poster"
    assert generate_posters.work_needed(tip("has-both", copy_override=approved), renders) is None
    assert generate_posters.work_needed(tip("d", status="draft"), renders) is None
    assert generate_posters.work_needed(tip("p", status="posted"), renders) is None
    assert generate_posters.work_needed({"id": "v", "type": "video", "status": "pending", "title": "t"}, renders) is None
    assert generate_posters.work_needed({"id": "x", "type": "nonsense", "status": "pending"}, renders) is None


def test_pending_work_counts(isolated_project, queue_file):
    queue_file.write([tip("a"), tip("b", copy_override={"headline": "H", "caption": "C"}), tip("c", status="draft")])
    assert generate_posters.pending_work(store.load_queue()) == {"needs_copy": 1, "needs_poster": 1, "total": 2}


# ---------------------------------------------------------------- running it

def test_makes_copy_saves_it_and_draws_the_poster(fake_claude, queue_file):
    queue_file.write([tip("a"), tip("b"), tip("d", status="draft")])
    lines = []
    summary = generate_posters.run(log=lines.append)
    assert summary["done"] == ["a", "b"] and not summary["failed"] and fake_claude == ["a", "b"]
    saved = {i["id"]: i for i in queue_file.read()}
    assert saved["a"]["copy_override"]["headline"] == "Headline for a" and "copy_override" not in saved["d"]
    assert {"a", "b"} <= set(poster_generator.latest_renders()) and "d" not in poster_generator.latest_renders()
    assert saved["a"]["status"] == "pending"                                   # nothing is posted or re-statused
    assert any("Made" in m or "Done: 2 made" in m for m in lines)


def test_replaces_a_half_filled_override_but_leaves_approved_copy_alone(fake_claude, queue_file):
    approved = {"headline": "My headline", "body": "b", "caption": "My caption", "caption_ar": "", "hashtags": []}
    queue_file.write([tip("junk", copy_override={"headline": "hi", "caption": ""}), tip("mine", copy_override=approved)])
    generate_posters.run(log=lambda m: None)
    saved = {i["id"]: i for i in queue_file.read()}
    assert saved["junk"]["copy_override"]["headline"] == "Headline for junk"
    assert saved["mine"]["copy_override"] == approved                          # never overwritten
    assert fake_claude == ["junk"]                                              # and Claude was not asked about it
    assert "mine" in poster_generator.latest_renders()                          # its poster was still drawn (no request)


def test_only_asks_claude_when_copy_is_missing(fake_claude, queue_file, monkeypatch):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", None)                     # a poster-only run needs no key at all
    queue_file.write([tip("a", copy_override={"headline": "H", "caption": "C"})])
    summary = generate_posters.run(log=lambda m: None)
    assert summary["done"] == ["a"] and fake_claude == []


def test_limit_and_id_filters(fake_claude, queue_file):
    queue_file.write([tip("a"), tip("b"), tip("c")])
    summary = generate_posters.run(limit=2, log=lambda m: None)
    assert summary["done"] == ["a", "b"] and summary["remaining"] == 1
    summary = generate_posters.run(ids=["c"], log=lambda m: None)
    assert summary["done"] == ["c"] and summary["remaining"] == 0


def test_nothing_to_do_is_a_clean_no_op(fake_claude, queue_file):
    queue_file.write([tip("d", status="draft")])
    lines = []
    assert generate_posters.run(log=lines.append)["done"] == [] and "Nothing to do" in lines[0]
    assert fake_claude == []


def test_missing_key_gives_one_clear_error_before_any_work(monkeypatch, queue_file):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", None)
    queue_file.write([tip("a"), tip("b")])
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        generate_posters.run(log=lambda m: None)
    assert "copy_override" not in queue_file.read()[0]


def test_one_failure_does_not_stop_the_rest_and_saves_nothing_for_it(monkeypatch, queue_file):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-test")

    def sometimes(item):
        if item["id"] == "bad":
            raise RuntimeError("Claude's reply contained figures that are not in the provided facts")
        return dict(COPY)

    monkeypatch.setattr(content_generator, "generate_copy", sometimes)
    queue_file.write([tip("a"), tip("bad"), tip("c")])
    summary = generate_posters.run(log=lambda m: None)
    assert summary["done"] == ["a", "c"] and summary["failed"][0][0] == "bad"
    assert "copy_override" not in {i["id"]: i for i in queue_file.read()}["bad"]


def test_stops_after_repeated_failures_instead_of_failing_every_post(monkeypatch, queue_file):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-test")
    attempts = []

    def always_fails(item):
        attempts.append(item["id"])
        raise RuntimeError("Rate limited by Anthropic API")

    monkeypatch.setattr(content_generator, "generate_copy", always_fails)
    queue_file.write([tip(f"t{i}") for i in range(8)])
    lines = []
    summary = generate_posters.run(log=lines.append)
    assert len(attempts) == generate_posters.MAX_CONSECUTIVE_FAILURES and summary["remaining"] == 8 - len(attempts)
    assert any("Stopping" in m for m in lines)


def test_a_post_deleted_mid_run_is_skipped_not_fatal(monkeypatch, queue_file):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-test")

    def deletes_itself(item):
        store.bulk_delete([item["id"]])                    # the user removes it while Claude is writing
        return dict(COPY)

    monkeypatch.setattr(content_generator, "generate_copy", deletes_itself)
    queue_file.write([tip("a"), tip("b")])
    summary = generate_posters.run(log=lambda m: None)
    assert summary["skipped"] == ["a", "b"] and not summary["failed"] and queue_file.read() == []


def test_edits_made_while_claude_was_writing_survive(monkeypatch, queue_file):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-test")

    def edited_meanwhile(item):
        store.update_item(item["id"], {"topic": "Edited by the user meanwhile"})
        return dict(COPY)

    monkeypatch.setattr(content_generator, "generate_copy", edited_meanwhile)
    queue_file.write([tip("a")])
    generate_posters.run(log=lambda m: None)
    saved = queue_file.read()[0]
    assert saved["topic"] == "Edited by the user meanwhile" and saved["copy_override"]["headline"] == "Made by Claude"


def test_posting_afterwards_uses_the_saved_copy_without_asking_claude_again(fake_claude, queue_file, monkeypatch):
    import facebook_poster
    import run_cycle
    queue_file.write([tip("a")])
    generate_posters.run(log=lambda m: None)
    fake_claude.clear()
    monkeypatch.setattr(config, "FB_PAGE_ID", "PAGE")
    monkeypatch.setattr(config, "FB_PAGE_ACCESS_TOKEN", "TOKEN")
    monkeypatch.setattr(facebook_poster, "post_photo", lambda path, caption: "PAGE_1")
    monkeypatch.setattr(facebook_poster, "post_instagram_photo", lambda path, caption: "IG_1")
    result = run_cycle.run(log=lambda m: None)
    assert result == 0 and fake_claude == []                                   # Claude wasn't called at post time
    assert queue_file.read()[0]["status"] == "posted"


def test_cli(fake_claude, queue_file, capsys):
    queue_file.write([tip("a")])
    assert generate_posters.main(["--limit", "1"]) == 0
    assert "Done: 1 made" in capsys.readouterr().out
    queue_file.write([tip("b")])
    config.ANTHROPIC_API_KEY = None
    assert generate_posters.main([]) == 1
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


# ---------------------------------------------------------------- the dashboard button

@pytest.fixture
def client():
    dashboard_app.core._FAILED_LOGINS.clear()
    dashboard_app.app.config["TESTING"] = True
    return dashboard_app.app.test_client()


def csrf(client):
    client.get("/")
    with client.session_transaction() as s:
        return s["csrf"]


def notice_text(response):
    import html
    found = re.findall(r'data-notice>.*?<div class="notice-body">(.*?)</div>', response.get_data(as_text=True), re.S)
    return [html.unescape(t) for t in found]


def test_queue_page_offers_the_button_only_when_there_is_work(client, queue_file):
    queue_file.write([tip("a"), tip("b")])
    body = client.get("/queue").get_data(as_text=True)
    assert "2 pending posts need a poster" in body and 'action="/queue/generate-posters"' in body
    assert "(about 2 requests in all)" in body and "built-in method" not in body     # regression: dict.copy shadowed the count
    assert "data-confirm=\"Ask Claude to write the copy" in body and "Nothing is posted" in body
    make_poster("a"), make_poster("b")
    queue_file.write([tip("a", copy_override={"headline": "H", "caption": "C"}), tip("b", copy_override={"headline": "H", "caption": "C"})])
    assert "need a poster" not in client.get("/queue").get_data(as_text=True)


def test_the_explanation_reads_as_sentences_whether_or_not_claude_has_text_to_write(client, queue_file):
    """It once read "...before they go out. and what you see is..." when every post already had its text."""
    import html
    queue_file.write([tip("a"), tip("b", copy_override={"headline": "H", "caption": "C"})])
    with_text = html.unescape(client.get("/queue").get_data(as_text=True))
    assert ("before they go out: what you see is exactly what will be posted. Each one asks Claude to write the "
            "headline and caption (about 1 request in all). Up to") in with_text
    queue_file.write([tip("b", copy_override={"headline": "H", "caption": "C"})])
    without = html.unescape(client.get("/queue").get_data(as_text=True))
    assert "before they go out: what you see is exactly what will be posted. Up to" in without
    assert ". and" not in without


def test_button_makes_a_batch_and_reports_what_is_left(client, queue_file, fake_claude, monkeypatch):
    monkeypatch.setattr(dashboard_app.queue_pages, "GENERATE_BATCH", 2)
    queue_file.write([tip("a"), tip("b"), tip("c")])
    r = client.post("/queue/generate-posters", data={"csrf_token": csrf(client), "next": "queue"}, follow_redirects=True)
    assert "Made 2 posters." in notice_text(r)[0] and "1 more still need one" in notice_text(r)[0]
    assert fake_claude == ["a", "b"]
    assert "1 pending post needs a poster" in r.get_data(as_text=True)


def test_button_reports_failures_as_an_error(client, queue_file, monkeypatch):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setattr(content_generator, "generate_copy", lambda item: (_ for _ in ()).throw(RuntimeError("Anthropic API key is invalid.")))
    queue_file.write([tip("a")])
    r = client.post("/queue/generate-posters", data={"csrf_token": csrf(client)}, follow_redirects=True)
    assert 'role="alert"' in r.get_data(as_text=True) and "Failed: a (Anthropic API key is invalid.)" in notice_text(r)[0]


def test_button_explains_a_missing_key(client, queue_file):
    queue_file.write([tip("a")])
    r = client.post("/queue/generate-posters", data={"csrf_token": csrf(client)}, follow_redirects=True)
    assert "Couldn't make posters" in notice_text(r)[0] and "ANTHROPIC_API_KEY" in notice_text(r)[0]


def test_button_needs_the_security_token(client, queue_file, fake_claude):
    queue_file.write([tip("a")])
    assert client.post("/queue/generate-posters").status_code == 403 and fake_claude == []


def test_button_when_everything_is_done(client, queue_file, fake_claude):
    queue_file.write([tip("d", status="draft")])
    r = client.post("/queue/generate-posters", data={"csrf_token": csrf(client)}, follow_redirects=True)
    assert "already has a poster" in notice_text(r)[0]


def test_thumbnail_exists_for_freshly_made_posters(fake_claude, queue_file):
    queue_file.write([tip("a")])
    generate_posters.run(log=lambda m: None)
    poster = poster_generator.latest_renders()["a"]
    with Image.open(poster_generator.thumb_path(poster)) as thumb:
        assert thumb.format == "JPEG"


def test_the_look_that_was_drawn_is_saved_with_the_copy_but_explicit_choices_are_kept(fake_claude, queue_file, monkeypatch):
    monkeypatch.setattr(config, "POSTER_STYLE_DEFAULT", "rotate")
    queue_file.write([tip("auto-styled"), tip("hand-styled", template="quote", theme="lime")])
    generate_posters.run(log=lambda m: None)
    saved = {i["id"]: i for i in queue_file.read()}
    rotated = poster_generator.style_for({"id": "auto-styled", "type": "tip"})
    assert {k: saved["auto-styled"][k] for k in ("template", "theme", "font")} == rotated
    assert (saved["hand-styled"]["template"], saved["hand-styled"]["theme"]) == ("quote", "lime")   # never overwritten
    assert saved["hand-styled"]["font"] == poster_generator.style_for({"id": "hand-styled", "type": "tip", "template": "quote", "theme": "lime"})["font"]
    monkeypatch.setattr(config, "POSTER_STYLE_DEFAULT", "brand")
    store.set_setting("poster_style", "brand")
    assert {k: store.load_queue()[0][k] for k in ("template", "theme", "font")} == rotated       # later settings can't change it
