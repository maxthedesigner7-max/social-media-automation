"""The photo pipeline: look at a photo, improve it for a poster, and crop it well.

Nothing here touches a stored photo. A photo is analysed and improved each time a poster is drawn (or a carousel is
posted), from the file as it was uploaded, so switching the pipeline off gives the untouched photo straight back.

- analyze()   what the photo is like (size, light, contrast, colour, sharpness) and what is wrong with it, in words a
              person can act on ("retake it in daylight"), with a score.
- enhance()   a gentle, adaptive improvement: only what this photo needs (lift a dark one, add life to a flat or dull
              one, a little sharpening), so nothing looks over-processed and one already in the sweet spot comes back
              almost as it went in.
- smart_fit() crop to a shape by keeping the most detailed part of the picture rather than always the centre, and,
              for a photo that would lose most of itself (a tall phone shot in a wide frame), show the whole photo over
              a blurred copy of itself instead of cutting it up.
- prepare()   fit + enhance: what a poster layout asks for.
- clean_upload() what an upload is turned into on arrival: upright, metadata (and GPS location) removed, not larger
              than needed, saved as JPEG.
"""
from __future__ import annotations

import io
import tempfile
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageEnhance, ImageFilter, ImageOps, ImageStat

MAX_SIDE = 2560                 # the longest side an uploaded photo is kept at (a poster is 1080 wide)
JPEG_QUALITY = 90
BLUR_FILL_BELOW = 0.58          # share of the photo a crop would keep, under which the whole photo is shown instead
RECOMMENDED_LONG_SIDE = 1080    # a full-width poster photo is 1080 pixels wide; smaller ones are enlarged and go soft
MIN_LONG_SIDE = 720
# sharpness() below SOFT_BAD is blurry, below SOFT_WARN a little soft. Measured on real photos, saved as JPEGs (whose
# blockiness fakes fine detail): sharp ones score about 0.95, and blurred by 2, 3 and 4 or more pixels about 0.69, 0.47
# and 0.32 or less.
SOFT_BAD = 0.36
SOFT_WARN = 0.62
SHARPNESS_SIZE = 640            # the picture is judged at this size (a poster shows it at 1080 or less)
SHARPNESS_PROBE = 1.2           # and blurred by this much to see how much fine detail was there to lose

_LAPLACIAN = ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], scale=1, offset=128)


# ---------------------------------------------------------------------------- looking at a photo

def _small_gray(image: Image.Image, longest: int = 800) -> Image.Image:
    gray = ImageOps.grayscale(image)
    gray.thumbnail((longest, longest), Image.Resampling.BILINEAR)
    return gray


def _detail(gray: Image.Image) -> float:
    """How much fine detail there is: the variance of the Laplacian (an edge filter). The outer ring of pixels is left
    out: the filter can't work there, and it would make a perfectly plain image look detailed."""
    edges = gray.filter(_LAPLACIAN).crop((1, 1, gray.width - 1, gray.height - 1))
    return ImageStat.Stat(edges).var[0]


def sharpness(image: Image.Image) -> float:
    """0 (a soft photo: blurring it changes nothing) to 1 (a sharp one: blurring it wipes out its fine detail)."""
    gray = _small_gray(image, SHARPNESS_SIZE)
    before = _detail(gray)
    if before < 1e-6:
        return 1.0
    return max(0.0, min(1.0, 1 - _detail(gray.filter(ImageFilter.GaussianBlur(SHARPNESS_PROBE))) / before))


def _issue(code: str, level: str, text: str, tip: str) -> dict:
    return {"code": code, "level": level, "text": text, "tip": tip}


