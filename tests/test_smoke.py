"""Smoke-Test der App.

Deterministisch (immer, ohne Netz zum Theme-Host):
  - alle Seiten liefern HTTP 200
  - HTML enthält den Theme-Link auf ui.weitzelnet.com/v1/weitzelnet.css
  - HTML nutzt das Theme-Template (class="wn-app", Sidebar/Mobile-Header)
  - Browser: keine Konsolenfehler und keine Seitenfehler außer dem Fehlschlagen
    externer Ressourcen (Theme-CSS, htmx, Lucide)

Netzabhängig (nur wenn ui.weitzelnet.com erreichbar, sonst skip mit Grund):
  - Theme-CSS wird im Browser geladen (HTTP 200), Layout aktiv
  - Icons gerendert, kein horizontaler Scroll auf 1440 und 390 px
  - Screenshots nach SMOKE_SCREENSHOT_DIR (Default: ./smoke-screenshots)

Konfiguration:
  SMOKE_BASE_URL              laufende Instanz testen (sonst startet der Test uvicorn auf 5102)
  SMOKE_SCREENSHOT_DIR        Zielordner für Screenshots
  SMOKE_SIMULATE_THEME_OFFLINE=1  Theme-Host im Browser blockieren (lokaler Test des Skip-Pfads)
  THEME_BASE                  Theme-Basis (Default https://ui.weitzelnet.com/v1); CI setzt lokal ausgelieferten dist-Stand
"""

import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
PORT = 5102
PAGES = ["/", "/import", "/sd", "/sd/1"]
VIEWPORTS = {"desktop": (1440, 900), "mobile": (390, 844)}
THEME_BASE = os.environ.get("THEME_BASE", "https://ui.weitzelnet.com/v1").rstrip("/")
THEME_CSS_URL = f"{THEME_BASE}/weitzelnet.css"
THEME_LINK_RE = re.compile(r'<link rel="stylesheet" href="' + re.escape(THEME_CSS_URL) + r'">')
SCREENSHOT_DIR = Path(os.environ.get("SMOKE_SCREENSHOT_DIR", ROOT / "smoke-screenshots"))
SIMULATE_OFFLINE = os.environ.get("SMOKE_SIMULATE_THEME_OFFLINE") == "1"


def _fetch(url: str, timeout: float = 5.0) -> tuple[int, str]:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return resp.status, resp.read().decode("utf-8", "replace")


def _wait_for(url: str, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            status, _ = _fetch(url, timeout=2)
            if status == 200:
                return
        except (urllib.error.URLError, OSError):
            pass
        if time.monotonic() > deadline:
            raise RuntimeError(f"App antwortet nicht unter {url}")
        time.sleep(0.5)


@pytest.fixture(scope="session")
def base_url():
    external = os.environ.get("SMOKE_BASE_URL")
    if external:
        url = external.rstrip("/")
        _wait_for(url + "/")
        yield url
        return

    url = f"http://127.0.0.1:{PORT}"
    env = {**os.environ, "DEST_DIR": tempfile.mkdtemp(prefix="smoke-sd-")}
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(PORT)],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        _wait_for(url + "/")
        yield url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


@pytest.fixture(scope="session")
def theme_reachable() -> tuple[bool, str]:
    """(erreichbar, Begründung). Prüft ui.weitzelnet.com einmal pro Testlauf."""
    if SIMULATE_OFFLINE:
        return False, "SMOKE_SIMULATE_THEME_OFFLINE=1 (Theme-Host im Browser blockiert)"
    try:
        status, _ = _fetch(THEME_CSS_URL, timeout=8)
        if status == 200:
            return True, ""
        return False, f"{THEME_CSS_URL} antwortet HTTP {status}"
    except Exception as exc:  # DNS, Timeout, TLS, Verbindung verweigert
        return False, f"{THEME_CSS_URL} nicht erreichbar ({type(exc).__name__}: {exc})"


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


