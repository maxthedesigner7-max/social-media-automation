"""Generates on-brand captions + poster copy for a content-queue item via the Claude API.

Facts (price, beds, location, promo terms, ...) always come from the queue
item itself, never from the model - the prompt explicitly forbids inventing
numbers or claims for a real business's public page, and _unverified_claims()
enforces it after the fact: a listing/promotion caption containing a number
that isn't in the item's facts is rejected instead of posted.
"""
from __future__ import annotations

import json
import re
import unicodedata

import config
import llm_utils

SYSTEM_PROMPT = f"""You write Facebook content for {config.BRAND_NAME}, a real estate agency \
in Ajman, UAE ({config.TAGLINE}). Voice: professional, warm, locally credible - never hype-y, \
never clickbait, no excessive emoji (at most 1-2).

Hard rule: only use facts given to you in the user message (price, size, beds/baths, location, \
promo terms). Never invent, estimate, or embellish a number, amenity, or claim. For general tips \
or awareness posts with no specific facts attached, stick to widely-known general knowledge about \
renting or property in the UAE - do not state a specific statistic, percentage or price you \
cannot verify.

Always respond with ONLY a JSON object, no markdown fences, no commentary, matching exactly:
{{"headline": "...", "body": "...", "caption": "...", "caption_ar": "...", "hashtags": ["...", "..."], \
"headline_ar": "...", "body_ar": "..."}}

- headline: <=70 characters, goes on the poster image itself. Not used for video posts.
- body: <=140 characters, short supporting line, also goes on the poster image. Not used for video posts.
- caption: 2-5 sentences for the Facebook post text itself, ends with a soft call to action \
(contact/WhatsApp/visit) using the contact details given.
- caption_ar: a natural Arabic translation of the caption for a UAE audience - not a literal \
word-for-word translation, same call to action, same hard rule about not inventing facts.
- hashtags: 5-8 relevant hashtags, no leading #, lowercase, no spaces.
- headline_ar: the headline in natural Arabic for the Arabic version of the poster, <=70 characters. Same meaning \
and the same hard rule about not inventing facts; not a word-for-word translation.
- body_ar: the supporting line in Arabic, <=140 characters.
"""

REQUIRED_KEYS = ("headline", "body", "caption", "caption_ar", "hashtags")
MAX_HEADLINE_CHARS = 100
MAX_BODY_CHARS = 200
MAX_HASHTAGS = 10
GENERATION_ATTEMPTS = 2


def _facts(item: dict) -> dict:
    if item["type"] == "listing":
        return {
            "type": "listing",
            "title": item.get("title"),
            "price": item.get("price"),
            "bedrooms": item.get("bedrooms"),
            "bathrooms": item.get("bathrooms"),
            "location": item.get("location"),
            "highlights": item.get("highlights", []),
        }
    if item["type"] == "promotion":
        return {"type": "promotion", "title": item.get("title"), "details": item.get("details")}
    if item["type"] == "video":
        return {"type": "video", "title": item.get("title")}
    return {"type": item["type"], "topic": item.get("topic")}


def _user_prompt(item: dict) -> str:
    instruction = {
        "listing": "Write a listing post using ONLY the facts below.",
        "promotion": "Write a promotion post using ONLY the offer details below.",
        "video": (
            "Write a caption for a video post about this. There is no poster image - "
            "the video is the visual, so headline/body can be brief filler."
        ),
    }.get(item["type"], "Write a general tip/awareness post expanding on this topic.")

    contact = {
        "phone": config.PHONE,
        "website": config.WEBSITE,
        "whatsapp": config.WHATSAPP_LINK,
    }
    return (
        f"{instruction}\n\nFacts:\n{json.dumps(_facts(item), indent=2)}\n\n"
        f"Contact details to reference in the caption's call to action:\n{json.dumps(contact, indent=2)}"
    )


# --- validation ----------------------------------------------------------------

_NUMBER = re.compile(r"\d+(?:[.,٫٬]\d+)*")  # 45,000 / 2.5 / ٤٥٬٠٠٠ as one token
_CURRENCY = r"(?:(?<![A-Za-z])(?:AED|Dhs?|dirhams?)(?![A-Za-z])|درهم)"
_PERCENT_OR_MONEY = re.compile(
    rf"\d\s*[%\u066a]|\d\s*(?:percent|per cent)\b|{_CURRENCY}\s*\d|\d[\d,.]*\s*{_CURRENCY}",  # \u066a = the Arabic %
    re.IGNORECASE,
)


def _ascii_digits(text: str) -> str:
    """Arabic-Indic digits -> ASCII, so an Arabic caption quoting the price still matches the facts."""
    return "".join(str(unicodedata.decimal(ch)) if unicodedata.decimal(ch, None) is not None else ch for ch in text)


