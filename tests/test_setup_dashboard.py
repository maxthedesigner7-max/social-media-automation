"""The Setup page: what it shows, the two buttons on it, and that no secret can end up in it."""
import html as htmllib
import re

import pytest

import config
import dashboard_app
import facebook_poster
import llm_utils
import poster_generator
import setup_check
import store

COPY = {"headline": "Get your deposit back", "body": "Document it.", "caption": "A caption.", "caption_ar": "",
        "hashtags": ["ajman"]}


@pytest.fixture(autouse=True)
def quiet_machine(monkeypatch):
    monkeypatch.setattr(setup_check, "_crontab", lambda: [])
    monkeypatch.setattr(setup_check, "_port_open", lambda host, port: False)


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


def page(client, path="/setup"):
    return client.get(path).get_data(as_text=True)


def text(html):
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", html)))


def notices(response):
    found = re.findall(r'data-notice>.*?<div class="notice-body">(.*?)</div>', response.get_data(as_text=True), re.S)
    return [htmllib.unescape(t) for t in found]


def rows(html):
    """{title: (state chip text, the row's visible text)} for every row on the page."""
    found = re.findall(r'<li>\s*<span class="state (\w+)">(.*?)</span>\s*<span class="setup-body">(.*?)</li>', html, re.S)
    return {re.match(r"\s*<span><strong>(.*?)\.</strong>", body, re.S).group(1): (chip, text(body))
            for _state, chip, body in found}


def configure(monkeypatch):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-ant-abcdef123456")
    monkeypatch.setattr(config, "FB_PAGE_ID", "1")
    monkeypatch.setattr(config, "FB_PAGE_ACCESS_TOKEN", "EAAB-abcdef123456")


def fake_services(monkeypatch, fail=()):
    def maybe(name, value):
        def call(*args, **kwargs):
            if name in fail:
                raise RuntimeError(f"{name} refused EAAB-abcdef123456 / sk-ant-abcdef123456")
            return value
        return call
    monkeypatch.setattr(facebook_poster, "get_page_name", maybe("facebook", "Swiss Properties"))
    monkeypatch.setattr(facebook_poster, "get_instagram_account_id", maybe("instagram", "17841400000000000"))
    models = type("Models", (), {"retrieve": staticmethod(maybe("claude", {}))})
    monkeypatch.setattr(llm_utils, "make_client", lambda: type("Client", (), {"models": models})())


# ---------------------------------------------------------------- reading it

def test_the_page_groups_everything_and_says_what_is_missing(client, queue_file):
    queue_file.write([{"id": "t1", "type": "tip", "status": "pending", "topic": "A", "copy_override": dict(COPY)}])
    html = page(client)
    for heading in ("To post at all", "What would post", "Running by itself", "Optional extras"):
        assert re.search(rf'>{re.escape(heading)} <span class="badge[^"]*">\d+/\d+</span></h2>', html), heading
    found = rows(html)
    assert found["The Facebook Page is connected"][0] == "To do"
    assert "FB_PAGE_ID and FB_PAGE_ACCESS_TOKEN are not set" in found["The Facebook Page is connected"][1]
    assert found["It runs on a schedule"][0] == "To do"
    assert found["Claude is set up to write captions"][0] == "Optional"
    assert "Not ready to post yet. Still to sort out: The Facebook Page is connected." in text(html)


def test_when_the_essentials_are_in_place_it_says_so(client, monkeypatch, queue_file):
    queue_file.write([{"id": "t1", "type": "tip", "status": "pending", "topic": "A", "copy_override": dict(COPY)}])
    monkeypatch.setattr(config, "FB_PAGE_ID", "1")
    monkeypatch.setattr(config, "FB_PAGE_ACCESS_TOKEN", "EAAB-abcdef123456")
    body = text(page(client))
    assert "The essentials are in place. A post can go out when the posting job runs." in body
    assert "A few other things below still want a look." in body
    assert "Not ready" not in body


