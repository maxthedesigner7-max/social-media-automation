import json

import pytest
import requests
from PIL import Image

import config
import facebook_poster as fb


class FakeResponse:
    def __init__(self, status=200, body=None, text=""):
        self.status_code, self._body, self.text = status, body, text or json.dumps(body)

    def json(self):
        if self._body is None:
            raise ValueError("not json")
        return self._body


@pytest.fixture
def api(monkeypatch, isolated_project):
    """Scripted Graph API: queue responses (or exceptions) and inspect every request made."""
    monkeypatch.setattr(config, "FB_PAGE_ID", "PAGE")
    monkeypatch.setattr(config, "FB_PAGE_ACCESS_TOKEN", "TOKEN")
    monkeypatch.setattr(fb.time, "sleep", lambda s: None)
    state = type("S", (), {"script": [], "calls": []})()

    def fake_request(method, url, **kwargs):
        upload = kwargs.get("files", {}).get("source")
        state.calls.append({"method": method, "url": url, "params": kwargs.get("params"), "data": kwargs.get("data"),
                            "file": getattr(upload, "name", None)})
        outcome = state.script.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(fb.requests, "request", fake_request)
    return state


@pytest.fixture
def poster(isolated_project):
    path = isolated_project / "poster.png"
    Image.new("RGBA", (30, 30), (255, 0, 0, 128)).save(path)
    return path


def test_post_photo_returns_post_id_and_sends_caption_and_token(api, poster):
    api.script = [FakeResponse(200, {"id": "photo1", "post_id": "PAGE_99"})]
    assert fb.post_photo(poster, "Hello") == "PAGE_99"
    call = api.calls[0]
    assert call["url"].endswith("/PAGE/photos") and call["data"] == {"caption": "Hello", "access_token": "TOKEN"}


def test_missing_credentials_fail_before_any_request(api, poster, monkeypatch):
    monkeypatch.setattr(config, "FB_PAGE_ID", None)
    with pytest.raises(RuntimeError, match="FB_PAGE_ID"):
        fb.post_photo(poster, "x")
    assert api.calls == []


def test_api_error_carries_code_and_message(api, poster):
    api.script = [FakeResponse(400, {"error": {"code": 190, "error_subcode": 463, "message": "Token expired"}})]
    with pytest.raises(fb.GraphError, match=r"\(190\) \[subcode 463\]: Token expired") as info:
        fb.post_photo(poster, "x")
    assert info.value.code == 190 and not info.value.transient and not info.value.ambiguous


def test_non_json_error_page_is_reported_not_a_decode_crash(api, poster):
    api.script = [FakeResponse(502, None, text="<html>Bad gateway</html>")]
    with pytest.raises(fb.GraphError, match="Bad gateway"):
        fb.post_photo(poster, "x")


def test_publishing_calls_are_never_retried(api, poster):
    api.script = [FakeResponse(500, {"error": {"code": 2, "message": "Temporary"}}), FakeResponse(200, {"id": "X"})]
    with pytest.raises(fb.GraphError) as info:
        fb.post_photo(poster, "x")
    assert info.value.transient and len(api.calls) == 1        # a retry here could double-post


def test_reads_are_retried_on_transient_errors_then_give_up(api):
    api.script = [FakeResponse(500, {"error": {"code": 2, "message": "Temp"}}),
                  FakeResponse(200, {"likes": {"summary": {"total_count": 4}}, "comments": {"summary": {"total_count": 1}}, "shares": {"count": 2}})]
    assert fb.get_post_metrics("P1") == {"likes": 4, "comments": 1, "shares": 2}
    assert len(api.calls) == 2

    api.calls.clear()
    api.script = [FakeResponse(200, {"error": {"code": 4, "message": "Rate"}})] * 3
    with pytest.raises(fb.GraphError, match="Rate"):
        fb.get_post_metrics("P1")
    assert len(api.calls) == 3


