import os

from fastapi.responses import HTMLResponse
from jinja2 import Environment, FileSystemLoader
from pathlib import Path

_BASE_DIR = Path(__file__).parent.parent
# theme/ enthält die weitzelnet-ui-Templates (make theme), Suchpfad nach der App-Templates
_env = Environment(loader=FileSystemLoader([str(_BASE_DIR / "templates"), str(_BASE_DIR / "theme")]))
# Theme-Basis überschreibbar (CI-Smoke-Test lädt Theme vom Runner); ohne WN_BASE gilt der Default im base.html
if os.environ.get("WN_BASE"):
    _env.globals["wn_base"] = os.environ["WN_BASE"]


def render(name: str, context: dict = None) -> HTMLResponse:
    t = _env.get_template(name)
    html = t.render(**(context or {}))
    return HTMLResponse(html)
