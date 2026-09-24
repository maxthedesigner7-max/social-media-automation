"""One search over everything the dashboard keeps: posts, leads, the Facebook inbox, WhatsApp groups, and the
dashboard's own pages (so "permit" finds Posting rules).

Every word typed must appear somewhere in a result (in any of its fields). Case doesn't matter, and neither do
Arabic diacritics or the usual letter variants (أ إ آ ا, ة ه, ى ي), so an Arabic name is found however it was typed.
Phone numbers match on their digits, with or without the country code or a leading 0. Nothing here reads a file:
the page hands in what to search.
"""
from __future__ import annotations

import re

PER_GROUP = 20
MIN_QUERY = 2
_DIACRITICS = re.compile("[\u064b-\u065f\u0670\u0640]")        # harakat, the dagger alef and the tatweel
_LETTERS = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ة": "ه", "ى": "ي", "ؤ": "و", "ئ": "ي"})
_SPACE = re.compile(r"\s+")
_LATIN = re.compile(r"[a-z0-9]")
_ARABIC = re.compile("[\u0600-\u06ff]")

# The dashboard's pages, and words people might use for what is on them.
PAGES = (
    ("Home", "index", "week plan today next run attention to do"),
    ("Queue", "queue_page", "posts posters pending drafts failed make posters"),
    ("Calendar", "schedule_page", "schedule time dates move spread"),
    ("Looks", "styles_page", "layouts themes fonts poster styles gallery"),
    ("Pipeline", "leads_page", "leads crm enquiries follow-up stages export"),
    ("Facebook inbox", "leads_inbox", "comments messages messenger lead forms"),
    ("Import leads", "leads_import", "csv spreadsheet meta lead download"),
    ("Numbers", "analytics_page", "performance engagement likes comments shares best times"),
    ("Posted posts", "history_page", "history log export csv refresh engagement"),
    ("Setup check", "setup_page", "keys env connections test what is missing"),
    ("Posting rules", "settings_page", "approval permits permit number poster language arabic style brand look"),
    ("Channels", "channels_page", "facebook instagram claude whatsapp alerts property system pms login password"),
    ("Brand & display", "settings_display", "theme dark light text size contrast spacing motion shortcuts brand data"),
    ("WhatsApp", "whatsapp_page", "groups link qr automatic sending failure alerts"),
)


def normalize(text) -> str:
    """Lower case, Arabic diacritics dropped and letter variants unified, spaces collapsed."""
    text = _DIACRITICS.sub("", str(text or "")).translate(_LETTERS).casefold()
    return _SPACE.sub(" ", text).strip()


def words(query) -> list[str]:
    """The words to look for. A query that is only a number, however spaced ("055 123 4567"), is one word."""
    query = normalize(query)
    if re.fullmatch(r"[\d\s+()-]+", query) and len(_digits(query)) >= 4:
        return [_digits(query)]
    return [w for w in query.split(" ") if w]


def _digits(text) -> str:
    return re.sub(r"\D", "", str(text or ""))


def _phone_matches(word: str, phone) -> bool:
    """A typed number matches a saved one on its digits: 0551234567, 551234567 and +971 55 123 4567 are the same."""
    digits, typed = _digits(phone), _digits(word)
    if len(typed) < 4 or len(typed) != len(word.replace("+", "").replace("-", "")):
        return False
    return typed in digits or (typed.startswith("0") and typed[1:] in digits)


def _word_pattern(word: str) -> str:
    """A typed word as a pattern. English words match from the start of a word ("rent" finds renting, not
    different); Arabic words match anywhere, since they carry prefixes such as ال (عقار finds العقار)."""
    if _LATIN.search(word) and not _ARABIC.search(word):
        return r"(?<![a-z0-9])" + re.escape(word)
    return re.escape(word)


def _contains(haystack: str, word: str) -> bool:
    return re.search(_word_pattern(word), haystack, re.IGNORECASE) is not None


def _hit(query_words: list[str], fields: list, phones: tuple = ()) -> bool:
    haystack = normalize(" ".join(str(f) for f in fields if f))
    return all(_contains(haystack, w) or any(_phone_matches(w, p) for p in phones) for w in query_words)


