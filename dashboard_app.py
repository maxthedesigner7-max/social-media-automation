"""Local Flask dashboard for managing the content queue and triggering runs.

Built for localhost. It can trigger a real Facebook post, so even there it
defends itself: it only answers to localhost Host headers (DNS-rebinding),
refuses cross-site form posts (CSRF token + Origin check), validates every
input and upload, and never runs the Werkzeug debugger unless asked to.
If it ever leaves your machine, set DASHBOARD_USERNAME/PASSWORD, serve it over
HTTPS behind a reverse proxy, and list its domain in DASHBOARD_ALLOWED_HOSTS.

Start it with `.venv/bin/python dashboard_app.py`. The code lives in web/: core.py is the app itself (settings,
security, sign-in, error pages), common.py the helpers the pages share, and one module per area of the dashboard.
"""
from __future__ import annotations

import config
import jobs
from web import (  # noqa: F401 - importing a pages module registers its routes on the app
    common,
    core,
    home_pages,
    inbox_pages,
    job_pages,
    leads_pages,
    packs_pages,
    photos_pages,
    queue_pages,
    run_pages,
    settings_pages,
    whatsapp_pages,
)
from web.core import app

if __name__ == "__main__":
    try:
        app.run(host=config.DASHBOARD_HOST, port=config.DASHBOARD_PORT, debug=config.DASHBOARD_DEBUG)
    finally:
        still_running = jobs.stop()       # nothing new starts; a running job finishes before the process exits
        if still_running:
            print(f"Waiting for {', '.join(still_running)} to finish before stopping, so nothing is cut off half way.",
                  flush=True)
