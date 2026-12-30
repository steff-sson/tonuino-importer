"""Bestand auf kurze Dateinamen umstellen: "001 - Titel.mp3" → "001.mp3", Titel nach track_names.

Nur Hardlinks: Inhalt und Änderungszeit der Tracks bleiben, grsync kopiert nichts neu.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from . import zusammenfassen as zf
from .importplan import track_nummer
from .scanner import build_dest_name


def pruefe(ordner: Path) -> tuple[str, list[Path], dict]:
    """("leer" | "fertig" | "umbenennen", Tracks, .import.json). Bei Unstimmigkeiten ZusammenfassenFehler."""
    ordner = Path(ordner)
    mp3s = zf.mp3_dateien(ordner)
    n = len(mp3s)
    if not n:
        return "leer", mp3s, {}
    daten = zf.lies_import_json(ordner)
    if [track_nummer(p.name) for p in mp3s] != list(range(1, n + 1)):
        raise zf.ZusammenfassenFehler(f"{ordner.name}: Nummerierung hat Lücken oder ist fremd")
    if daten.get("total_tracks") != n:
        raise zf.ZusammenfassenFehler(
            f"{ordner.name}: {n} Tracks, .import.json nennt {daten.get('total_tracks')}")
    try:
        zf.pruefe_zuordnung(daten, n)
    except zf.PlanFehler as e:
        raise zf.ZusammenfassenFehler(f"{ordner.name}: {e}") from e
    if any(p.is_dir() for p in ordner.iterdir()):
        raise zf.ZusammenfassenFehler(f"{ordner.name}: enthält Unterordner")
    kurz = [p.name == build_dest_name(i) for i, p in enumerate(mp3s, 1)]
    if zf.lies_track_names(daten, n) is None and any(kurz):
        raise zf.ZusammenfassenFehler(f"{ordner.name}: kurze Namen, aber keine passenden track_names")
    return ("fertig" if all(kurz) else "umbenennen"), mp3s, daten


def benenne_um(ordner: Path) -> str:
    """Benennt einen Ordner um. Liefert den Zustand aus pruefe(); bei Fehler bleibt der alte Ordner."""
    ordner = Path(ordner)
    zf.wiederherstellen(ordner)
    zustand, mp3s, daten = pruefe(ordner)
    if zustand != "umbenennen":
        return zustand

    def bauen(neu: Path) -> dict:
        neu.parent.mkdir(exist_ok=True)
        neu.mkdir()
        shutil.copymode(ordner, neu)
        zf._uebertrage_eigentuemer(ordner, neu)
        for i, p in enumerate(mp3s, 1):
            os.link(p, neu / build_dest_name(i))
        zf._uebernimm_fremd(ordner, neu)
        zf._schreibe_ij_datei(ordner, neu, {**daten, "track_names": zf.track_titel_liste(mp3s, daten)})
        return {}

    zf.tausche_ordner(ordner, bauen)
    return zustand