def analyze(image: Image.Image, full_size: tuple[int, int] | None = None) -> dict:
    """{"width", "height", "brightness", "contrast", "saturation", "sharpness", "issues", "score", "verdict"}.
    brightness and contrast are 0-255 (mean and spread of the light), saturation and sharpness 0-1; issues are
    {"code", "level" ("warn" or "bad"), "text", "tip"}; verdict is "good", "ok" or "weak". `full_size` is the photo's
    real size when `image` is a smaller copy of it (so the size checks judge the real photo)."""
    width, height = full_size or image.size
    small = image.convert("RGB")
    small.thumbnail((600, 600), Image.Resampling.BILINEAR)
    gray_stat = ImageStat.Stat(ImageOps.grayscale(small))
    brightness, contrast = gray_stat.mean[0], gray_stat.stddev[0]
    saturation = ImageStat.Stat(small.convert("HSV")).mean[1] / 255
    soft = sharpness(image)
    long_side = max(width, height)
    issues = []
    if long_side < MIN_LONG_SIDE:
        issues.append(_issue("small", "bad", f"Only {long_side} pixels across: too small for a sharp poster.",
                             "Use the original from the camera, not a screenshot or a forwarded copy."))
    elif long_side < RECOMMENDED_LONG_SIDE:
        issues.append(_issue("small", "warn", f"{long_side} pixels across: it will be enlarged for the poster and look "
                                              "a little soft.", "Use the original from the camera if you have it."))
    if brightness < 45:
        issues.append(_issue("dark", "bad", "Very dark.", "Retake it in daylight, or with the lights on."))
    elif brightness < 75:
        issues.append(_issue("dark", "warn", "A little dark.", "The pipeline lightens it; daylight is better still."))
    elif brightness > 205:
        issues.append(_issue("bright", "warn", "Very bright: detail in the light areas is lost.",
                             "Retake it with less window or sun in the frame."))
    if contrast < 32:
        issues.append(_issue("flat", "warn", "Flat and low in contrast.", "Retake it with more light on the room."))
    if soft < SOFT_BAD:
        issues.append(_issue("soft", "bad", "Blurry.", "Hold the phone still, or tap to focus, and retake it."))
    elif soft < SOFT_WARN:
        issues.append(_issue("soft", "warn", "A little soft.", "Tap the screen to focus and hold still."))
    aspect = width / height if height else 1
    if aspect < 0.62 or aspect > 2.2:
        issues.append(_issue("shape", "warn", "A very tall or wide shape: much of it is cropped for a square poster.",
                             "Take it in landscape (a normal photo shape) for listings."))
    score = 100 - sum(35 if i["level"] == "bad" else 15 for i in issues)
    score = max(0, min(100, score))
    verdict = "good" if score >= 85 else "ok" if score >= 60 else "weak"
    return {"width": width, "height": height, "brightness": round(brightness), "contrast": round(contrast),
            "saturation": round(saturation, 2), "sharpness": round(soft, 2), "issues": issues, "score": score,
            "verdict": verdict}


@lru_cache(maxsize=256)
def _report_for(path: str, mtime_ns: int) -> dict:
    with Image.open(path) as img:
        width, height = img.size
        if img.getexif().get(0x0112) in (5, 6, 7, 8):        # stored sideways: the real shape is the other way round
            width, height = height, width
        if img.format == "JPEG":
            img.draft("RGB", (1600, 1600))                    # decode big JPEGs smaller (analysis needn't see all)
        picture = ImageOps.exif_transpose(img).convert("RGB")
    return analyze(picture, full_size=(width, height))


def report_for(path) -> dict | None:
    """analyze() for a photo file, kept until the file changes. None if the file can't be read as a photo."""
    path = Path(path)
    try:
        return dict(_report_for(str(path), path.stat().st_mtime_ns))
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None


def notes(report: dict | None, name: str = "") -> list[str]:
    """What is wrong with a photo, as sentences to show its owner ("beach.jpg: Blurry. Tap to focus...")."""
    prefix = f"{name}: " if name else ""
    return [f"{prefix}{issue['text']} {issue['tip']}" for issue in (report or {}).get("issues", [])]


# ---------------------------------------------------------------------------- improving it

def enhance(image: Image.Image, report: dict | None = None) -> Image.Image:
    """The photo, improved only as much as it needs. `report` is analyze() of the whole photo (pass it when the image
    is a crop, so the crop is judged by the photo it came from)."""
    image = image.convert("RGB")
    report = report or analyze(image)
    brightness, contrast, saturation = report["brightness"], report["contrast"], report["saturation"]
    out = image
    if contrast < 58:                                       # flat: stretch the tones, more the flatter it is
        out = ImageOps.autocontrast(out, cutoff=0.4 + (58 - contrast) / 40)
    gamma = 0.80 if brightness < 95 else 0.90 if brightness < 118 else 1.10 if brightness > 178 else 1.0
    if gamma != 1.0:                                        # lift the shadows of a dark photo, calm a bright one
        table = [round(255 * (v / 255) ** gamma) for v in range(256)]
        out = out.point(table * 3)
    if saturation < 0.30:
        out = ImageEnhance.Color(out).enhance(1.25)         # a dull photo gets some life
    elif saturation < 0.40:
        out = ImageEnhance.Color(out).enhance(1.12)
    radius = max(1.0, min(out.size) / 700)                  # sharpen a little, more for a slightly soft photo
    percent = 70 if report["sharpness"] >= SOFT_WARN else 110
    return out.filter(ImageFilter.UnsharpMask(radius=radius, percent=percent, threshold=3))


# ---------------------------------------------------------------------------- cropping it

def _energy(gray: Image.Image) -> Image.Image:
    return gray.filter(ImageFilter.FIND_EDGES)


