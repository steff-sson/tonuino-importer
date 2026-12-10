import os

from fastapi.responses import HTMLResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape
from pathlib import Path

_BASE_DIR = Path(__file__).parent.parent
# theme/ enthält die weitzelnet-ui-Templates (make theme), Suchpfad nach der App-Templates
# Autoescape für HTML: Dateinamen und andere Nutzerdaten werden escaped. |safe nur für serverseitig erzeugtes HTML.
_env = Environment(
    loader=FileSystemLoader([str(_BASE_DIR / "templates"), str(_BASE_DIR / "theme")]),
    autoescape=select_autoescape(["html", "xml"]),
)
# Theme-Basis überschreibbar (CI-Smoke-Test lädt Theme vom Runner); ohne WN_BASE gilt der Default im base.html
if os.environ.get("WN_BASE"):
    _env.globals["wn_base"] = os.environ["WN_BASE"]


def render(name: str, context: dict = None) -> HTMLResponse:
    t = _env.get_template(name)
    html = t.render(**(context or {}))
    return HTMLResponse(html)
