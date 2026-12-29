import asyncio
import json
import threading
import uuid
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from .. import config, importlauf, importplan
from .. import zusammenfassen as zf
from ..importplan import ImportFehler, PlanVeraltetFehler
from ..overview import ordner_uebersicht
from ..render import render

router = APIRouter()

# In-memory task store (ein Prozess, ein Benutzer)
_tasks: dict[str, dict] = {}
_import_sperre = threading.Lock()
_laufender_import: dict[str, str | None] = {"task": None}

BROWSE_ROOT = Path("/volume1/")
NAV_ROOT = Path("/")


def resolve_source(value: str) -> Path:
    """Quellpfad gegen NAV_ROOT auflösen. Relativ = relativ zu NAV_ROOT.
    Pfade, die nach dem Auflösen (inkl. ../ und Symlinks) außerhalb NAV_ROOT liegen, werden abgelehnt."""
    root = NAV_ROOT.resolve()
    p = Path(value)
    if not p.is_absolute():
        p = root / p
    p = p.resolve()
    if not p.is_relative_to(root):
        raise ValueError("Pfad liegt außerhalb der erlaubten Quelle")
    return p


SYSTEM_EXCLUDED = {"/proc", "/sys", "/dev", "/run", "/lost+found", "/snapshots", "/backups", "@eaDir"}


def start_pfad() -> str:
    """Startordner des Browsers, relativ zu NAV_ROOT: SOURCE_DIR, sonst /source."""
    root = NAV_ROOT.resolve()
    quelle = config.SOURCE_DIR.resolve()
    if quelle != root and quelle.is_relative_to(root) and quelle.is_dir():
        return str(quelle.relative_to(root))
    return "source"


@router.get("/import")
async def import_page(request: Request):
    return render("import.html", {"request": request, "start": start_pfad()})


@router.get("/browse/{path:path}")
async def browse(request: Request, path: str = "", q: str = ""):
    """Breadcrumb + List-View für eine Verzeichnisebene."""
    target = (NAV_ROOT / path).resolve() if path else NAV_ROOT.resolve()

    # Sicherheit: Systemverzeichnisse blocken
    if any(str(target).startswith(p) for p in SYSTEM_EXCLUDED):
        return JSONResponse(status_code=403, content={"error": "Nicht erlaubt"})

    # Sicherheit: Nicht über NAV_ROOT hinaus
    if not str(target).startswith(str(NAV_ROOT.resolve())):
        target = NAV_ROOT.resolve()

    if not target.exists() or not target.is_dir():
        # 200 + Hinweis statt 404: htmx würde bei 404 nicht tauschen, der Lade-Platzhalter bliebe stehen
        return render("partials/browse_error.html", {"request": request})

    # Breadcrumb bauen (von NAV_ROOT)
    crumbs = []
    current = target
    while current != NAV_ROOT.resolve() and current != current.parent:
        crumbs.insert(0, {"name": current.name, "path": str(current.relative_to(NAV_ROOT))})
        current = current.parent
    crumbs.insert(0, {"name": NAV_ROOT.name, "path": ""})

    # Items auflisten
    items = []
    try:
        for item in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if item.name.startswith('.'):
                continue
            if item.is_dir() and not item.is_symlink():
                has_mp3 = False
                try:
                    has_mp3 = any(item.glob("*.mp3"))
                except (PermissionError, OSError):
                    pass
                items.append({
                    "type": "folder",
                    "name": item.name,
                    "rel_path": str(item.relative_to(NAV_ROOT)),
                    "has_mp3": has_mp3,
                })
            elif not item.is_dir():
                items.append({"type": "file", "name": item.name})
    except PermissionError:
        pass

    # Filter (case-insensitive)
    if q:
        ql = q.lower()
        items = [i for i in items if ql in i["name"].lower()]

    # Der Startordner selbst (und alles darüber) wird nicht als Ganzes angeboten
    start = (NAV_ROOT / start_pfad()).resolve()
    waehlbar = not start.is_relative_to(target) and bool(
        any(i["type"] == "folder" or i["name"].endswith(".mp3") for i in items))

    return render("partials/browser.html", {
        "request": request,
        "crumbs": crumbs,
        "items": items,
        "current_path": "" if target == NAV_ROOT.resolve() else str(target.relative_to(NAV_ROOT.resolve())),
        "current_name": target.name,
        "waehlbar": waehlbar,
        "parent_path": None if target == NAV_ROOT.resolve() else ("" if target.parent == NAV_ROOT.resolve() else str(target.parent.relative_to(NAV_ROOT))),
    })


# --- Tasks --------------------------------------------------------------


def _neue_aufgabe() -> str:
    task_id = uuid.uuid4().hex[:8]
    _tasks[task_id] = {"status": "running", "progress": None, "result": None, "error": None}
    return task_id


def _fortschritt(task_id: str):
    def punkt(phase: str, current: int, total: int, text: str = "") -> None:
        _tasks[task_id]["progress"] = {
            "phase": phase,
            "current": current,
            "total": total,
            "text": text,
            "percent": round(current / total * 100, 1) if total else 0,
        }
    return punkt


def _fehler_text(e: Exception) -> str:
    if isinstance(e, zf.ZusammenfassenFehler):
        return str(e)
    return f"Unerwarteter Fehler: {e}"


class PlanRequest(BaseModel):
    paths: list[str]


