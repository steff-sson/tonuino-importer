from fastapi.responses import HTMLResponse
from jinja2 import Environment, FileSystemLoader
from pathlib import Path

_BASE_DIR = Path(__file__).parent.parent
# theme/ enthält die weitzelnet-ui-Templates (make theme), Suchpfad nach der App-Templates
_env = Environment(loader=FileSystemLoader([str(_BASE_DIR / "templates"), str(_BASE_DIR / "theme")]))


def render(name: str, context: dict = None) -> HTMLResponse:
    t = _env.get_template(name)
    html = t.render(**(context or {}))
    return HTMLResponse(html)
