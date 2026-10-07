"""Automated accessibility checks: page structure (landmarks, headings, labels, names, ids) on every
page, and WCAG 2.2 AA colour contrast computed from the actual tokens in static/css/studio.css.
These catch regressions, not everything - keyboard and screen-reader testing still matter."""
import html as htmllib
import re
import threading
from html.parser import HTMLParser
from pathlib import Path

import pytest

import config
import dashboard_app
import jobs
import poster_generator
import run_cycle
import leads
import permits
import store
import wa_link
import whatsapp

CSS = (Path(dashboard_app.__file__).parent / "static" / "css" / "studio.css").read_text()


# ---------------------------------------------------------------- contrast from the stylesheet

def _block(selector: str, css: str = CSS) -> dict:
    """Custom properties declared in the first rule whose selector is exactly `selector`."""
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert match, f"no CSS rule for {selector}"
    return dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", match.group(1)))


def _dark_media_block() -> dict:
    match = re.search(r"@media \(prefers-color-scheme: dark\) \{\s*:root:not\(\[data-theme=\"light\"\]\) \{([^}]*)\}", CSS)
    assert match
    return dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", match.group(1)))


def _high_dark_media_block() -> dict:
    match = re.search(r"@media \(prefers-color-scheme: dark\) \{\s*:root:not\(\[data-theme=\"light\"\]\)\[data-contrast=\"high\"\] \{([^}]*)\}", CSS)
    assert match
    return dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", match.group(1)))


LIGHT = _block(":root")
LIGHT_HIGH = {**LIGHT, **_block(':root[data-contrast="high"]')}
DARK = {**LIGHT, **_block(':root[data-theme="dark"]')}
DARK_HIGH = {**DARK, **_block(':root[data-theme="dark"][data-contrast="high"]')}
THEMES = {"light": LIGHT, "light, high contrast": LIGHT_HIGH, "dark": DARK, "dark, high contrast": DARK_HIGH}