@router.post("/api/import/plan")
async def api_import_plan(req: PlanRequest):
    """Quelle prüfen (Dauern, Bitraten) und Plan ablegen. Liefert task_id; Ergebnis: plan_id."""
    if not req.paths:
        return JSONResponse(status_code=400, content={"error": "Keine Quelle gewählt."})
    try:
        quellen = [resolve_source(p) for p in req.paths]
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})
    for q in quellen:
        if not q.is_dir():
            return JSONResponse(status_code=400, content={"error": f"Kein Ordner: {q}"})

    task_id = _neue_aufgabe()
    punkt = _fortschritt(task_id)

    def _lauf():
        try:
            eingabe = importplan.pruefe_quellen(quellen, punkt)
            plan = importplan.baue_plan(eingabe, zusammenfassen=True)
            importplan.ablegen(plan, eingabe)
            _tasks[task_id]["result"] = {"plan_id": plan["id"]}
            _tasks[task_id]["status"] = "complete"
        except Exception as e:
            _tasks[task_id]["error"] = _fehler_text(e)
            _tasks[task_id]["status"] = "error"

    threading.Thread(target=_lauf, daemon=True).start()
    return JSONResponse(status_code=202, content={"task_id": task_id})


@router.get("/api/import/plan/{plan_id}")
async def api_import_plan_vorschau(plan_id: str):
    try:
        plan = importplan.hole(plan_id)
    except PlanVeraltetFehler as e:
        return JSONResponse(status_code=409, content={"error": str(e)})
    return importplan.plan_vorschau_json(plan)


@router.get("/api/import/plan/{plan_id}/vorschau")
async def api_import_plan_html(request: Request, plan_id: str):
    """Vorschau als HTML-Teil für die Oberfläche."""
    try:
        plan = importplan.hole(plan_id)
    except PlanVeraltetFehler as e:
        return render("partials/preview.html", {"request": request, "error": str(e)})
    return render("partials/preview.html", {"request": request,
                                            "plan": importplan.plan_vorschau_json(plan),
                                            "ordner": ordner_uebersicht()})


class OptionenRequest(BaseModel):
    zusammenfassen: bool


@router.post("/api/import/plan/{plan_id}/optionen")
async def api_import_plan_optionen(plan_id: str, req: OptionenRequest):
    """Schalter „Kurze Tracks zusammenfassen“. Rechnet den Plan neu, ohne Dekodierung."""
    try:
        plan = importplan.neu_mit_optionen(plan_id, req.zusammenfassen)
    except PlanVeraltetFehler as e:
        return JSONResponse(status_code=409, content={"error": str(e)})
    except ImportFehler as e:
        return JSONResponse(status_code=400, content={"error": str(e)})
    return importplan.plan_vorschau_json(plan)


class TeilWahl(BaseModel):
    index: int
    ordner: int
    modus: str = "ersetzen"  # "ersetzen" | "anhaengen"


class StartRequest(BaseModel):
    plan_id: str
    teile: list[TeilWahl]


@router.post("/api/import/start")
async def api_import_start(req: StartRequest):
    """Startet den Import. Nur Plan-ID, Teil-Zuordnung. Ein Import gleichzeitig, sonst 409."""
    auswahl = [t.model_dump() for t in req.teile]
    try:
        plan, auswahl = importlauf.pruefe_start(req.plan_id, auswahl)
    except PlanVeraltetFehler as e:
        return JSONResponse(status_code=409, content={"error": str(e)})
    except ImportFehler as e:
        return JSONResponse(status_code=400, content={"error": str(e)})
    except zf.ZusammenfassenFehler as e:
        return JSONResponse(status_code=400, content={"error": str(e)})

    if not _import_sperre.acquire(blocking=False):
        return JSONResponse(status_code=409, content={"error": "Ein Import läuft bereits. Bitte warten."})

    task_id = _neue_aufgabe()
    _laufender_import["task"] = task_id
    punkt = _fortschritt(task_id)

    def _lauf():
        try:
            result = importlauf.fuehre_aus(plan, auswahl, punkt)
            _tasks[task_id]["result"] = result
            _tasks[task_id]["status"] = "complete"
        except Exception as e:
            _tasks[task_id]["error"] = _fehler_text(e)
            _tasks[task_id]["status"] = "error"
        finally:
            # Ein Abbruch gilt nur für diesen Lauf, sonst scheitert die nächste Prüfung
            zf.abbruch_zuruecksetzen()
            _laufender_import["task"] = None
            _import_sperre.release()

    threading.Thread(target=_lauf, daemon=True).start()
    return JSONResponse(status_code=202, content={"task_id": task_id})


@router.post("/api/import/abbrechen")
async def api_import_abbrechen():
    """Bricht den laufenden Import ab. Zielordner bleiben unverändert."""
    if _laufender_import["task"] is None:
        return JSONResponse(status_code=409, content={"error": "Kein Import läuft."})
    zf.abbrechen()
    return {"ok": True}


@router.get("/api/import/freie-ordner")
async def api_import_freie_ordner(anzahl: int = 1):
    frei = importplan.freie_ordner()
    return {"frei": frei, "vorschlag": importplan.vorschlag_zusammenhaengend(max(1, anzahl), frei)}


@router.get("/api/import/progress/{task_id}")
async def api_import_progress(task_id: str):
    async def event_stream():
        while True:
            task = _tasks.get(task_id)
            if not task:
                yield f"event: error\ndata: {json.dumps({'message': 'Aufgabe nicht gefunden'}, ensure_ascii=False)}\n\n"
                break

            if task["status"] == "running" and task["progress"]:
                yield f"event: progress\ndata: {json.dumps(task['progress'], ensure_ascii=False)}\n\n"
            elif task["status"] == "complete":
                yield f"event: complete\ndata: {json.dumps(task['result'], ensure_ascii=False)}\n\n"
                break
            elif task["status"] == "error":
                yield f"event: error\ndata: {json.dumps({'message': task['error']}, ensure_ascii=False)}\n\n"
                break

            # Keepalive
            yield ": ping\n\n"
            await asyncio.sleep(0.5)

    return StreamingResponse(event_stream(), media_type="text/event-stream")
