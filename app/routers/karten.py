import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from .. import karten as karten_modul
from .. import kopplung

router = APIRouter()

NO_STORE = {"Cache-Control": "no-store"}


@router.get("/api/karten")
async def api_karten(request: Request):
    # Code zuerst prüfen, bevor irgendein SD-Ordner gelesen wird
    if not kopplung.code_gueltig(request.headers.get("authorization")):
        return JSONResponse({"fehler": "nicht autorisiert"}, status_code=401, headers=NO_STORE)
    daten = await asyncio.to_thread(karten_modul.build_karten)
    return JSONResponse(daten, headers=NO_STORE)
