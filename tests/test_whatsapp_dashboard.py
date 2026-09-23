"""The dashboard's WhatsApp controls: linking, choosing groups, the on/off switch, limits, preview and Send now.

The WhatsApp helper is replaced by a fake, so nothing here touches WhatsApp or the network.
"""
import html as htmllib
import re

import pytest

import config
import dashboard_app
import wa_link
import whatsapp
import whatsapp_auto

JID_A = "120363000000000001@g.us"
JID_B = "120363000000000002@g.us"
COPY = {"headline": "Ejari explained", "body": "b", "caption": "Register your contract.",
        "caption_ar": "سجّل عقدك.", "hashtags": ["ejari"]}


@pytest.fixture
def client():
    dashboard_app.core._FAILED_LOGINS.clear()
    dashboard_app.app.config["TESTING"] = True
    return dashboard_app.app.test_client()


def csrf(client):
    client.get("/")
    with client.session_transaction() as s:
        return s["csrf"]


def post(client, url, **data):
    return client.post(url, data={"csrf_token": csrf(client), **data})


def notices(response):
    found = re.findall(r'data-notice>.*?<div class="notice-body">(.*?)</div>', response.get_data(as_text=True), re.S)
    return [htmllib.unescape(t) for t in found]


class FakeLink:
    """Stands in for wa_link: set .state / .groups_found / .errors, read .calls."""

    def __init__(self):
        self.state, self.me, self.qr, self.error = "connected", "971551872442", None, None
        self.groups_found = [{"jid": JID_A, "name": "Tenants", "size": 12}, {"jid": JID_B, "name": "Owners", "size": 5}]
        self.fail = {}
        self.calls = []
        self.problem = None

    def status(self, timeout=2):
        out = {"running": self.state not in ("stopped", "off"), "state": self.state, "me": self.me, "qr": self.qr}
        if self.error:
            out["error"] = self.error
        return out

    def groups(self):
        if "groups" in self.fail:
            raise self.fail["groups"]
        return self.groups_found

    def start(self):
        self.calls.append("start")
        if "start" in self.fail:
            raise self.fail["start"]
        return "running" if self.state == "connected" else "started"

    def logout(self):
        self.calls.append("logout")
        if "logout" in self.fail:
            raise self.fail["logout"]


@pytest.fixture
def link(monkeypatch):
    fake = FakeLink()
    monkeypatch.setattr(wa_link, "enabled", lambda: True)
    monkeypatch.setattr(wa_link, "status", fake.status)
    monkeypatch.setattr(wa_link, "groups", fake.groups)
    monkeypatch.setattr(wa_link, "start", fake.start)
    monkeypatch.setattr(wa_link, "logout", fake.logout)
    monkeypatch.setattr(wa_link, "install_problem", lambda: fake.problem)
    return fake


def page(client, path="/whatsapp"):
    return client.get(path).get_data(as_text=True)


# ---------------------------------------------------------------- the link panel

@pytest.mark.usefixtures("studio_design")
def test_the_automatic_panel_is_hidden_when_the_link_is_switched_off(client, queue_file):
    queue_file.write([])
    html = page(client)
    assert "Switched off" in html and "WA_BRIDGE_URL" in html and 'id="auto"' not in html
    assert "4. Share a poster yourself" in html  # sharing by hand always works


def test_not_started_offers_a_start_button_or_says_what_is_missing(client, queue_file, link):
    queue_file.write([])
    link.state = "stopped"
    html = page(client)
    assert "Not started" in html and f'action="{"/whatsapp/link/start"}"' in html and "Start the WhatsApp link" in html
    link.problem = "Node.js isn't installed on this computer (the WhatsApp link needs it)."
    html = page(client)
    assert "Node.js isn&#39;t installed" in html and "Start the WhatsApp link" not in html


