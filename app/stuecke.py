"""Stück-Regeln, die Neubau (Bestand) und Import gemeinsam nutzen.

- gruppen_bereiche(): Stück-Bereiche einer Folge: Neuschnitt an stillen Stellen, Einzel-Originale
  oder zusammengefasste Originale bis 300 s.
- aktion_einzel(): Aktion für ein unverändertes Einzel-Original (kopie | gain | kodieren).
- schreibe_stueck(): führt eine Aktion aus. Gain fällt bei Unsicherheit auf kodieren zurück.

Die Aktion "kodieren" braucht die dekodierte PCM der Folge (nahtlos.decode_folge). Der Aufrufer
dekodiert nur, wenn braucht_pcm() wahr ist.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from . import lautheit as lh
from . import mp3strom as m
from . import zusammenfassen as zf


def gruppen_bereiche(orig_zahl: int, dauern: list[float], grenzen: list[int], einzeln: bool,
                     zeitgeschnitten: bool, pcm: Path, arbeit: Path) -> list[dict]:
    """Stück-Bereiche (start, ende, erstes Original) einer Folge."""
    if zeitgeschnitten:
        fp = zf.plane_folge(pcm, grenzen, arbeit)
        stuecke = []
        for st in fp.stuecke:
            k = zf.original_index(st.start, grenzen)
            stuecke.append({"start": st.start, "ende": st.ende, "orig": k,
                            "ohne_stille": st.ohne_stille})
        return stuecke
    if einzeln:
        gruppen = [[j] for j in range(orig_zahl)]
    else:
        gruppen = zf._gruppen(list(range(1, orig_zahl + 1)), dauern, zf.MAX_SEKUNDEN, True)
        gruppen = [[j - 1 for j in g] for g in gruppen]
    stuecke = []
    for g in gruppen:
        start = grenzen[g[0] - 1] if g[0] > 0 else 0
        ende = grenzen[g[-1]]
        stuecke.append({"start": start, "ende": ende, "orig": g[0], "ohne_stille": None,
                        "gruppe": g})
    return stuecke


def aktion_einzel(cbr: bool, stufen: int, quelle: Path, *, format_ok: bool = True) -> str:
    """Aktion für ein unverändertes Original. VBR und fremdes Format werden immer neu kodiert."""
    if not cbr or not format_ok:
        return "kodieren"
    if stufen == 0:
        return "kopie"
    if stufen < 0 or lh.sicher_anhebbar(lh.spitze_db(quelle), stufen):
        return "gain"
    return "kodieren"


def braucht_pcm(stuecke: list[dict]) -> bool:
    """Braucht die Folge die dekodierte PCM? gain kann auf kodieren zurückfallen."""
    return any(st["aktion"] in ("kodieren", "gain") for st in stuecke)


def schreibe_stueck(st: dict, pcm: Path | None, quelle: Path | None, ziel: Path) -> bool:
    """Schreibt ein Stück nach ziel. st: aktion, start, ende, stufen. Liefert True bei Neukodierung."""
    aktion = st["aktion"]
    if aktion == "kopie":
        shutil.copyfile(quelle, ziel)
        return False
    if aktion == "gain":
        try:
            ziel.write_bytes(lh.gain_bytes(quelle, st["stufen"]))
            return False
        except m.GainUnsicher:
            pass  # unsicher: aus der PCM neu kodieren
    if pcm is None:
        raise zf.KodierFehler(f"{ziel.name}: PCM fehlt für Neukodierung")
    lh.kodiere_stueck(pcm, st["start"], st["ende"], ziel, st["stufen"])
    return True
