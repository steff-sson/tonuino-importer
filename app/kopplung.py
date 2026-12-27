"""Kopplungscode für die TonUINO-App: Erzeugen, Prüfen, Aufheben.

Gespeichert wird nur der SHA-256-Hash des Codes, in DATA_DIR, Datei 0600, atomar ersetzt.
Der Code selbst wird nie gespeichert und nie geloggt.
"""

import hashlib
import hmac
import os
import secrets
import tempfile
from pathlib import Path

from . import config

HASH_DATEI = "kopplung.sha256"


def _hash_pfad() -> Path:
    return config.DATA_DIR / HASH_DATEI


def _gespeicherter_hash() -> str | None:
    try:
        wert = _hash_pfad().read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return wert or None


def ist_gekoppelt() -> bool:
    return _gespeicherter_hash() is not None


def neuer_code() -> str:
    """Erzeugt einen neuen Code, ersetzt den alten und gibt den Klartext einmalig zurück."""
    code = secrets.token_urlsafe(32)
    _atomar_schreiben(_hash_pfad(), hashlib.sha256(code.encode("utf-8")).hexdigest() + "\n")
    return code


def aufheben() -> None:
    try:
        _hash_pfad().unlink()
    except FileNotFoundError:
        pass


def code_gueltig(authorization: str | None) -> bool:
    """Prüft `Authorization: Bearer <code>` gegen den gespeicherten Hash. Ohne Hash immer False."""
    gespeichert = _gespeicherter_hash()
    if not gespeichert or not authorization:
        return False
    schema, _, token = authorization.partition(" ")
    token = token.strip()
    if schema.lower() != "bearer" or not token:
        return False
    eingang = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return hmac.compare_digest(eingang.encode("ascii"), gespeichert.encode("utf-8"))


def origin_erlaubt(origin: str | None) -> bool:
    """Exakter Vergleich mit PUBLIC_ORIGIN. Fehlt die Variable, ist nichts erlaubt."""
    erwartet = config.PUBLIC_ORIGIN
    return bool(erwartet) and origin == erwartet


def _atomar_schreiben(pfad: Path, inhalt: str) -> None:
    pfad.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=pfad.parent, prefix=pfad.name + ".", suffix=".tmp")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(inhalt)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, pfad)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