def test_waiting_for_the_scan_shows_the_code_and_refreshes_itself(client, queue_file, link):
    queue_file.write([])
    link.state, link.qr = "qr", "2@abcdefghijklmnop,qrstuv,wxyz"
    html = page(client)
    assert 'data-wa-live="/whatsapp/link/status"' in html and 'data-state="qr"' in html
    assert re.search(r'<img data-wa-qr src="data:image/svg\+xml[^"]+" alt="WhatsApp pairing QR code"', html)
    assert "Linked devices" in html and 'href="/whatsapp/import"' not in html  # nothing to choose until linked


def test_connecting_says_so_and_polls(client, queue_file, link):
    queue_file.write([])
    link.state = "connecting"
    html = page(client)
    assert "Getting ready" in html and "data-wa-live" in html


def test_connected_shows_the_number_and_the_next_steps(client, queue_file, link):
    queue_file.write([])
    html = page(client)
    assert "Connected" in html and "+971551872442" in html and 'href="/whatsapp/import"' in html
    assert "data-wa-live" not in html  # nothing to wait for
    assert re.search(r'data-confirm="Unlink WhatsApp\?[^"]*" data-confirm-label="Unlink"', html)


def test_an_unreachable_helper_shows_why(client, queue_file, link):
    queue_file.write([])
    link.state, link.error = "error", "The WhatsApp helper rejected the shared secret."
    assert "rejected the shared secret" in page(client)


def test_the_status_endpoint_feeds_the_page(client, link):
    link.state, link.qr = "qr", "2@abcdefghijklmnop,qrstuv,wxyz"
    response = client.get("/whatsapp/link/status")
    data = response.get_json()
    assert response.headers["Cache-Control"] == "no-store"
    assert data["state"] == "qr" and data["label"] == "Waiting for the QR scan" and data["running"] is True
    assert data["qr"].startswith("data:image/svg+xml")
    link.state, link.qr = "connected", None
    assert client.get("/whatsapp/link/status").get_json()["qr"] is None


def test_starting_the_helper(client, queue_file, link):
    queue_file.write([])
    link.state = "stopped"
    assert client.post("/whatsapp/link/start").status_code == 403  # needs the security token
    response = post(client, "/whatsapp/link/start")
    assert response.status_code == 302 and "starting=1" in response.headers["Location"] and link.calls == ["start"]
    assert "QR code appears below" in notices(client.get(response.headers["Location"]))[0]
    assert "data-wa-live" in page(client, response.headers["Location"])  # keeps checking until it is up
    link.state = "connected"
    post(client, "/whatsapp/link/start")
    assert "already running" in notices(client.get("/whatsapp"))[0]


def test_a_helper_that_cannot_start_says_why(client, queue_file, link):
    queue_file.write([])
    link.fail["start"] = wa_link.BridgeError("Node.js isn't installed on this computer (the WhatsApp link needs it).")
    post(client, "/whatsapp/link/start")
    assert "Node.js isn't installed" in notices(client.get("/whatsapp"))[0]


def test_unlinking_switches_automatic_sending_off_first_even_if_unlinking_fails(client, queue_file, link):
    queue_file.write([])
    whatsapp.save_auto({"enabled": True})
    link.fail["logout"] = wa_link.BridgeError("The WhatsApp helper isn't running.")
    assert client.post("/whatsapp/link/logout").status_code == 403
    post(client, "/whatsapp/link/logout")
    assert whatsapp.auto_settings()["enabled"] is False
    message = notices(client.get("/whatsapp"))[0]
    assert "switched off" in message and "could not be unlinked" in message and "isn't running" in message
    link.fail.clear()
    post(client, "/whatsapp/link/logout")
    assert "WhatsApp unlinked" in notices(client.get("/whatsapp"))[0] and link.calls.count("logout") == 2


# ---------------------------------------------------------------- choosing groups