def test_a_found_cron_job_shows_its_schedule(client, monkeypatch):
    monkeypatch.setattr(setup_check, "_crontab",
                        lambda: [f'0 11,16 * * * cd "{config.BASE_DIR}" && .venv/bin/python run_cycle.py'])
    chip, body = rows(page(client))["It runs on a schedule"]
    assert chip == "Done" and "schedule: 0 11,16 * * *" in body


def test_no_secret_value_appears_anywhere_on_the_page(client, monkeypatch):
    values = {"ANTHROPIC_API_KEY": "sk-ant-should-not-appear", "FB_PAGE_ACCESS_TOKEN": "EAAB-should-not-appear",
              "FB_APP_SECRET": "app-secret-should-not-appear", "FB_WEBHOOK_VERIFY_TOKEN": "verify-should-not-appear",
              "PMS_API_KEY": "pms-should-not-appear", "DASHBOARD_PASSWORD": "password-should-not-appear"}
    for name, value in values.items():
        monkeypatch.setattr(config, name, value)
    monkeypatch.setattr(config, "FB_PAGE_ID", "1")
    for route in ("/setup", "/", "/settings"):
        html = page(client, route)
        assert not any(value in html for value in values.values()), route


def test_titles_from_the_queue_are_escaped(client, queue_file):
    queue_file.write([{"id": "l1", "type": "listing", "status": "pending", "title": "<script>alert(1)</script>",
                       "price": "AED 1", "location": "Ajman", "copy_override": dict(COPY)}])
    html = page(client)
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_the_command_to_run_is_shown_as_code(client, monkeypatch):
    monkeypatch.setattr(config, "FB_APP_SECRET", "app-secret-value")
    monkeypatch.setattr(config, "FB_WEBHOOK_VERIFY_TOKEN", "verify-token-value")
    assert '<code class="mono">python fb_webhook.py</code>' in page(client)


@pytest.mark.usefixtures("studio_design")
def test_the_page_is_part_of_settings_in_the_sidebar_and_linked_from_where_people_look(client):
    current = re.findall(r'<a class="nav"[^>]*aria-current="page"[^>]*>.*?<span>(.*?)</span>', page(client), re.S)
    assert current == ["Settings"]
    assert 'href="/setup">Setup check</a>' in page(client, "/")
    assert 'href="/setup">Check my whole setup</a>' in page(client, "/settings")


# ---------------------------------------------------------------- Test connections

def test_the_test_button_is_off_until_there_is_something_to_test(client, monkeypatch):
    html = page(client)
    assert re.search(r"<button[^>]*disabled[^>]*>.*?Test connections", html, re.S) and "Add a key to" in html
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-ant-abcdef123456")
    html = page(client)
    assert not re.search(r"<button[^>]*disabled[^>]*>.*?Test connections", html, re.S) and "Add a key to" not in html


def test_the_page_itself_never_calls_facebook_or_claude(client, monkeypatch):
    configure(monkeypatch)
    for name in ("get_page_name", "get_instagram_account_id", "_graph"):
        monkeypatch.setattr(facebook_poster, name, lambda *a, **k: pytest.fail("the page made a network call"))
    monkeypatch.setattr(llm_utils, "make_client", lambda: pytest.fail("the page made a network call"))
    assert client.get("/setup").status_code == 200


def test_testing_connections_reports_and_the_results_stay_on_the_page(client, monkeypatch):
    configure(monkeypatch)
    fake_services(monkeypatch)
    response = post(client, "/setup/test")
    assert response.status_code == 302 and response.headers["Location"].endswith("/setup")
    assert notices(client.get("/setup")) == ["Tested 3 connections: all fine. Nothing was posted."]
    found = rows(page(client))
    assert found["Facebook accepts the token for this Page"][0] == "Done"
    assert 'Connected to the Page "Swiss Properties".' in found["Facebook accepts the token for this Page"][1]
    assert "(tested just now)" in found["Claude accepts the key"][1] and "Last tested just now." in text(page(client))


