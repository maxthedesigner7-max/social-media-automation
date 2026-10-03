"""Publishes to the Swiss Properties LLC Facebook Page (single photo, multi-photo
carousel, or native video) and cross-posts to the linked Instagram account (a single
image, or a carousel for a listing with extra photos).

Requires a Page (not personal profile) and a Page access token with the
pages_manage_posts scope (plus instagram_basic + instagram_content_publish for
Instagram). See README.md for how to obtain a long-lived token.

Retry policy: calls that cannot create anything visible (reads, invisible
unpublished uploads, Instagram container creation) are retried on transient
failures. Calls that PUBLISH (a photo post, a feed post, a video, media_publish)
are never retried automatically - if the connection drops after Facebook
accepted the post, a retry would put it on the Page twice.

Note on video: this posts a regular Page video (appears in the Page's video
tab and feed). Facebook Reels use a separate, more complex resumable-upload
API that isn't implemented here.
"""
from __future__ import annotations

import json
import re
import tempfile
import time
from pathlib import Path

import requests
from PIL import Image, ImageOps

import config

GRAPH_URL = f"https://graph.facebook.com/{config.FB_GRAPH_API_VERSION}"

# Graph API error codes worth retrying: 1/2 = unexpected/temporary, 4/17/32/613 = rate limits.
_TRANSIENT_CODES = {1, 2, 4, 17, 32, 613}
_RETRIES = 3
_BACKOFF_SECONDS = 2.0

IG_CAPTION_LIMIT = 2200
IG_CONTAINER_POLLS = 5
IG_CONTAINER_POLL_SECONDS = 2.0
IG_CAROUSEL_MAX = 10       # Instagram's limit per carousel
IG_WIDTH = 1080


class GraphError(RuntimeError):
    """A Graph API call failed.

    `transient`: trying again later could help.
    `ambiguous`: a PUBLISHING call lost its connection after the request was
    sent, so Facebook may have accepted it anyway - the caller must not simply retry.
    """

    def __init__(self, message: str, *, code=None, transient: bool = False, ambiguous: bool = False):
        super().__init__(message)
        self.code = code
        self.transient = transient
        self.ambiguous = ambiguous


def _lost_after_sending(error: requests.exceptions.RequestException) -> bool:
    """True if the request probably reached Facebook before the connection failed
    (as opposed to never connecting at all)."""
    if isinstance(error, (requests.exceptions.ReadTimeout, requests.exceptions.ChunkedEncodingError)):
        return True
    text = str(error)
    return isinstance(error, requests.exceptions.ConnectionError) and any(
        marker in text for marker in ("Connection aborted", "RemoteDisconnected", "Connection reset")
    )


def _graph(method: str, path: str, *, action: str, retry: bool, timeout: int = 60,
           params: dict | None = None, data: dict | None = None, file_path: Path | None = None) -> dict:
    """One Graph API call with uniform error handling. Returns the parsed JSON body.

    `path` is relative to the Graph root (e.g. "123/photos"); the access token
    is added here. `retry=True` retries transient failures - only pass it for
    calls that can't create a visible duplicate (see module docstring).
    """
    config.require_env("FB_PAGE_ACCESS_TOKEN")
    url = f"{GRAPH_URL}/{path}"
    attempts = _RETRIES if retry else 1
    last_error = GraphError(f"Facebook request to {action} did not run.")

    for attempt in range(attempts):
        if attempt:
            time.sleep(_BACKOFF_SECONDS * (2 ** (attempt - 1)))
        try:
            kwargs: dict = {"timeout": timeout}
            if method == "GET" or method == "DELETE":
                kwargs["params"] = {**(params or {}), "access_token": config.FB_PAGE_ACCESS_TOKEN}
            else:
                kwargs["data"] = {**(data or {}), "access_token": config.FB_PAGE_ACCESS_TOKEN}
            if file_path is not None:
                with open(file_path, "rb") as handle:
                    response = requests.request(method, url, files={"source": handle}, **kwargs)
            else:
                response = requests.request(method, url, **kwargs)
        except requests.exceptions.RequestException as e:
            last_error = GraphError(
                f"Could not reach Facebook while trying to {action}: {e}",
                transient=True, ambiguous=(not retry) and _lost_after_sending(e),
            )
            continue

        try:
            body = response.json()
        except ValueError:
            body = None

        if response.status_code == 200 and isinstance(body, dict) and "error" not in body:
            return body

        error = body.get("error", {}) if isinstance(body, dict) else {}
        code = error.get("code")
        message = error.get("message") or response.text[:200] or f"HTTP {response.status_code}"
        detail = f" [subcode {error['error_subcode']}]" if error.get("error_subcode") else ""
        transient = response.status_code >= 500 or code in _TRANSIENT_CODES
        last_error = GraphError(f"Facebook API error while trying to {action} ({code}){detail}: {message}",
                                code=code, transient=transient)
        if not transient:
            break

    raise last_error