def test_the_picker_lists_the_groups_the_number_is_in(client, queue_file, link):
    queue_file.write([])
    whatsapp.add_group("Tenants", jid=JID_A, auto=True)
    html = page(client, "/whatsapp/import")
    assert "Tenants" in html and "Owners" in html and "12 members" in html
    assert html.count(" checked") == 1 and "In your list" in html
    assert 'name="jid" value="120363000000000002@g.us"' in html


def test_the_picker_explains_an_empty_or_unreachable_helper(client, queue_file, link):
    queue_file.write([])
    link.groups_found = []
    assert "No groups found" in page(client, "/whatsapp/import")
    link.fail["groups"] = wa_link.BridgeError("WhatsApp is not connected")
    response = client.get("/whatsapp/import")
    assert response.status_code == 302 and "Could not read your WhatsApp groups" in notices(client.get("/whatsapp"))[0]


def test_saving_the_picker_adds_links_and_switches_off(client, queue_file, link):
    queue_file.write([])
    old = whatsapp.add_group("Owners", jid=JID_B, auto=True)                  # ticked before
    manual = whatsapp.add_group("Tenants", "https://chat.whatsapp.com/AbCdEfGhIjKlMn", "ar")  # same name, no id yet
    assert client.post("/whatsapp/import", data={"jid": JID_A}).status_code == 403
    response = post(client, "/whatsapp/import", jid=JID_A)                    # only Tenants ticked now
    assert response.status_code == 302
    groups = {g["name"]: g for g in whatsapp.load()["groups"]}
    assert groups["Tenants"]["id"] == manual["id"] and groups["Tenants"]["jid"] == JID_A and groups["Tenants"]["auto"]
    assert groups["Tenants"]["invite"] and groups["Tenants"]["language"] == "ar"
    assert groups["Owners"]["id"] == old["id"] and groups["Owners"]["auto"] is False
    assert "0 added, 1 linked to your list, 1 switched off" in notices(client.get("/whatsapp"))[0]


def test_a_forged_group_id_in_the_form_is_ignored(client, queue_file, link):
    queue_file.write([])
    forged = "120363999999999999@g.us"
    post(client, "/whatsapp/import", jid=[JID_A, forged, "971551872442@s.whatsapp.net", "x"])
    assert [g["jid"] for g in whatsapp.load()["groups"]] == [JID_A]  # only ids WhatsApp itself lists get in


# ---------------------------------------------------------------- per-group switch

def test_a_group_switch_needs_a_whatsapp_id(client, queue_file, link):
    queue_file.write([])
    plain = whatsapp.add_group("Plain")
    known = whatsapp.add_group("Known", jid=JID_A)
    post(client, f"/whatsapp/groups/{plain['id']}/auto", state="on")
    assert "Import this group" in notices(client.get("/whatsapp"))[0]
    post(client, f"/whatsapp/groups/{known['id']}/auto", state="on")
    assert whatsapp.load()["groups"][1]["auto"] is True
    post(client, f"/whatsapp/groups/{known['id']}/auto", state="off")
    assert whatsapp.load()["groups"][1]["auto"] is False
    post(client, "/whatsapp/groups/nope/auto", state="on")
    assert "no longer in the list" in notices(client.get("/whatsapp"))[0]


def test_the_group_table_shows_the_automatic_state(client, queue_file, link):
    queue_file.write([])
    whatsapp.add_group("Plain")
    whatsapp.add_group("On group", jid=JID_A, auto=True)
    whatsapp.add_group("Off group", jid=JID_B)
    html = page(client)
    assert "Not imported" in html and "Turn off" in html and "Turn on" in html
    assert "2 groups chosen" not in html and "1 group chosen" in html


# ---------------------------------------------------------------- the stat cards

def kpis(html):
    return html.split('class="kpis"', 1)[1].split("</section>", 1)[0]


def test_the_stat_cards_show_all_four_numbers(client, queue_file, link):
    queue_file.write([])
    section = kpis(page(client))
    assert "Linked" in section and "Automatic sending" in section and "Groups" in section and "Shared so far" in section


