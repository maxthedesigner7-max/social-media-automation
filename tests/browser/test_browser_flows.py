"""What app.js does, in a real browser: the Queue's panel and list update in place (and Back works), bulk actions,
the confirmation and new-post dialogs, a slow button running in the background, the theme switch, keyboard shortcuts,
and the Queue still working with JavaScript off. The pages' HTML is tested without a browser elsewhere; these test
the behaviour that only exists once the script runs."""
import re

import pytest
from playwright.sync_api import expect

import jobs


def post(item_id, title, **extra):
    return {"id": item_id, "type": "tip", "status": "pending", "topic": title,
            "copy_override": {"headline": title, "body": "Body", "caption": f"Caption for {title}.",
                              "caption_ar": "تعليق.", "hashtags": ["ajman"]}, **extra}


@pytest.fixture
def three_posts(queue_file):
    queue_file.write([post("tip-1", "Renting in Ajman"), post("tip-2", "Chiller-free flats"),
                      post("tip-3", "Moving to Sharjah")])


def stays_on_the_same_page(page):
    """Mark the page; still_same() is True only if it was never reloaded or left since."""
    page.evaluate("window.__notReloaded = true")
    return lambda: page.evaluate("window.__notReloaded === true")


def card_link(page, item_id):
    return page.locator(f'a.card-link[href*="item={item_id}"]')


# ---------------------------------------------------------------- the Queue

def test_choosing_a_post_opens_it_beside_the_list_without_reloading_and_back_returns(page, visit, three_posts):
    visit("/queue")
    still_same = stays_on_the_same_page(page)
    card_link(page, "tip-2").click()
    page.locator('aside.inspector[data-post="tip-2"]').wait_for()
    assert "item=tip-2" in page.url and still_same()
    assert card_link(page, "tip-2").get_attribute("aria-current") == "true"
    assert page.evaluate("document.activeElement.id") == "inspector-heading"     # keyboard users land on the post

    card_link(page, "tip-3").click()
    page.locator('aside.inspector[data-post="tip-3"]').wait_for()
    page.go_back()
    page.locator('aside.inspector[data-post="tip-2"]').wait_for()
    assert "item=tip-2" in page.url and still_same()


def test_searching_updates_the_list_in_place_and_back_brings_everything_back(page, visit, three_posts):
    visit("/queue")
    still_same = stays_on_the_same_page(page)
    page.fill("#q", "Sharjah")
    page.press("#q", "Enter")
    expect(page.locator("#queue-list a.card-link")).to_have_count(1)
    assert "q=Sharjah" in page.url and still_same()
    assert "Showing 1 of 1 post matching your filters" in page.locator(".result-line").inner_text()
    assert page.evaluate("document.activeElement.classList.contains('result-line')")   # the new count is read out

    page.go_back()
    expect(page.locator("#queue-list a.card-link")).to_have_count(3)
    assert "q=" not in page.url and still_same()


def test_bulk_actions_change_only_the_chosen_posts_and_keep_the_page(page, visit, three_posts, queue_file):
    visit("/queue")
    still_same = stays_on_the_same_page(page)
    count = page.locator("[data-bulk-count]")
    assert count.inner_text() == "Select posts to change several at once"
    page.check('input.card-select[value="tip-1"]')
    page.check('input.card-select[value="tip-3"]')
    assert count.inner_text() == "2 selected"
    page.click('[data-bulk-bar] button[value="draft"]')
    page.locator("[data-notice]").wait_for()
    assert {i["id"]: i["status"] for i in queue_file.read()} == {"tip-1": "draft", "tip-2": "pending",
                                                                 "tip-3": "draft"}
    assert still_same()
    assert page.locator("[data-bulk-count]").inner_text() == "Select posts to change several at once"


def test_deleting_asks_first_and_cancelling_deletes_nothing(page, visit, three_posts, queue_file):
    visit("/queue")
    page.check('input.card-select[value="tip-2"]')
    page.click('[data-bulk-bar] button[value="delete"]')
    dialog = page.locator("#confirm-dialog")
    dialog.wait_for()
    assert "Delete the selected posts?" in page.locator("#confirm-message").inner_text()
    assert page.locator("#confirm-ok").inner_text() == "Delete posts"
    page.keyboard.press("Escape")
    dialog.wait_for(state="hidden")
    assert len(queue_file.read()) == 3

    page.click('[data-bulk-bar] button[value="delete"]')
    page.click("#confirm-ok")
    expect(card_link(page, "tip-2")).to_have_count(0)
    assert [i["id"] for i in queue_file.read()] == ["tip-1", "tip-3"]