def _digits(token: str) -> str:
    return re.sub(r"\D", "", token)


def _unverified_claims(item: dict, copy: dict) -> list[str]:
    """Numbers/amounts in the generated text that the item's facts don't back up.

    Listings and promotions: every number must appear in the facts or the
    contact details. Tips/awareness (no facts attached): no percentages or
    money amounts at all - structural numbers like "5 things to check" are fine.
    A heuristic guard, not a proof - it exists to catch the obvious
    hallucinated price or statistic before it goes on a real business's page.
    """
    text = _ascii_digits(" ".join(str(copy.get(k, "")) for k in ("headline", "body", "caption", "caption_ar",
                                                                     "headline_ar", "body_ar")))
    if item["type"] in ("listing", "promotion"):
        allowed_source = _ascii_digits(
            json.dumps(_facts(item), ensure_ascii=False) + " " + config.PHONE + " " + config.WHATSAPP_LINK
        )
        allowed = {_digits(m.group()) for m in _NUMBER.finditer(allowed_source)}
        return sorted({m.group() for m in _NUMBER.finditer(text) if _digits(m.group()) not in allowed})
    return sorted({m.group().strip() for m in _PERCENT_OR_MONEY.finditer(text)})


def _clean_hashtags(value) -> list[str]:
    if isinstance(value, str):
        value = re.split(r"[,\s]+", value)
    if not isinstance(value, list):
        return []
    seen: list[str] = []
    for tag in value:
        tag = re.sub(r"[^\w]", "", str(tag).lstrip("#").lower())
        if tag and tag not in seen:
            seen.append(tag)
    return seen[:MAX_HASHTAGS]


def _truncate(text: str, limit: int) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rsplit(" ", 1)[0].rstrip(",;:- ") + "…"


def _validate(item: dict, data: dict) -> dict:
    missing = [k for k in REQUIRED_KEYS if k not in data]
    if missing:
        raise ValueError(f"reply is missing fields {missing}")
    copy = {
        "headline": _truncate(str(data["headline"] or ""), MAX_HEADLINE_CHARS),
        "body": _truncate(str(data["body"] or ""), MAX_BODY_CHARS),
        "caption": str(data["caption"] or "").strip(),
        "caption_ar": str(data["caption_ar"] or "").strip(),
        "hashtags": _clean_hashtags(data["hashtags"]),
        # The Arabic poster text is optional (older replies and saved copy don't have it): "" means "none yet".
        "headline_ar": _truncate(str(data.get("headline_ar") or ""), MAX_HEADLINE_CHARS),
        "body_ar": _truncate(str(data.get("body_ar") or ""), MAX_BODY_CHARS),
    }
    if not copy["caption"]:
        raise ValueError("reply has an empty caption")
    if item["type"] != "video" and not copy["headline"]:
        raise ValueError("reply has an empty headline")
    bad = _unverified_claims(item, copy)
    if bad:
        raise ValueError(f"reply contains figures that are not in the provided facts: {', '.join(bad)}")
    return copy


def usable_override(item: dict) -> dict | None:
    """The saved, approved copy (from the poster editor) if it is complete enough
    to post as-is, else None - meaning fresh copy has to be generated.

    "Complete" = a caption, plus a headline for anything that gets a poster. A
    blank or half-filled override (e.g. the editor's AI seed failed and a theme
    pick auto-saved the empty form) must never be posted as if it were approved.
    """
    override = item.get("copy_override")
    if not isinstance(override, dict) or not str(override.get("caption") or "").strip():
        return None
    if item["type"] != "video" and not str(override.get("headline") or "").strip():
        return None
    return override


def generate_copy(item: dict) -> dict:
    """Returns {"headline", "body", "caption", "caption_ar", "hashtags"} for the given queue item.

    Retries once if the reply is malformed or breaks the no-invented-facts
    rule (the retry tells Claude exactly what was wrong); fails closed after that.
    """
    prompt = _user_prompt(item)
    last_problem = ""
    for _ in range(GENERATION_ATTEMPTS):
        text = llm_utils.ask(
            SYSTEM_PROMPT,
            prompt if not last_problem else f"{prompt}\n\nYour previous reply was rejected: {last_problem}. Fix that.",
        )
        try:
            return _validate(item, llm_utils.extract_json(text, dict))
        except ValueError as e:
            last_problem = str(e)
    raise RuntimeError(f"Claude did not produce usable copy after {GENERATION_ATTEMPTS} tries: {last_problem}")


if __name__ == "__main__":
    config.require_env("ANTHROPIC_API_KEY")
    sample_item = {"type": "tip", "topic": "3 things to check before signing a rental contract in Ajman"}
    print(json.dumps(generate_copy(sample_item), indent=2, ensure_ascii=False))