def test_permanent_errors_are_not_retried(api):
    api.script = [FakeResponse(400, {"error": {"code": 100, "message": "Invalid parameter"}})]
    with pytest.raises(fb.GraphError):
        fb.get_post_metrics("P1")
    assert len(api.calls) == 1


def test_connection_lost_after_sending_a_publish_is_flagged_ambiguous(api, poster):
    api.script = [requests.exceptions.ReadTimeout("read timed out")]
    with pytest.raises(fb.GraphError) as info:
        fb.post_photo(poster, "x")
    assert info.value.ambiguous


def test_failing_to_connect_at_all_is_not_ambiguous(api, poster):
    api.script = [requests.exceptions.ConnectTimeout("connect timed out")]
    with pytest.raises(fb.GraphError) as info:
        fb.post_photo(poster, "x")
    assert not info.value.ambiguous


def test_dropped_connection_mid_request_is_ambiguous_for_publish_but_not_for_invisible_uploads(api, poster):
    dropped = requests.exceptions.ConnectionError("('Connection aborted.', RemoteDisconnected('closed'))")
    api.script = [dropped]
    with pytest.raises(fb.GraphError) as info:
        fb.post_photo(poster, "x")
    assert info.value.ambiguous
    api.script = [dropped, dropped, dropped]
    with pytest.raises(fb.GraphError) as info:
        fb._upload_unpublished_photo(poster)
    assert not info.value.ambiguous and len(api.calls) == 4        # 1 + the 3 attempts


def test_carousel_uploads_unpublished_then_publishes_once(api, poster):
    api.script = [FakeResponse(200, {"id": "p1"}), FakeResponse(200, {"id": "p2"}), FakeResponse(200, {"id": "PAGE_7"})]
    assert fb.post_carousel([poster, poster], "cap") == "PAGE_7"
    assert [c["data"].get("published") for c in api.calls[:2]] == ["false", "false"]
    feed = api.calls[2]
    assert feed["url"].endswith("/PAGE/feed") and json.loads(feed["data"]["attached_media"]) == [{"media_fbid": "p1"}, {"media_fbid": "p2"}]
    with pytest.raises(ValueError):
        fb.post_carousel([poster], "cap")


def test_video_upload(api, poster):
    api.script = [FakeResponse(200, {"id": "vid1"})]
    assert fb.post_video(poster, "desc") == "vid1"
    assert api.calls[0]["url"].endswith("/PAGE/videos") and api.calls[0]["data"]["description"] == "desc"


def test_instagram_flow_converts_png_to_jpeg_polls_and_publishes(api, poster):
    api.script = [
        FakeResponse(200, {"instagram_business_account": {"id": "IG"}}),
        FakeResponse(200, {"id": "photo1"}),                                   # unpublished upload (for a public URL)
        FakeResponse(200, {"images": [{"source": "https://cdn/x.jpg"}]}),
        FakeResponse(200, {"id": "container1"}),
        FakeResponse(200, {"status_code": "IN_PROGRESS"}),
        FakeResponse(200, {"status_code": "FINISHED"}),
        FakeResponse(200, {"id": "IG_MEDIA_1"}),
    ]
    assert fb.post_instagram_photo(poster, "caption") == "IG_MEDIA_1"
    upload = next(c for c in api.calls if c["file"])
    assert upload["file"].endswith(".jpg")                                     # Instagram accepts JPEG only
    assert not poster.with_suffix(".jpg").exists()                             # temp file cleaned up
    container = next(c for c in api.calls if c["url"].endswith("/IG/media"))
    assert container["data"]["image_url"] == "https://cdn/x.jpg" and container["data"]["caption"] == "caption"
    publish = api.calls[-1]
    assert publish["url"].endswith("/IG/media_publish") and publish["data"]["creation_id"] == "container1"