def test_linked_and_automatic_sending_reflect_the_real_state(client, queue_file, link):
    queue_file.write([])
    section = re.sub(r"\s+", " ", kpis(page(client)))
    assert "Yes" in section and "as +971551872442" in section
    assert "Off" in section and "switched off" in section
    link.state, link.me = "qr", None                        # the real bridge clears "me" once it isn't connected
    not_linked = re.sub(r"\s+", " ", kpis(page(client)))
    assert "No" in not_linked and wa_link.STATE_LABELS["qr"] in not_linked


def test_groups_and_shared_counts_match_the_data(client, queue_file, link):
    queue_file.write([{"id": "t1", "type": "tip", "status": "posted", "topic": "T1", "copy_override": dict(COPY)}])
    whatsapp.add_group("On group", jid=JID_A, auto=True)
    whatsapp.add_group("Off group", jid=JID_B)
    a, b = whatsapp.load()["groups"]
    whatsapp.mark_sent("t1", a["id"], via="auto")
    whatsapp.mark_sent("t1", b["id"], via="manual")
    section = re.sub(r"\s+", " ", kpis(page(client)))
    assert "2" in section and "1 set up for automatic sending" in section
    assert "1 by hand, 1 automatic" in section


def test_shared_so_far_is_honest_about_nothing_sent_yet(client, queue_file, link):
    queue_file.write([])
    section = re.sub(r"\s+", " ", kpis(page(client)))
    assert "nothing sent yet" in section


def test_automatic_sending_on_shows_the_chosen_group_count_not_switched_off(client, queue_file, link):
    queue_file.write([])
    whatsapp.add_group("On group", jid=JID_A, auto=True)
    post(client, "/whatsapp/auto/switch", state="on")
    section = re.sub(r"\s+", " ", kpis(page(client)))
    assert "On" in section and "1 group chosen" in section and "switched off" not in section


def test_a_paused_automatic_run_shows_why_on_the_card(client, queue_file, link):
    queue_file.write([])
    whatsapp.add_group("On group", jid=JID_A, auto=True)
    whatsapp.set_auto_enabled(True)
    whatsapp.set_auto_enabled(False, "Unclear result sending to On group.")
    section = re.sub(r"\s+", " ", kpis(page(client)))
    assert "paused: Unclear result sending to On group." in section


def test_the_page_still_reads_and_writes_nothing_it_should_not(client, queue_file, link):
    queue_file.write([])
    before = config.WHATSAPP_PATH.read_text() if config.WHATSAPP_PATH.exists() else None
    page(client)
    after = config.WHATSAPP_PATH.read_text() if config.WHATSAPP_PATH.exists() else None
    assert before == after


# ---------------------------------------------------------------- the switch, limits, preview and Send now

def test_switching_on_needs_a_connected_number_and_a_chosen_group(client, queue_file, link):
    queue_file.write([])
    link.state = "qr"
    post(client, "/whatsapp/auto/switch", state="on")
    assert "Link WhatsApp first" in notices(client.get("/whatsapp"))[0] and not whatsapp.auto_settings()["enabled"]
    link.state = "connected"
    post(client, "/whatsapp/auto/switch", state="on")
    assert "at least one group" in notices(client.get("/whatsapp"))[0] and not whatsapp.auto_settings()["enabled"]
    whatsapp.add_group("Tenants", jid=JID_A, auto=True)
    assert client.post("/whatsapp/auto/switch", data={"state": "on"}).status_code == 403
    post(client, "/whatsapp/auto/switch", state="on")
    assert whatsapp.auto_settings()["enabled"] is True and "is ON" in notices(client.get("/whatsapp"))[0]


def test_pausing_always_works_even_with_no_link(client, queue_file, link):
    queue_file.write([])
    whatsapp.save_auto({"enabled": True})
    link.state = "error"
    post(client, "/whatsapp/auto/switch", state="off")
    assert whatsapp.auto_settings()["enabled"] is False and "paused" in notices(client.get("/whatsapp"))[0]


