"""The photo library (photo_library.py): safe names, cleaning on the way in, and which photo a post uses."""
import io
import json
import random

import pytest
from PIL import Image, ImageDraw

import config
import photo_library as lib


def picture(size=(1400, 1000), seed=1, fmt="JPEG"):
    rng = random.Random(seed)
    image = Image.new("RGB", size, (120, 118, 112))
    draw = ImageDraw.Draw(image)
    for _ in range(300):
        x, y = rng.randrange(size[0]), rng.randrange(size[1])
        shift = rng.randrange(-110, 111)
        draw.rectangle([x, y, x + rng.randrange(20, 160), y + rng.randrange(20, 160)],
                       fill=tuple(max(0, min(255, c + shift)) for c in (120, 118, 112)))
    out = io.BytesIO()
    image.save(out, fmt)
    return out.getvalue()


@pytest.fixture
def library(isolated_project):
    return isolated_project / "content" / "library"


def test_an_empty_library_has_no_photos_and_no_folder_is_needed(isolated_project):
    assert lib.names() == [] and lib.count() == 0 and lib.resolve({"id": "t1"}) is None


def test_adding_a_photo_stores_a_clean_jpeg_under_a_safe_name_and_reports_on_it(library):
    name, report = lib.add(picture(fmt="PNG"), "My Ajman Tower (final).PNG")
    assert lib.NAME.match(name) and name.startswith("my-ajman-tower-final-") and name.endswith(".jpg")
    assert (library / name).is_file() and Image.open(library / name).format == "JPEG"
    assert report["verdict"] == "good" and lib.names() == [name] and lib.count() == 1


@pytest.mark.parametrize("original, start", [("", "photo-"), ("../../etc/passwd", "passwd-"), ("صورة.jpg", "photo-"),
                                               ("A" * 200 + ".jpg", "a" * 40 + "-"), ("..", "photo-")])
def test_whatever_the_file_was_called_the_stored_name_is_plain_and_safe(library, original, start):
    name, _ = lib.add(picture(), original)
    assert lib.NAME.match(name) and name.startswith(start) and "/" not in name and ".." not in name


def test_a_photo_that_cannot_be_read_is_refused_and_nothing_is_stored(library):
    with pytest.raises(OSError):
        lib.add(b"not a photo", "x.jpg")
    assert lib.names() == []


def test_the_library_has_a_size_limit(library, monkeypatch):
    monkeypatch.setattr(lib, "MAX_PHOTOS", 2)
    lib.add(picture(seed=1), "a.jpg")
    lib.add(picture(seed=2), "b.jpg")
    with pytest.raises(ValueError, match="at most 2"):
        lib.add(picture(seed=3), "c.jpg")
    assert lib.count() == 2


@pytest.mark.parametrize("bad", ["../x.jpg", "a/b.jpg", "x.png", "", None, 7, "X.jpg", "-a.jpg", "a b.jpg", ".hidden.jpg"])
def test_a_name_that_could_reach_outside_the_library_is_never_a_photo(library, bad):
    lib.add(picture(), "real.jpg")
    assert lib.path_for(bad) is None and not lib.delete(bad if isinstance(bad, str) else "x.jpg")


def test_deleting_removes_the_file(library):
    name, _ = lib.add(picture(), "a.jpg")
    assert lib.path_for(name) is not None and lib.delete(name) and lib.path_for(name) is None
    assert not lib.delete(name) and lib.count() == 0


def test_a_post_uses_the_photo_chosen_for_it_none_or_an_automatic_one(library):
    a, _ = lib.add(picture(seed=1), "a.jpg")
    b, _ = lib.add(picture(seed=2), "b.jpg")
    assert lib.resolve({"id": "t1", "background_photo": a}).name == a
    assert lib.resolve({"id": "t1", "background_photo": lib.NONE}) is None
    automatic = [lib.resolve({"id": f"t{n}"}).name for n in range(30)]
    assert set(automatic) == {a, b}                                        # both get used across posts
    assert automatic == [lib.resolve({"id": f"t{n}"}).name for n in range(30)]      # and each post always gets the same


def test_a_photo_that_has_since_been_deleted_falls_back_to_an_automatic_choice(library):
    a, _ = lib.add(picture(seed=1), "a.jpg")
    keep, _ = lib.add(picture(seed=2), "b.jpg")
    lib.delete(a)
    assert lib.resolve({"id": "t1", "background_photo": a}).name == keep
    assert lib.resolve({"id": "t1", "background_photo": "../../secret.jpg"}).name == keep


def test_usage_counts_the_posts_that_chose_a_photo_by_name(library):
    queue = [{"id": "a", "background_photo": "x-1.jpg"}, {"id": "b", "background_photo": "x-1.jpg"},
             {"id": "c", "background_photo": lib.NONE}, {"id": "d"}, {"id": "e", "background_photo": "y-2.jpg"}]
    assert lib.usage(queue) == {"x-1.jpg": 2, "y-2.jpg": 1}


def test_the_library_lives_in_the_content_folder_so_it_is_committed_with_the_rest():
    assert config.LIBRARY_DIR.parts[-2:] == ("content", "library")


# ---------------------------------------------------------------- the automatic choice leaves out weak photos

def dark_small():
    image = Image.open(io.BytesIO(picture((640, 480), seed=8))).point([v // 3 for v in range(256)] * 3)
    out = io.BytesIO()
    image.save(out, "JPEG")
    return out.getvalue()


def test_the_index_remembers_each_photos_verdict_and_forgets_deleted_ones(library):
    good, _ = lib.add(picture(), "good.jpg")
    weak, _ = lib.add(dark_small(), "weak.jpg")
    assert lib.verdicts() == {good: "good", weak: "weak"}
    assert set(json.loads((library / "index.json").read_text())) == {good, weak}
    lib.delete(weak)
    assert lib.verdicts() == {good: "good"} and set(json.loads((library / "index.json").read_text())) == {good}


def test_the_automatic_choice_never_picks_a_weak_photo_while_a_better_one_exists(library):
    good, _ = lib.add(picture(), "good.jpg")
    weak, _ = lib.add(dark_small(), "weak.jpg")
    assert lib.verdicts()[weak] == "weak"
    assert {lib.resolve({"id": f"t{n}"}).name for n in range(40)} == {good}
    assert lib.resolve({"id": "t1", "background_photo": weak}).name == weak        # but you can still choose it yourself


def test_when_every_photo_is_weak_one_is_still_used_rather_than_none(library):
    weak, _ = lib.add(dark_small(), "weak.jpg")
    assert lib.resolve({"id": "t1"}).name == weak


def test_a_photo_put_in_the_folder_by_hand_is_looked_at_and_indexed(library):
    library.mkdir(parents=True)
    (library / "by-hand.jpg").write_bytes(picture())
    assert lib.verdicts() == {"by-hand.jpg": "good"} and (library / "index.json").is_file()


def test_a_damaged_index_is_rebuilt_not_trusted(library):
    name, _ = lib.add(picture(), "a.jpg")
    for text in ("not json", "[]", '{"a": 1}', json.dumps({name: {"nope": 1}})):
        (library / "index.json").write_text(text)
        assert lib.verdicts() == {name: "good"}


def test_the_index_is_not_mistaken_for_a_photo(library):
    lib.add(picture(), "a.jpg")
    assert "index.json" not in lib.names() and lib.count() == 1
