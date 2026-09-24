"""Ready-made replies to people who enquire, in English and Arabic, filled in with their name and, when they asked
about a listing, its details.

The dashboard shows them on a lead's page and in the Facebook inbox; a person reads, edits and sends them (WhatsApp
opens with the text ready, or it is copied to paste on Facebook). Nothing here sends anything, and nothing is made
up: a reply that needs a listing is only offered when the enquiry came from one, and a fact the listing doesn't have
is left out rather than guessed.
"""
from __future__ import annotations

from urllib.parse import quote

import config

BRAND = config.BRAND_NAME.replace(" LLC", "")
LANGUAGES = {"en": "English", "ar": "العربية"}

# (key, label, needs a listing, {language: text}). {hello}: "Hello Ahmed" / "مرحبًا أحمد"; {place}: the listing's
# name in quotes, or "the property"; {facts}: the listing's price, location, rooms and highlights, one per line.
TEMPLATES = (
    ("first", "First reply", False, {
        "en": "{hello}, thank you for contacting {brand}. I'd be glad to help. Are you looking to rent or to buy, and "
              "which area do you prefer? When is a good time to call you?",
        "ar": "{hello}، شكرًا لتواصلك مع {brand}. يسعدني مساعدتك. هل تبحث عن الإيجار أم الشراء، وما المنطقة التي "
              "تفضلها؟ ما الوقت المناسب للاتصال بك؟",
    }),
    ("listing", "The listing's details", True, {
        "en": "{hello}, thank you for your interest in {place}.\n\n{facts}\n\nWould you like to see it? Tell me which "
              "day suits you.",
        "ar": "{hello}، شكرًا لاهتمامك بـ {place}.\n\n{facts}\n\nهل ترغب في معاينته؟ أخبرني باليوم المناسب لك.",
    }),
    ("viewing", "Offer a viewing", False, {
        "en": "{hello}, I can show you {place} this week. Which day and time suit you?",
        "ar": "{hello}، يمكنني أن أريك {place} هذا الأسبوع. ما اليوم والوقت المناسبان لك؟",
    }),
    ("documents", "What you need to rent", False, {
        "en": "{hello}, to rent in Ajman you usually need a copy of your Emirates ID, passport and visa, and the "
              "security deposit. The tenancy contract is then registered with the municipality. Let me know if you "
              "have any questions.",
        "ar": "{hello}، للاستئجار في عجمان تحتاج عادةً إلى نسخة من الهوية الإماراتية وجواز السفر والإقامة، ومبلغ "
              "التأمين. بعد ذلك يُسجَّل عقد الإيجار لدى البلدية. أخبرني إن كان لديك أي سؤال.",
    }),
    ("follow_up", "Following up", False, {
        "en": "{hello}, just following up about {place}. Are you still looking? I'm happy to answer any questions or "
              "arrange a viewing.",
        "ar": "{hello}، أتابع معك بخصوص {place}. هل ما زلت تبحث؟ يسعدني الإجابة عن أي سؤال أو ترتيب موعد للمعاينة.",
    }),
    ("taken", "No longer available", False, {
        "en": "{hello}, thank you for asking. Unfortunately {place} is no longer available, but we have similar "
              "options in {area}. Would you like me to send you a few?",
        "ar": "{hello}، شكرًا لسؤالك. للأسف لم يعد {place} متاحًا، لكن لدينا خيارات مشابهة في {area}. هل ترغب أن أرسل "
              "لك بعضها؟",
    }),
)
GENERIC_PLACE = {"en": "the property", "ar": "العقار"}
GENERIC_AREA = {"en": "Ajman", "ar": "عجمان"}
QUOTES = {"en": "\u201c{}\u201d", "ar": "\u00ab{}\u00bb"}         # a listing's name, quoted the way each language does


def _first_name(name) -> str:
    first = str(name or "").strip().split(" ")[0]
    return "" if first.lower() in ("someone", "facebook", "unnamed") else first


def _facts(listing: dict, language: str) -> str:
    """The listing's facts, one per line, only the ones it has."""
    labels = {"en": ("Price", "Location", "Highlights"), "ar": ("السعر", "الموقع", "المميزات")}[language]
    rooms = []
    for field, one, many, arabic_label in (("bedrooms", "bedroom", "bedrooms", "غرف النوم"),
                                            ("bathrooms", "bathroom", "bathrooms", "الحمامات")):
        count = listing.get(field)
        if count and language == "en":
            rooms.append(f"{count} {one if str(count) == '1' else many}")
        elif count:
            rooms.append(f"{arabic_label}: {count}")
    highlights = ", ".join(str(h) for h in (listing.get("highlights") or []) if str(h).strip())
    lines = [f"{labels[0]}: {listing['price']}" if listing.get("price") else "",
             f"{labels[1]}: {listing['location']}" if listing.get("location") else "",
             ", ".join(rooms) if language == "en" else "، ".join(rooms),
             f"{labels[2]}: {highlights}" if highlights else ""]
    return "\n".join(line for line in lines if line)


def options(name, listing: dict | None = None) -> list[dict]:
    """Every reply that fits this enquiry, in both languages: [{"key", "label", "en", "ar"}]. `listing` is the queue
    item the enquiry came from, if it was a listing (or None)."""
    first = _first_name(name)
    out = []
    for key, label, needs_listing, texts in TEMPLATES:
        if needs_listing and not listing:
            continue
        found = {"key": key, "label": label}
        for language, text in texts.items():
            title = str((listing or {}).get("title") or "").strip()
            place = QUOTES[language].format(title) if title else GENERIC_PLACE[language]
            hello = {"en": f"Hello {first}" if first else "Hello", "ar": f"مرحبًا {first}" if first else "مرحبًا"}
            found[language] = text.format(hello=hello[language], brand=BRAND, place=place,
                                          area=(listing or {}).get("location") or GENERIC_AREA[language],
                                          facts=_facts(listing, language) if listing else "")
        out.append(found)
    return out


def whatsapp_link(phone: str, text: str = "") -> str:
    """A wa.me link that opens a chat with this number, with `text` ready to send (the person presses Send)."""
    digits = "".join(ch for ch in str(phone or "") if ch.isdigit())
    return f"https://wa.me/{digits}" + (f"?text={quote(text)}" if text else "")
