"""The sign-in page and session: who gets in, who gets locked out, and where a person lands afterwards."""
import base64
import html as htmllib
import re
from urllib.parse import parse_qs, urlparse

import pytest

import config
import dashboard_app

USER, PASSWORD = "admin", "s3cret-passw0rd"
HTML = {"Accept": "text/html,application/xhtml+xml"}


@pytest.fixture(autouse=True)
def fresh_throttle():
    dashboard_app.core._FAILED_LOGINS.clear()
    yield
    dashboard_app.core._FAILED_LOGINS.clear()


@pytest.fixture
def client():
    dashboard_app.app.config["TESTING"] = True
    return dashboard_app.app.test_client()


@pytest.fixture
def protected(monkeypatch):
    monkeypatch.setattr(config, "DASHBOARD_USERNAME", USER)
    monkeypatch.setattr(config, "DASHBOARD_PASSWORD", PASSWORD)


def token(client):
    client.get("/login", headers=HTML)
    with client.session_transaction() as s:
        return s["csrf"]


def sign_in(client, username=USER, password=PASSWORD, **extra):
    """What a browser's form does: a POST that says it wants a page back."""
    return client.post("/login", headers=HTML,
                       data={"csrf_token": token(client), "username": username, "password": password, **extra})


def basic(user, password):
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


def text(html):
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", html)))


# ---------------------------------------------------------------- when nobody has set a password

def test_with_no_password_set_nothing_asks_for_one_and_the_login_address_just_goes_home(client):
    assert client.get("/", headers=HTML).status_code == 200
    response = client.get("/login", headers=HTML)
    assert response.status_code == 302 and response.headers["Location"] == "/"
    with client.session_transaction() as s:
        s["csrf"] = "t"
    response = client.post("/login", headers=HTML, data={"csrf_token": "t", "username": "a", "password": "b"})
    assert response.status_code == 302 and response.headers["Location"] == "/"
    assert "Sign out" not in client.get("/").get_data(as_text=True)


def test_the_page_can_be_previewed_before_it_is_switched_on_and_says_it_does_nothing(client):
    html = client.get("/login?preview=1", headers=HTML).get_data(as_text=True)
    assert "Preview." in text(html) and "its button does nothing" in text(html) and "DASHBOARD_PASSWORD" in html
    assert "data-preview-form" in html and 'name="username"' in html


def test_the_preview_cannot_be_used_to_sign_in_and_is_ignored_once_a_password_is_set(client, protected):
    assert client.post("/login?preview=1", data={"username": USER, "password": PASSWORD}).status_code == 403
    assert "Preview." not in client.get("/login?preview=1", headers=HTML).get_data(as_text=True)


# ---------------------------------------------------------------- being sent to the sign-in page

def test_a_browser_asking_for_a_page_is_sent_to_sign_in_and_brought_back(client, protected):
    for path in ("/", "/queue?status=pending&q=a+b", "/leads/inbox", "/queue?q=%26next%3D%2F%2Fevil.example"):
        response = client.get(path, headers=HTML)
        assert response.status_code == 302 and response.headers["Location"].startswith("/login?next=")
        assert parse_qs(urlparse(response.headers["Location"]).query) == {"next": [path]}      # comes back exactly
    assert client.head("/", headers=HTML).status_code == 302


def test_a_script_or_a_form_post_without_a_login_gets_a_401_not_a_redirect(client, protected):
    for response in (client.get("/"), client.get("/", headers={"Accept": "application/json"}),
                     client.post("/queue/add", headers=HTML, data={})):
        assert response.status_code == 401 and "Basic" in response.headers["WWW-Authenticate"]


def test_http_basic_still_works_for_scripts_and_a_wrong_one_counts_as_an_attempt(client, protected):
    assert client.get("/", headers=basic(USER, PASSWORD)).status_code == 200
    assert client.get("/", headers=basic(USER, "wrong")).status_code == 401
    assert len(dashboard_app.core._FAILED_LOGINS["127.0.0.1"]) == 1
    assert client.get("/", headers={"Accept": "text/html", **basic(USER, PASSWORD)}).status_code == 200


