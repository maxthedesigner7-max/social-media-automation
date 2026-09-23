import json

import pytest
import requests

import config
import sync_listings as sl

UNIT = {"id": "u1", "title": "2 Bedroom — Tower, Unit 4", "type": "2 Bedroom", "bedrooms": 2, "sizeSqm": 95.4,
        "price": "AED 45,000/year", "location": "Street, Ajman", "notes": "Sea view", "vacantSince": "2026-09-01T00:00:00.000Z"}


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setattr(config, "PMS_API_URL", "http://pms.test")
    monkeypatch.setattr(config, "PMS_API_KEY", "secret")


def test_unconfigured_is_a_no_op(monkeypatch):
    monkeypatch.setattr(config, "PMS_API_KEY", None)
    assert sl.sync([], []) == ([], {"configured": False})


def test_new_unit_becomes_a_pending_listing_with_facts_only():
    queue, summary = sl.sync([], [UNIT])
    item = queue[0]
    assert summary["added"] == 1
    assert item["id"] == "listing-pms-u1" and item["status"] == "pending" and item["source"] == "pms"
    assert item["highlights"] == ["95 sqm", "Sea view"] and item["bedrooms"] == 2


def test_unchanged_unit_is_not_counted_as_updated_every_sync():
    queue, _ = sl.sync([], [UNIT])
    _, summary = sl.sync(queue, [UNIT])
    assert summary["updated"] == 0 and summary["added"] == 0 and len(queue) == 1


def test_hand_edits_survive_syncs_that_bring_no_new_facts():
    queue, _ = sl.sync([], [UNIT])
    queue[0]["highlights"] = ["My own highlight"]
    queue[0]["copy_override"] = {"headline": "Approved", "caption": "c"}
    sl.sync(queue, [UNIT])
    assert queue[0]["highlights"] == ["My own highlight"] and queue[0]["copy_override"]["headline"] == "Approved"


def test_price_change_refreshes_facts_and_discards_stale_approved_copy():
    queue, _ = sl.sync([], [UNIT])
    queue[0]["copy_override"] = {"headline": "Approved", "caption": "AED 45,000/year"}
    queue[0]["template"] = "magazine"
    _, summary = sl.sync(queue, [{**UNIT, "price": "AED 48,000/year"}])
    assert summary["updated"] == 1
    assert queue[0]["price"] == "AED 48,000/year" and "copy_override" not in queue[0]
    assert queue[0]["template"] == "magazine"                      # design choices are kept
    assert "discarded" in queue[0]["note"]


def test_status_is_never_reset_by_a_sync():
    queue, _ = sl.sync([], [UNIT])
    queue[0]["status"] = "draft"                                    # parked by hand
    sl.sync(queue, [{**UNIT, "price": "AED 50,000/year"}])
    assert queue[0]["status"] == "draft" and queue[0]["price"] == "AED 50,000/year"


def test_posted_and_in_flight_listings_are_left_alone():
    queue, _ = sl.sync([], [UNIT])
    queue[0]["status"] = "posting"
    sl.sync(queue, [{**UNIT, "price": "AED 1/year"}])
    assert queue[0]["price"] == "AED 45,000/year"
    queue[0]["status"] = "posted"
    sl.sync(queue, [{**UNIT, "price": "AED 1/year"}])
    assert queue[0]["price"] == "AED 45,000/year" and len(queue) == 1


def test_a_new_vacancy_of_an_already_posted_unit_is_advertised_again():
    queue, _ = sl.sync([], [UNIT])
    queue[0]["status"] = "posted"
    _, summary = sl.sync(queue, [{**UNIT, "vacantSince": "2027-03-01T00:00:00.000Z"}])
    assert summary["added"] == 1 and [i["id"] for i in queue] == ["listing-pms-u1", "listing-pms-u1-2"]
    assert queue[1]["status"] == "pending"


def test_unit_no_longer_vacant_is_withdrawn_then_reactivates():
    queue, _ = sl.sync([], [UNIT])
    _, summary = sl.sync(queue, [])
    assert summary["withdrawn"] == 1 and queue[0]["status"] == "draft" and queue[0]["auto_withdrawn"]
    _, summary = sl.sync(queue, [UNIT])
    assert summary["reactivated"] == 1 and queue[0]["status"] == "pending" and "auto_withdrawn" not in queue[0]
    assert "note" not in queue[0]


def test_manual_drafts_do_not_reactivate():
    queue, _ = sl.sync([], [UNIT])
    queue[0]["status"] = "draft"
    sl.sync(queue, [UNIT])
    assert queue[0]["status"] == "draft"


def test_malformed_units_are_skipped_not_fatal():
    queue, summary = sl.sync([], [{"id": "x"}, "junk", {**UNIT, "price": ""}, UNIT])
    assert summary["skipped_invalid"] == 3 and len(queue) == 1


def test_size_that_is_not_a_number_is_ignored():
    queue, _ = sl.sync([], [{**UNIT, "sizeSqm": "n/a"}])
    assert queue[0]["highlights"] == ["Sea view"]


def test_studio_without_bedroom_count_gets_its_type_as_a_highlight():
    queue, _ = sl.sync([], [{**UNIT, "bedrooms": None, "type": "Penthouse", "notes": None, "sizeSqm": None}])
    assert queue[0]["highlights"] == ["Penthouse"] and "bedrooms" not in queue[0]


class FakeResponse:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code, self._payload, self.text = status, payload, text

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


@pytest.mark.parametrize("response,message", [
    (FakeResponse(401, text="Unauthorized"), "PMS returned 401"),
    (FakeResponse(200, None), "not valid JSON"),
    (FakeResponse(200, {"error": "x"}), "unexpected shape"),
])
def test_fetch_units_errors(monkeypatch, response, message):
    monkeypatch.setattr(requests, "get", lambda *a, **k: response)
    with pytest.raises(RuntimeError, match=message):
        sl.fetch_units()


def test_fetch_units_network_error(monkeypatch):
    def boom(*a, **k):
        raise requests.exceptions.ConnectionError("refused")
    monkeypatch.setattr(requests, "get", boom)
    with pytest.raises(RuntimeError, match="Could not reach the PMS"):
        sl.fetch_units()


def test_fetch_units_sends_bearer_token(monkeypatch):
    seen = {}
    monkeypatch.setattr(requests, "get", lambda url, **k: (seen.update(url=url, **k), FakeResponse(200, [UNIT]))[1])
    assert sl.fetch_units() == [UNIT]
    assert seen["url"] == "http://pms.test/api/marketing/vacant-units"
    assert seen["headers"] == {"Authorization": "Bearer secret"}


def test_pull_records_each_sync_for_the_setup_check(queue_file, monkeypatch):
    monkeypatch.setattr(config, "PMS_API_KEY", "pms-secret-key")
    queue_file.write([])
    monkeypatch.setattr(sl, "fetch_units", lambda: [UNIT, {"id": "bad"}])
    assert sl.pull()["added"] == 1
    record = json.loads(config.PMS_SYNC_PATH.read_text())
    assert record["ok"] is True and record["url"] == "http://pms.test"
    assert record["seen"] == 2 and record["skipped_invalid"] == 1 and record["error"] == ""

    def refused():
        raise RuntimeError("PMS returned 401: bad key pms-secret-key")
    monkeypatch.setattr(sl, "fetch_units", refused)
    with pytest.raises(RuntimeError, match="401"):
        sl.pull()
    text = config.PMS_SYNC_PATH.read_text()
    assert json.loads(text)["ok"] is False and "PMS returned 401" in text and "pms-secret-key" not in text
