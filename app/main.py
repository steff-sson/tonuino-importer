from pathlib import Path
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from . import importlauf
from .config import DEST_DIR
from .routers import dashboard, import_, karten, koppeln, sd

BASE_DIR = Path(__file__).parent.parent


@asynccontextmanager
async def lifespan(app):
    DEST_DIR.mkdir(parents=True, exist_ok=True)
    importlauf.aufraeumen()  # Arbeitsreste und halbe Tausche vom letzten Lauf
    yield


app = FastAPI(title="TonUINO Importer", lifespan=lifespan)

app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

app.include_router(dashboard.router)
app.include_router(import_.router)
app.include_router(sd.router)
app.include_router(karten.router)
app.include_router(koppeln.router)
