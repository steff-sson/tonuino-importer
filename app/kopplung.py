"""Kopplungscodes für die TonUINO-App: je Gerät ein Code. Erzeugen, Prüfen, Entfernen.

Gespeichert werden nur Name, Datum und SHA-256-Hash je Gerät, in DATA_DIR, Datei 0600, atomar
ersetzt. Der Code selbst wird nie gespeichert und nie geloggt.
"""

import hashlib
import hmac
import json
import os
import secrets
import tempfile
import threading
from datetime import date
from pathlib import Path

from . import config

GERAETE_DATEI = "kopplungen.json"
HASH_DATEI = "kopplung.sha256"  # bis 01/2027: ein einziger Code. Wird beim nächsten Schreiben übernommen.
NAME_MAX = 40

_sperre = threading.Lock()


class NameFehler(ValueError):
    """Gerätename fehlt, ist zu lang oder schon vergeben."""


def _lies() -> list[dict]:
    """Gekoppelte Geräte {id, name, erstellt, hash}. Unlesbare Datei: OSError, nie eine leere Liste."""
    try:
        geraete = json.loads((config.DATA_DIR / GERAETE_DATEI).read_text(encoding="utf-8"))
        if not isinstance(geraete, list) or not all(
                isinstance(g, dict) and all(isinstance(g.get(k), str) for k in ("id", "name", "erstellt", "hash"))
                for g in geraete):
            raise OSError("Geräteliste beschädigt")
        return geraete
    except ValueError as e:
        raise OSError("Geräteliste beschädigt") from e
    except FileNotFoundError:
        pass
    alt = config.DATA_DIR / HASH_DATEI
    try:
        wert = alt.read_text(encoding="utf-8").strip()
        datum = date.fromtimestamp(alt.stat().st_mtime).isoformat()
    except FileNotFoundError:
        return []
    return [{"id": "bisher", "name": "Bisherige Kopplung", "erstellt": datum, "hash": wert}] if wert else []


def _schreibe(geraete: list[dict]) -> None:
    _atomar_schreiben(config.DATA_DIR / GERAETE_DATEI, json.dumps(geraete, indent=2, ensure_ascii=False) + "\n")
    (config.DATA_DIR / HASH_DATEI).unlink(missing_ok=True)


def geraete() -> list[dict]:
    """Geräte für die Anzeige, ohne Hash."""
    return [{"id": g["id"], "name": g["name"], "erstellt": date.fromisoformat(g["erstellt"])} for g in _lies()]


def neuer_code(name: str) -> str:
    """Koppelt ein weiteres Gerät und gibt dessen Code einmalig im Klartext zurück."""
    name = " ".join(name.split())
    if not name:
        raise NameFehler("Bitte einen Namen für das Gerät eingeben.")
    if len(name) > NAME_MAX:
        raise NameFehler(f"Der Name darf höchstens {NAME_MAX} Zeichen haben.")
    with _sperre:
        liste = _lies()
        if any(g["name"].casefold() == name.casefold() for g in liste):
            raise NameFehler(f"„{name}“ gibt es schon. Anderen Namen wählen oder das Gerät zuerst entfernen.")
        code = secrets.token_urlsafe(32)
        liste.append({"id": secrets.token_hex(8), "name": name, "erstellt": date.today().isoformat(),
                      "hash": hashlib.sha256(code.encode("utf-8")).hexdigest()})
        _schreibe(liste)
    return code


def entfernen(geraet_id: str) -> None:
    """Der Code dieses Geräts gilt sofort nicht mehr. Unbekannte ID: nichts zu tun."""
    with _sperre:
        liste = _lies()
        rest = [g for g in liste if g["id"] != geraet_id]
        if len(rest) != len(liste):
            _schreibe(rest)


def code_gueltig(authorization: str | None) -> bool:
    """Prüft `Authorization: Bearer <code>` gegen alle Geräte. Ohne lesbare Liste immer False."""
    schema, _, token = (authorization or "").partition(" ")
    token = token.strip()
    if schema.lower() != "bearer" or not token:
        return False
    try:
        liste = _lies()
    except OSError:
        return False
    eingang = hashlib.sha256(token.encode("utf-8")).hexdigest().encode("ascii")
    return any([hmac.compare_digest(eingang, g["hash"].encode("utf-8")) for g in liste])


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
