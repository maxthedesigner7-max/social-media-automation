import csv
import threading
from datetime import datetime, timedelta, timezone

import pytest

import config
import store

COPY = {"caption": "A caption", "headline": "H"}


def test_load_queue_missing_file_is_empty(queue_file):
    assert store.load_queue() == []


def test_load_queue_corrupt_raises_and_leaves_file_untouched(queue_file):
    config.CONTENT_QUEUE_PATH.parent.mkdir(parents=True)
    config.CONTENT_QUEUE_PATH.write_text("{not json", encoding="utf-8")
    with pytest.raises(store.QueueError):
        store.load_queue()
    with pytest.raises(store.QueueError):
        with store.transaction():
            pass
    assert config.CONTENT_QUEUE_PATH.read_text(encoding="utf-8") == "{not json"


def test_save_is_atomic_and_leaves_no_temp_files(queue_file):
    store.save_queue([{"id": "a", "caption_ar": "مرحبا"}])
    assert "مرحبا" in config.CONTENT_QUEUE_PATH.read_text(encoding="utf-8")  # readable, not \u-escaped
    assert [p.name for p in config.CONTENT_QUEUE_PATH.parent.iterdir()] == ["content_queue.json"]


def test_transaction_saves_changes_and_skips_noops(queue_file, tip):
    queue_file.write([tip()])
    before = config.CONTENT_QUEUE_PATH.stat().st_mtime_ns
    with store.transaction() as queue:
        pass
    assert config.CONTENT_QUEUE_PATH.stat().st_mtime_ns == before  # untouched
    with store.transaction() as queue:
        queue[0]["status"] = "draft"
    assert queue_file.read()[0]["status"] == "draft"


def test_transaction_discards_changes_on_error(queue_file, tip):
    queue_file.write([tip()])
    with pytest.raises(RuntimeError):
        with store.transaction() as queue:
            queue[0]["status"] = "draft"
            raise RuntimeError("boom")
    assert queue_file.read()[0]["status"] == "pending"


def test_claim_prefers_fewest_attempts_then_queue_order(queue_file, tip):
    queue_file.write([tip("a", attempts=2), tip("b"), tip("c"), tip("d", status="draft")])
    assert store.claim()["id"] == "b"
    assert store.claim()["id"] == "c"
    assert store.claim()["id"] == "a"
    assert store.claim() is None
    assert {i["id"]: i["status"] for i in queue_file.read()}["a"] == "posting"


def test_claim_marks_posting_and_counts_attempts(queue_file, tip):
    queue_file.write([tip()])
    claimed = store.claim()
    assert claimed["status"] == "posting" and claimed["attempts"] == 1 and claimed["claimed_at"]


def test_claim_specific_item_requires_pending(queue_file, tip):
    queue_file.write([tip("a", status="draft"), tip("b")])
    with pytest.raises(store.QueueError, match="not 'pending'"):
        store.claim("a")
    with pytest.raises(store.QueueError, match="not found"):
        store.claim("zzz")
    assert store.claim("b")["id"] == "b"


def test_peek_next_changes_nothing(queue_file, tip):
    queue_file.write([tip()])
    assert store.peek_next()["id"] == "tip-1"
    assert queue_file.read()[0]["status"] == "pending"


def test_release_retries_then_parks_as_failed(queue_file, tip):
    queue_file.write([tip()])
    for expected in ("pending", "pending", "failed"):
        assert store.claim("tip-1")["id"] == "tip-1"
        assert store.release("tip-1", "kaboom") == expected
    item = queue_file.read()[0]
    assert item["status"] == "failed" and item["last_error"] == "kaboom" and item["attempts"] == config.MAX_ATTEMPTS


def test_release_ignores_items_no_longer_posting(queue_file, tip):
    queue_file.write([tip(status="posted")])
    assert store.release("tip-1", "x") == ""
    assert queue_file.read()[0]["status"] == "posted"


def test_record_posted_logs_first_then_updates_item(queue_file, tip):
    queue_file.write([tip(attempts=1, last_error="old")])
    item = store.claim()
    store.record_posted(item, COPY, "output/p.png", "PAGE_123")
    saved = queue_file.read()[0]
    assert saved["status"] == "posted" and saved["fb_post_id"] == "PAGE_123"
    assert not {"attempts", "claimed_at", "last_error"} & set(saved)
    rows = store.read_log()
    assert rows[0]["id"] == "tip-1" and rows[0]["fb_post_id"] == "PAGE_123" and rows[0]["caption"] == "A caption"


def test_record_posted_logs_the_poster_look(queue_file, tip):
    queue_file.write([tip()])
    look = {"template": "editorial", "theme": "ocean", "font": "georgia", "language": "ar"}
    store.record_posted(store.claim(), COPY, "output/p.png", "PAGE_1", look=look)
    row = store.read_log()[0]
    assert [row[f"poster_{k}"] for k in ("template", "theme", "font", "language")] == ["editorial", "ocean", "georgia",
                                                                                       "ar"]