def test_switching_on_asks_for_confirmation_and_names_the_risk_and_the_number(client, queue_file, link):
    queue_file.write([])
    html = htmllib.unescape(page(client))
    match = re.search(r'data-confirm="(Switch on automatic sending\?[^"]*)" data-confirm-label="Switch on"', html)
    assert match and "+971551872442" in match.group(1) and "can ban" in match.group(1) and "can't be unsent" in match.group(1)
    assert "Pause automatic sending" not in html and "Send now" not in html  # not offered while it is off
    whatsapp.add_group("Tenants", jid=JID_A, auto=True)
    whatsapp.save_auto({"enabled": True})
    html = page(client)
    assert "Pause automatic sending" in html and "Send now" in html and 'badge badge-posted">On<' in html


def test_saving_limits(client, queue_file, link):
    queue_file.write([])
    post(client, "/whatsapp/auto/settings", per_day="2", hour_from="10", hour_to="18", pause_min="30", pause_max="60")
    saved = whatsapp.auto_settings()
    assert (saved["per_day"], saved["hour_from"], saved["hour_to"], saved["pause_min"], saved["pause_max"]) == (2, 10, 18, 30, 60)
    assert "Sending limits saved" in notices(client.get("/whatsapp"))[0]
    post(client, "/whatsapp/auto/settings", per_day="9", hour_from="10", hour_to="18", pause_min="30", pause_max="60")
    assert whatsapp.auto_settings()["per_day"] == 2 and "between 1 and 5" in notices(client.get("/whatsapp"))[0]
    post(client, "/whatsapp/auto/settings", per_day="1", hour_from="18", hour_to="10", pause_min="30", pause_max="60")
    assert "must end after" in notices(client.get("/whatsapp"))[0]


def test_saving_limits_never_changes_the_switch(client, queue_file, link):
    queue_file.write([])
    whatsapp.save_auto({"enabled": True})
    post(client, "/whatsapp/auto/settings", per_day="3", hour_from="9", hour_to="20", pause_min="45", pause_max="90")
    assert whatsapp.auto_settings()["enabled"] is True
    whatsapp.set_auto_enabled(False)
    post(client, "/whatsapp/auto/settings", per_day="4", hour_from="9", hour_to="20", pause_min="45", pause_max="90")
    assert whatsapp.auto_settings()["enabled"] is False


def test_the_preview_lists_what_would_go_where_and_sends_nothing(client, queue_file, link, monkeypatch):
    from PIL import Image
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (8, 8)).save(config.OUTPUT_DIR / "20260101-120000_tip-1.png")
    queue_file.write([{"id": "tip-1", "type": "tip", "status": "pending", "topic": "Ejari", "copy_override": COPY}])
    whatsapp.add_group("Tenants", jid=JID_A, auto=True)
    monkeypatch.setattr(wa_link, "send", lambda *a, **k: pytest.fail("a preview must never send"))
    response = post(client, "/whatsapp/auto/run", mode="dry")
    text = notices(client.get(response.headers["Location"]))[0]
    assert "Would send 1 post(s)" in text and "switched off" in text and "Tenants: Ejari" in text
    assert whatsapp.load()["sent"] == []


def test_send_now_starts_a_background_run_only_when_it_is_switched_on(client, queue_file, link, monkeypatch):
    queue_file.write([])
    started = []
    monkeypatch.setattr(whatsapp_auto, "run_in_background", lambda: started.append(1))
    assert client.post("/whatsapp/auto/run", data={"mode": "live"}).status_code == 403
    post(client, "/whatsapp/auto/run", mode="live")
    assert started == [] and "switched off" in notices(client.get("/whatsapp"))[0]
    whatsapp.save_auto({"enabled": True})
    post(client, "/whatsapp/auto/run", mode="live")
    assert started == [1] and "Started" in notices(client.get("/whatsapp"))[0]