def test_a_failure_is_shown_with_the_secrets_scrubbed(client, monkeypatch):
    configure(monkeypatch)
    fake_services(monkeypatch, fail=("facebook", "claude"))
    post(client, "/setup/test")
    assert notices(client.get("/setup")) == ["Tested 3 connections: 2 need attention (see below)."]
    html = page(client)
    assert "EAAB-abcdef123456" not in html and "sk-ant-abcdef123456" not in html
    found = rows(html)
    assert found["Facebook accepts the token for this Page"][0] == "Check"
    assert "facebook refused [hidden] / [hidden]" in found["Facebook accepts the token for this Page"][1]
    assert found["Instagram is linked to the Page"][0] == "Done"


def test_one_failure_reads_in_the_singular(client, monkeypatch):
    configure(monkeypatch)
    fake_services(monkeypatch, fail=("instagram",))
    post(client, "/setup/test")
    assert notices(client.get("/setup")) == ["Tested 3 connections: 1 needs attention (see below)."]


def test_testing_with_nothing_configured_says_what_to_do_first(client):
    post(client, "/setup/test")
    assert "Nothing to test yet: add ANTHROPIC_API_KEY or the Facebook settings to .env first." in notices(
        client.get("/setup"))[0]


def test_testing_needs_the_csrf_token_and_a_same_origin_request(client, monkeypatch):
    configure(monkeypatch)
    fake_services(monkeypatch)
    assert client.post("/setup/test").status_code == 403
    assert client.post("/setup/test", headers={"Origin": "http://evil.example"},
                       data={"csrf_token": csrf(client)}).status_code == 403
    assert not config.SETUP_CHECK_PATH.exists()          # nothing was asked of Facebook or Claude


# ---------------------------------------------------------------- the manual item

def arabic_queue(queue_file):
    queue_file.write([{"id": "t1", "type": "tip", "status": "pending", "topic": "A",
                       "copy_override": {**COPY, "caption_ar": "مرحبا"}}])


def test_the_arabic_review_can_be_ticked_and_unticked(client, queue_file):
    arabic_queue(queue_file)
    chip, body = rows(page(client))[setup_check.MANUAL["arabic_reviewed"]]
    assert chip == "To do" and "1 post has Arabic text" in body and "Mark as done" in body
    response = post(client, "/setup/tick/arabic_reviewed", done="1")
    assert response.status_code == 302 and notices(client.get("/setup")) == ["Marked as done."]
    chip, body = rows(page(client))[setup_check.MANUAL["arabic_reviewed"]]
    assert chip == "Done" and "Undo" in body
    post(client, "/setup/tick/arabic_reviewed", done="0")
    assert notices(client.get("/setup")) == ["Marked as not done yet."]
    assert rows(page(client))[setup_check.MANUAL["arabic_reviewed"]][0] == "To do"


def test_the_button_says_which_item_it_is_for_a_screen_reader(client, queue_file):
    arabic_queue(queue_file)
    assert 'aria-label="Mark as done: Someone who reads Arabic has checked' in page(client)


def test_only_a_known_item_can_be_ticked_and_the_request_must_be_genuine(client, queue_file):
    arabic_queue(queue_file)
    assert post(client, "/setup/tick/something_else", done="1").status_code == 404
    assert post(client, "/setup/tick/..%2F..", done="1").status_code == 404
    assert client.post("/setup/tick/arabic_reviewed", data={"done": "1"}).status_code == 403
    assert client.post("/setup/tick/arabic_reviewed", headers={"Origin": "http://evil.example"},
                       data={"csrf_token": csrf(client), "done": "1"}).status_code == 403
    assert store.get_setting("setup_ticks") is None


def test_there_is_no_arabic_item_when_there_is_no_arabic_text(client, queue_file):
    queue_file.write([{"id": "t1", "type": "tip", "status": "pending", "topic": "A", "copy_override": dict(COPY)}])
    assert setup_check.MANUAL["arabic_reviewed"] not in rows(page(client))


# ---------------------------------------------------------------- odd conditions

def test_a_damaged_queue_file_is_reported_on_the_page_which_still_loads(client, isolated_project):
    config.CONTENT_QUEUE_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.CONTENT_QUEUE_PATH.write_text("not json")
    response = client.get("/setup")
    assert response.status_code == 200
    chip, body = rows(response.get_data(as_text=True))["The queue can be read"]
    assert chip == "Check" and "not valid JSON" in body and "Fix or delete content/content_queue.json" in body
    assert "Not ready to post yet." in text(response.get_data(as_text=True))