def _luminance(hex_colour: str) -> float:
    h = hex_colour.strip().lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    lin = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4  # noqa: E731
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def contrast(fg: str, bg: str) -> float:
    hi, lo = sorted((_luminance(fg), _luminance(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


TEXT_PAIRS = [
    ("--text", "--bg"), ("--text", "--surface"), ("--text", "--sunken"),
    ("--text-2", "--bg"), ("--text-2", "--surface"), ("--text-2", "--sunken"),
    ("--text-3", "--surface"), ("--text-3", "--bg"),
    ("--on-accent", "--accent"), ("--on-ink", "--ink"),
    ("--accent-text", "--surface"), ("--accent-text", "--bg"), ("--accent-soft-text", "--accent-soft"),
    ("--success", "--success-bg"), ("--danger", "--danger-bg"), ("--warning", "--warning-bg"), ("--info", "--info-bg"),
    ("--danger", "--surface"),
    ("--focus", "--surface"),              # hashtags in the Facebook / Instagram preview
]


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("fg,bg", TEXT_PAIRS)
def test_text_colours_meet_wcag_aa(theme, fg, bg):
    tokens = THEMES[theme]
    ratio = contrast(tokens[fg], tokens[bg])
    assert ratio >= 4.5, f"{theme}: {fg} on {bg} is {ratio:.2f}:1 (needs 4.5:1)"


@pytest.mark.parametrize("theme", THEMES)
def test_focus_ring_and_control_borders_meet_the_3_to_1_non_text_rule(theme):
    tokens = THEMES[theme]
    for against in ("--bg", "--surface"):
        assert contrast(tokens["--focus"], tokens[against]) >= 3, f"{theme}: focus ring on {against}"
    assert contrast(tokens["--border-strong"], tokens["--surface"]) >= 3, f"{theme}: input border"


PLANNER_CSS = (Path(dashboard_app.__file__).parent / "static" / "css" / "planner.css").read_text()


def test_colour_tokens_live_in_one_place():
    """planner.css lays things out and styles components, but every colour token is set in studio.css: if planner.css
    re-coloured one, the contrast checks above would be checking colours the dashboard doesn't show."""
    found = re.findall(r"(--(?:bg|surface|sunken|border|text|accent|on-|ink|focus|success|danger|warning|info)[\w-]*)\s*:",
                       PLANNER_CSS)
    assert found == []


def test_the_system_dark_theme_is_identical_to_the_chosen_dark_theme():
    chosen = {k: v.strip() for k, v in _block(':root[data-theme="dark"]').items()}
    system = {k: v.strip() for k, v in _dark_media_block().items()}
    assert chosen == system
    high_chosen = {k: v.strip() for k, v in _block(':root[data-theme="dark"][data-contrast="high"]').items()}
    assert high_chosen == {k: v.strip() for k, v in _high_dark_media_block().items()}


def test_high_contrast_is_strictly_stronger_than_standard():
    for tokens_std, tokens_high in ((LIGHT, LIGHT_HIGH), (DARK, DARK_HIGH)):
        assert contrast(tokens_high["--text-2"], tokens_high["--surface"]) > contrast(tokens_std["--text-2"], tokens_std["--surface"])
        assert contrast(tokens_high["--border"], tokens_high["--surface"]) > contrast(tokens_std["--border"], tokens_std["--surface"])


def test_stylesheet_honours_the_users_system_and_focus_needs():
    for needle in ("@media (prefers-reduced-motion: reduce)", "@media (forced-colors: active)", ":focus-visible",
                   "@media (prefers-color-scheme: dark)", "@media (max-width: 820px)", '[data-text="xl"]'):
        assert needle in CSS, f"stylesheet lost: {needle}"
    assert not re.search(r"outline:\s*(none|0)\b(?![^}]*focus)", CSS.replace(".card-link:focus-visible { outline: none; }", "")
                             .replace(".lead-link:focus-visible { outline: none; }", ""))  # the whole card shows the ring


# ---------------------------------------------------------------- page structure

class Page(HTMLParser):
    """Collects what the structure checks need from one rendered page."""

    def __init__(self, html: str):
        super().__init__(convert_charrefs=True)
        self.tags = []            # (tag, attrs dict)
        self.text_stack = []      # current open element texts, for accessible-name checks
        self.labels_for = set()
        self.wrapped_inputs = set()
        self.label_depth = 0
        self.inline_scripts = 0
        self.headings = []
        self.buttons = []         # (attrs, text)
        self.links = []
        self.title = ""
        self._in_title = False
        self._open = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.tags.append((tag, a))
        if tag == "title":
            self._in_title = True
        if tag == "label":
            self.label_depth += 1
            if a.get("for"):
                self.labels_for.add(a["for"])
        if tag in ("input", "select", "textarea") and self.label_depth:
            self.wrapped_inputs.add(id(a))
            a["_wrapped"] = True
        if tag == "script" and not a.get("src"):
            self.inline_scripts += 1
        if tag in ("h1", "h2", "h3", "h4"):
            self.headings.append(int(tag[1]))
        if tag in ("button", "a"):
            self._open.append({"tag": tag, "attrs": a, "text": ""})
        if tag == "svg":
            pass

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag == "label":
            self.label_depth -= 1
        if tag in ("button", "a") and self._open:
            for i in range(len(self._open) - 1, -1, -1):
                if self._open[i]["tag"] == tag:
                    entry = self._open.pop(i)
                    (self.buttons if tag == "button" else self.links).append(entry)
                    break

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        for entry in self._open:
            entry["text"] += data

    def find(self, tag):
        return [a for t, a in self.tags if t == tag]


def _accessible_name(entry) -> str:
    a = entry["attrs"]
    return (a.get("aria-label") or entry["text"] or "").strip()


@pytest.fixture
def seeded(queue_file):
    queue_file.write([
        {"id": "tip-1", "type": "tip", "status": "pending", "topic": "How Ejari registration works", "source": "auto",
         "copy_override": {"headline": "Ejari explained", "body": "Body", "caption": "Register your contract.",
                           "caption_ar": "سجّل عقدك.", "hashtags": ["ejari"]}},
        {"id": "aw-1", "type": "awareness", "status": "failed", "topic": "Rent payments", "attempts": 3, "last_error": "token expired"},
        {"id": "l-1", "type": "listing", "status": "draft", "title": "2BHK in Al Rashidiya", "price": "AED 45,000/year",
         "location": "Ajman", "bedrooms": 2, "highlights": ["Parking"], "photos": ["content/photos/missing.jpg"]},
        {"id": "pr-1", "type": "promotion", "status": "posted", "title": "Zero commission", "fb_post_id": "PAGE_1",
         "ig_error": "no scope", "copy_override": {"headline": "Zero", "caption": "Cap", "caption_ar": "", "hashtags": []}},
        {"id": "v-1", "type": "video", "status": "posting", "title": "Tour", "video_path": "content/videos/none.mp4"},
    ])
    poster_generator.generate_poster({"id": "tip-1", "type": "tip"}, {"headline": "Ejari explained", "body": "Body"})
    whatsapp.add_group("Tenants", "https://chat.whatsapp.com/AbCdEfGhIjKlMn", "both", "Weekly tips")
    whatsapp.add_group("Owners", language="ar")
    store.append_log({"id": "pr-1", "type": "promotion", "fb_post_id": "PAGE_1", "ig_post_id": "IG_1", "caption": "Cap",
                      "timestamp_utc": "2026-01-01T10:00:00+00:00", "poster_path": ""})
    store.append_log({"id": "tip-9", "type": "tip", "fb_post_id": "PAGE_9", "caption": "Removed", "deleted_at": "2026-01-02"})


PAGES = ["/", "/queue", "/queue?item=aw-1", "/queue?item=l-1", "/queue?item=v-1", "/queue?item=pr-1", "/queue?status=failed",
         "/queue?q=nothing-at-all", "/queue?new=1", "/history", "/settings", "/styles", "/styles?post=tip-1", "/styles?kind=listing",
         "/queue/pr-1/design", "/whatsapp", "/whatsapp/send/tip-1", "/whatsapp/send/aw-1", "/no-such-page",
         "/schedule", "/settings/display", "/channels",
         "/queue/tip-1/preview", "/queue/pr-1/preview", "/queue/aw-1/preview", "/queue/v-1/preview",
         "/search", "/search?q=ejari", "/search?q=nothing-matches-this", "/search?q=a", "/search?q=permit"]


@pytest.fixture
def pages(seeded, monkeypatch):
    """Every page."""
    client = dashboard_app.app.test_client()
    found = {path: client.get(path).get_data(as_text=True) for path in PAGES}

    # The poster editor and Settings with Arabic posters: chosen, asked for without an Arabic headline, and English.
    found["/queue/tip-1/design [english]"] = client.get("/queue/tip-1/design").get_data(as_text=True)
    store.update_item("tip-1", {"poster_language": "ar"})
    found["/queue/tip-1/design [arabic]"] = client.get("/queue/tip-1/design").get_data(as_text=True)
    found["/queue/tip-1/design [arabic, no arabic headline]"] = None
    override = store.find_item(store.load_queue(), "tip-1")["copy_override"]
    store.update_item("tip-1", {"copy_override": {**override, "headline_ar": ""}})
    found["/queue/tip-1/design [arabic, no arabic headline]"] = client.get("/queue/tip-1/design").get_data(as_text=True)
    store.update_item("tip-1", {"copy_override": override}, remove=["poster_language"])
    store.set_setting("poster_language", "mix")
    found["/settings [poster language: mix]"] = client.get("/settings").get_data(as_text=True)
    store.set_setting("poster_language", "en")

    # Approval before posting, switched on: waiting, approved and changed-since-approval posts, the banner, the filter.
    import approvals
    store.set_setting("approval_mode", "all")
    approvals.approve_many(["tip-1"])
    override = store.find_item(store.load_queue(), "tip-1")["copy_override"]
    store.save_queue([{**i, "copy_override": {**override, "headline": "Edited after approval"}} if i["id"] == "tip-1" else i
                      for i in store.load_queue()])
    found["/queue [approval: changed]"] = client.get("/queue").get_data(as_text=True)
    found["/queue?item=tip-1 [approval: changed]"] = client.get("/queue?item=tip-1").get_data(as_text=True)
    approvals.approve_many(["tip-1"])
    found["/queue?item=tip-1 [approval: approved]"] = client.get("/queue?item=tip-1").get_data(as_text=True)
    found["/queue?item=aw-1 [approval: waiting]"] = client.get("/queue?item=aw-1").get_data(as_text=True)
    found["/queue?approval=waiting"] = client.get("/queue?approval=waiting").get_data(as_text=True)
    found["/ [approval on]"] = client.get("/").get_data(as_text=True)
    found["/settings [approval on]"] = client.get("/settings").get_data(as_text=True)
    store.set_setting("approval_mode", "off")

    # Property ads in every permit state (held back, expired, ending soon, fine), the banner, the filter and the rule.
    ads = {"type": "listing", "status": "pending", "price": "AED 1", "location": "Ajman"}
    store.save_queue(store.load_queue() + [
        {**ads, "id": "pm-1", "title": "No permit"},
        {**ads, "id": "pm-2", "title": "Expired permit", "type": "promotion", "permit_number": "AJ-1", "permit_expires": "2020-01-01"},
        {**ads, "id": "pm-3", "title": "Ending soon", "permit_number": "AJ-2", "permit_expires": permits.today().isoformat()},
        {**ads, "id": "pm-4", "title": "Valid permit", "permit_number": "AJ-3", "permit_expires": "2999-01-01"},
    ])
    for path in ("/queue", "/queue?permit=blocked", "/queue?item=pm-1", "/queue?item=pm-2", "/queue?item=pm-3",
                 "/queue?item=pm-4", "/"):
        found[f"{path} [permits]"] = client.get(path).get_data(as_text=True)
    store.set_setting("permit_rule", "warn")
    found["/settings [permit rule: warn]"] = client.get("/settings").get_data(as_text=True)
    found["/queue [permit rule: warn]"] = client.get("/queue").get_data(as_text=True)
    store.set_setting("permit_rule", "require")

    # Scheduled posts in every state (waiting, due, missed, unreadable, a scheduled draft) on every page that shows them.
    import schedule
    from datetime import timedelta
    found["/schedule [nothing scheduled]"] = client.get("/schedule").get_data(as_text=True)
    now = schedule.now()

    def when(**delta):
        return (now + timedelta(**delta)).isoformat(timespec="minutes")
    plain = {"type": "tip", "status": "pending"}
    store.save_queue(store.load_queue() + [
        {**plain, "id": "sc-1", "topic": "Waiting", "scheduled_for": when(days=1)},
        {**plain, "id": "sc-2", "topic": "Waiting a while", "scheduled_for": when(days=3)},
        {**plain, "id": "sc-3", "topic": "Due", "scheduled_for": when(hours=-1)},
        {**plain, "id": "sc-4", "topic": "Missed", "scheduled_for": when(hours=-30)},
        {**plain, "id": "sc-5", "topic": "Unreadable", "scheduled_for": "soon"},
        {**plain, "id": "sc-6", "topic": "Draft with a time", "status": "draft", "scheduled_for": when(days=2)},
    ])
    for path in ("/schedule", "/queue", "/", "/queue?item=sc-1", "/queue?item=sc-3", "/queue?item=sc-4",
                 "/queue?item=sc-5", "/queue?item=sc-6"):
        found[f"{path} [scheduled posts]"] = client.get(path).get_data(as_text=True)
    client.get("/")
    with client.session_transaction() as sess:
        found["/schedule [error shown]"] = client.post(
            "/schedule/spread", data={"csrf_token": sess["csrf"], "ids": ["tip-1"], "start": "", "every": "1"},
            follow_redirects=True).get_data(as_text=True)
    store.save_queue([i for i in store.load_queue() if not i["id"].startswith("sc-")])

    # The WhatsApp page in every link state, with automatic sending on and off (the helper is faked).
    link = {"state": "connected", "qr": None}
    monkeypatch.setattr(wa_link, "enabled", lambda: True)
    monkeypatch.setattr(wa_link, "status", lambda timeout=2: {"running": link["state"] != "stopped",
                                                             "state": link["state"], "me": "971551872442", "qr": link["qr"]})
    monkeypatch.setattr(wa_link, "groups", lambda: [{"jid": "120363000000000001@g.us", "name": "Tenants", "size": 12},
                                                    {"jid": "120363000000000002@g.us", "name": "Owners", "size": None}])
    monkeypatch.setattr(wa_link, "install_problem", lambda: None)
    whatsapp.add_group("Imported", jid="120363000000000001@g.us", auto=True)
    whatsapp.set_auto_enabled(False, "Unclear result sending X to Imported. Check the group in WhatsApp.")
    for state, qr in (("connected", None), ("qr", "2@abcdefghijklmnop,qrstuv,wxyz"), ("connecting", None),
                      ("stopped", None), ("error", None)):
        link.update(state=state, qr=qr)
        found[f"/whatsapp [link {state}, sending off]"] = client.get("/whatsapp").get_data(as_text=True)
    link.update(state="connected", qr=None)
    whatsapp.save_auto({"enabled": True})
    whatsapp.record_run("sent", "Sent 1 post(s).", [])
    found["/whatsapp [link connected, sending on]"] = client.get("/whatsapp").get_data(as_text=True)
    found["/whatsapp/import"] = client.get("/whatsapp/import").get_data(as_text=True)

    # The Leads pages with a realistic spread of leads (overdue, new, closed, from a post) and an empty board.
    found["/leads [empty]"] = client.get("/leads").get_data(as_text=True)
    ahmed = leads.add_lead({"name": "Ahmed Ali", "phone": "0551872442", "email": "a@x.com", "source": "portal",
                            "post_id": "tip-1", "details": "2BR near the Corniche", "language": "ar", "consent": "on"})
    leads.set_stage(ahmed["id"], "contacted")
    leads.set_follow_up(ahmed["id"], "2020-01-01")                     # long overdue
    leads.add_note(ahmed["id"], "call", "Called; wants a viewing")
    leads.add_lead({"name": "Fatima"})
    leads.set_stage(leads.add_lead({"name": "Omar", "source": "call"})["id"], "won")
    leads.set_stage(leads.add_lead({"name": "Sara"})["id"], "lost", "No response")
    for path in ("/leads", "/leads?view=list", "/leads?filter=attention", "/leads?filter=lost", "/leads?post=tip-1",
                 "/leads?q=nobody", "/leads/new", "/leads/new?post=tip-1", "/leads/import", f"/leads/{ahmed['id']}"):
        found[path] = client.get(path).get_data(as_text=True)
    closed = next(lead for lead in leads.load() if lead["name"] == "Sara")
    found["/leads/<closed lead>"] = client.get(f"/leads/{closed['id']}").get_data(as_text=True)
    client.get("/")
    with client.session_transaction() as sess:
        token = sess["csrf"]
    found["/leads/new [error shown]"] = client.post("/leads/new", data={"csrf_token": token, "name": "", "phone": "12"}).get_data(as_text=True)
    found[f"/leads/{ahmed['id']} [error shown]"] = client.post(
        f"/leads/{ahmed['id']}/edit", data={"csrf_token": token, "name": "Ahmed", "phone": "12"}).get_data(as_text=True)
    assert 'role="alert"' in found["/leads/new [error shown]"] and 'role="alert"' in found[f"/leads/{ahmed['id']} [error shown]"]

    # Performance: nothing posted yet, then a realistic spread (measured, not measured, too new, an Arabic poster, leads).
    found["/analytics [nothing posted]"] = client.get("/analytics").get_data(as_text=True)
    found["/history [with tabs]"] = client.get("/history").get_data(as_text=True)
    import analytics
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    store.update_item("aw-1", {"poster_language": "ar"})

    def logged(item_id, kind, days, likes, comments=0, shares=0):
        blank = likes is None
        store.append_log({"timestamp_utc": (now - timedelta(days=days)).isoformat(), "id": item_id, "type": kind,
                          "fb_post_id": f"FB_{item_id}", "poster_path": f"20260101-000000_{item_id}.png",
                          "caption": f"Caption of {item_id}", "likes": "" if blank else likes,
                          "comments": "" if blank else comments, "shares": "" if blank else shares})
    for n in range(4):
        logged("tip-1" if n == 0 else f"pf-t{n}", "tip", 3 + 3 * n, 12 + n, 2, 1)
        logged("aw-1" if n == 0 else f"pf-a{n}", "awareness", 4 + 3 * n, 3 + n)
    logged("l-1", "listing", 9, 30, 4, 2)
    logged("pf-blank", "tip", 6, None)
    logged("pf-new", "promotion", 0.05, 40)
    found["/analytics"] = client.get("/analytics").get_data(as_text=True)
    for period in ("7", "90", "all"):
        found[f"/analytics?period={period}"] = client.get(f"/analytics?period={period}").get_data(as_text=True)
    analytics.record_refresh(3)
    found["/analytics [refreshed]"] = client.get("/analytics").get_data(as_text=True)
    found["/analytics [no looks recorded]"] = client.get("/analytics").get_data(as_text=True)
    for n, (template, theme, font) in enumerate([("glass", "orange", "arial"), ("editorial", "ocean", "georgia")] * 3):
        logged(f"pf-look{n}", "tip", 5 + n, 6 + 3 * n)
        store.update_log_row(f"FB_pf-look{n}", {"poster_template": template, "poster_theme": theme,
                                                "poster_font": font, "poster_language": "en"})
    found["/analytics [looks compared]"] = client.get("/analytics").get_data(as_text=True)

    # The Facebook inbox: not connected, then a realistic spread (comments incl. hostile and Arabic text, a message,
    # lead forms with and without answers), each tab, each filter, and the Leads page and Home that point at it.
    import json

    import fb_inbox
    found["/leads/inbox [not connected]"] = client.get("/leads/inbox").get_data(as_text=True)
    monkeypatch.setattr(config, "FB_APP_SECRET", "not-a-real-secret")
    monkeypatch.setattr(config, "FB_WEBHOOK_VERIFY_TOKEN", "not-a-real-token")
    found["/leads/inbox [connected, nothing yet]"] = client.get("/leads/inbox").get_data(as_text=True)

    def on_facebook(comment_id, sender, name, body):
        return {"field": "feed", "value": {"item": "comment", "verb": "add", "from": {"id": sender, "name": name},
                                           "post_id": "111_222", "comment_id": comment_id, "message": body,
                                           "created_time": 1758500000}}
    entry = {"id": "111", "changes": [
        on_facebook("222_1", "9", "Ahmed Ali", "Is this still available?"),
        on_facebook("222_2", "10", "<b>Omar</b>", "<script>alert(1)</script> 0551234567"),
        on_facebook("222_3", "11", "سارة", "هل الشقة متاحة؟"),
        on_facebook("222_4", "12", "Layla", ""),
        {"field": "leadgen", "value": {"leadgen_id": "444455556666", "created_time": 1758500000}},
        {"field": "leadgen", "value": {"leadgen_id": "444455557777", "created_time": 1758500000}}],
        "messaging": [{"sender": {"id": "55"}, "timestamp": 1758500000000,
                       "message": {"mid": "m1", "text": "Do you have a studio to rent?"}}]}
    ahmed, _omar, _sara, layla, form_a, _form_b, _msg = fb_inbox.record(
        fb_inbox.parse({"object": "page", "entry": [entry]}, "111"))
    # One lead form gets its answers written directly here: fetching them for real needs the Facebook token.
    store.atomic_write(config.FB_INBOX_PATH, json.dumps({"items": [
        {**item, **({"fields": {"full_name": "Fatima Noor", "phone_number": "0551234567", "preferred_area": "Ajman"},
                    "needs_details": False, "from_name": "Fatima Noor"} if item["id"] == form_a["id"] else {})}
        for item in fb_inbox.load()], "last_delivery_at": store.now_iso()}))
    fb_inbox.add_as_lead(ahmed["id"])
    fb_inbox.dismiss([layla["id"]])
    for path in ("/leads/inbox", "/leads/inbox?status=added", "/leads/inbox?status=dismissed",
                 "/leads/inbox?kind=leadform", "/leads/inbox?kind=message", "/leads", "/"):
        found[f"{path} [facebook inbox]"] = client.get(path).get_data(as_text=True)

    # The Setup check: nothing set up, then configured (with a cron job), then after a failed connection test, with the
    # manual Arabic-review item ticked and not.
    import facebook_poster
    import llm_utils
    import setup_check
    monkeypatch.setattr(setup_check, "_crontab", lambda: [])
    monkeypatch.setattr(setup_check, "_port_open", lambda host, port: False)
    found["/setup [nothing set up]"] = client.get("/setup").get_data(as_text=True)
    override = store.find_item(store.load_queue(), "tip-1")["copy_override"]
    store.update_item("tip-1", {"copy_override": {**override, "caption_ar": "مرحبا"}})
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-ant-not-a-real-key")
    monkeypatch.setattr(config, "FB_PAGE_ID", "111")
    monkeypatch.setattr(config, "FB_PAGE_ACCESS_TOKEN", "EAAB-not-a-real-token")
    monkeypatch.setattr(setup_check, "_crontab",
                        lambda: [f'0 11,16 * * * cd "{config.BASE_DIR}" && .venv/bin/python run_cycle.py'])
    found["/setup [configured]"] = client.get("/setup").get_data(as_text=True)

    def refused(*args, **kwargs):
        raise RuntimeError("Facebook refused the token EAAB-not-a-real-token")
    monkeypatch.setattr(facebook_poster, "get_page_name", refused)
    monkeypatch.setattr(facebook_poster, "get_instagram_account_id", lambda: "17841400000000000")
    monkeypatch.setattr(llm_utils, "make_client", lambda: type("C", (), {"models": type("M", (), {
        "retrieve": staticmethod(lambda model: {})})()})())
    setup_check.run_connection_tests()
    found["/setup [connections tested, one failed]"] = client.get("/setup").get_data(as_text=True)
    setup_check.set_tick("arabic_reviewed", True)
    found["/setup [arabic reviewed]"] = client.get("/setup").get_data(as_text=True)

    # The Queue's list view ("/queue" itself, in the grid view, is above).
    for path in ("/queue?view=list", "/queue?view=list&item=tip-1",
                 "/queue?status=pending&view=list"):
        found[path] = client.get(path).get_data(as_text=True)

    # Background jobs: Activity with nothing yet; a finished job (its result at the top of the page, and its own
    # page); then one running with another waiting behind it (the progress notes, Activity, and both jobs' pages).
    found["/jobs [nothing yet]"] = client.get("/jobs").get_data(as_text=True)
    with client.session_transaction() as s:
        token = s["csrf"]
    monkeypatch.setattr(run_cycle, "run", lambda dry_run=False, log=print, scheduled_only=False:
                        log("Selected: tip-1 (tip)") or 0)
    client.post("/run/dry-run", data={"csrf_token": token})
    finished = jobs.recent()[0]["id"]
    found["/ [a job finished]"] = client.get("/").get_data(as_text=True)
    found["/jobs/<finished>"] = client.get(f"/jobs/{finished}").get_data(as_text=True)
    jobs.INLINE = False
    gate, started = threading.Event(), threading.Event()

    def slow(dry_run=False, log=print, scheduled_only=False):
        log("Selected: tip-1 (tip)")
        started.set()
        gate.wait(10)
        return 0
    monkeypatch.setattr(run_cycle, "run", slow)
    try:
        client.post("/run/live", data={"csrf_token": token})
        assert started.wait(10)
        client.post("/run/dry-run", data={"csrf_token": token})
        going = {j["kind"]: j["id"] for j in jobs.recent() if j["status"] in jobs.ACTIVE}
        found["/ [jobs running]"] = client.get("/").get_data(as_text=True)
        found["/jobs [jobs running]"] = client.get("/jobs").get_data(as_text=True)
        found["/jobs/<running>"] = client.get(f"/jobs/{going['live_run']}").get_data(as_text=True)
        found["/jobs/<waiting>"] = client.get(f"/jobs/{going['dry_run']}").get_data(as_text=True)
    finally:
        gate.set()
    for job_id in going.values():
        jobs.wait(job_id, 10)
    jobs.INLINE = True
    return found


def test_every_page_has_a_language_title_landmarks_and_one_h1(pages):
    for path, html in pages.items():
        page = Page(html)
        assert 'lang="en"' in html.split(">", 3)[1] + html[:200], path
        assert page.title.strip() and "Swiss Properties" in page.title, f"{path}: title"
        mains = [a for a in page.find("main")]
        assert len(mains) == 1 and mains[0].get("id") == "main", f"{path}: exactly one <main id=main>"
        navs = [a for a in page.find("nav") if a.get("aria-label") == "Main"]
        assert len(navs) == 1, f"{path}: main navigation landmark"
        assert page.headings.count(1) == 1, f"{path}: exactly one h1 (found {page.headings.count(1)})"


def test_pages_have_banner_and_footer_landmarks_and_named_search_regions(pages):
    for path, html in pages.items():
        page = Page(html)
        assert len(page.find("header")) == 1 and len(page.find("footer")) == 1, path
        navs = sorted(a.get("aria-label") for a in page.find("nav") if a.get("aria-label") in ("Main", "Footer"))
        assert navs == ["Main"], f"{path}: {navs}"  # the footer is a status line; links live in the tabs
        searches = [a for _, a in page.tags if a.get("role") == "search"]
        assert searches and all(a.get("aria-label") for a in searches), f"{path}: every search landmark needs a name"
        assert len({a["aria-label"] for a in searches}) == len(searches), f"{path}: search landmarks must be distinguishable"


def test_icon_only_controls_in_the_header_are_named(pages):
    for path, html in pages.items():
        header = html.split("<header", 1)[1].split("</header>", 1)[0]
        assert 'data-toggle-theme aria-label="Switch to' in header, path


def test_skip_link_is_first_and_points_at_the_main_region(pages):
    for path, html in pages.items():
        first_link = Page(html).links[0]
        assert first_link["attrs"].get("class") == "skip" and first_link["attrs"].get("href") == "#main", path
        assert 'id="main"' in html


def test_headings_never_skip_a_level(pages):
    for path, html in pages.items():
        levels = Page(html).headings
        for previous, current in zip(levels, levels[1:], strict=False):
            assert current <= previous + 1, f"{path}: h{previous} is followed by h{current}"


def test_current_page_is_marked_in_the_navigation(pages):
    expected = {"/": "Home", "/queue": "Queue", "/styles": "Looks", "/history": "Posted posts",
                "/settings": "Posting rules", "/channels": "Channels", "/whatsapp": "Channels", "/schedule": "Calendar"}
    for path, label in expected.items():
        current = re.findall(r'aria-current="page">([^<]+)', pages[path])
        assert current == [label], path


def test_every_image_has_alternative_text(pages):
    for path, html in pages.items():
        for attrs in Page(html).find("img"):
            assert "alt" in attrs, f"{path}: <img src={attrs.get('src')}> has no alt attribute"


def test_every_form_control_has_a_label(pages):
    for path, html in pages.items():
        page = Page(html)
        for tag in ("input", "select", "textarea"):
            for a in page.find(tag):
                kind = a.get("type", "text")
                if kind in ("hidden", "submit", "button"):
                    continue
                labelled = (
                    a.get("id") in page.labels_for or a.get("_wrapped") or a.get("aria-label") or a.get("aria-labelledby")
                )
                assert labelled, f"{path}: <{tag} name={a.get('name')} id={a.get('id')}> has no label"


def test_every_button_has_a_type_and_a_name(pages):
    for path, html in pages.items():
        for entry in Page(html).buttons:
            assert entry["attrs"].get("type") in ("button", "submit"), f"{path}: button without explicit type: {entry['text']!r}"
            assert _accessible_name(entry), f"{path}: unnamed button {entry['attrs']}"


def test_every_link_has_a_name_and_new_tab_links_say_so(pages):
    for path, html in pages.items():
        for entry in Page(html).links:
            assert _accessible_name(entry), f"{path}: unnamed link {entry['attrs']}"
            if entry["attrs"].get("target") == "_blank":
                assert "noopener" in entry["attrs"].get("rel", ""), f"{path}: {entry['attrs']}"
                assert "opens in a new tab" in entry["text"], f"{path}: new-tab link doesn't say so"


def test_ids_are_unique_and_every_reference_resolves(pages):
    for path, html in pages.items():
        page = Page(html)
        ids = [a["id"] for _, a in page.tags if a.get("id")]
        assert len(ids) == len(set(ids)), f"{path}: duplicate ids {sorted({i for i in ids if ids.count(i) > 1})}"
        for _, a in page.tags:
            for attr in ("aria-describedby", "aria-labelledby", "aria-controls"):
                for ref in (a.get(attr) or "").split():
                    assert ref in ids, f"{path}: {attr} points at missing id {ref}"
        for target in page.labels_for:
            assert target in ids, f"{path}: <label for={target}> has no control"


def test_no_inline_scripts_or_event_handlers(pages):
    """The Content-Security-Policy forbids them, so any that slip in would silently not work."""
    for path, html in pages.items():
        page = Page(html)
        assert page.inline_scripts == 0, path
        assert not re.search(r"\son[a-z]+\s*=", html), f"{path}: inline event handler"
        assert "javascript:" not in html, path


def test_no_inline_styles_either(pages):
    """The policy forbids those too (style-src 'self'), so a style="" would be silently ignored."""
    for path, html in pages.items():
        assert not re.search(r"<[a-zA-Z][^>]*\sstyle\s*=", html), f"{path}: style attribute"
        assert "<style" not in html, f"{path}: <style> block"


def test_a_control_named_for_screen_readers_still_says_the_words_it_shows(pages):
    """WCAG 2.5.3, label in name: someone using voice control says what they see ("click Add as lead"), so a button's
    or link's aria-label must contain its visible words, in order, not reword them."""
    named = re.compile(r'<(button|a)\b[^>]*\saria-label="([^"]*)"[^>]*>(.*?)</\1>', re.S)
    mismatched = set()
    for path, html in pages.items():
        for _, label, inner in named.findall(html):
            shown = re.sub(r'<span class="sr-only">.*?</span>', "", inner, flags=re.S)
            shown = " ".join(htmllib.unescape(re.sub(r"<[^>]+>", " ", shown)).split())
            if shown.lower() not in htmllib.unescape(label).lower():
                mismatched.add(f"{path.split()[0].split('?')[0]}: shows {shown!r}, named {htmllib.unescape(label)!r}")
    assert not mismatched, "\n".join(sorted(mismatched))


def test_every_dialog_has_an_accessible_name(pages):
    for path, html in pages.items():
        for attrs in Page(html).find("dialog"):
            assert attrs.get("aria-labelledby") in re.findall(r'id="([^"]+)"', html), f"{path}: dialog {attrs.get('id')}"


def test_every_post_form_carries_a_csrf_token(pages):
    for path, html in pages.items():
        forms = re.findall(r'<form\b[^>]*method="post"[^>]*>(.*?)</form>', html, re.S)
        for body in forms:
            assert 'name="csrf_token"' in body, f"{path}: a POST form without a CSRF token"


def test_status_is_never_shown_by_colour_alone(pages):
    """Every status badge carries the status as text next to its icon."""
    html = pages["/queue"]
    for status in ("Pending", "Failed", "Draft", "Posted", "Posting"):
        assert re.search(rf'class="badge badge-{status.lower()}">.*?{status}</span>', html, re.S), status


def test_selected_state_is_exposed_to_assistive_technology(pages):
    html = pages["/queue?item=aw-1"]
    assert re.search(r'<a class="card-link" href="[^"]*item=aw-1[^"]*" aria-current="true"', html)
    assert 'aria-current="true">All' in html or re.search(r'aria-current="true">All', html)


def test_arabic_caption_field_is_marked_right_to_left(pages):
    assert re.search(r'<textarea[^>]*name="caption_ar"[^>]*dir="rtl" lang="ar"', pages["/queue/pr-1/design"])


def test_touch_targets_are_at_least_24_css_pixels(pages):
    """WCAG 2.2 target size: the smallest control heights in the stylesheet are >= 2.125rem (34px at 16px)."""
    for selector in (".btn-sm", ".icon-btn", ".segs a", ".pill span"):
        rule = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
        assert rule, selector
        heights = re.findall(r"(?:min-)?height:\s*([\d.]+)rem", rule.group(1))
        assert heights and min(float(h) for h in heights) >= 1.5, f"{selector} is smaller than 24px"
    assert config.POSTER_SIZE  # keep the config import used