def _post_id(body: dict) -> str:
    post_id = body.get("post_id") or body.get("id")
    if not post_id:
        raise GraphError("Facebook accepted the request but returned no post id.")
    return str(post_id)


def post_photo(image_path: Path, caption: str) -> str:
    """Uploads image_path directly (no public hosting needed) with caption as the post text.
    Returns the Facebook post id (savable for later review/deletion).
    """
    config.require_env("FB_PAGE_ID", "FB_PAGE_ACCESS_TOKEN")
    body = _graph("POST", f"{config.FB_PAGE_ID}/photos", action="post the photo", retry=False,
                  data={"caption": caption}, file_path=image_path)
    return _post_id(body)


def _upload_unpublished_photo(image_path: Path) -> str:
    """Uploads a photo without creating a visible post - used to build a carousel
    and to get a public URL for Instagram. Invisible, so safe to retry."""
    config.require_env("FB_PAGE_ID", "FB_PAGE_ACCESS_TOKEN")
    body = _graph("POST", f"{config.FB_PAGE_ID}/photos", action="upload a photo", retry=True,
                  data={"published": "false"}, file_path=image_path)
    if not body.get("id"):
        raise GraphError("Facebook accepted the photo but returned no id.")
    return str(body["id"])


def post_carousel(image_paths: list[Path], caption: str) -> str:
    """Posts multiple photos as one multi-photo Page post. First image is the cover."""
    config.require_env("FB_PAGE_ID", "FB_PAGE_ACCESS_TOKEN")
    if len(image_paths) < 2:
        raise ValueError("post_carousel needs at least 2 images - use post_photo for a single image.")

    photo_ids = [_upload_unpublished_photo(p) for p in image_paths]
    body = _graph(
        "POST", f"{config.FB_PAGE_ID}/feed", action="publish the carousel", retry=False,
        data={"message": caption, "attached_media": json.dumps([{"media_fbid": pid} for pid in photo_ids])},
    )
    return _post_id(body)


def post_video(video_path: Path, caption: str) -> str:
    """Uploads and publishes a native Page video (not a Reel - see module docstring)."""
    config.require_env("FB_PAGE_ID", "FB_PAGE_ACCESS_TOKEN")
    body = _graph("POST", f"{config.FB_PAGE_ID}/videos", action="post the video", retry=False, timeout=300,
                  data={"description": caption}, file_path=video_path)
    return _post_id(body)


# --- Instagram ---------------------------------------------------------------

def get_page_name() -> str:
    """The name of the Page the token belongs to. Read-only; the setup check uses it to prove the token works and
    matches FB_PAGE_ID."""
    config.require_env("FB_PAGE_ID", "FB_PAGE_ACCESS_TOKEN")
    body = _graph("GET", f"{config.FB_PAGE_ID}", action="look up the Page", retry=True, timeout=20,
                  params={"fields": "name"})
    return str(body.get("name") or "")