def test_the_new_post_dialog_shows_only_the_fields_for_the_chosen_type(page, visit, three_posts, queue_file):
    visit("/queue")
    page.keyboard.press("n")
    page.locator("#add-dialog").wait_for()
    topic = page.locator("#add-topic")
    assert topic.is_visible() and topic.is_enabled()
    page.locator("#add-dialog label.pill", has_text="Listing").click()
    assert not topic.is_visible() and topic.is_disabled()          # a hidden field is never sent with the form
    assert page.locator('#add-dialog [data-type-group~="listing"]').first.is_visible()
    page.locator("#add-dialog label.pill", has_text="Tip").click()
    topic.fill("Parking rules in Ajman buildings")
    page.locator('#add-dialog button[type="submit"]').last.click()
    page.locator("[data-notice]").wait_for()
    assert any(i.get("topic") == "Parking rules in Ajman buildings" for i in queue_file.read())


def test_with_javascript_off_the_queue_still_works_as_plain_pages(open_tab, visit, three_posts):
    tab = open_tab(java_script_enabled=False)
    visit("/queue", tab=tab)
    card_link(tab, "tip-2").click()
    tab.wait_for_url(re.compile(r"item=tip-2"))
    assert tab.locator('aside.inspector[data-post="tip-2"]').count() == 1
    tab.fill("#q", "Sharjah")
    tab.press("#q", "Enter")
    tab.wait_for_url(re.compile(r"q=Sharjah"))
    assert tab.locator("#queue-list a.card-link").count() == 1


# ---------------------------------------------------------------- slow buttons, notices, theme, shortcuts

def test_a_slow_button_returns_at_once_and_the_result_appears_when_the_job_is_done(page, visit, three_posts):
    jobs.INLINE = False                      # the real worker thread, as when the dashboard runs
    visit("/")
    page.locator("button", has_text="Dry run").click()
    result = page.locator("[data-notice] .notice-body", has_text="Dry run finished")
    result.wait_for(timeout=60_000)          # the page reloaded by itself once the job was done
    assert "Selected: tip-1" in result.inner_text()
    [job] = jobs.recent()
    assert job["status"] == "done" and job["label"] == "Dry run"

    page.locator("[data-notice] [data-dismiss]").first.click()
    assert page.locator("[data-notice]").count() == 0
    assert page.evaluate("document.activeElement.id") == "main"


def test_the_theme_switch_changes_the_look_and_is_remembered(page, visit):
    visit("/")
    toggle = page.locator("[data-toggle-theme]")
    assert toggle.get_attribute("aria-label") == "Switch to dark theme"
    light = page.evaluate("getComputedStyle(document.body).backgroundColor")
    toggle.click()
    assert page.evaluate("document.documentElement.dataset.theme") == "dark"
    assert page.evaluate("getComputedStyle(document.body).backgroundColor") != light
    page.reload()
    assert page.evaluate("document.documentElement.dataset.theme") == "dark"
    assert toggle.get_attribute("aria-label") == "Switch to light theme"


def test_keyboard_shortcuts_list_search_and_step_through_posts(page, visit, three_posts):
    visit("/queue")
    page.keyboard.press("?")
    keys = page.locator("[data-keys-dialog]")
    keys.wait_for()
    page.keyboard.press("Escape")
    keys.wait_for(state="hidden")

    page.keyboard.press("/")
    assert page.evaluate("document.activeElement.id") == "q"
    page.keyboard.press("Escape")
    page.locator("h1").click()                # out of the search box: letters are shortcuts again

    assert page.locator('aside.inspector[data-post="tip-1"]').count() == 1     # the first post shows to begin with
    page.keyboard.press("j")
    page.locator('aside.inspector[data-post="tip-2"]').wait_for()
    page.keyboard.press("j")
    page.locator('aside.inspector[data-post="tip-3"]').wait_for()
    assert page.evaluate("document.activeElement.getAttribute('href')").endswith("item=tip-3")
    page.keyboard.press("k")
    page.locator('aside.inspector[data-post="tip-2"]').wait_for()