def test_instagram_container_error_aborts_before_publishing(api, poster):
    api.script = [FakeResponse(200, {"instagram_business_account": {"id": "IG"}}), FakeResponse(200, {"id": "p"}),
                  FakeResponse(200, {"images": [{"source": "u"}]}), FakeResponse(200, {"id": "c"}),
                  FakeResponse(200, {"status_code": "ERROR"})]
    with pytest.raises(RuntimeError, match="could not process"):
        fb.post_instagram_photo(poster, "caption")
    assert not any(c["url"].endswith("media_publish") for c in api.calls)


def test_instagram_status_check_trouble_does_not_block_publishing(api, poster):
    api.script = [FakeResponse(200, {"instagram_business_account": {"id": "IG"}}), FakeResponse(200, {"id": "p"}),
                  FakeResponse(200, {"images": [{"source": "u"}]}), FakeResponse(200, {"id": "c"}),
                  FakeResponse(500, {"error": {"code": 1, "message": "hiccup"}}), FakeResponse(200, {"id": "IG_OK"})]
    assert fb.post_instagram_photo(poster, "caption") == "IG_OK"


def test_no_linked_instagram_account_is_explained(api):
    api.script = [FakeResponse(200, {"id": "PAGE"})]
    with pytest.raises(RuntimeError, match="No Instagram professional account"):
        fb.get_instagram_account_id()


def test_instagram_caption_is_trimmed_to_the_2200_limit():
    long = "word " * 1000
    trimmed = fb._ig_caption(long)
    assert len(trimmed) <= fb.IG_CAPTION_LIMIT and trimmed.endswith("…")
    assert fb._ig_caption("short") == "short"


def test_delete_helpers_use_delete_verb(api):
    api.script = [FakeResponse(200, {"success": True}), FakeResponse(200, {"success": True})]
    fb.delete_post("PAGE_1")
    fb.delete_instagram_post("IG_1")
    assert [c["method"] for c in api.calls] == ["DELETE", "DELETE"]
    assert api.calls[0]["params"]["access_token"] == "TOKEN"


# ---------------------------------------------------------------- lead capture lookups

def test_a_lead_forms_answers_are_fetched_by_its_id_and_flattened(api):
    api.script = [FakeResponse(200, {"created_time": "2026-09-22T01:00:00+0000", "id": "444455556666", "field_data": [
        {"name": "full_name", "values": ["Fatima Noor"]}, {"name": "preferred_area", "values": ["Ajman", "Sharjah"]},
        {"name": "phone_number", "values": []}, {"name": "bad", "values": "not a list"}, {"values": ["no name"]},
        "junk", {"name": 5, "values": ["x"]}]})]
    got = fb.get_lead("444455556666")
    assert got == {"created_time": "2026-09-22T01:00:00+0000", "fields": {
        "full_name": "Fatima Noor", "preferred_area": "Ajman, Sharjah", "phone_number": "", "bad": ""}}
    call = api.calls[0]
    assert call["method"] == "GET" and call["url"].endswith("/444455556666")
    assert call["params"] == {"fields": "created_time,field_data", "access_token": "TOKEN"}


def test_a_lead_with_no_answers_is_an_empty_set_not_an_error(api):
    api.script = [FakeResponse(200, {"id": "444455556666"})]
    assert fb.get_lead("444455556666") == {"created_time": None, "fields": {}}


@pytest.mark.parametrize("bad_id", ["", "abc", "12", "123456; DELETE", "../me", "1234 5678", "١٢٣٤٥٦"])
def test_only_numeric_ids_ever_reach_the_graph_path(api, bad_id):
    with pytest.raises(ValueError):
        fb.get_lead(bad_id)
    with pytest.raises(ValueError):
        fb.get_sender_name(bad_id)
    assert api.calls == []


def test_a_lead_lookup_reports_a_graph_error_clearly(api):
    api.script = [FakeResponse(400, {"error": {"code": 200, "message": "(#200) Requires leads_retrieval permission"}})]
    with pytest.raises(fb.GraphError, match="leads_retrieval"):
        fb.get_lead("444455556666")