def get_instagram_account_id() -> str:
    """Looks up the Instagram professional account linked to the configured Page.

    Requires the Page token to also carry instagram_basic and
    instagram_content_publish (in addition to the Facebook-only scopes) -
    see README.md.
    """
    config.require_env("FB_PAGE_ID", "FB_PAGE_ACCESS_TOKEN")
    body = _graph("GET", f"{config.FB_PAGE_ID}", action="find the linked Instagram account", retry=True,
                  timeout=30, params={"fields": "instagram_business_account"})
    ig_account = body.get("instagram_business_account")
    if not ig_account:
        raise RuntimeError("No Instagram professional account is linked to this Facebook Page.")
    return ig_account["id"]


def _to_jpeg(image_path: Path, folder: Path, shape: tuple[int, int] | None = None) -> Path:
    """A JPEG copy for Instagram (its API accepts JPEG only; posters are PNG), written into `folder` - never next to
    the original, which may itself be a .jpg that deleting the copy would then destroy. Phone photos are turned
    upright. With `shape` (width, height) the copy is centre-cropped to that shape, IG_WIDTH wide."""
    with Image.open(image_path) as img:
        picture = ImageOps.exif_transpose(img).convert("RGB")
    if shape:
        width, height = shape
        picture = ImageOps.fit(picture, (IG_WIDTH, round(IG_WIDTH * height / width)), Image.Resampling.LANCZOS)
    jpeg_path = folder / f"{len(list(folder.iterdir())):02d}-{image_path.stem}.jpg"
    picture.save(jpeg_path, "JPEG", quality=92, optimize=True)
    return jpeg_path


def ig_caption(caption: str) -> str:
    """Instagram rejects captions over 2,200 characters - trim at a word boundary."""
    if len(caption) <= IG_CAPTION_LIMIT:
        return caption
    return caption[: IG_CAPTION_LIMIT - 1].rsplit(None, 1)[0].rstrip() + "…"


def _public_photo_url(image_path: Path) -> str:
    """Instagram's API needs a public image URL, not a file upload - this
    uploads to Facebook (unpublished, invisible on the Page) purely to get
    one, reusing hosting that's already paid for and already authenticated.
    """
    photo_id = _upload_unpublished_photo(image_path)
    body = _graph("GET", photo_id, action="read the uploaded photo", retry=True, timeout=30,
                  params={"fields": "images"})
    images = body.get("images") or []
    if not images:
        raise RuntimeError("Uploaded photo has no accessible URL.")
    return images[0]["source"]  # first entry is the largest resolution


def _wait_for_container(container_id: str) -> None:
    """Best-effort: give Instagram a moment to finish processing before publishing.
    Publishing right away usually works for a single image, so any trouble
    reading the status is ignored - only an explicit ERROR aborts."""
    for _ in range(IG_CONTAINER_POLLS):
        try:
            body = _graph("GET", container_id, action="check the Instagram upload", retry=False, timeout=30,
                          params={"fields": "status_code"})
        except GraphError:
            return
        status = body.get("status_code")
        if status == "FINISHED":
            return
        if status in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram could not process the image (status {status}).")
        time.sleep(IG_CONTAINER_POLL_SECONDS)


def _publish_container(ig_id: str, container_id: str) -> str:
    _wait_for_container(container_id)
    published = _graph("POST", f"{ig_id}/media_publish", action="publish to Instagram", retry=False,
                       data={"creation_id": container_id})
    return str(published["id"])


def post_instagram_photo(image_path: Path, caption: str) -> str:
    """Posts a single image to the linked Instagram account. Returns the IG media id.

    Scope note: images only, never video/Reels (a separate, more involved IG API flow not built here).
    """
    ig_id = get_instagram_account_id()
    with tempfile.TemporaryDirectory(prefix="ig-") as folder:
        image_url = _public_photo_url(_to_jpeg(image_path, Path(folder)))

    # Creating the container makes nothing visible yet, so it is safe to retry.
    container = _graph("POST", f"{ig_id}/media", action="create the Instagram post", retry=True,
                       data={"image_url": image_url, "caption": ig_caption(caption)})
    return _publish_container(ig_id, container["id"])