def test_the_page_and_its_logo_load_without_signing_in_but_nothing_else_does(client, protected):
    page = client.get("/login", headers=HTML)
    assert page.status_code == 200 and client.get("/logo.png").status_code == 200
    css = re.search(r'href="(/static/css/[^"]+)"', page.get_data(as_text=True)).group(1)
    assert client.get(css).status_code == 200
    for private in ("/posters/x.png", "/thumbs/x.png", "/photos/x.jpg", "/videos/x.mp4", "/history.csv", "/leads.csv",
                    "/setup", "/analytics", "/schedule"):
        assert client.get(private).status_code == 401, private


def test_the_sign_in_page_shows_nothing_from_the_dashboard(client, protected, queue_file):
    queue_file.write([{"id": "a", "type": "tip", "status": "pending", "topic": "Secret upcoming post"}])
    html = client.get("/login", headers=HTML).get_data(as_text=True)
    assert "Secret upcoming post" not in html and "Pending" not in html and 'class="rail"' not in html


# ---------------------------------------------------------------- the page

def test_the_page_is_a_proper_accessible_form(client, protected):
    html = client.get("/login", headers=HTML).get_data(as_text=True)
    assert html.count("<h1>") == 1 and '<html lang="en">' in html and 'class="skip"' in html
    assert '<label for="login-user">Username</label>' in html and '<label for="login-pass">Password</label>' in html
    assert 'autocomplete="username"' in html and 'autocomplete="current-password"' in html
    assert 'type="password"' in html and "required" in html and "autofocus" in html
    assert re.search(r'<button type="button"[^>]*data-toggle-password="login-pass"[^>]*aria-label="Show password"', html)
    assert "aria-pressed" not in html                                               # the label changes instead
    assert 'name="remember"' in html and "for 30 days" in html and 'meta name="robots" content="noindex"' in html
    assert re.search(r'<input type="hidden" name="csrf_token" value="[^"]+">', html)


def test_the_page_is_never_cached_and_carries_the_usual_security_headers(client, protected):
    response = client.get("/login", headers=HTML)
    assert response.headers["Cache-Control"] == "no-store" and response.headers["X-Frame-Options"] == "DENY"
    assert "script-src 'self'" in response.headers["Content-Security-Policy"]
    assert "onclick" not in response.get_data(as_text=True) and "onsubmit" not in response.get_data(as_text=True)


# ---------------------------------------------------------------- signing in

def test_the_right_details_sign_you_in_and_land_you_where_you_were_going(client, protected):
    response = sign_in(client, next="/queue?status=pending")
    assert response.status_code == 302 and response.headers["Location"] == "/queue?status=pending"
    assert client.get("/queue?status=pending", headers=HTML).status_code == 200
    assert client.get("/", headers=HTML).status_code == 200
    assert "Sign out" in client.get("/", headers=HTML).get_data(as_text=True)


def test_without_a_next_page_you_land_on_the_overview(client, protected):
    assert sign_in(client).headers["Location"] == "/"


def test_the_session_cookie_is_http_only_lax_and_ends_with_the_browser_unless_asked_to_stay(client, protected):
    cookie = sign_in(client).headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie and "Expires" not in cookie
    stay = sign_in(dashboard_app.app.test_client(), remember="1").headers["Set-Cookie"]
    assert "Expires" in stay and "HttpOnly" in stay


def test_a_wrong_password_or_username_gets_the_same_plain_answer_and_keeps_the_username(client, protected):
    for user, password in ((USER, "wrong-one"), ("nobody", PASSWORD), ("", ""), ("nobody", "wrong-two")):
        dashboard_app.core._FAILED_LOGINS.clear()                                            # keep each try below the lock
        response = sign_in(client, user, password)
        html = response.get_data(as_text=True)
        assert response.status_code == 401 and "That username or password isn&#39;t right." in html
        assert 'role="alert"' in html and "Too many" not in html
        assert password not in html or password == ""                                   # the password is never handed back
        assert f'value="{user}"' in html                                                # the username is, to save retyping
    assert client.get("/", headers=HTML).status_code == 302                             # still not in


def test_details_that_could_break_the_page_are_shown_as_text_and_do_not_crash_it(client, protected):
    response = sign_in(client, '"><script>alert(1)</script>', "x" * 100_000)
    html = response.get_data(as_text=True)
    assert response.status_code == 401 and "<script>alert(1)</script>" not in html
    assert "&#34;&gt;&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert sign_in(client, "adminé", "pässword").status_code == 401