def snippet(text, query_words: list[str], width: int = 140) -> list[tuple[str, bool]]:
    """A piece of `text` around the first match, as (text, is_match) pieces for the page to mark. Matching here is on
    the text as written, so an Arabic word typed without its diacritics is found but not marked; that's fine."""
    text = _SPACE.sub(" ", str(text or "")).strip()
    if not text:
        return []
    pattern = re.compile("|".join(_word_pattern(w) for w in sorted(query_words, key=len, reverse=True)),
                         re.IGNORECASE)
    first = pattern.search(text)
    start = max(0, (first.start() if first else 0) - width // 3)
    end = min(len(text), start + width)
    piece = ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")
    out, at = [], 0
    for found in pattern.finditer(piece):
        if found.start() > at:
            out.append((piece[at:found.start()], False))
        out.append((found.group(0), True))
        at = found.end()
    if at < len(piece):
        out.append((piece[at:], False))
    return out


def _best(query_words: list[str], fields: list) -> str:
    """The field to quote: the first one that holds a typed word, else the first one with anything in it."""
    filled = [str(f) for f in fields if f]
    return next((f for f in filled if any(_contains(normalize(f), w) for w in query_words)),
                filled[0] if filled else "")


def _post(item: dict, query_words: list[str], type_labels: dict) -> dict | None:
    copy = item.get("copy_override") if isinstance(item.get("copy_override"), dict) else {}
    title = str(item.get("title") or item.get("topic") or item.get("id") or "")
    fields = [title, item.get("topic"), copy.get("headline"), copy.get("body"), copy.get("caption"),
              copy.get("caption_ar"), copy.get("headline_ar"), item.get("location"), item.get("price"),
              " ".join(f"#{h}" for h in copy.get("hashtags") or []), item.get("permit_number"), item.get("id"),
              type_labels.get(item.get("type"), item.get("type"))]
    if not _hit(query_words, fields):
        return None
    return {"title": title, "meta": f"{type_labels.get(item.get('type'), 'Post')} · {item.get('status', '')}",
            "snippet": snippet(_best(query_words, fields[1:-1]), query_words),
            "endpoint": "queue_page", "args": {"item": item.get("id")}}


def _lead(lead: dict, query_words: list[str], labels: dict) -> dict | None:
    notes = [e.get("text") for e in lead.get("history") or [] if isinstance(e, dict)]
    # The phone is matched on its digits only (_phone_matches), so two typed digits don't find everyone.
    fields = [lead.get("name"), lead.get("email"), lead.get("details"), *notes,
              labels["sources"].get(lead.get("source"), ""), labels["stages"].get(lead.get("stage"), "")]
    if not _hit(query_words, fields, phones=(lead.get("phone"),)):
        return None
    return {"title": str(lead.get("name") or "Someone"),
            "meta": " · ".join(x for x in (labels["stages"].get(lead.get("stage"), ""), lead.get("phone") or "",
                                           labels["sources"].get(lead.get("source"), "")) if x),
            "snippet": snippet(_best(query_words, fields[2:]), query_words),
            "endpoint": "lead_detail", "args": {"lead_id": lead.get("id")}}


def _inbox(item: dict, query_words: list[str], kinds: dict) -> dict | None:
    answers = item.get("fields") if isinstance(item.get("fields"), dict) else {}
    phones = tuple(v for k, v in answers.items() if "phone" in str(k))
    fields = [item.get("from_name"), item.get("text"), *(v for k, v in answers.items() if "phone" not in str(k)),
              kinds.get(item.get("kind"), "")]
    if not _hit(query_words, fields, phones=phones):
        return None
    return {"title": str(item.get("from_name") or kinds.get(item.get("kind"), "Facebook")),
            "meta": f"{kinds.get(item.get('kind'), 'Item')} · {item.get('status', '')}",
            "snippet": snippet(_best(query_words, fields[1:-1]), query_words),
            "endpoint": "leads_inbox", "args": {"status": item.get("status")}, "anchor": f"inbox-{item.get('id')}"}


def _group(group: dict, query_words: list[str]) -> dict | None:
    fields = [group.get("name"), group.get("notes")]
    if not _hit(query_words, fields):
        return None
    return {"title": str(group.get("name") or "Group"), "meta": "WhatsApp group",
            "snippet": snippet(group.get("notes"), query_words), "endpoint": "whatsapp_page", "args": {},
            "anchor": "groups"}


def run(query, *, queue: list[dict], leads: list[dict], inbox: list[dict], groups: list[dict],
        labels: dict) -> dict:
    """Everything that matches, grouped: {"words", "groups": [{"key", "title", "results", "more"}], "total"}.
    `labels` holds the display names: {"types", "sources", "stages", "kinds"}. Each group shows PER_GROUP results
    and says how many more there are."""
    query_words = words(query)
    if sum(len(w) for w in query_words) < MIN_QUERY:
        return {"words": query_words, "groups": [], "total": 0, "too_short": bool(query_words)}
    found = [
        ("pages", "Pages", [{"title": label, "meta": "Dashboard page", "snippet": [], "endpoint": endpoint, "args": {}}
                            for label, endpoint, extra in PAGES if _hit(query_words, [label, extra])]),
        ("posts", "Posts", [r for i in queue if (r := _post(i, query_words, labels["types"]))]),
        ("leads", "Leads", [r for lead in leads if (r := _lead(lead, query_words, labels))]),
        ("inbox", "Facebook inbox", [r for i in inbox if (r := _inbox(i, query_words, labels["kinds"]))]),
        ("groups", "WhatsApp groups", [r for g in groups if (r := _group(g, query_words))]),
    ]
    for _key, _title, results in found:
        for result in results[:PER_GROUP]:
            result["title_marked"] = snippet(result["title"], query_words, width=200)
    out = [{"key": key, "title": title, "results": results[:PER_GROUP], "more": max(0, len(results) - PER_GROUP),
            "count": len(results)} for key, title, results in found if results]
    return {"words": query_words, "groups": out, "total": sum(g["count"] for g in out), "too_short": False}