def test_the_page_shows_why_it_paused_and_how_the_last_run_went(client, queue_file, link):
    queue_file.write([])
    whatsapp.set_auto_enabled(False, "Unclear result sending X to Y: no clear answer. Check the group in WhatsApp.")
    whatsapp.record_run("sent", "Sent 2 post(s).", [])
    html = htmllib.unescape(page(client))
    assert "Paused: Unclear result sending X to Y" in html and "Last run just now: Sent 2 post(s)." in html
    assert 'role="alert"' in html


def test_group_names_from_whatsapp_cannot_inject_markup(client, queue_file, link):
    queue_file.write([])
    link.groups_found = [{"jid": JID_A, "name": '<img src=x onerror=alert(1)> "quoted"', "size": 3}]
    html = page(client, "/whatsapp/import")
    assert "<img src=x" not in html and "&lt;img src=x" in html
    post(client, "/whatsapp/import", jid=JID_A)
    html = page(client)
    assert "<img src=x" not in html and "&lt;img src=x" in html


def test_the_qr_code_is_never_cached(client, link):
    link.state, link.qr = "qr", "2@abcdefghijklmnop,qrstuv,wxyz"
    assert client.get("/whatsapp/link/status").headers["Cache-Control"] == "no-store"


# ---------------------------------------------------------------- failure alerts

def test_the_alert_panel_offers_only_groups_from_the_linked_number(client, queue_file, link):
    queue_file.write([])
    assert "choose groups from the linked number (1. Link your WhatsApp number, Choose groups)" in page(client)
    whatsapp.add_group("Typed in", invite="https://chat.whatsapp.com/AbCdEfGhIjKlMn")
    whatsapp.add_group("Office team", jid=JID_A)
    html = page(client)
    assert 'id="alerts"' in html and "Failure alerts" in html and "Office team</option>" in html
    assert "Typed in</option>" not in html and "Send a test alert" not in html  # nothing chosen yet


def test_choosing_and_clearing_the_alert_group(client, queue_file, link):
    queue_file.write([])
    team = whatsapp.add_group("Office team", jid=JID_A)
    response = post(client, "/whatsapp/alerts", group_id=team["id"])
    assert response.status_code == 302 and response.headers["Location"].endswith("/whatsapp#alerts")
    assert whatsapp.alert_settings()["group"]["id"] == team["id"]
    html = page(client)
    assert f'<option value="{team["id"]}" selected>' in html and "Send a test alert" in html
    post(client, "/whatsapp/alerts", group_id="")
    assert whatsapp.alert_settings()["group"] is None


def test_a_hand_added_group_is_refused_with_a_reason(client, queue_file, link):
    queue_file.write([])
    typed = whatsapp.add_group("Typed in", invite="https://chat.whatsapp.com/AbCdEfGhIjKlMn")
    response = client.post("/whatsapp/alerts", data={"csrf_token": csrf(client), "group_id": typed["id"]},
                           follow_redirects=True)
    assert any("added by hand" in n for n in notices(response))
    assert whatsapp.alert_settings()["group"] is None


def test_the_test_button_reports_what_happened(client, queue_file, link, monkeypatch):
    import alerts
    queue_file.write([])
    monkeypatch.setattr(alerts, "send_test", lambda: ("sent", 'Sent to "Office team".'))
    response = client.post("/whatsapp/alerts/test", data={"csrf_token": csrf(client)}, follow_redirects=True)
    assert any('Test alert sent. Sent to "Office team".' in n for n in notices(response))
    monkeypatch.setattr(alerts, "send_test", lambda: ("failed", "WhatsApp is not connected (Not started)."))
    response = client.post("/whatsapp/alerts/test", data={"csrf_token": csrf(client)}, follow_redirects=True)
    assert any("Test alert: WhatsApp is not connected" in n for n in notices(response))