def test_the_form_needs_the_security_token_and_a_same_origin_request(client, protected):
    assert client.post("/login", data={"username": USER, "password": PASSWORD}).status_code == 403
    good = token(client)
    assert client.post("/login", data={"csrf_token": "wrong", "username": USER, "password": PASSWORD}).status_code == 403
    cross = client.post("/login", headers={"Origin": "http://evil.example"},
                        data={"csrf_token": good, "username": USER, "password": PASSWORD})
    assert cross.status_code == 403 and client.get("/", headers=HTML).status_code == 302


def test_signing_in_starts_a_fresh_session_so_an_old_token_stops_working(client, protected):
    before = token(client)
    sign_in(client)
    with client.session_transaction() as s:
        after = s.get("csrf")
    assert after != before and client.post("/logout", data={"csrf_token": before}).status_code == 403


def test_a_person_who_is_already_signed_in_is_sent_on_instead_of_seeing_the_form(client, protected):
    sign_in(client)
    response = client.get("/login?next=/leads", headers=HTML)
    assert response.status_code == 302 and response.headers["Location"] == "/leads"


# ---------------------------------------------------------------- where you can be sent

@pytest.mark.parametrize("value, expected", [
    ("/queue", "/queue"), ("/queue?status=pending&q=a", "/queue?status=pending&q=a"), ("/x#fragment", "/x"),
    ("//evil.example/x", "/"), ("https://evil.example", "/"), ("/\\evil.example", "/"), ("javascript:alert(1)", "/"),
    ("/login", "/"), ("/login?next=/x", "/"), ("/logout", "/"), ("", "/"), (None, "/"), (["/queue"], "/"),
    ("/a\nb", "/"), ("/a\r\nSet-Cookie: x=1", "/"), ("evil", "/"), ("///evil", "/"), ("/ok/../x", "/ok/../x")])
def test_only_a_page_on_this_site_can_be_the_place_you_are_sent_after_signing_in(client, value, expected):
    with dashboard_app.app.test_request_context("/"):
        assert dashboard_app.core._safe_next(value) == expected


def test_a_sign_in_that_asks_to_go_to_another_site_goes_home_instead(client, protected):
    assert sign_in(client, next="//evil.example").headers["Location"] == "/"
    assert sign_in(dashboard_app.app.test_client(), next="https://evil.example/login").headers["Location"] == "/"


# ---------------------------------------------------------------- getting locked out

def test_five_wrong_tries_lock_the_page_and_even_the_right_password_is_refused(client, protected, monkeypatch):
    monkeypatch.setattr(dashboard_app.core.time, "monotonic", lambda: 1000.0)
    for _ in range(4):
        assert sign_in(client, password="wrong").status_code == 401
    fifth = sign_in(client, password="wrong")
    assert fifth.status_code == 429 and fifth.headers["Retry-After"] == "300"
    html = fifth.get_data(as_text=True)
    assert "Too many attempts. Please wait 5 minutes and try again." in text(html)
    assert re.search(r"<button[^>]*login-submit[^>]*disabled", html) and "autofocus" not in html
    refused = sign_in(client)                                                       # the right details now
    assert refused.status_code == 429 and client.get("/", headers=HTML).status_code == 429


def test_the_lockout_reaches_the_pages_a_browser_asks_for_and_the_scripts_too(client, protected):
    for _ in range(5):
        client.get("/", headers=basic(USER, "wrong"))
    page = client.get("/", headers=HTML)
    assert page.status_code == 429 and "Too many attempts" in page.get_data(as_text=True)
    assert client.get("/", headers=basic(USER, PASSWORD)).status_code == 429
    assert client.get("/login", headers=HTML).status_code == 429