def _new_page(browser, viewport: str, base_url: str):
    width, height = VIEWPORTS[viewport]
    ctx = browser.new_context(viewport={"width": width, "height": height})
    page = ctx.new_page()
    if SIMULATE_OFFLINE:
        page.route(f"{THEME_BASE}/**", lambda route: route.abort())

    console_errors: list[str] = []

    def on_console(msg):
        if msg.type != "error":
            return
        url = msg.location.get("url", "") or ""
        if url.endswith("/favicon.ico"):
            return
        # Externe Ressourcen (Theme-CSS, htmx, Lucide) dürfen fehlschlagen; lokale nicht.
        if "Failed to load resource" in msg.text and url and not url.startswith(base_url):
            return
        console_errors.append(f"{msg.text} @ {url}")

    page.on("console", on_console)
    page.on("pageerror", lambda exc: console_errors.append(f"pageerror: {exc}"))
    return ctx, page, console_errors


@pytest.mark.parametrize("path", PAGES)
def test_html_references_theme(base_url, path):
    status, html = _fetch(base_url + path)
    assert status == 200, f"{path}: HTTP {status}"
    assert THEME_LINK_RE.search(html), f"{path}: Theme-Link auf {THEME_CSS_URL} fehlt im HTML"
    assert 'class="wn-app"' in html, f"{path}: Theme-Template (wn-app) nicht gerendert"
    assert "wn-mobile-header" in html and "wn-sidebar" in html, f"{path}: Theme-Layout-Elemente fehlen"
    assert "TonUINO Importer" in html, f"{path}: App-Titel fehlt"


@pytest.mark.parametrize("viewport", list(VIEWPORTS))
@pytest.mark.parametrize("path", PAGES)
def test_page_loads_without_console_errors(browser, base_url, path, viewport):
    ctx, page, console_errors = _new_page(browser, viewport, base_url)
    try:
        resp = page.goto(base_url + path, wait_until="load")
        assert resp is not None and resp.status == 200, f"{path}: HTTP {resp.status if resp else 'keine Antwort'}"
        page.wait_for_timeout(500)  # Skripte (htmx/Lucide) ausführen lassen
        assert not console_errors, f"{path} ({viewport}): Konsolenfehler: {console_errors}"
    finally:
        ctx.close()


@pytest.mark.parametrize("viewport", list(VIEWPORTS))
@pytest.mark.parametrize("path", PAGES)
def test_theme_css_layout(browser, base_url, theme_reachable, path, viewport):
    reachable, reason = theme_reachable
    if not reachable:
        pytest.skip(f"Theme-Layout-Prüfung übersprungen: {reason}")

    ctx, page, console_errors = _new_page(browser, viewport, base_url)
    theme_status: list[int] = []
    page.on("response", lambda r: theme_status.append(r.status) if r.url == THEME_CSS_URL else None)
    try:
        resp = page.goto(base_url + path, wait_until="networkidle")
        assert resp is not None and resp.status == 200, f"{path}: HTTP {resp.status if resp else 'keine Antwort'}"

        assert theme_status, f"{path}: {THEME_CSS_URL} wurde nicht geladen"
        assert theme_status[0] == 200, f"{path}: Theme-CSS HTTP {theme_status[0]}"

        display = page.evaluate("() => getComputedStyle(document.querySelector('.wn-app')).display")
        assert display == "flex", f"{path}: Theme-Layout nicht aktiv (display={display})"

        unresolved = page.evaluate("() => document.querySelectorAll('i[data-lucide]').length")
        assert unresolved == 0, f"{path}: {unresolved} Icons nicht gerendert"

        scroll = page.evaluate(
            "() => ({ sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth })"
        )
        assert scroll["sw"] <= scroll["cw"] + 1, f"{path}: horizontaler Scroll (scrollWidth={scroll['sw']} > {scroll['cw']})"

        SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
        slug = "index" if path == "/" else path.strip("/").replace("/", "-")
        page.screenshot(path=str(SCREENSHOT_DIR / f"{slug}-{viewport}.png"), full_page=True)
        assert not console_errors, f"{path} ({viewport}): Konsolenfehler: {console_errors}"
    finally:
        ctx.close()
