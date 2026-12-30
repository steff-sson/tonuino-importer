#!/usr/bin/env python3
"""Bestand einmalig auf kurze Dateinamen umstellen (001.mp3, Titel in .import.json).

Ohne --ausfuehren nur prüfen. Wiederholbar: fertige Ordner bleiben unverändert.
  kurznamen.py --dest D [--nur 45,46] [--ausfuehren]

Erst ausführen, wenn die laufende App beide Namensformen versteht. Nicht während eines
Imports, eines App-Starts oder solange jemand aus D kopiert.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config, karten, kurznamen  # noqa: E402
from app import zusammenfassen as zf  # noqa: E402


def _karten() -> dict:
    liste = karten.build_karten()
    del liste["stand"]
    return liste


def _dateien(ordner: Path) -> list[tuple[int, int, int]]:
    """Inode, Größe, Änderungszeit in Trackreihenfolge. Gleiche Inode = gleicher Inhalt."""
    return [(s.st_ino, s.st_size, s.st_mtime_ns) for s in (p.stat() for p in zf.mp3_dateien(ordner))]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dest", required=True, type=Path, help="SD-Ordner, z. B. .../sd-card-complete")
    parser.add_argument("--nur", default="", help="Nur diese Ordner, z. B. 45,46")
    parser.add_argument("--ausfuehren", action="store_true", help="Wirklich umbenennen")
    args = parser.parse_args(argv)
    if not args.dest.is_dir():
        print(f"Ziel fehlt: {args.dest}", file=sys.stderr)
        return 2
    nur = {int(x) for x in args.nur.split(",") if x.strip()}
    ordner = [args.dest / f"{n:02d}" for n in range(1, 100) if not nur or n in nur]

    # Halbe Tausche eines abgebrochenen Laufs zurückrollen, sonst fehlt der Ordner unten
    reste = [o for o in ordner if any(p.exists() for p in zf.umbau_pfade(o))]
    if reste and not args.ausfuehren:
        print("Reste eines abgebrochenen Laufs: " + ", ".join(o.name for o in reste), file=sys.stderr)
        return 1
    for o in reste:
        zf.wiederherstellen(o)
    ordner = [o for o in ordner if o.is_dir()]

    config.DEST_DIR = args.dest
    vorher = _karten()
    zaehler = {"umbenennen": 0, "fertig": 0, "leer": 0}
    tracks = fehler = 0
    for o in ordner:
        try:
            alt = _dateien(o)
            zustand = kurznamen.benenne_um(o) if args.ausfuehren else kurznamen.pruefe(o)[0]
            if _dateien(o) != alt:
                raise zf.ZusammenfassenFehler(f"{o.name}: Tracks nach dem Umbenennen verändert")
        except (zf.ZusammenfassenFehler, OSError) as e:
            fehler += 1
            print(f"FEHLER {e}", file=sys.stderr)
            continue
        zaehler[zustand] += 1
        if zustand == "umbenennen":
            tracks += len(alt)
    print(f"{'Umbenannt' if args.ausfuehren else 'Umzubenennen'}: {tracks} Tracks in {zaehler['umbenennen']} Ordnern, "
          f"bereits kurz: {zaehler['fertig']}, leer: {zaehler['leer']}, Fehler: {fehler}")
    gleich = _karten() == vorher
    if args.ausfuehren:
        print("Kartenliste unverändert" if gleich else "FEHLER: Kartenliste hat sich geändert")
    return 0 if gleich and not fehler else 1


if __name__ == "__main__":
    raise SystemExit(main())