def test_the_page_says_how_long_is_left_and_the_lock_lifts_when_the_time_is_up(client, protected, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(dashboard_app.core.time, "monotonic", lambda: clock[0])
    for _ in range(5):
        sign_in(client, password="wrong")
    assert "wait 5 minutes" in text(client.get("/login", headers=HTML).get_data(as_text=True))
    clock[0] += 170
    page = client.get("/login", headers=HTML)
    assert "wait 3 minutes" in text(page.get_data(as_text=True)) and page.headers["Retry-After"] == "130"
    assert client.get("/").headers["Retry-After"] == "130"                          # a script is told the same
    clock[0] += 125
    assert "wait 1 minute and" in text(client.get("/login", headers=HTML).get_data(as_text=True))
    clock[0] += 10
    assert client.get("/login", headers=HTML).status_code == 200
    assert sign_in(client).status_code == 302


def test_signing_in_clears_the_count_of_wrong_tries(client, protected):
    for _ in range(3):
        sign_in(client, password="wrong")
    sign_in(client)
    assert "127.0.0.1" not in dashboard_app.core._FAILED_LOGINS


def test_different_addresses_are_counted_separately(client, protected):
    for _ in range(5):
        client.get("/", headers={**basic(USER, "wrong")}, environ_overrides={"REMOTE_ADDR": "10.0.0.5"})
    assert client.get("/", headers=basic(USER, PASSWORD), environ_overrides={"REMOTE_ADDR": "10.0.0.5"}).status_code == 429
    assert client.get("/", headers=basic(USER, PASSWORD), environ_overrides={"REMOTE_ADDR": "10.0.0.6"}).status_code == 200


# ---------------------------------------------------------------- the session itself

def test_changing_the_password_in_env_signs_everyone_out(client, protected, monkeypatch):
    sign_in(client)
    assert client.get("/", headers=HTML).status_code == 200
    monkeypatch.setattr(config, "DASHBOARD_PASSWORD", "a-brand-new-password")
    assert client.get("/", headers=HTML).status_code == 302


def test_turning_the_login_off_again_stops_asking_and_a_stale_session_is_harmless(client, protected, monkeypatch):
    sign_in(client)
    monkeypatch.setattr(config, "DASHBOARD_PASSWORD", None)
    assert client.get("/", headers=HTML).status_code == 200
    assert "Sign out" not in client.get("/", headers=HTML).get_data(as_text=True)


def test_a_made_up_session_value_does_not_sign_anyone_in(client, protected):
    with client.session_transaction() as s:
        s["auth"] = "0" * 64
    assert client.get("/", headers=HTML).status_code == 302
    with client.session_transaction() as s:
        s["auth"] = 5
    assert client.get("/", headers=HTML).status_code == 302


def test_the_sign_out_button_is_only_for_people_who_signed_in_with_the_form(client, protected):
    assert "Sign out" not in client.get("/", headers=basic(USER, PASSWORD)).get_data(as_text=True)
    sign_in(client)
    html = client.get("/", headers=HTML).get_data(as_text=True)
    assert 'action="/logout"' in html and 'aria-label="Sign out"' in html


def test_signing_out_ends_the_session_and_needs_the_security_token(client, protected):
    sign_in(client)
    assert client.post("/logout").status_code == 403
    assert client.get("/logout", headers=HTML).status_code == 405
    with client.session_transaction() as s:
        csrf = s["csrf"]
    response = client.post("/logout", data={"csrf_token": csrf})
    assert response.status_code == 302 and response.headers["Location"].endswith("/login")
    assert client.get("/", headers=HTML).status_code == 302


def test_credentials_are_compared_as_a_pair_including_odd_input(protected):
    match = dashboard_app.core._credentials_match
    assert match(USER, PASSWORD)
    assert not any((match(USER, "x"), match("x", PASSWORD), match("", ""), match(USER, ""), match("", PASSWORD),
                    match(USER.upper(), PASSWORD), match(USER, PASSWORD + " "), match("adminé", "pässword")))


# ---------------------------------------------------------------- the standalone page's structure
# The shared accessibility checks assume the dashboard shell (sidebar, header, footer); this page has none of that,
# so its structure is checked here, in each state it can be in.

def _states(client, monkeypatch):
    found = {}
    monkeypatch.setattr(config, "DASHBOARD_USERNAME", None)
    monkeypatch.setattr(config, "DASHBOARD_PASSWORD", None)
    found["preview"] = client.get("/login?preview=1", headers=HTML).get_data(as_text=True)
    monkeypatch.setattr(config, "DASHBOARD_USERNAME", USER)
    monkeypatch.setattr(config, "DASHBOARD_PASSWORD", PASSWORD)
    found["plain"] = client.get("/login", headers=HTML).get_data(as_text=True)
    found["wrong password"] = sign_in(client, USER, "wrong").get_data(as_text=True)
    found["wrong, odd username"] = sign_in(client, '"><b>é', "x").get_data(as_text=True)
    for _ in range(5):
        sign_in(client, USER, "wrong")
    found["locked"] = client.get("/login", headers=HTML).get_data(as_text=True)
    return found


def test_every_state_of_the_page_is_a_well_formed_standalone_page(client, monkeypatch):
    for state, html in _states(client, monkeypatch).items():
        assert html.startswith("<!doctype html>") and '<html lang="en">' in html, state
        assert len(re.findall(r"<main\b", html)) == 1 and 'id="main"' in html, state
        assert len(re.findall(r"<h1\b", html)) == 1 and re.search(r"<title>Sign in · [^<]+</title>", html), state
        assert html.index('class="skip"') < html.index("<main"), state
        assert not re.search(r"<nav\b|<aside\b", html), f"{state}: the dashboard menu must not show before signing in"
        assert 'name="csrf_token"' in html and "<form" in html, state


def test_every_control_has_a_name_and_every_reference_resolves_in_every_state(client, monkeypatch):
    for state, html in _states(client, monkeypatch).items():
        ids = re.findall(r'\sid="([^"]+)"', html)
        assert len(ids) == len(set(ids)), f"{state}: duplicate ids"
        for target in re.findall(r'<label for="([^"]+)"', html):
            assert target in ids, f"{state}: label for a missing control {target}"
        for attr in ("aria-describedby", "aria-controls"):
            for ref in re.findall(rf'{attr}="([^"]+)"', html):
                assert all(part in ids for part in ref.split()), f"{state}: {attr} points at nothing ({ref})"
        for control in re.findall(r"<input\b[^>]*>", html):
            if 'type="hidden"' in control:
                continue
            own_id = re.search(r'\sid="([^"]+)"', control)
            assert own_id and f'<label for="{own_id.group(1)}"' in html, f"{state}: unlabelled {control}"
        for tag in re.findall(r"<button\b[^>]*>", html):
            assert 'type="button"' in tag or 'type="submit"' in tag, f"{state}: {tag}"
            assert "aria-label" in tag or "login-submit" in tag, f"{state}: unnamed {tag}"
        assert "<img" not in html or all("alt=" in tag for tag in re.findall(r"<img\b[^>]*>", html)), state
        assert not re.search(r"<script(?![^>]*\ssrc=)", html) and "javascript:" not in html, state


def test_the_error_is_announced_and_tied_to_the_fields_it_is_about(client, monkeypatch):
    states = _states(client, monkeypatch)
    wrong = states["wrong password"]
    assert 'role="alert"' in wrong and wrong.count('aria-describedby="login-error"') == 2 and 'id="login-error"' in wrong
    assert 'role="alert"' not in states["plain"] and "login-error" not in states["plain"]
    locked = states["locked"]
    assert 'role="alert"' in locked and "aria-describedby" not in locked            # nothing to correct while locked


def test_the_page_keeps_the_theme_switch_and_the_small_hints_readable_without_scripts(client, protected):
    html = client.get("/login", headers=HTML).get_data(as_text=True)
    assert 'data-toggle-theme aria-label="Switch to dark theme"' in html
    assert re.search(r"<span[^>]*data-caps hidden[^>]*>Caps Lock is on\.</span>", html)
    assert "<details" in html and "Forgot the password?" in html and "DASHBOARD_PASSWORD" in html
    assert "asset(" not in html and re.search(r'src="/static/js/theme\.js', html)


def test_what_the_page_promises_about_staying_signed_in_is_what_the_cookie_does(client, protected):
    html = client.get("/login", headers=HTML).get_data(as_text=True)
    assert f"for {dashboard_app.core.REMEMBER_DAYS} days" in html
    assert dashboard_app.app.config["PERMANENT_SESSION_LIFETIME"].days == dashboard_app.core.REMEMBER_DAYS
    assert "max-age" not in sign_in(client).headers["Set-Cookie"].lower()           # without the box: ends with the browser