def _focus(image: Image.Image, target_ratio: float) -> tuple[float, float]:
    """Where to centre a crop of shape `target_ratio` (width / height): (x, y) as 0-1 fractions of the photo. It is
    the most detailed window along the axis that has room to move, with a light pull towards the middle so a photo
    of mostly nothing (a clear sky) doesn't swing the crop to a corner."""
    width, height = image.size
    gray = _small_gray(image, 240)
    energy = _energy(gray)
    if width / height > target_ratio:                        # too wide: the crop slides left and right
        span, window = gray.width, max(1, round(gray.height * target_ratio))
        profile = list(energy.resize((span, 1), Image.Resampling.BOX).tobytes())
    else:                                                    # too tall: it slides up and down
        span, window = gray.height, max(1, round(gray.width / target_ratio))
        profile = list(energy.resize((1, span), Image.Resampling.BOX).tobytes())
    window = min(window, span)
    if window >= span:
        return 0.5, 0.5
    sums = [sum(profile[:window])]
    for start in range(1, span - window + 1):
        sums.append(sums[-1] + profile[start + window - 1] - profile[start - 1])
    middle = (span - window) / 2
    best = max(range(len(sums)), key=lambda s: sums[s] * (1 - 0.18 * abs(s - middle) / max(middle, 1)))
    centre = (best + window / 2) / span
    return (centre, 0.5) if width / height > target_ratio else (0.5, centre)


def kept_share(size: tuple[int, int], target: tuple[int, int]) -> float:
    """The share of the photo a cover crop to `target` keeps (1 = all of it)."""
    (iw, ih), (tw, th) = size, target
    scale = max(tw / iw, th / ih)
    return (tw * th) / (iw * scale * ih * scale)


def smart_fit(image: Image.Image, width: int, height: int) -> Image.Image:
    """The photo as exactly width x height: the most detailed part of it, or - if a crop would cut most of it away
    - the whole photo over a soft, darkened copy of itself."""
    image = image.convert("RGB")
    if kept_share(image.size, (width, height)) < BLUR_FILL_BELOW:
        backdrop = ImageOps.fit(image, (width, height), Image.Resampling.BILINEAR)
        backdrop = backdrop.filter(ImageFilter.GaussianBlur(max(width, height) / 32))
        backdrop = ImageEnhance.Brightness(backdrop).enhance(0.62)
        fitted = ImageOps.contain(image, (width, height), Image.Resampling.LANCZOS)
        backdrop.paste(fitted, ((width - fitted.width) // 2, (height - fitted.height) // 2))
        return backdrop
    return ImageOps.fit(image, (width, height), Image.Resampling.LANCZOS, centering=_focus(image, width / height))


def prepare(image: Image.Image, width: int, height: int, improve: bool = True) -> Image.Image:
    """What a poster layout asks for: the photo fitted to width x height, and (unless `improve` is False) improved."""
    image = image.convert("RGB")
    report = analyze(image) if improve else None
    fitted = smart_fit(image, width, height)
    return enhance(fitted, report) if improve else fitted


@contextmanager
def publishable(paths, improve: bool = True):
    """The photos as they should be posted to Facebook and Instagram: with `improve`, an improved JPEG copy of each
    (in a temporary folder, removed afterwards, under the same file name so a carousel keeps its order and names),
    otherwise the files themselves. A photo that can't be improved is posted as it is: this never blocks a post."""
    paths = [Path(p) for p in paths]
    if not improve or not paths:
        yield paths
        return
    with tempfile.TemporaryDirectory(prefix="sp-photos-") as folder:
        ready = []
        for path in paths:
            try:
                with Image.open(path) as img:
                    picture = ImageOps.exif_transpose(img).convert("RGB")
                copy = Path(folder) / f"{path.stem}.jpg"
                enhance(picture).save(copy, "JPEG", quality=92, optimize=True)
                ready.append(copy)
            except (OSError, ValueError, Image.DecompressionBombError):
                ready.append(path)
        yield ready


# ---------------------------------------------------------------------------- what an upload becomes

def clean_upload(data: bytes) -> tuple[bytes, tuple[int, int]]:
    """An uploaded photo as it is stored: upright, with all metadata (camera, time, GPS location) gone, no larger than
    MAX_SIDE, as a JPEG. Returns (bytes, (width, height)). Raises OSError if it can't be read."""
    with Image.open(io.BytesIO(data)) as img:
        picture = ImageOps.exif_transpose(img)
        if picture.mode in ("RGBA", "LA") or (picture.mode == "P" and "transparency" in picture.info):
            flat = Image.new("RGB", picture.size, (255, 255, 255))
            flat.paste(picture.convert("RGBA"), mask=picture.convert("RGBA").split()[3])
            picture = flat
        else:
            picture = picture.convert("RGB")
    if max(picture.size) > MAX_SIDE:
        picture.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=JPEG_QUALITY, optimize=True)         # no exif= argument: nothing is carried over
    return out.getvalue(), picture.size
