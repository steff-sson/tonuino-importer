from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel

from .. import config, kopplung
from ..render import render

router = APIRouter()

NO_STORE = {"Cache-Control": "no-store"}


class CodeRequest(BaseModel):
    name: str


@router.get("/koppeln")
async def koppeln_seite(request: Request):
    try:
        geraete, lesefehler = kopplung.geraete(), False
    except (OSError, ValueError):
        geraete, lesefehler = [], True
    resp = render("koppeln.html", {
        "request": request,
        "geraete": geraete,
        "lesefehler": lesefehler,
        "name_max": kopplung.NAME_MAX,
        "origin_gesetzt": bool(config.PUBLIC_ORIGIN),
    })
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.post("/koppeln/code")
async def koppeln_code(request: Request, req: CodeRequest):
    if not kopplung.origin_erlaubt(request.headers.get("origin")):
        return PlainTextResponse("Forbidden", status_code=403, headers=NO_STORE)
    try:
        code = kopplung.neuer_code(req.name)
    except kopplung.NameFehler as e:
        return JSONResponse({"fehler": str(e)}, status_code=400, headers=NO_STORE)
    except OSError:
        # Keine Details und kein Code in der Antwort
        return JSONResponse({"fehler": "Speichern fehlgeschlagen"}, status_code=500, headers=NO_STORE)
    return JSONResponse({"code": code}, headers=NO_STORE)


@router.post("/koppeln/{geraet_id}/entfernen")
async def koppeln_entfernen(request: Request, geraet_id: str):
    if not kopplung.origin_erlaubt(request.headers.get("origin")):
        return PlainTextResponse("Forbidden", status_code=403, headers=NO_STORE)
    try:
        kopplung.entfernen(geraet_id)
    except OSError:
        return JSONResponse({"fehler": "Entfernen fehlgeschlagen"}, status_code=500, headers=NO_STORE)
    return RedirectResponse("/koppeln", status_code=303, headers=NO_STORE)
