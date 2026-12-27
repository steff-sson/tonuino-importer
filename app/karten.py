"""Liste der SD-Ordner für die TonUINO-App (GET /api/karten).

Nur Ordner mit MP3s und gültiger .import.json kommen in "ordner". Alles andere
landet mit einem festen Grund in "fehler"; Serverpfade werden nie ausgegeben.
"""

import json
from datetime import datetime, timezone
from pathlib import Path

from . import config

SCHEMA = 1
MAX_JSON_BYTES = 2 * 1024 * 1024


def build_karten(now: datetime | None = None) -> dict:
    ordner = []
    fehler = []
    for n in range(1, 100):
        folder = config.DEST_DIR / f"{n:02d}"
        try:
            if not folder.is_dir():
                continue
            tracks = len([p for p in folder.glob("*.mp3") if p.is_file()])
            if tracks == 0:
                continue  # leere Ordner fehlen einfach
            eintrag, grund = _pruefe(folder, n, tracks)
        except Exception:
            eintrag, grund = None, "Ordner nicht lesbar"
        if eintrag is not None:
            ordner.append(eintrag)
        else:
            fehler.append({"nummer": n, "grund": grund})
    stand = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return {
        "schema": SCHEMA,
        "stand": stand.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ordner": ordner,
        "fehler": fehler,
    }


def _pruefe(folder: Path, n: int, tracks: int) -> tuple[dict | None, str | None]:
    if tracks > config.MAX_TRACKS:
        return None, f"mehr als {config.MAX_TRACKS} Tracks"
    p = folder / ".import.json"
    try:
        if p.stat().st_size > MAX_JSON_BYTES:
            return None, "import.json zu groß"
        roh = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, "import.json fehlt"
    except (OSError, ValueError):
        return None, "import.json defekt"

    if not isinstance(roh, dict) or not isinstance(roh.get("series"), str):
        return None, "import.json ungültig"
    folgen_roh = roh.get("episodes", [])
    if not isinstance(folgen_roh, list):
        return None, "import.json ungültig"

    folgen = []
    for ep in folgen_roh:
        if not isinstance(ep, dict):
            return None, "Folge ungültig"
        titel = ep.get("title")
        von = ep.get("track_start")
        bis = ep.get("track_end")
        if not isinstance(titel, str) or not _ist_int(von) or not _ist_int(bis):
            return None, "Folge ungültig"
        if not (1 <= von <= bis <= tracks):
            return None, "Folge ungültig"
        folgen.append({"titel": titel, "von": von, "bis": bis})

    return {
        "nummer": n,
        "serie": roh["series"],
        "importiert": _zeit(roh.get("imported_at")),
        "tracks": tracks,
        "folgen": folgen,
    }, None


def _ist_int(wert) -> bool:
    return isinstance(wert, int) and not isinstance(wert, bool)


def _zeit(wert) -> str | None:
    if not isinstance(wert, str):
        return None
    try:
        dt = datetime.fromisoformat(wert)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