def test_a_damaged_settings_file_does_not_stop_the_page(client, isolated_project):
    config.SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.SETTINGS_PATH.write_text("not json")
    assert client.get("/setup").status_code == 200


def test_the_fonts_row_follows_the_installed_fonts(client, monkeypatch):
    monkeypatch.setattr(poster_generator, "FONT_PAIRS", {})
    assert rows(page(client))["Poster fonts are installed"][0] == "Check"


# ---------------------------------------------------------------- the stat cards and the per-group badges

def kpis(html):
    return html.split('class="kpis"', 1)[1].split("</section>", 1)[0]


def kpis_values(section):
    """{label: value} for every stat card that has a number ("Ready to post" is words, not a count)."""
    found = re.findall(r'<span class="kpi-label">(?:<svg.*?</svg>)?(.*?)</span>\s*<span class="kpi-main">'
                       r'<span class="kpi-value">(.*?)</span>', section, re.S)
    return {label: value for label, value in found if label != "Ready to post"}


def test_the_stat_cards_show_all_four_numbers(client, queue_file):
    queue_file.write([{"id": "t1", "type": "tip", "status": "pending", "topic": "A", "copy_override": dict(COPY)}])
    section = kpis(page(client))
    assert "Ready to post" in section and "To do" in section and "Needs a look" in section and "Done" in section


def test_ready_to_post_reflects_the_real_state(client, queue_file, monkeypatch):
    queue_file.write([{"id": "t1", "type": "tip", "status": "pending", "topic": "A", "copy_override": dict(COPY)}])
    not_ready = text(kpis(page(client)))
    assert "Not yet" in not_ready and "thing" in not_ready and "in the way" in not_ready
    monkeypatch.setattr(config, "FB_PAGE_ID", "1")
    monkeypatch.setattr(config, "FB_PAGE_ACCESS_TOKEN", "EAAB-abcdef123456")
    ready = text(kpis(page(client)))
    assert "Yes" in ready and "the posting job can pick something up" in ready


def test_the_counts_on_the_cards_match_the_summary(client, queue_file, monkeypatch):
    configure(monkeypatch)
    fake_services(monkeypatch)
    html = page(client)
    section = kpis(html)
    result = setup_check.summary(setup_check.run_all())
    assert kpis_values(section) == {"To do": str(result["todo"]), "Needs a look": str(result["attention"]),
                                    "Done": str(result["done"])}
    assert f"of {result['total']} checks" in section


def test_each_group_heading_gets_a_done_over_total_badge(client, queue_file, monkeypatch):
    configure(monkeypatch)
    html = page(client)
    for group in setup_check.grouped(setup_check.run_all()):
        assert re.search(rf'>{re.escape(group["label"])} <span class="badge[^"]*">{group["done"]}/{group["total"]}<',
                         html), group["label"]


def test_a_fully_done_group_gets_the_green_badge(client, queue_file, monkeypatch):
    monkeypatch.setattr(setup_check, "grouped", lambda rows: [
        {"key": "posting", "label": "To post at all", "rows": [], "done": 3, "total": 3},
        {"key": "extras", "label": "Optional extras", "rows": [], "done": 1, "total": 3}])
    html = page(client)
    posting = html.split('id="group-posting"', 1)[1].split("</h2>", 1)[0]
    extras = html.split('id="group-extras"', 1)[1].split("</h2>", 1)[0]
    assert '<span class="badge badge-posted">3/3</span>' in posting
    assert '<span class="badge">1/3</span>' in extras and "badge-posted" not in extras


def test_the_page_still_reads_and_writes_nothing(client, queue_file):
    before = config.CONTENT_QUEUE_PATH.read_bytes() if config.CONTENT_QUEUE_PATH.exists() else None
    page(client)
    after = config.CONTENT_QUEUE_PATH.read_bytes() if config.CONTENT_QUEUE_PATH.exists() else None
    assert before == after
    assert not config.SETUP_CHECK_PATH.exists()
