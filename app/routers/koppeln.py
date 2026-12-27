from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse

from .. import config, kopplung
from ..render import render

router = APIRouter()

NO_STORE = {"Cache-Control": "no-store"}


@router.get("/koppeln")
async def koppeln_seite(request: Request):
    resp = render("koppeln.html", {
        "request": request,
        "gekoppelt": kopplung.ist_gekoppelt(),
        "origin_gesetzt": bool(config.PUBLIC_ORIGIN),
    })
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.post("/koppeln/code")
async def koppeln_code(request: Request):
    if not kopplung.origin_erlaubt(request.headers.get("origin")):
        return PlainTextResponse("Forbidden", status_code=403, headers=NO_STORE)
    try:
        code = kopplung.neuer_code()
    except OSError:
        # Keine Details und kein Code in der Antwort
        return JSONResponse({"fehler": "Speichern fehlgeschlagen"}, status_code=500, headers=NO_STORE)
    return JSONResponse({"code": code}, headers=NO_STORE)


@router.post("/koppeln/aufheben")
async def koppeln_aufheben(request: Request):
    if not kopplung.origin_erlaubt(request.headers.get("origin")):
        return PlainTextResponse("Forbidden", status_code=403, headers=NO_STORE)
    try:
        kopplung.aufheben()
    except OSError:
        return JSONResponse({"fehler": "Aufheben fehlgeschlagen"}, status_code=500, headers=NO_STORE)
    return RedirectResponse("/koppeln", status_code=303, headers=NO_STORE)
