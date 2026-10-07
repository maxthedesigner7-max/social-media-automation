# Swiss Properties LLC — Facebook Auto-Poster

Generates on-brand posters (logo + contact details, composed locally with
Pillow — no AI image generation) and captions in English and Arabic (via the
Claude API), then posts them to the Swiss Properties LLC Facebook Page — and the
linked Instagram account — on a schedule. By default there is no approval step
(every post is logged so you can review it afterwards, and `undo_last_post.py`
pulls one down if something's wrong); switch on *Approval before posting* if you
would rather look first, or give any post its own date and time.

Around that, a local dashboard runs the whole thing: the queue and a poster
editor, a schedule, a marketing CRM for leads (including a triage inbox for
Facebook comments, messages and lead forms), sharing to WhatsApp groups,
performance numbers, and a setup check that says what is still missing.

## 1. Install

Needs **Python 3.10 or newer** (3.12+ recommended). The Mac's built-in
`/usr/bin/python3` is 3.9, which is end-of-life and can't install the patched
Pillow — use a virtual environment:

```bash
/opt/homebrew/bin/python3 -m venv .venv          # any Python 3.10+ works
.venv/bin/pip install -r requirements.txt
cp .env.example .env
```

From here on, run everything with `.venv/bin/python` (or `source .venv/bin/activate` first).

Fill in `.env` yourself (don't paste these values into a chat with anyone,
including an AI assistant):

- `ANTHROPIC_API_KEY` — from [console.anthropic.com](https://console.anthropic.com)
- `FB_PAGE_ID` / `FB_PAGE_ACCESS_TOKEN` — see below

Then make the file private to you (`chmod 600 .env`) and run
`.venv/bin/python setup_check.py` (or open **Settings, Setup check** in
the dashboard): it lists exactly what is still missing, without ever showing a key.

## 2. Get a Facebook Page access token

You said you already have a Meta Developer App. To post automatically you need
a **long-lived Page access token** (not a short-lived user token, which expires
in ~1-2 hours):

1. In [Meta Business Suite](https://business.facebook.com), under **Business Settings → Users → System Users**, create a System User (or use an existing one) and assign it the Page with **Content Creator** or **Manage Page** access.
2. Generate a token for that System User with `pages_manage_posts`, `pages_read_engagement`, `instagram_basic`, and `instagram_content_publish` — the last two are for the Instagram cross-posting below; skip them if you don't want that. Scope the token to your Page. Tokens generated this way for System Users don't expire.
3. Your `FB_PAGE_ID` is visible in **Page Settings → About**, or via `GET /me/accounts` in the [Graph API Explorer](https://developers.facebook.com/tools/explorer/).

If your Page has a small following and you're an admin of both the app and the
Page, this works in the app's **Development Mode** without needing full Meta
App Review. If you outgrow that, Meta will prompt you to submit for review.

## 3. Instagram (automatic, no extra setup beyond the token above)

Since your Page already has an Instagram professional account linked, every
photo-based post (tips, awareness, promotions, listings) automatically also
posts to Instagram, right after the Facebook post succeeds - using the same
`FB_PAGE_ACCESS_TOKEN`, no separate Instagram login or credentials needed.

- Instagram is treated as a bonus, not a second critical path: if it fails
  (wrong token scopes, account unlinked, temporary API issue), the Facebook
  post still stands and the item is still marked posted - the failure is
  shown on the item in the dashboard, not thrown away silently.
- Instagram only accepts JPEG, so the poster is converted from PNG on the way
  out, and captions are trimmed to Instagram's 2,200-character limit.
- **Listings with several photos go as a carousel** on Instagram too (one
  swipeable post): the poster first, then the extra photos, at most 10 in all
  (Instagram's limit; Facebook still gets every photo). Instagram shows every
  image in the poster's square shape, so the extra photos are turned upright
  and centre-cropped to it before they go, rather than leaving it to Instagram
  (which would refuse a tall phone photo outright). With the Poster photos
  setting on (the default, see *Photos* below) each extra is also brightened
  and sharpened a little, only as much as it needs, and cropped to its most
  detailed part instead of its middle. The photo you uploaded is never changed:
  only the copy that goes out.
- **Scope limits:** never video/Reels (a separate, more involved Instagram API
  flow not built here); video-type items post to Facebook only. Instagram
  allows 50 API-published posts per 24 hours (a carousel counts as one), far
  above what this uses.
- Click **Test Instagram connection** on the dashboard's Settings page any time
  to check it without waiting for a real post.
- `undo_last_post.py` (and the dashboard's Undo button) delete the Instagram
  post too when there is one.

## 4. Test locally before posting anything

```bash
# The automated checks (no network, no credentials, never touches your real queue)
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m playwright install chromium   # once: the browser the browser tests drive (about 150 MB)
.venv/bin/python -m pytest          # the tests
.venv/bin/ruff check .              # lint
.venv/bin/python -m mypy            # type checks

# Generate a sample poster only - no API calls at all, just verifies the design
.venv/bin/python poster_generator.py

# What is set up and what is still missing (offline; --connect also tests Facebook and Claude, read-only)
.venv/bin/python setup_check.py

# Generate real copy + poster for the next queued item, but skip the actual Facebook post
.venv/bin/python run_cycle.py --dry-run

# Or make (and review) posters for every pending post ahead of time - needs ANTHROPIC_API_KEY, posts nothing
.venv/bin/python generate_posters.py --limit 3
```

Open the PNG it saves under `output/posters/` and check it looks right before
you ever let it post live.

### The browser tests

Most tests check what the dashboard sends; `tests/browser/` checks what it does once a real browser runs it. Each test starts the dashboard (Waitress, on a throwaway copy of the project like every other test) and drives Chromium through [Playwright](https://playwright.dev/python/):

- Every page opens with no script error, nothing refused by the Content-Security-Policy and no missing file; on a laptop the header fits one row with every tab in full, and on a phone, in dark mode, no page scrolls sideways.
- The Queue: choosing a post opens it beside the list without reloading, and Back returns; search, bulk actions and the confirmation before deleting; the New post dialog shows only the fields for the chosen type; with JavaScript off, it all still works as plain pages.
- A slow button (Dry run) comes straight back and the result appears once the background job is done; the light/dark switch is remembered; the keyboard shortcuts.

Without Chromium these tests are skipped with a note, so the rest still runs; `pytest -m browser` runs only them, `pytest -m "not browser"` everything else. To use a Chrome you already have, set `E2E_CHROMIUM=/path/to/chrome`.

### The same checks on GitHub (CI)

Once the project is on GitHub, every pull request (and `main` after each push) runs those three checks (the browser tests included: CI installs Chromium and fails if they can't run) plus the WhatsApp helper's own tests (`.github/workflows/ci.yml`), on GitHub's machines, with the same poster fonts as the posting workflow. A red cross on a pull request means one of them failed: open it for the details. CI never posts, needs no keys and doesn't touch your queue; the posting bot's own commits skip it. Each run takes a few minutes of the private repository's free GitHub Actions allowance.

### Updating dependencies

`requirements.txt` and `requirements-dev.txt` are **lockfiles**: the exact version of every package, direct or not, each with its hashes, so every install (this Mac, GitHub's runners, a new computer) gets byte-for-byte the same code, and pip refuses a download that doesn't match. Don't edit them by hand. The packages the project actually asks for, with the lowest versions it works with, are in `requirements.in` and `requirements-dev.in`. To add a package or move to newer versions, edit the `.in` file if needed and regenerate both lockfiles with [uv](https://docs.astral.sh/uv/):

```bash
uv pip compile requirements.in --universal --python-version 3.10 --generate-hashes --upgrade -o requirements.txt
uv pip compile requirements-dev.in --universal --python-version 3.10 --generate-hashes --upgrade -c requirements.txt -o requirements-dev.txt
.venv/bin/pip install -r requirements-dev.txt && .venv/bin/python -m pytest
```

(`--upgrade` takes the newest allowed versions; leave it out to only add what changed. `--universal` makes one file that works on macOS, Linux and Windows, from Python 3.10 up.) Commit the `.in` and `.txt` files together; CI tests the new versions on the pull request before they reach `main`.

## 5. Content queue

`content/content_queue.json` is the only place content comes from. Five types:

- `tip` / `awareness` — just needs a `topic`; Claude writes safe, general content around it. Ships with 17 ready to go (`status: "pending"`), and auto-refills itself when it runs low (see below).
- `listing` / `promotion` — needs **real facts** (price, beds, location, offer terms). Claude is instructed to never invent numbers — and the result is checked: a listing/promotion caption containing a number that isn't in the facts you gave is rejected, not posted. The two examples ship with `status: "draft"` on purpose — **the automation only ever posts items with `status: "pending"`**, so a fabricated example can't accidentally go out as a real listing. Fill in real data and flip the status yourself when it's ready.
  - A listing can have one photo (`"photo": "path.jpg"`) or several (`"photos": ["cover.jpg", "extra1.jpg", "extra2.jpg"]`) — the first photo becomes the poster's cover background; any additional ones post alongside it as a Facebook carousel (multi-photo post). Phone photos are rotated upright automatically, and photos uploaded in the dashboard are stored without their camera details or GPS location. Photo paths are relative to the project folder.
- `video` — `{"title": "...", "video_path": "content/videos/walkthrough.mp4"}`. Posts as a native Page video (not a Reel — see `facebook_poster.py`'s docstring for that distinction). No poster is generated for this type; the video is the visual.

Every caption is written bilingually — English, then a natural (not literal) Arabic translation — since that's standard practice for a UAE audience. Both come from the same Claude call, using the same fact-only constraint. (The text *on the poster image* is English unless you choose Arabic posters: see *Arabic posters* below.)

### Item statuses

| Status | Meaning |
| --- | --- |
| `draft` | Parked — never posted. Listings/promotions start here. |
| `pending` | Will be posted, in queue order (or at its scheduled time, if it has one). |
| `posting` | A run has picked it up right now. If it stays like this for 15+ minutes the dashboard flags it "stuck" (see below). |
| `posted` | Done. |
| `failed` | Failed 3 times in a row and was parked so it can't hold up the queue. The error is shown on the card. Fix the cause, set it back to `pending`. |

### How a run stays safe

- The next item is **claimed** (`posting`) before anything goes out, so two overlapping runs — the schedule plus a dashboard click, say — can never post the same item.
- A failed item goes to the back of the line (fewest attempts first), so one bad item can't block everything behind it.
- A missing setting stops a run **before** it claims anything: without `FB_PAGE_ID` and `FB_PAGE_ACCESS_TOKEN` (or, for a post with no saved text, `ANTHROPIC_API_KEY`) the run reports the error and leaves the queue exactly as it was. Otherwise every scheduled run would count as a failed attempt against a post, and three of those park it as `failed`.
- The Facebook result is written to disk the moment Facebook accepts the post — before the Instagram attempt — so a later hiccup can't cause a repeat post.
- If the connection drops *while Facebook may already have accepted* a post, the item is deliberately left as `posting` and the run reports it. Check the Page: if the post is there set the item to `posted`, if not set it back to `pending`. It is never retried automatically, because that could post it twice.
- The queue and log are written atomically and under a file lock, so the dashboard, a scheduled run and "Refresh engagement" can all run at once without clobbering each other or leaving a half-written file.

Keep adding new items to the queue as your inventory/promotions change.

### The dashboard

```bash
.venv/bin/python dashboard_app.py
```

Open [http://localhost:5055](http://localhost:5055). Every page has a **header** with five tabs, a search box that jumps to the queue, a red "needs attention" link when a post failed, a **New post** button and a one-click light/dark switch; the tab you are in shows its own pages in a second row underneath. A slim **footer** shows the last live run's result.

- **Home** ("Your week") - whether posting is on schedule or what is stopping it, the next seven days with each poster at the time it should go out, what comes after that, anything that needs your attention (failed posts, leads waiting, held-back posts), your to-do list from the Setup check, the lead pipeline, the last 30 days in numbers, and **Run by hand** (Dry run, Run live now, Undo last post, Sync listings now) with the last live run's result and a link to **Activity** (see *Slow buttons run in the background*).
- **Posts**
  - **Queue** - every post as a poster card (with badges for its schedule, approval and permit state; see *Scheduling posts*). Click a card to see it in the inspector on the right: the full poster (downloadable), saved caption (with a Copy button), what went wrong if it failed, and all actions - Design, Preview, Post now, **Move to front** (make it the next post without posting it), **Duplicate** (a draft copy of a listing or promotion, e.g. for next month's offer), **Share on WhatsApp**, Delete, and a form to edit its details and status. **Post next** at the top posts the next pending item now.
    - Filter by status (All / Pending / Drafts / Posted / Failed / Posting), by type, or by searching title, topic and location; sort by "needs attention first", type or title. Filters live in the address, so you can bookmark a view. 24 posts per page.
    - **Select several cards** (checkbox on each) for bulk actions: set to pending, set to draft, or delete. Bulk "pending" deliberately skips posts that were already posted, are being posted right now, or are missing required fields, and tells you which and why.
    - **Make posters** - a panel appears when pending posts have no reviewed poster yet. It asks Claude to write each post's headline and caption, saves them on the post, and draws the poster, so you can look at (and edit) every one before it goes out. Up to 10 per click, one Claude request each, in the background (the page shows the progress); nothing is posted. The saved copy is what gets posted, so the scheduled run won't ask Claude again. The same thing from the terminal: `.venv/bin/python generate_posters.py` (`--limit 5`, `--id tip-004`).
    - **New post** opens a form for the five types. If something is missing you get the form back with what you typed kept and the problems listed.
  - **Calendar** - the next four weeks: which post goes out on which run, the posts you gave a time of their own, and any that are held back and why.
  - **Looks** - browse every poster layout in any colour theme and font (see *Poster styles* below).
  - **Packs** - look packs: sets of ready-made looks with one mood, for new posts and for restyling the queue (see *Look packs* below).
- **Leads** - **Pipeline**: the marketing CRM, everyone who enquires and where they are (see *Leads* below). **Facebook inbox**: comments, messages and lead forms waiting to be looked at (see *Facebook lead capture*). **Import**: bring leads in from a CSV or a Meta lead download.
- **Performance** - **Numbers**: what is working (see *Performance*). **Posted posts**: every post with its poster, likes, comments and shares, links to the Facebook post, totals, **Refresh engagement**, and **Export CSV** (formulas in captions are defused so a spreadsheet can't execute them).
- **Settings** - **Setup check** (see *Setup check*). **Posting rules**: poster style, approval before posting, poster language and the property ad permit rule. **Channels**: one card per connection (Facebook Page, Instagram with a connection test, Claude, WhatsApp, failure alerts, lead capture, the listing sync, dashboard login) saying whether it works and what to do if not; WhatsApp's own page (groups, the automatic link, the alert group) opens from here (see *WhatsApp groups* below). **Brand & display**: the display and accessibility options (below), the brand details used on posters, and where your data lives.

The **poster editor** (Design on any post) has the same look: layout, colour theme and font as radio choices that re-draw the poster as soon as you pick one (switchable in Settings), headline, supporting line, English and Arabic captions, hashtags, and a live count of the full post text against Instagram's 2,200-character limit. **Regenerate with AI** asks before replacing your text.

Once you change anything, it's saved to that post as a `copy_override` plus its own `template`/`theme`/`font`; posting (scheduled, `Post now`, or the CLI) then uses exactly what you approved instead of asking Claude for new text. An override with no headline or caption is ignored. Only the newest 5 renders per post are kept on disk, and the grid uses small thumbnails (`output/posters/thumbs/`) so it stays fast.

### Slow buttons run in the background

Anything that waits on Claude, Facebook or the property system runs as a **background job**: Dry run, Run live now, Post now, Undo last post, Preview (writing the text and drawing the poster), Make posters, Refresh engagement, Sync listings now, Test connections and Test Instagram connection. The page comes straight back instead of hanging for a minute or two, and while the job runs:

- **A note at the top of every page** says what is running and shows its newest line ("Selected: tip-004 (tip)"), so you can keep working elsewhere in the dashboard. When it is done the page refreshes by itself and shows the result once, like any other message. If you are in the middle of typing, or the page came from a form, it doesn't refresh: it says the job is done and you refresh when ready.
- **Activity** (Home, *See all activity*) lists the last 50 jobs with their status, when they started, how long they took and their result. Each one has its own page with every line it reported, updating live while it runs. A job still waiting for its turn can be cancelled there; one that has started can't, because a post may already be on its way.
- **One thing at a time where it matters.** Everything that posts or decides what posts next (live run, Post now, Undo, dry run) takes turns, in the order you pressed them, so two can never overlap. Making posters, syncing and connection tests each have their own turn and run alongside. Pressing a button again while its job is still going doesn't start a second one: you are shown the one already running.
- **If the dashboard stops mid-job** (closed, restarted, the Mac went to sleep), a job that is running is allowed to finish first when you stop it normally (Ctrl+C), and jobs still waiting are not started. A job cut off anyway is marked *Interrupted* the next time the dashboard starts, and is **never retried by itself**: re-running a post could post it twice. Check the Page, as with a post left *posting* (see *How a run stays safe*).
- The list is kept in `logs/jobs.json` (git-ignored). Like everything else the dashboard keeps, keys and tokens are replaced with `[hidden]` before anything is written down or shown.

Scheduled runs (cron, GitHub Actions) and the command-line tools don't change: they run directly, as before.

### Approval before posting

By default posts go out on their own and you review them afterwards. Turn on **Settings, Posting rules, Approval before posting** and a pending post waits until you approve it:

- **Approve property ads first**: listings and promotions need approval; tips and awareness posts still go out on their own.
- **Approve every post first**: everything waits for you.
- **Posts go out on their own** (the default): nothing changes.

How it works:
- **Approving.** Open a post in the Queue, look at the poster and text, then choose **Approve** (or tick several and use **Approve** in the bar above the posters). A post needs its saved text and poster first (Make posters, or Design), so there is something real to approve; text that is only written at the moment of posting can't have been reviewed. Videos are the exception.
- **An approval covers exactly what you saw**: the saved text, the poster's design and language, the facts, photos and permit. Change any of it (even a Settings change that alters how the poster would be drawn) and the post shows **Approve again**. **Take back approval** undoes one.
- **Held back, not lost.** A scheduled run skips unapproved posts and posts the next approved one; if only unapproved ones are left it posts nothing and says so ("2 pending posts are waiting for your approval"), which also appears in the run's notification. The Queue, Home and the post itself show what is waiting. The WhatsApp automation skips them too. Posts already posted never need approval again.
- **Post now is your own decision**, so it doesn't need a separate approval (it still respects the ad-permit rule).
- Turning approval on doesn't approve anything for you: posts already in the queue wait like any other.

### Scheduling posts

A post can carry a date and time (**UAE time**), for "this one on Thursday at 6 pm". Set it in **New post**, under **Edit details** on a post, or use the **Calendar** (Posts, Calendar) to plan many at once: tick the posts, choose when the first goes out and how far apart the rest are (every day, every 2 days, every week…). The page lists what is coming up by day, and starts a new batch the day after your last scheduled post so days don't double up.

- **"Not before", not "exactly at".** Nothing runs by itself: a scheduled post goes out when the posting job next runs after its time. With the usual twice-a-day job that can be hours late. For on-time posts add a second job every 15 minutes that posts only what is due (see step 7, "Scheduled posts on time"). It is cheap: it does nothing else (no PMS sync, no topic top-up) and doesn't touch the dashboard's "last run" chip when nothing was due.
- **Due posts go first**, earliest first, ahead of posts with no time. Posts with no time behave exactly as before, and a post whose time hasn't come is skipped like any held-back post ("2 pending posts are scheduled for later (next: Tomorrow, 18:00, UAE time)"). The WhatsApp automation skips it too.
- **Late is held, not posted.** If a post missed its time by more than 24 hours (the Mac was off, a run failed), it is *not* posted late: a "today only" post on the wrong day is worse than a gap. The Queue, Home and the Calendar flag it; give it a new time, remove the schedule, or use Post now.
- **Post now ignores the schedule** (your own decision). Once a post has gone out, or is taken down with Undo, its schedule is cleared. Duplicates start unscheduled. A draft can hold a time but won't post until it is set to pending.
- Changing a time doesn't take back an approval, and the permit and approval rules still apply when the time comes.

### Arabic posters

Captions come in English and Arabic; posters can too. An Arabic poster is the same design with an Arabic headline and supporting line, right-aligned, an Arabic label ("نصيحة عقارية", "عرض خاص", "هل تعلم؟") and, on ads, the permit line in Arabic. English stays the default, so nothing you have reviewed changes until you choose otherwise.

- **Choosing.** In the **poster editor**, pick the poster language (English or Arabic) per post; **Settings, Posting rules, Poster language** sets what posts without a choice get: English, Arabic, or **Mix** (alternates by post, the same way every time for a given post). Changing the setting leaves posts you have already reviewed in the language they were reviewed in, and bulk *Make posters* pins the language it drew, so what you reviewed is what posts.
- **The text.** Claude now writes an Arabic headline and supporting line with each post's copy; they are two more fields in the poster editor (right-to-left) that you can edit. A post with no Arabic headline stays English, and the editor says so.
- **What is covered.** Tips, awareness posts and promotions, in the **Glass, Classic and Bold** layouts and the four **Photo** layouts (the other layouts draw letter-spaced text piece by piece, which would break Arabic joining, so they stay English), drawn in Arial. Listings stay English: they are a sheet of facts (price, place, rooms).
- **How it works.** This Pillow build can't shape Arabic, so two small libraries do it: `arabic-reshaper` (joins the letters) and `python-bidi` (right-to-left line order, keeping Latin words and numbers such as "AED 40,000" readable). The font is checked for real Arabic letters, so a machine without one falls back to English instead of drawing boxes; the Linux runner uses DejaVu Sans.
- The Arabic poster text for the 17 reviewed posts was hand-written for you to check. Please have someone who reads Arabic go through it, as with the Arabic captions.

### Property ad permits

Ajman has a **Real Estate Advertising Permit** for real estate professionals ([Department of Digital Ajman](https://www.ajman.ae/en/servicecatalog/services/3221): applied for through UAE Pass, valid for 3 months, fees by type). Listings and promotions are property ads; tips, awareness posts and videos are never affected. That page doesn't say whether the number must be printed on the ad, and which of your posts need a permit is for you to confirm with Ajman, so the dashboard makes it a setting instead of guessing.

- **Entering it.** Listings and promotions have **Ad permit number** and **Permit valid until** fields (when you add one, and under *Edit details*). The queue shows a red **No permit** / **Permit expired** badge, an amber **Permit ends soon** (within 7 days) or **No permit end date**, and the inspector says exactly what is wrong.
- **The rule** (Settings, Posting rules, *Property ad permits*):
  - **Don't post property ads without a valid permit** (the default, because it fails safe): a pending ad with no number, or with an expired permit, is skipped when the next post is picked. The scheduled run posts the next allowed post instead; if only held-back ads are left it posts nothing and says so in the log and on the dashboard ("2 pending property ads are waiting for a valid ad permit"). *Post now* isn't offered for a held-back ad, and the WhatsApp automation skips them too.
  - **Warn me, but post anyway**: flagged everywhere, never blocked.
  - **Ignore permits**: no flags, no blocking.
- **Checked when it goes out.** A permit can lapse between saving and posting, so validity is judged at the moment a post is picked, not when it's saved. Expiry is judged in **UAE time** and the last day counts as valid.
- **Printing.** By default the number is printed in the poster's footer (**Ad permit no. ...**) and at the end of the caption in English and Arabic (`رقم تصريح الإعلان`), on Facebook, Instagram and WhatsApp. Choose *No, keep it for my records* in Settings to keep it off the ad. Please have someone who reads Arabic check that wording.
- A listing that is set to pending without a permit is saved, with a note that it won't post until it has one.

### Leads (the marketing CRM)

Posts bring in enquiries; the **Leads** page is where you keep track of them so none is forgotten and you can see which posts actually work. It never contacts anyone: it records people and what happened.

- **Adding leads.** **New lead** (only a name is required), **Import** a CSV (a portal export or your own sheet; download the template for the columns), or, from a posted post in the queue, **Log a lead** (the post is pre-selected). Phone numbers are understood UAE-style (`055 123 4567` becomes `+971551234567`); a phone number or email that is already a lead is refused (or skipped on import), so nobody is added twice and re-importing a file is safe.
- **Board.** New, Contacted, Viewing and Negotiating as columns, each lead a card with what they want, where they came from, the post that brought them, a follow-up chip, a **WhatsApp** button (opens a chat with a greeting in their language ready to send) and a one-click move to the next stage. Won and Lost live in the list. On a phone the columns stack.
- **Follow-ups.** Give a lead a date (or tomorrow / 3 days / a week). A lead **needs attention** when it is new and nobody has answered, or its follow-up is today or overdue; that count shows on the Leads tab and on Home. Logging a call, WhatsApp or email on a new lead moves it to Contacted; a viewing moves it to Viewing.
- **The lead page.** Move it through the pipeline (Lost needs a reason, so you can see why you lose people), set follow-ups, log calls and notes, and read the full history. **Delete** removes a lead and everything about them for good.
- **Which posts work.** Choose the post that brought a lead and the page shows where leads come from and which posts bring the most (and how many were won). The queue inspector shows how many leads a post brought.
- **Search and export.** Search by name, phone, email or what they want; filter by source or stage; **Export CSV** (spreadsheet formulas in names and notes are defused).

Leads hold names, phone numbers and emails, so `content/leads.json` is **git-ignored** and never leaves this computer. Only log people who contacted you, and keep the "OK to message" tick honest: it records that they agreed to be contacted. What isn't built yet: enquiries arriving by themselves. That needs Facebook (and WhatsApp Business) webhooks on a public HTTPS address plus a Meta app review; when it exists it will simply call `leads.add_lead(..., source="facebook_message", post_id=...)`, so everything here already works with it.

### Facebook lead capture

People who comment on a post, message the Page or fill in a lead form can show up on **Leads, Facebook inbox** by themselves. **Nothing becomes a lead on its own**: a comment like "thanks!" isn't an enquiry and one person may write five. Each item waits for you to choose **Add as lead** (or **Dismiss**, or **Dismiss all new comments**). A comment knows which post it is on, so the lead is credited to that post (it then counts in Performance); a person added twice becomes a note on their existing lead. Lead forms arrive with name, phone and email filled in; comments and messages are a name and what they wrote, and you reply on Facebook.

**The short version first.** Meta only sends *real customers'* comments, messages and lead forms to an app that has passed **App Review** for Advanced Access (it takes days to weeks and needs business verification). Until then a new app only receives Meta's test deliveries and activity from people who have a role on the app. So there are two routes, and the first works today.

**Route A: works today, no App Review (start here).**

1. Keep answering comments and messages in Meta Business Suite's inbox, as now. When one is a real enquiry, add it under **Leads, New lead** (source Facebook post or Facebook message; pick the post so it counts in Performance).
2. Lead forms: in Meta Business Suite open **Leads Center** (or the lead form's **Download leads**) and download the leads file.
3. **Leads, Import**: upload that file as it comes. Meta's layout is recognised (its column names, tab-separated UTF-16 files, phone numbers written `p:+971...`): each lead is marked Facebook lead form, or Instagram, with the form name, ad name and the answers to your own questions in its details. People already in your leads (same phone or email) are skipped, so importing the same download twice is safe.

**Route B: the automatic inbox (after App Review).** This needs the Facebook Page connection from step 2 first (same Meta app, same Page token). Then, in order:

1. **Meta app**: the one you post with (developers.facebook.com, type Business). Add the **Webhooks** product, and copy the **App Secret** from App settings, Basic.
2. **`.env`** (fill these in yourself; never paste them into a chat): `FB_APP_SECRET` = that App Secret, and `FB_WEBHOOK_VERIFY_TOKEN` = a long random string you make up, for example the output of `python3 -c "import secrets; print(secrets.token_urlsafe(24))"`. The receiver refuses to start without both.
3. **Start the receiver** and keep it running: `.venv/bin/python fb_webhook.py` (listens on 127.0.0.1:5060 only).
4. **Test it locally, before touching ngrok or Meta**: in another terminal, `.venv/bin/python tools/send_test_webhook.py --all` sends one fake (but correctly signed) comment, message and lead form straight to the receiver above, over real HTTP. It should print `200` for each and the three test items should appear on **Leads, Facebook inbox** right away - proof the receiver, the signature check and the parsing all work, before you've set up a tunnel or gone anywhere near Meta. Nothing is sent to Facebook and nothing outside your own inbox file changes.
5. **Give it a public HTTPS address with ngrok** (already installed and signed in on this Mac). The free plan includes one fixed address, shown under **Domains** in your ngrok dashboard; it stays the same every time, which a webhook needs. Run `ngrok http 5060 --url https://<that address>` and keep it running. Your callback URL is then `https://<that address>/webhook`. Point ngrok at 5060 only, **never at the dashboard** (5055). (A Cloudflare tunnel would need your domain's DNS on Cloudflare; swissproperties.ae is at InMotion, so ngrok is the simpler choice.) The Mac must be on with both running; Meta retries a missed delivery for up to 36 hours, and a repeat is recognised and ignored.
6. **In the Meta app, Webhooks, Page**: enter the callback URL and your verify token, then subscribe to `feed` (comments), `messages` (Messenger) and `leadgen` (lead forms, only if you run Lead Ads). **Then subscribe the Page itself** (Meta only sends fields subscribed on both): in the Graph API Explorer, `POST /<page id>/subscribed_apps` with `subscribed_fields=feed,messages,leadgen`, using a Page access token that has `pages_manage_metadata`.
7. **Test against Meta itself**: the Test button beside each field in the Webhooks screen should show up on **Leads, Facebook inbox** (which says when Meta last sent something). A comment from an account with a role on the app works before App Review.
8. **App Review**: request Advanced Access for comments (`pages_manage_metadata`, `pages_read_engagement`, `pages_show_list`), Messenger (`pages_messaging`) and lead forms (`leads_retrieval`, plus `ads_management`), complete business verification if asked, then switch the app to Live. Meta changes these screens and rules often, so follow their current App Review pages.

This is built from Meta's documentation and tested here with simulated deliveries; it has not been tried against the live Meta service yet, so rely on steps 4 and 7 before trusting it.

**How it is kept safe.** Facebook needs a public HTTPS address to send to, and the dashboard must never be that address. So there is a separate, tiny receiver, `fb_webhook.py`, with one route. It listens on `127.0.0.1` only (it refuses any other address), answers Facebook's handshake only with your verify token, and accepts a delivery only if its `X-Hub-Signature-256` matches your app secret over the exact bytes received; anything else is refused before it is parsed. It writes to the inbox and does nothing else: it never posts, sends, replies or creates a lead, so even a leaked app secret could only add junk to an inbox a person reads. The inbox is capped at 2,000 items, and `content/fb_inbox.json` (names and messages) is git-ignored like the leads.

Not covered: Instagram comments and WhatsApp messages (log those by hand or import them from a spreadsheet as before).

### WhatsApp groups

The **WhatsApp** page (Settings, Channels, WhatsApp settings) has two ways to get a poster into your groups.

**Automatic (posts and ads into your groups on their own).** A small local helper (`wa_bridge/`, Node + the Baileys library) links **one WhatsApp number** by QR code and posts the poster with its caption into the groups you choose. One-time install (needs Node 20+): `cd wa_bridge && npm ci --ignore-scripts`. Then, on the page:

1. **Start the WhatsApp link** and scan the QR code with the phone that has the number (WhatsApp, Settings, Linked devices, Link a device).
2. **Choose groups** - the groups that number belongs to are listed; tick the ones that should get posters. Each group has its own caption language (English, Arabic or both).
3. **Preview what would be sent** (sends nothing), then **Switch on**. **Pause** stops it at once, even mid-run.

Conservative defaults you can change on the page: at most **1 post per group per day**, only between **9:00 and 20:00**, one group at a time with a **45-90 second pause**, one post per group per run, and never the same post to the same group twice. Pending posts go first, in queue order; only posts with a saved poster and caption are sent (drafts, failed posts and videos never are). A caption over ~1,000 characters goes as the picture with the headline, then the full text.

To send on a schedule, run it from cron on this Mac (it starts the helper itself if needed and keeps to your hours and daily limit, so running it often is safe):

```bash
*/30 9-19 * * * cd /path/to/Swiss-Properties-Social-Automation && .venv/bin/python whatsapp_auto.py --run >> logs/whatsapp_auto.log 2>&1
```

`.venv/bin/python whatsapp_auto.py --dry-run` shows what a run would send. The Mac must be on and awake: the WhatsApp login lives on this computer, so GitHub Actions can't do this part.

**The risk, plainly.** Automating a WhatsApp number breaks WhatsApp's terms of service, and numbers that do it get banned. If the linked number is banned, WhatsApp contact on that number stops working. Automatic sending is **off until you switch it on**, and it stops at the first problem: a clear refusal stops the run and shows why; an unclear result (timeout, dropped connection) stops it **and switches it off** until you have checked the group in WhatsApp. Nothing is retried automatically, because a message can't be unsent.

How the helper is locked down: it listens on `127.0.0.1` only, every call needs a secret kept in `.wa_bridge_token` (owner-only), it refuses requests from web pages, it can message **groups only** (never individuals) and attach only images from the posters folder, and it is started with a minimal environment so it never sees your API keys. Its WhatsApp login (`wa_bridge/auth/`) works like a password and is git-ignored; **Unlink** deletes it. Its dependencies are pinned exactly (`package-lock.json`) and install without running any install scripts. `WA_BRIDGE_URL` in `.env` changes the port; blank switches the link off.

**By hand (assisted).** Works with or without the above and needs nothing installed: it keeps your groups (name, optional invite link, caption language) and a record of what went where, and you press Send in WhatsApp yourself. Choose the post in the Queue and press **WhatsApp**: **Copy poster image** puts the picture on your clipboard to paste into the chat (or use Download), **Copy** takes the caption, **Open group** opens the chat, **Mark as sent** records it (undoable).

The group list, settings and send record live in `content/whatsapp.json`, which is git-ignored because an invite link lets anyone join the group.

### Poster styles

Posters come in a wide range of looks, all with the logo and contact footer:

- **Text posts** (tips, awareness, promotions) - 20 layouts: *Glass* (default), *Classic*, *Bold*, *Editorial* (paper look, big type), *Quote* (big quotation mark), *Blueprint* (dark drafting grid), *Split* (colour block over dark), *Aurora* (vivid colour, text on top), *Statement* (huge capitals on a full-colour field), *Checklist* (the supporting line as ticked rows), *Steps* (the same as numbered steps), *Skyline* (a dusk city, words in the sky), *Arch* (an arched window over a star lattice), *Swiss* (a big circle on a strict grid), *Icon* (a line icon picked from the topic: a banknote for deposits, a snowflake for chillers, a magnifier for viewings...) *Glow* (soft light on dark) and four **Photo** layouts that put your own photo behind the words: *Photo story* (the photo full-bleed, the headline rising from the bottom), *Photo tint* (the photo turned into the theme's colours), *Photo frost* (a frosted card over the photo) and *Photo split* (the photo above, the words below). The Photo layouts need photos in the library (see *Photos* below); without one they draw the theme's colours, so a post never fails for want of a photo. Checklist and Steps split the supporting line into points at the sentences and commas (and the last "and" of a list); if it isn't a list they show it as a paragraph.
- **Listings** - 10 layouts: *Glass* (default), *Classic*, *Magazine*, *Frame* (tilted photo print), *Band* (colour bar with a big price), *Tiles* (price, rooms and location tiles), *Ribbon* (a "Now available" corner ribbon and a price pill), *Split* (photo beside the details and a price block), *Gallery* (one big photo and two small ones - or, with a single photo, the price and rooms as tiles) and *Round* (the photo in a circle, price on its edge).
- **20 colour themes** - Swiss Orange, Navy & Gold, Emerald, Charcoal Mono, Royal Violet, Ocean Blue, Sunset Rose, Midnight Indigo, Terracotta, Fresh Lime, Desert Sand, Gulf Teal, Pearl Rose, Burgundy & Champagne, Sage Green, Cobalt Blue, Onyx & Copper, Slate, Saffron, Forest & Gold.
- **13 fonts** - Arial, Georgia, Trebuchet, Futura, Avenir, Didot, Baskerville, Rockwell, Impact, Optima, Palatino, Charter, Condensed (these use the fonts installed on your Mac; on GitHub Actions they fall back to look-alike sans/serif fonts). The contact details in the footer are always set in the plain brand sans, so the phone number stays readable in any of them.

Ways to choose:
- **Automatically.** By default, posts you haven't styled get a look from a curated set, chosen the same way every time for a given post (so the preview is exactly what posts) - your feed won't look like one poster repeated. Turn that off on the **Settings** page (or set `POSTER_STYLE=brand` in `.env`) to always use the brand look: Glass, Swiss Orange, Arial.
- **Per post, with pictures.** In the poster editor every choice is a small picture of *this post* (its own headline, its own photo) drawn in that look, so you judge a layout on your real words. Under **Ready-made looks** (22 for text posts, plus four Photo looks once the library has a photo, and 13 for listings: "Desert Luxe", "Night City", "Loud & Proud", "Round Sunset"...) one click sets the layout, colour and font together and keeps any text you have typed; **Surprise me** tries one at random. Below that, **Layout** and **Colour theme** are grids of pictures and **Font** shows your headline set in each typeface. Arabic posts are only offered the looks whose layout supports Arabic. A style saved on a post always wins.
- **Browse.** **Looks** (Posts, Looks) shows every layout for a colour and font you choose, on sample text. Press **Browse all styles** in the editor to reach it, and **Use for this post** to apply one.

**Look packs** (Posts, Packs). A pack is a set of ready-made looks that share a mood, in an order that never puts the same layout next to itself: *Brand orange* (one look for everything), *Luxury*, *Modern and clean*, *Warm and local*, *Fresh and calm*, *Bold offers*, *Your photos* (the four Photo looks; it appears once the library has a photo), *Night mode* and *Everything*. A pack does two separate things:

- **For new posts.** *Use ... for new posts* makes posts without a look of their own, and posts made from now on, take one of the pack's looks (the same one every time for a given post, so the preview is exactly what posts). This is saved as the poster style setting in `content/settings.json`, so GitHub Actions follows it too; Settings, Posting rules shows it, and choosing one of the two options there replaces the pack.
- **For the queue.** Every pack page shows your pending posts, each in the look it would get - one after another in queue order, so neighbours never match - with a tick box each. *Restyle the ticked posts* changes only the layout, colour and font of the ticked posts (never the words, photos, times or status) and redraws any poster that already exists. If approval is on, a post you had approved needs approving again. Only the first 60 are restyled per click. *Put the earlier looks back* undoes the last restyle (`logs/pack_undo.json`, git-ignored); a post that has gone out since is left alone.

The editor's pictures are drawn the first time they are needed and kept in `output/posters/looks/` (git-ignored, at most 900 files). Their names include the text, photos, permit and language they were drawn from and the modification time of the poster code, so editing a post or a layout never leaves an old picture on show. They only draw: nothing in the picker writes to the queue, calls Claude or posts.

All layouts fit long text by shrinking it (never cutting it off silently, never splitting a word) and balance their line breaks; the text on the frosted Glass panel is checked to keep at least 4.5:1 contrast in every theme. The layouts live in `poster_generator.py` (engine, the first three layouts, themes, fonts, ready-made looks), `poster_designs.py` and `poster_more.py` (the rest); the drawn artwork (icons, skyline, lattice) is in `poster_art.py` and the editor's pictures in `look_previews.py`. The Photo layouts are in `poster_photos.py` and the photo handling in `photos.py` and `photo_library.py`. Adding a layout is one function plus a line to register it. The newer layouts other than the Photo ones are English-only for now (Arabic keeps to Glass, Classic, Bold and the Photo layouts).

### Photos

Your own photos make the strongest posters, so the dashboard has a library for them (**Posts, Photos**) and looks after them.

- **The library.** Add up to 20 photos at a time (JPEG, PNG or WebP; up to 200 in all). Each is stored upright, without its camera details or GPS location, and no larger than it needs to be (2,560 px on the long side, as a JPEG). The file you picked is not touched. The library lives in `content/library/` and is committed with the rest of your content, so GitHub Actions can use it too.
- **A check on every photo.** Each photo is graded *good*, *usable* or *weak* from its size, brightness, contrast, colour and sharpness, in plain words ("Sharp, well lit and big enough", "A little dark: it is brightened on the poster"). A weak photo is worth retaking; it is never deleted or hidden from you. The verdicts are kept in `content/library/index.json`.
- **Which photo a post uses.** Under **Background photo** in the poster editor, a post can use *Automatic* (a photo from the library chosen by the post, the same one every time, skipping weak photos while any better one exists), one photo of your choosing, or *None*. The choice is part of what you approve, so changing it asks for approval again. Listings keep using their own photos; the **Photo check** panel in a listing's editor shows how each of its photos looks and how it will be drawn.
- **On the poster.** With **Settings, Posting rules, Poster photos** on *Improve my photos for posters* (the default), each photo is brightened (or calmed, when it is too bright), given contrast and colour when it is flat or dull, and sharpened, only as much as it needs, and cropped to keep its most detailed part instead of its middle (or, when a crop would cut most of the picture away, shown whole over a soft blurred copy of itself). Set to *Use my photos exactly as they are* it does the plain centre crop it always did. Either way your stored photos are never modified: the improvement is done fresh each time a poster is drawn. Changing the setting asks for approval again on posts with a photo.
- **The Photo layouts and looks.** *Photo story*, *Photo tint*, *Photo frost* and *Photo split* (see Poster styles) work in English and Arabic. Their ready-made looks appear in the editor and on the **Your photos** look pack once the library has a photo.
- Photos you add to a post in the dashboard are cleaned the same way (upright, camera details and GPS removed).

### Performance (what is working)

**Performance, Numbers** shows what your posts have earned and which kinds of post, days and times do best. It uses only what the system already keeps: the posting log (likes, comments and shares, fetched by **Refresh engagement**), what each post was, and the leads you logged against posts. Reach and impressions are not included: Facebook only gives them out with extra permissions that can only be tried with a real Page token.

- **Engagement = likes + comments + shares.** A post whose numbers haven't been fetched is "not measured", which is *not* zero: it is left out of every average and counted in a note at the top. Engagement takes a couple of days to arrive, so posts under 2 days old count in the totals but aren't compared with older ones.
- **Small numbers are labelled as small.** A group (a kind of post, a weekday, an hour of the day, Arabic against English posters) is only ranked once it has 3 posts with numbers, and "What stands out" always says how many posts each figure rests on ("Tips average 12 (6 posts), against 4 for awareness posts (5 posts)"). Treat it as a hint until each group has about ten posts. Times are UAE time. The poster-language comparison appears only after an Arabic poster has gone out.
- **Which looks work best.** Every post records the layout, colour theme, font and poster language it was drawn with (new columns in `logs/posted_log.csv`; blank for videos and for posts from before this was added, which are left out rather than guessed). Tips, awareness posts and promotions are compared with each other by layout, colour theme and font; listings earn differently, so they are only compared with other listings, by layout. The same 3-post rule applies. With **Settings, Poster styles** on "Always use the brand look", every post looks the same and there is nothing to compare; the page says so.
- **Also here:** week by week (the current week is marked "so far"), your best posts and (with 8 or more) the least engaging ones, each with a link to the Facebook post and the leads it brought, and where leads came from in the period. Choose 7, 30, 90 days or all time.
- Read-only: it never changes the queue, the log or the leads. **Refresh engagement** fetches numbers for the last 50 posts and needs the Facebook connection; the page shows when it last ran. Nothing has been posted yet, so it is empty until the first posts are out.

### Accessibility and display options

The dashboard aims for WCAG 2.2 AA and is checked by automated tests (`tests/test_accessibility.py`: every colour pair's contrast in light, dark and high-contrast, plus page structure - landmarks, headings, labels, names, unique ids). Automated checks don't replace trying it with a keyboard or screen reader, so please report anything that gets in your way.

- Works entirely from the keyboard, with a "Skip to main content" link, visible focus rings, and native dialogs that trap focus and close with Esc. The default button in every confirmation is Cancel.
- Messages appear at the top of the page, are announced by screen readers, get keyboard focus, and stay until you dismiss them (they never time out).
- Status is always shown as text plus an icon, never colour alone.
- **Settings** lets you choose: light / dark / follow your device; text size (standard, large, extra large - the whole layout scales); high contrast; compact spacing; reduced motion; single-key shortcuts on/off (press `?` for the list: `/` search, `n` new post, `j`/`k` between posts, `g` then a letter for a tab); and whether poster-editor changes apply instantly. These are saved in your browser only.
- Reflows down to phone width with no sideways scrolling, and respects your system's dark-mode, reduced-motion and forced-colours settings. No fonts, icons or scripts are loaded from other websites.

**Checking it with axe.** axe-core is the standard automated accessibility checker. `tools/axe_audit.py` runs it over every page (WCAG 2.2 A/AA and axe's best practices; desktop and phone width; light, dark and high contrast) on a throwaway copy of the dashboard, so nothing in the project changes:

```bash
.venv/bin/python tools/axe_audit.py --axe /path/to/node_modules/axe-core/axe.min.js
```

then open http://127.0.0.1:5098/__audit. axe-core isn't part of the project: `npm install axe-core` in any folder gives you the file (or set `AXE_CORE` to its path). The last run (2026-10-07, axe-core 4.14, 198 page checks) found one problem: the Facebook inbox's buttons gave screen readers reworded names ("Add Layla as a lead" for a button that says "Add as lead"), which voice control can't match to what is on screen. That is fixed, and `tests/test_accessibility.py` now checks every button and link on every page for it. What axe can't decide on its own - mostly text partly scrolled out of view, like the tab row on a phone - is listed for you to look at by eye. A test (`tests/test_axe_audit_tool.py`) makes sure every new page is added to the audit. Automated checks still don't replace a screen reader: try the main tasks with VoiceOver (Cmd+F5) now and then.

### Dashboard security

The dashboard is built for your own machine, and can post to a real Page, so it
protects itself even there:

- It listens on `127.0.0.1` only and answers only to `localhost`/`127.0.0.1`/`[::1]` Host headers (defeats DNS-rebinding).
- Every form carries a CSRF token and is checked against the request's Origin, so a web page you happen to visit can't click "Run live now" behind your back.
- A strict Content-Security-Policy: scripts and styles only from the dashboard's own files (no inline script, no `style=""` or `<style>`, nothing from other sites), and the page can't be framed. So markup slipped into a page can neither run code nor restyle it, for instance to hide a warning.
- Uploads are checked by content, not filename: real JPEG/PNG/WebP images, real MP4/MOV videos, size-limited (512 MB).
- It is served by **Waitress**, a production web server, not Flask's development server. Debug mode is off (it would allow remote code execution): `DASHBOARD_DEBUG=1` switches to Flask's development server with its reloader and debugger, only while developing the dashboard itself.
- The session secret is generated randomly on first start and kept in `.dashboard_secret` (gitignored) - or set `DASHBOARD_SECRET_KEY`.
- Keys live in `.env`, which the setup check flags if other users on the computer can read it (`chmod 600 .env`). The dashboard and the setup check never show a key, only whether it is set.
- The only part of this project meant to be reached from the internet is the separate Facebook webhook receiver (`fb_webhook.py`, see *Facebook lead capture*): one route, signed requests only, listens on `127.0.0.1`. Never point a tunnel or proxy at the dashboard itself. The WhatsApp helper is local-only as well.

If you ever want to reach it from elsewhere, set `DASHBOARD_USERNAME` and
`DASHBOARD_PASSWORD` in `.env`, put it behind an HTTPS reverse proxy, and list
the domain in `DASHBOARD_ALLOWED_HOSTS`. Never expose it over plain HTTP - the
password would travel in the clear either way it's sent.

Once both are set, a browser is sent to a sign-in page (`/login`) instead of
the old browser-native prompt; a script (curl, the setup check's `--test`,
etc.) still gets a plain HTTP Basic challenge, so nothing that already
authenticates that way needs to change. Either way, 5 wrong attempts in 5
minutes lock that IP address out for 5 minutes - the lock applies to both at
once. "Keep me signed in" on the sign-in page issues a 30-day cookie; without
it, the session ends when the browser is closed. Changing `DASHBOARD_USERNAME`
or `DASHBOARD_PASSWORD` signs every open session out immediately. Turning
login off again (unsetting both) goes back to no prompt at all.

### Changing how it looks

The styling is in `static/css/studio.css` (shared components; the colours are CSS variables at the top, in light, dark and high-contrast sets) and `static/css/planner.css`, loaded after it, which adds the header with its tabs and the Home page and gives the shared components their final look. Page markup is in `templates/`. After changing a colour, run the tests - they fail if a text colour drops below WCAG AA contrast.

Templates never use `style="..."`: the Content-Security-Policy (see *Dashboard security*) would ignore it. For a one-off margin or alignment there are small utility classes in `studio.css`, on one spacing scale (`mt-1` to `mt-8`, `mb-3`, `justify-between`, `measure` for a readable line length, ...); something whose size or colour comes from the data, like a chart bar or a theme's colour sample, is drawn as SVG (`bar()` and `swatch()` in `templates/_macros.html`). The tests fail if a template has a style attribute, and the browser tests if any page breaks the policy. Copies of earlier templates are in `.design-backup/` (not in git); delete that folder once you no longer need them.

### Setup check (what is left to do)

**Settings, Setup check** (and the To do list on Home) lists everything that stands between you and the first real post, in plain words with the fix: keys in `.env`, whether anything would actually post (and, if not, why: a permit, an approval, a scheduled time), whether the schedule is switched on, WhatsApp, lead capture, and the Arabic text review. The same check runs from a terminal:

```bash
.venv/bin/python setup_check.py             # offline; exits 1 until a post could go out
.venv/bin/python setup_check.py --connect   # also test the connections
```

- **It never shows a secret.** It says whether a key is *set*, by name. Anything that comes back from Facebook or Claude is scrubbed of every configured secret before it is kept or shown.
- **Offline by default.** The page and the command only read: your `.env` file's permissions (never its contents), the queue, this Mac's schedule (`crontab -l`, read-only; it never changes cron), whether the local helpers are running, and how the last PMS listing sync went (`logs/pms_sync.json`, written by every sync - so the row says what the PMS actually answered, not just that `PMS_API_URL` is filled in). **Test connections** is the one thing that goes online, and only when you press it: it asks Facebook which Page the token belongs to, whether an Instagram account is linked, and asks Claude whether the key and model are accepted. Nothing is posted, no text is written, nothing is changed. The last result is kept in `logs/setup_check.json` (git-ignored, no secrets).
- **"Ready" means a post could go out**: keys set (and accepted, once tested), something pending that isn't held back. A missing schedule, a readable `.env`, one ad without a permit or unchecked Arabic text are listed as things to do but don't block the rest.
- The Arabic review can't be detected, so it is a tick you set yourself ("Mark as done") once someone who reads Arabic has checked the captions and poster text.

## 6. Run it for real

```bash
.venv/bin/python run_cycle.py
```

This posts to the live Page. Do one manual run like this first and check the
Page before turning on a schedule.

## 7. Turn on the schedule

Two options — pick one:

### Option A: cron on this Mac (simplest, but only runs while this Mac is on and awake)

```bash
crontab -e
```

Add a line (adjust the path and time; this runs at 11:00 and 16:00 local time):

```
0 11,16 * * * cd "/Users/maxthedesigner/Projects/Swiss-Properties-Social-Automation" && .venv/bin/python run_cycle.py >> logs/cron.log 2>&1
```

**A sleeping Mac misses runs, and cron never makes them up.** If the Mac is asleep or off at 11:00, that run simply doesn't happen, and neither does that day's post. A Mac on battery goes to sleep a few minutes after the screen turns off, and "Prevent automatic sleeping on power adapter when the display is off" (System Settings, Battery) only helps while it is plugged in. The setup check and the Home page compare the run times in your crontab with `logs/cron.log` (and `logs/last_run.json`, for a run you started by hand that worked), and say so ("The posting job didn't run at 11:00 today") when a run in the last 36 hours left no trace. For posting that doesn't depend on this Mac, use Option B.

**Keep the project out of `~/Desktop`, `~/Documents` and `~/Downloads`.** macOS privacy protection stops cron from reading or writing in those folders: every run fails with `Operation not permitted` (cron emails that to the Mac's local mailbox, so it is easy to miss). That is why the project lives in `~/Projects`, with a shortcut on the Desktop. Giving `/usr/sbin/cron` Full Disk Access is not enough on its own: Python checks its own permission separately, and that breaks each time Homebrew updates Python. The setup check warns if the project is back in one of those folders.

**Scheduled posts on time (optional).** Posts you gave a time to (see "Scheduling posts") go out at the next run after that time. To have them go out within about 15 minutes of it, add one more line that runs only when something is due and otherwise does nothing:

```
3-59/15 * * * * cd "/Users/maxthedesigner/Projects/Swiss-Properties-Social-Automation" && .venv/bin/python run_cycle.py --scheduled-only >> logs/cron-scheduled.log 2>&1
```

(`3-59/15` means minutes 3, 18, 33 and 48: it deliberately avoids :00, so it never fires at the same moment as the 11:00 and 16:00 posting runs and can't post two things at once.) It needs the Mac to be on and awake at that time, like the rest of Option A. `--scheduled-only` also works with `--dry-run` to see what would go out.

### Option B: GitHub Actions (actual 24/7 — runs on GitHub's servers regardless of your Mac)

`.github/workflows/post.yml` is already set up to run twice a day. To activate it:

1. Push this folder to a **private** GitHub repo (the queue and posting log are committed back to it, so it must not be public). Commit your listing photos too — the runner can only use files that are in the repo. The photo library (`content/library/`) is committed with your content, so the Photo layouts work there too.
2. In the repo's Settings → Secrets and variables → Actions, add `ANTHROPIC_API_KEY`, `FB_PAGE_ID`, `FB_PAGE_ACCESS_TOKEN` as secrets.
3. That's it — it'll run on the cron schedule in the workflow file, and you can also trigger it manually from the Actions tab to test.

**The workflow is live as soon as the repository is on GitHub, secrets or not.** Until the three secrets are added, every scheduled run stops at once with "Missing required environment variable(s): FB_PAGE_ID, FB_PAGE_ACCESS_TOKEN": nothing is claimed, posted or changed, but GitHub marks the run failed and emails you about it twice a day. Add the secrets when you are ready to go live, or switch it off until then: Actions tab, *Social Auto-Poster*, the **...** menu, **Disable workflow** (and **Enable workflow** later).

The workflow never runs two jobs at once, times out after 15 minutes, installs the poster fonts, and commits the queue/log back even when the posting step fails (so the failure is recorded). Optional `PMS_API_URL` / `PMS_API_KEY` secrets enable listing sync, but only work if your PMS is reachable from the internet — a PMS running on `localhost` isn't.

The workflow runs at 11:00 and 16:00 Gulf time, so a scheduled post goes out at the first of those after its time. Running it every 15 minutes for exact timing means about 96 runs a day, which would use up the free GitHub Actions minutes on a private repo (roughly 2,000 a month on the free plan); the Mac cron line above (or a small always-on machine) is the cheaper way to keep scheduled posts on time.

**Don't just add a `*/15` line to the workflow's `schedule:`.** Its one run step is `python run_cycle.py`, so every trigger would run a *normal* cycle and post an ordinary queued item every 15 minutes. If you want it anyway, the step has to pass the flag for that trigger only, for example `run: python run_cycle.py ${{ github.event.schedule == '*/15 * * * *' && '--scheduled-only' || '' }}` (not tried here).

This repository is already on GitHub (privately) with the workflow active; see the note above about the secrets.

## 8. If a post shouldn't have gone out

```bash
.venv/bin/python undo_last_post.py
```

Shows you the most recent live post and asks for confirmation before deleting
it from the Page (and Instagram). Already deleted it by hand on Facebook? Run it
with `--already-deleted` to just mark it removed in the log.

## 9. Engagement tracking

```bash
.venv/bin/python refresh_metrics.py
```

Pulls current like/comment/share counts for the 50 most recent posts in
`logs/posted_log.csv` and updates the file (same thing the dashboard's
**Refresh engagement** button does). It stops early if several requests in a
row fail (an expired token, say). Nothing calls this automatically.

## 10. Real listings from your property management system

If `PMS_API_URL` and `PMS_API_KEY` are set in `.env`, every cycle also syncs
vacant, priced units in from `Swiss-Property_Management_System`:

- New vacant units (with a listing price set in the PMS) get added as `listing`
  items, `status: "pending"`, `"source": "pms"` — price, size, location, and
  notes come straight from that system, never invented here.
- Still vacant and not posted yet: the item is refreshed **only when the PMS
  itself changed** (so highlights you tweaked by hand, and copy you approved,
  survive ordinary syncs). If a fact changed after you approved copy, that saved
  copy is discarded — it would quote the old price — and gets regenerated.
- If a unit stops being vacant/priced before its post went out, the item is
  parked as `draft` with a note. If the unit comes back, it re-activates by
  itself; a draft you parked by hand never does.
- A unit that was posted, rented out, and later vacated again is advertised
  again as a new item.
- Units with incomplete data are skipped and counted, not fatal.
- Photos aren't part of this feed (the PMS keeps property images behind a
  login) — attach one manually via the dashboard if you want a real photo
  instead of the gradient placeholder.

Run `.venv/bin/python sync_listings.py` standalone to sync without posting, or
use the dashboard's **Sync listings now** button. The PMS side is a single
read-only endpoint, `GET /api/marketing/vacant-units`, scoped to the Swiss
Properties brand only and to marketing-safe fields only (see that route's
docstring for the full contract).

## Keeping the queue alive + knowing when something breaks

Two things run automatically now, no setup needed:

- **Auto-refill.** Tip/awareness topics get consumed permanently once posted. Every cycle checks the
  pending count first, and if it's below 3, asks Claude for more evergreen topics (skipping anything
  that duplicates or closely paraphrases an existing topic) before picking what to post.
  `topic_refill.py` can also be run standalone to top up the queue without posting anything.
- **Last-run status.** Every live run (success or failure) writes `logs/last_run.json`, shown as a status
  in the dashboard's footer and under **Run by hand** on Home (a dry run never overwrites it, so a successful test
  can't hide a real failure). On a local run, a failure also fires a macOS notification. On GitHub
  Actions, a failed run shows up as a failed workflow run and GitHub emails you about it by default.
- **Failure alerts on WhatsApp (optional).** Choose a group under **Settings, Channels, Failure alerts** and a failed
  scheduled run (cron, or `run_cycle.py` from a terminal) posts one message about it in that group, through
  the linked number, so a problem is noticed when nobody is at this Mac. It only ever posts into a group
  (the WhatsApp helper never messages a person), so use a small group such as you and your staff; the
  linked number's own phone doesn't ring for its own messages anyway. The same problem is reported at most
  once a day, keys and tokens are scrubbed from the text, and an alert that can't be sent is recorded (the
  setup check shows it) without ever affecting the run. **Send a test alert** checks it any time. Only
  groups chosen from the linked number (Choose groups) can receive alerts. `alerts.py` has the rules.

## Notes / limits

- Posting is **fully autonomous** once the schedule is on, by default: no
  approval step before a post goes live, only the review-and-undo step above.
  If you'd rather look at posts first, switch on *Approval before posting*
  (Settings; see below).
- Facebook's Graph API version is pinned in `config.py` (`FB_GRAPH_API_VERSION`)
  — Meta deprecates old versions roughly every 2 years, so check
  [developers.facebook.com/docs/graph-api/changelog](https://developers.facebook.com/docs/graph-api/changelog)
  if posting ever starts failing with a version error.
- Caption generation defaults to `claude-sonnet-5` (Anthropic's documented
  choice for high-volume production workloads like this). Set
  `CAPTION_MODEL=claude-opus-5` in `.env` for higher-quality copy at higher
  cost per post.
- Posters are English by default; Arabic posters are an option (see *Arabic
  posters*). Arabic always appears in the captions.
- Real-estate advertising in the UAE can carry regulatory requirements. Ajman has
  an advertising permit service for real estate professionals; *Property ad
  permits* holds property ads back until they have a valid permit number (the
  default) and prints it on the poster and caption. Whether the number must
  appear in the ad, and which posts need one, is for you to confirm; this
  project only enforces the rule you choose in Settings.
