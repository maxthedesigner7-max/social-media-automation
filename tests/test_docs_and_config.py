"""Things that drift silently as features are added: documented settings, scripts named in the README, dependencies."""
import ast
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
IMPORT_TO_PACKAGE = {"PIL": "pillow", "dotenv": "python-dotenv", "bidi": "python-bidi", "arabic_reshaper":
                     "arabic-reshaper", "flask": "flask", "markupsafe": "flask", "werkzeug": "flask"}


def project_python_files():
    skip = {".venv", "node_modules", "tests", ".design-backup", "__pycache__", "wa_bridge"}
    return [p for p in BASE.rglob("*.py") if not skip & set(p.relative_to(BASE).parts)]


def test_every_setting_config_reads_from_the_environment_is_in_env_example():
    names = set(re.findall(r'os\.(?:environ\.get|getenv)\(\s*"([A-Z][A-Z0-9_]+)"', (BASE / "config.py").read_text()))
    example = (BASE / ".env.example").read_text()
    assert len(names) >= 15, "the pattern should find config.py's settings"
    missing = sorted(n for n in names if not re.search(rf"\b{n}\b", example))
    assert missing == [], f"add these to .env.example (commented out is fine): {missing}"


def test_every_script_the_readme_names_exists():
    readme = (BASE / "README.md").read_text()
    named = {m for m in re.findall(r"`([\w./-]+\.py)`", readme) if not m.startswith((".venv", "/"))}
    named |= set(re.findall(r"\.venv/bin/python ([\w./-]+\.py)", readme))
    assert len(named) >= 10, "the pattern should find the scripts the README mentions"
    missing = sorted(n for n in named if not (BASE / n).exists())
    assert missing == [], f"the README mentions files that don't exist: {missing}"


def test_every_third_party_package_the_code_imports_is_in_requirements():
    """The GitHub runner installs only requirements.txt, so an import missing from it breaks a scheduled run."""
    required = {re.split(r"[<>=!~ ;#\[]", line.strip(), maxsplit=1)[0].lower().replace("_", "-")
                for line in (BASE / "requirements.txt").read_text().splitlines()
                if line.strip() and not line.strip().startswith("#")}
    local = {p.stem for p in BASE.glob("*.py")} | {p.parent.name for p in BASE.glob("*/__init__.py")}  # web/
    used = set()
    for path in project_python_files():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                used |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                used.add(node.module.split(".")[0])
    third_party = {m for m in used if m not in sys.stdlib_module_names and m not in local and m != "__future__"}
    assert {"requests", "flask", "PIL", "anthropic"} <= third_party, "the scan should see the main dependencies"
    missing = sorted(m for m in third_party if IMPORT_TO_PACKAGE.get(m, m).lower().replace("_", "-") not in required)
    assert missing == [], f"imported but not in requirements.txt: {missing}"


def test_the_webhook_receivers_server_is_a_declared_dependency():
    requirements = (BASE / "requirements.txt").read_text().lower()
    assert "waitress" in requirements          # imported lazily inside fb_webhook.main(), so the scan above can't see it


def test_new_generated_files_are_git_ignored():
    """Personal details and local state must never be committed by accident."""
    ignored = (BASE / ".gitignore").read_text().splitlines()
    for path in ("content/leads.json", "content/fb_inbox.json", "content/whatsapp.json", "logs/setup_check.json",
                 "logs/metrics_refreshed.json", "logs/last_run.json", "logs/cron.log", "logs/cron-scheduled.log", ".env", ".dashboard_secret", ".wa_bridge_token"):
        assert path in ignored or any(line.strip("/") == path.split("/")[0] for line in ignored), path


def test_the_top_bar_connection_chips_keep_their_own_style_rules():
    """`.conn` is the header's chip row; a dashboard card once reused the name and turned it into a grid on every page."""
    css = (BASE / "static" / "css" / "studio.css").read_text()
    assert len(re.findall(r"^\.conn\b", css, re.M)) == 1
    assert re.search(r"^\.conn \{[^}]*display: flex", css, re.M)
    assert not re.search(r"^\.conn\b[^{]*\{[^}]*display: grid", css, re.M)


def test_no_table_is_hidden_by_putting_the_visually_hidden_class_on_the_table_itself():
    """A <table> ignores that class's clip and keeps its width, which makes a phone's page scroll sideways. The class goes
    on a wrapper (<div class="sr-only"><table>...)."""
    for path in (BASE / "templates").glob("*.html"):
        assert not re.search(r"<table[^>]*class=\"[^\"]*\bsr-only\b", path.read_text()), path.name


NEW_STYLE_SECTIONS = ("overview (dashboard home)", "queue: health strip, list view and calendar",
                      "login: the sign-in page")


def test_a_new_style_section_never_redefines_a_class_another_part_of_the_stylesheet_owns():
    """Class names are global. Two dashboard cards once reused `.conn` and `.chip` (the top bar's chips) and restyled
    the header on every page. Each rule in a new section must start with a class no other section starts a rule with."""
    css = (BASE / "static" / "css" / "studio.css").read_text()
    parts = re.split(r"/\* ---------- (.+?) ---------- \*/", css)
    sections = dict(zip(parts[1::2], parts[2::2], strict=True))
    assert set(NEW_STYLE_SECTIONS) <= set(sections)
    # A rule that starts with the class on its own; `.bar-fill.stage-new` (a modifier of someone else's class) is fine.
    first = re.compile(r"^\.([a-z][a-z0-9_-]*)(?=[\s,{:\[>])", re.M)             # column 0 only: not media-query rules
    mine = {c for name in NEW_STYLE_SECTIONS for c in first.findall(sections[name])}
    theirs = {c for name, text in sections.items() if name not in NEW_STYLE_SECTIONS for c in first.findall(text)}
    theirs |= set(first.findall(parts[0]))
    assert len(mine) > 40
    assert sorted(mine & theirs) == []