def test_the_sender_of_a_message_is_named_from_whatever_facebook_gives(api):
    api.script = [FakeResponse(200, {"name": "Omar Khalid", "id": "55555"}),
                  FakeResponse(200, {"first_name": "Sara", "last_name": "Ali", "id": "55556"}),
                  FakeResponse(200, {"id": "55557"})]
    assert fb.get_sender_name("55555") == "Omar Khalid"
    assert fb.get_sender_name("55556") == "Sara Ali"
    assert fb.get_sender_name("55557") == ""
    assert api.calls[0]["params"]["fields"] == "name,first_name,last_name"


def test_lookups_are_reads_so_they_are_retried_on_a_temporary_failure(api):
    api.script = [FakeResponse(500, {"error": {"code": 2, "message": "temporary"}}),
                  FakeResponse(200, {"created_time": None, "field_data": []})]
    assert fb.get_lead("444455556666")["fields"] == {}
    assert len(api.calls) == 2


# ---------------------------------------------------------------- Instagram carousels

def test_instagram_carousel_posts_the_items_then_one_captioned_carousel(api, poster, isolated_project):
    photo = isolated_project / "room.jpg"
    Image.new("RGB", (30, 40), (0, 0, 255)).save(photo)          # a portrait phone photo that is already a .jpg
    api.script = [
        FakeResponse(200, {"instagram_business_account": {"id": "IG"}}),
        FakeResponse(200, {"id": "p1"}), FakeResponse(200, {"images": [{"source": "https://cdn/1.jpg"}]}),
        FakeResponse(200, {"id": "p2"}), FakeResponse(200, {"images": [{"source": "https://cdn/2.jpg"}]}),
        FakeResponse(200, {"id": "c1"}), FakeResponse(200, {"id": "c2"}),
        FakeResponse(200, {"id": "carousel"}), FakeResponse(200, {"status_code": "FINISHED"}),
        FakeResponse(200, {"id": "IG_CAROUSEL"}),
    ]
    assert fb.post_instagram_carousel([poster, photo], "caption") == "IG_CAROUSEL"
    uploads = [c["file"] for c in api.calls if c["file"]]
    assert len(uploads) == 2 and all(u.endswith(".jpg") for u in uploads)          # JPEG only
    items = [c["data"] for c in api.calls if c["url"].endswith("/IG/media") and c["data"].get("is_carousel_item")]
    assert [d["image_url"] for d in items] == ["https://cdn/1.jpg", "https://cdn/2.jpg"]
    assert not any("caption" in d for d in items)                                  # the caption is the carousel's
    carousel = next(c["data"] for c in api.calls if (c["data"] or {}).get("media_type") == "CAROUSEL")
    assert carousel["children"] == "c1,c2" and carousel["caption"] == "caption"
    assert api.calls[-1]["url"].endswith("/IG/media_publish") and api.calls[-1]["data"]["creation_id"] == "carousel"
    assert photo.exists() and Image.open(photo).size == (30, 40)                   # the original is never touched


def test_extra_carousel_photos_are_turned_upright_and_cropped_to_the_posters_shape(tmp_path):
    photo = tmp_path / "phone.jpg"
    stored = Image.new("RGB", (40, 30))
    exif = stored.getexif()
    exif[0x0112] = 6                                    # "rotate 90°": the phone held it upright, 30 wide x 40 tall
    stored.save(photo, exif=exif)
    folder = tmp_path / "out"
    folder.mkdir()
    assert Image.open(fb._to_jpeg(photo, folder)).size == (30, 40)
    cropped = fb._to_jpeg(photo, folder, shape=(1080, 1080))
    assert Image.open(cropped).size == (1080, 1080) and cropped.parent == folder and photo.exists()


def test_an_instagram_carousel_takes_two_to_ten_images(api, poster):
    for count in (1, 11):
        with pytest.raises(ValueError, match="2 to 10"):
            fb.post_instagram_carousel([poster] * count, "c")
    assert api.calls == []
