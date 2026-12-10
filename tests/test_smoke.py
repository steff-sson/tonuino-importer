"""Smoke-Test: Seiten rendern (200), Theme-CSS geladen, keine Konsolenfehler,
kein horizontaler Scroll auf Desktop (1440) und Mobile (390).

Ohne SMOKE_BASE_URL startet der Test die App selbst (uvicorn, Port 5102) mit
temporärem DEST_DIR. Mit SMOKE_BASE_URL testet er eine laufende Instanz
(z. B. den Container in CI).

Screenshots landen in SMOKE_SCREENSHOT_DIR (Default: ./smoke-screenshots).
"""

import os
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
THEME_CSS = "ui.weitzelnet.com/v1/weitzelnet.css"
SCREENSHOT_DIR = Path(os.environ.get("SMOKE_SCREENSHOT_DIR", ROOT / "smoke-screenshots"))


def _wait_for(url: str, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                if resp.status == 200:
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
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.mark.parametrize("viewport", list(VIEWPORTS))
@pytest.mark.parametrize("path", PAGES)
def test_page_smoke(browser, base_url, path, viewport):
    width, height = VIEWPORTS[viewport]
    ctx = browser.new_context(viewport={"width": width, "height": height})
    page = ctx.new_page()

    console_errors: list[str] = []
    theme_responses: list[int] = []

    def on_console(msg):
        # Favicon fehlt in der App absichtlich nicht geprüft; alles andere zählt.
        if msg.type == "error" and not msg.location.get("url", "").endswith("/favicon.ico"):
            console_errors.append(msg.text)

    page.on("console", on_console)
    page.on("pageerror", lambda exc: console_errors.append(str(exc)))
    page.on(
        "response",
        lambda r: theme_responses.append(r.status) if THEME_CSS in r.url else None,
    )

    try:
        resp = page.goto(base_url + path, wait_until="networkidle")
        assert resp is not None and resp.status == 200, f"{path}: HTTP {resp.status if resp else 'keine Antwort'}"

        assert theme_responses, f"{path}: {THEME_CSS} wurde nicht angefragt"
        assert theme_responses[0] == 200, f"{path}: Theme-CSS HTTP {theme_responses[0]}"

        # Theme-CSS wirkt: Rahmen-Layout des Theme (.wn-app ist flex)
        display = page.evaluate("() => getComputedStyle(document.querySelector('.wn-app')).display")
        assert display == "flex", f"{path}: Theme-Layout nicht aktiv (display={display})"

        # Lucide hat die Icons ersetzt (kein <i data-lucide> übrig)
        unresolved = page.evaluate("() => document.querySelectorAll('i[data-lucide]').length")
        assert unresolved == 0, f"{path}: {unresolved} Icons nicht gerendert"

        scroll = page.evaluate(
            "() => ({ sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth })"
        )
        assert scroll["sw"] <= scroll["cw"] + 1, f"{path}: horizontaler Scroll (scrollWidth={scroll['sw']} > {scroll['cw']})"

        SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
        slug = "index" if path == "/" else path.strip("/").replace("/", "-")
        page.screenshot(path=str(SCREENSHOT_DIR / f"{slug}-{viewport}.png"), full_page=True)

        assert not console_errors, f"{path}: Konsolenfehler: {console_errors}"
    finally:
        ctx.close()