def test_a_log_written_before_a_column_was_added_is_upgraded_not_misaligned():
    old_fields = config.POSTED_LOG_FIELDS[:11]  # the columns before the poster look was recorded
    config.POSTED_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.POSTED_LOG_PATH.write_text(",".join(old_fields) + "\r\n" + ",".join(
        {"id": "old", "type": "tip", "fb_post_id": "P0", "likes": "5"}.get(f, "") for f in old_fields) + "\r\n")
    store.append_log({"id": "new", "type": "tip", "fb_post_id": "P1", "poster_template": "glass"})
    old, new = store.read_log()
    assert config.POSTED_LOG_PATH.read_text().splitlines()[0] == ",".join(config.POSTED_LOG_FIELDS)
    assert old["id"] == "old" and old["likes"] == "5" and old["poster_template"] == ""
    assert new["id"] == "new" and new["poster_template"] == "glass" and new["likes"] == ""
    store.append_log({"id": "next", "fb_post_id": "P2"})  # the upgraded file takes plain appends again
    assert [r["id"] for r in store.read_log()] == ["old", "new", "next"]


def test_record_posted_still_logs_if_item_was_deleted_meanwhile(queue_file, tip):
    queue_file.write([tip()])
    item = store.claim()
    queue_file.write([])
    store.record_posted(item, COPY, None, "PAGE_9")
    assert store.read_log()[0]["fb_post_id"] == "PAGE_9"


def test_record_instagram_success_and_error(queue_file, tip):
    queue_file.write([tip()])
    item = store.claim()
    store.record_posted(item, COPY, None, "PAGE_1")
    store.record_instagram("tip-1", "PAGE_1", ig_error="token expired")
    assert queue_file.read()[0]["ig_error"] == "token expired"
    store.record_instagram("tip-1", "PAGE_1", ig_post_id="IG_7")
    saved = queue_file.read()[0]
    assert saved["ig_post_id"] == "IG_7" and "ig_error" not in saved
    assert store.read_log()[0]["ig_post_id"] == "IG_7"


def test_is_stuck():
    fresh = {"status": "posting", "claimed_at": datetime.now(timezone.utc).isoformat()}
    old = {"status": "posting", "claimed_at": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()}
    assert not store.is_stuck(fresh)
    assert store.is_stuck(old)
    assert store.is_stuck({"status": "posting"})
    assert not store.is_stuck({"status": "pending"})


def test_concurrent_claims_never_hand_out_the_same_item(queue_file, tip):
    queue_file.write([tip(f"t{i}") for i in range(24)])
    got: list[str] = []
    guard = threading.Lock()

    def worker():
        while (item := store.claim()) is not None:
            with guard:
                got.append(item["id"])

    threads = [threading.Thread(target=worker) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(got) == 24 and len(set(got)) == 24


def test_update_item_merges_and_removes(queue_file, tip):
    queue_file.write([tip(extra="x", other="y")])
    result = store.update_item("tip-1", {"topic": "New"}, remove=["extra", "nope"])
    assert result["topic"] == "New"
    assert "extra" not in queue_file.read()[0] and queue_file.read()[0]["other"] == "y"
    with pytest.raises(store.QueueError):
        store.update_item("missing", {})


def test_missing_fields_by_type():
    assert store.missing_fields({"type": "tip", "topic": "  "}) == ["topic"]
    assert store.missing_fields({"type": "listing", "title": "t"}) == ["price", "location"]
    assert store.missing_fields({"type": "promotion", "title": "t"}) == []


def test_log_metrics_update_keeps_rows_appended_since(queue_file):
    store.append_log({"id": "a", "fb_post_id": "P1"})
    snapshot_ids = {r["fb_post_id"] for r in store.read_log()}
    store.append_log({"id": "b", "fb_post_id": "P2"})  # arrives while metrics were being fetched
    updated = store.update_log_metrics({"P1": {"likes": 3, "comments": 1, "shares": 0}})
    rows = {r["fb_post_id"]: r for r in store.read_log()}
    assert updated == 1 and snapshot_ids == {"P1"}
    assert rows["P1"]["likes"] == "3" and rows["P2"]["id"] == "b"


def test_log_header_written_once(queue_file):
    store.append_log({"id": "a", "fb_post_id": "P1"})
    store.append_log({"id": "b", "fb_post_id": "P2"})
    with open(config.POSTED_LOG_PATH, newline="", encoding="utf-8") as f:
        assert len(list(csv.reader(f))) == 3


def test_mark_undone_parks_item_and_skips_row_for_next_undo(queue_file, tip):
    queue_file.write([tip("a"), tip("b")])
    for _ in range(2):
        item = store.claim()
        store.record_posted(item, COPY, None, f"P_{item['id']}")
    assert store.last_live_row()["fb_post_id"] == "P_b"
    store.mark_undone("P_b")
    assert store.last_live_row()["fb_post_id"] == "P_a"
    b = next(i for i in queue_file.read() if i["id"] == "b")
    assert b["status"] == "draft" and "fb_post_id" not in b and "Undo" in b["note"]
    assert next(r for r in store.read_log() if r["id"] == "b")["deleted_at"]


def test_last_live_row_raises_when_empty(queue_file):
    with pytest.raises(RuntimeError):
        store.last_live_row()