def post_instagram_carousel(image_paths: list[Path], caption: str) -> str:
    """Posts 2 to 10 images as one Instagram carousel (a single swipeable post). Returns the IG media id.

    Instagram shows every image in the shape of the first one (the poster), so the others are centre-cropped to that
    shape here: what goes out is exactly what was decided, and a tall phone photo can't be refused for its shape.
    Everything before media_publish is invisible, so it is retried; the publish itself never is.
    """
    if not 2 <= len(image_paths) <= IG_CAROUSEL_MAX:
        raise ValueError(f"An Instagram carousel takes 2 to {IG_CAROUSEL_MAX} images.")
    ig_id = get_instagram_account_id()
    with tempfile.TemporaryDirectory(prefix="ig-") as tmp:
        folder = Path(tmp)
        with Image.open(image_paths[0]) as first:
            shape = ImageOps.exif_transpose(first).size
        jpegs = [_to_jpeg(image_paths[0], folder)] + [_to_jpeg(p, folder, shape) for p in image_paths[1:]]
        urls = [_public_photo_url(jpeg) for jpeg in jpegs]
    children = [
        _graph("POST", f"{ig_id}/media", action="add a photo to the Instagram carousel", retry=True,
               data={"image_url": url, "is_carousel_item": "true"})["id"]
        for url in urls
    ]
    container = _graph("POST", f"{ig_id}/media", action="create the Instagram carousel", retry=True,
                       data={"media_type": "CAROUSEL", "children": ",".join(children),
                             "caption": ig_caption(caption)})
    return _publish_container(ig_id, container["id"])


def delete_instagram_post(media_id: str) -> None:
    _graph("DELETE", media_id, action="delete the Instagram post", retry=False, timeout=30)


# --- reading / removing existing posts ----------------------------------------

def get_post_metrics(post_id: str) -> dict:
    """Current like/comment/share counts for a post - used by refresh_metrics.py."""
    body = _graph(
        "GET", post_id, action="fetch engagement metrics", retry=True, timeout=30,
        params={"fields": "likes.summary(true).limit(0),comments.summary(true).limit(0),shares"},
    )
    return {
        "likes": body.get("likes", {}).get("summary", {}).get("total_count", 0),
        "comments": body.get("comments", {}).get("summary", {}).get("total_count", 0),
        "shares": body.get("shares", {}).get("count", 0),
    }


_NUMERIC_ID = re.compile(r"^[0-9]{5,30}$")  # ASCII only: \d would also match Arabic-Indic digits


def get_lead(leadgen_id: str) -> dict:
    """The answers on one lead-form submission ({"created_time", "fields": {question name: answer}}). A webhook only
    carries the lead's id, so this is what turns it into a name, phone number and email. Needs the leads_retrieval
    permission on the Page token."""
    if not _NUMERIC_ID.match(str(leadgen_id)):
        raise ValueError("That isn't a lead id.")
    body = _graph("GET", str(leadgen_id), action="fetch the lead's details", retry=True, timeout=15,
                  params={"fields": "created_time,field_data"})
    fields: dict[str, str] = {}
    for entry in body.get("field_data") or []:
        if isinstance(entry, dict) and isinstance(entry.get("name"), str):
            values = entry.get("values")
            fields[entry["name"][:60]] = ", ".join(str(v) for v in values) if isinstance(values, list) else ""
    return {"created_time": body.get("created_time"), "fields": fields}


def get_sender_name(psid: str) -> str:
    """The name of someone who messaged the Page ("" if Facebook doesn't say). Best effort: needs pages_messaging."""
    if not _NUMERIC_ID.match(str(psid)):
        raise ValueError("That isn't a Facebook user id.")
    body = _graph("GET", str(psid), action="look up who sent a message", retry=True, timeout=10,
                  params={"fields": "name,first_name,last_name"})
    return str(body.get("name") or " ".join(p for p in (body.get("first_name"), body.get("last_name")) if p) or "")


def delete_post(post_id: str) -> None:
    """Safety-net helper for the 'review after posting' workflow - removes a live post."""
    _graph("DELETE", post_id, action="delete the post", retry=False, timeout=30)
