"""Import-Vorschau: Quelle prüfen, Plan mit ID ablegen, Teile und Obergrenzen berechnen.

In der Vorschau wird nichts dekodiert. Gelesen werden nur ffprobe-Dauern und -Bitraten.
Lautheit und Neuschnitt entstehen erst beim Import (importlauf.py).

Der Plan ist die einzige Quelle für Vorschau und Import. Der Start schickt nur die Plan-ID,
Zielordner und Anhängen/Ersetzen je Teil. Ändert sich die Quelle, wird der Start abgelehnt.
"""

from __future__ import annotations

import math
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from . import config
from . import zusammenfassen as zf
from .scanner import find_mp3s, scan_multiple_sources, scan_source, track_titel

PLAN_LEBENSDAUER_S = 2 * 3600
GRENZE_SCHNITT_S = zf.SUCHE_VON_S  # Neuschnitt: zwei Schnitte liegen mind. 180 s auseinander
SAMPLE_RATE = zf.ZIEL_ABTASTRATE
_RE_NUMMER = re.compile(r"^(\d{3})(?:\.mp3$|\s*[-–])")  # 001.mp3 oder alt: 001 - Titel.mp3

_plaene: dict[str, dict] = {}
_sperre = threading.Lock()


class ImportFehler(zf.ZusammenfassenFehler):
    pass


class PlanVeraltetFehler(ImportFehler):
    """Quelle geändert oder Plan abgelaufen: die Vorschau muss neu geladen werden."""


def _jetzt() -> float:
    return time.monotonic()


def _aufraeumen_plaene() -> None:
    with _sperre:
        for pid in list(_plaene):
            if _jetzt() - _plaene[pid]["zeit"] > PLAN_LEBENSDAUER_S:
                del _plaene[pid]


def ablegen(plan: dict, eingabe: dict) -> None:
    _aufraeumen_plaene()
    with _sperre:
        _plaene[plan["id"]] = {"plan": plan, "eingabe": eingabe, "zeit": _jetzt()}


def hole(plan_id: str) -> dict:
    """Plan zu einer ID. Unbekannt oder abgelaufen: PlanVeraltetFehler."""
    _aufraeumen_plaene()
    with _sperre:
        eintrag = _plaene.get(plan_id)
    if eintrag is None:
        raise PlanVeraltetFehler("Vorschau abgelaufen oder unbekannt. Bitte Vorschau neu laden.")
    return eintrag["plan"]


def _eingabe(plan_id: str) -> dict:
    with _sperre:
        return _plaene[plan_id]["eingabe"]


# --- Quelle ---------------------------------------------------------------


def quelle_stand(quellen: list[Path]) -> list[dict]:
    """Name, Größe und mtime aller MP3s der Quellen. Vergleich beim Start."""
    stand = []
    for q in quellen:
        for p in sorted(find_mp3s(Path(q)), key=lambda x: str(x)):
            st = p.stat()
            stand.append({"pfad": str(p), "groesse": st.st_size, "mtime_ns": st.st_mtime_ns})
    return stand


def ist_musik_quelle(quellen: list[Path]) -> bool:
    return any(zf.ist_musik(str(q)) for q in quellen)


def pruefe_quellen(quellen: list[Path], punkt: Callable[[str, int, int, str], None] | None = None) -> dict:
    """Scannt die Quellen und liest Dauern/Bitraten. Ergebnis: Eingabe für baue_plan()."""
    quellen = [Path(q) for q in quellen]
    stand = quelle_stand(quellen)
    if len(quellen) == 1:
        scan = scan_source(quellen[0])
    else:
        scan = scan_multiple_sources(quellen)
    tracks = scan["tracks"]
    if not tracks:
        raise ImportFehler("Keine MP3-Dateien in der Quelle")
    originale = []
    n = len(tracks)
    for i, t in enumerate(tracks, 1):
        if punkt:
            punkt("Prüfen", i, n, t["src_name"])
        a = zf.analysiere(Path(t["src"]))
        originale.append({
            "pfad": t["src"], "name": t["src_name"], "dauer": a.dauer, "cbr": a.cbr,
            "bitrate": a.bitrate, "abtastrate": a.abtastrate, "kanaele": a.kanaele,
            "warnungen": list(a.warnungen),
        })
    return {
        "serie": scan["series"],
        "quellen": [str(q) for q in quellen],
        "musik": ist_musik_quelle(quellen),
        "episoden": scan["episodes"],
        "originale": originale,
        "quelle_stand": stand,
    }


# --- Planung (rein) -------------------------------------------------------


def obergrenze_stuecke(dauer_s: float) -> int:
    """Höchstens so viele Stücke entstehen beim Neuschnitt einer Folge der Länge dauer_s.

    Jeder Schnitt liegt frühestens 180 s nach dem vorherigen (zf.plane_schnitte), also
    gibt es höchstens floor(D / 180) Schnitte.
    """
    return int(math.floor((dauer_s + 0.01) / GRENZE_SCHNITT_S)) + 1


def _format_ok(o: dict) -> bool:
    return o["abtastrate"] == SAMPLE_RATE and o["kanaele"] == 2


def baue_plan(eingabe: dict, *, zusammenfassen: bool, plan_id: str | None = None) -> dict:
    """Plan aus Eingabe (Dauern, Bitraten, Folgen). Liest nichts von der Platte.

    Zusammenfassen gilt nie für Musik. Eine Folge, die nach Zeit zerschnitten ist, bekommt
    eine Obergrenze statt einer festen Stückzahl.
    """
    musik = bool(eingabe["musik"])
    zus = bool(zusammenfassen) and not musik
    originale = eingabe["originale"]
    dauern = [o["dauer"] for o in originale]
    cbr = [o["cbr"] for o in originale]
    folgen_out: list[dict] = []
    warnungen: list[str] = []

    for o in originale:
        for w in o["warnungen"]:
            if w not in ("VBR", "über 5 min"):
                warnungen.append(f"{o['name']}: {w}")

    for ep in sorted(eingabe["episoden"], key=lambda e: e["track_start"]):
        a, b = ep["track_start"], ep["track_end"]
        n_orig = b - a + 1
        dauern_folge = dauern[a - 1:b]
        dauer_folge = sum(dauern_folge)
        zeit = zus and zf.ist_zeitgeschnitten(dauern_folge)
        if zeit:
            ober = obergrenze_stuecke(dauer_folge)
            folge = {
                "title": ep["title"], "track_start": a, "track_end": b, "dauer": dauer_folge,
                "zeitgeschnitten": True, "tracks_vorher": n_orig, "tracks_nachher": ober,
                "obergrenze": True, "gruppen": None,
                "kodierungen_sicher": ober, "kodierungen_offen": 0,
            }
        else:
            lokal = [{"title": ep["title"], "track_start": 1, "track_end": n_orig}]
            plan = zf.plane(lokal, dauern_folge, cbr[a - 1:b], zusammenfassen=zus)
            gruppen = [[q + a - 1 for q in st.quellen] for st in plan.stuecke]
            sicher = 0
            offen = 0
            for g in gruppen:
                if len(g) > 1:
                    sicher += 1
                    continue
                o = originale[g[0] - 1]
                if not o["cbr"] or not _format_ok(o):
                    sicher += 1
                else:
                    offen += 1
            folge = {
                "title": ep["title"], "track_start": a, "track_end": b, "dauer": dauer_folge,
                "zeitgeschnitten": False, "tracks_vorher": n_orig, "tracks_nachher": len(gruppen),
                "obergrenze": False, "gruppen": gruppen,
                "kodierungen_sicher": sicher, "kodierungen_offen": offen,
            }
        if folge["tracks_nachher"] > config.MAX_TRACKS:
            raise ImportFehler(
                f"Folge „{ep['title']}“ hat {folge['tracks_nachher']}"
                f"{' (höchstens)' if folge['obergrenze'] else ''} Tracks, "
                f"das Maximum pro Ordner ist {config.MAX_TRACKS}. Eine Folge passt nicht in einen Ordner."
            )
        folgen_out.append(folge)

    teile = _teile_bilden(folgen_out)
    gesamt_vorher = sum(f["tracks_vorher"] for f in folgen_out)
    gesamt_nachher = sum(f["tracks_nachher"] for f in folgen_out)
    return {
        "id": plan_id or uuid.uuid4().hex[:12],
        "erstellt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "serie": eingabe["serie"],
        "quellen": eingabe["quellen"],
        "musik": musik,
        "zusammenfassen": zus,
        "zusammenfassen_gesperrt": musik,
        "gesamt_vorher": gesamt_vorher,
        "gesamt_nachher": gesamt_nachher,
        "gesamt_obergrenze": any(f["obergrenze"] for f in folgen_out),
        "kodierungen_sicher": sum(f["kodierungen_sicher"] for f in folgen_out),
        "kodierungen_offen": sum(f["kodierungen_offen"] for f in folgen_out),
        "folgen": folgen_out,
        "teile": teile,
        "originale": originale,
        "warnungen": warnungen,
        "quelle_stand": eingabe["quelle_stand"],
    }


def _teile_bilden(folgen: list[dict], limit: int = config.MAX_TRACKS) -> list[dict]:
    """Gruppen aufeinanderfolgender Folgen, je höchstens limit Tracks. Nur an Folgengrenzen."""
    teile: list[dict] = []
    aktuell: list[int] = []
    summe = 0
    for i, f in enumerate(folgen):
        n = f["tracks_nachher"]
        if aktuell and summe + n > limit:
            teile.append(_teil(folgen, aktuell, len(teile) + 1))
            aktuell, summe = [], 0
        aktuell.append(i)
        summe += n
    if aktuell:
        teile.append(_teil(folgen, aktuell, len(teile) + 1))
    return teile


def _teil(folgen: list[dict], idx: list[int], nummer: int) -> dict:
    tracks = sum(folgen[i]["tracks_nachher"] for i in idx)
    return {
        "index": nummer - 1,
        "folgen": idx,
        "tracks": tracks,
        "obergrenze": any(folgen[i]["obergrenze"] for i in idx),
        "von": folgen[idx[0]]["title"],
        "bis": folgen[idx[-1]]["title"],
    }


# --- Optionen, Zielordner ---------------------------------------------------


def neu_mit_optionen(plan_id: str, zusammenfassen: bool) -> dict:
    eingabe = _eingabe(plan_id)
    if eingabe["musik"] and zusammenfassen:
        raise ImportFehler("Musik-Quellen werden nie zusammengefasst.")
    plan = baue_plan(eingabe, zusammenfassen=zusammenfassen, plan_id=plan_id)
    ablegen(plan, eingabe)
    return plan


def track_nummer(name: str) -> int | None:
    m = _RE_NUMMER.match(name)
    return int(m.group(1)) if m else None


def pruefe_ziel(ordner: int, modus: str, tracks: int) -> int:
    """Prüft einen Zielordner für ein Teil mit `tracks` neuen Tracks. Liefert die Zahl vorhandener Tracks.

    modus: "ersetzen" oder "anhaengen". Ersetzen braucht nur das Limit, Anhängen auch eine
    lückenlose Nummerierung und eine .import.json.
    """
    if modus not in ("ersetzen", "anhaengen"):
        raise ImportFehler(f"Unbekannter Modus {modus!r}")
    if tracks > config.MAX_TRACKS:
        raise ImportFehler(f"Ordner {ordner:02d}: {tracks} Tracks, das Maximum ist {config.MAX_TRACKS}.")
    dest = config.DEST_DIR / f"{ordner:02d}"
    vorhanden = zf.mp3_dateien(dest) if dest.is_dir() else []
    n_alt = len(vorhanden)
    if modus == "anhaengen" and n_alt > 0:
        if not (dest / ".import.json").exists():
            raise ImportFehler(
                f"Ordner {ordner:02d} hat Tracks, aber keine .import.json. Anhängen ist nicht möglich.")
        nummern = [track_nummer(p.name) for p in vorhanden]
        if sorted(nummern) != list(range(1, n_alt + 1)):
            raise ImportFehler(
                f"Ordner {ordner:02d}: Nummerierung hat Lücken oder ist fremd. Anhängen abgelehnt.")
        try:
            zf.pruefe_zuordnung(zf.lies_import_json(dest), n_alt)
        except zf.ZusammenfassenFehler as e:
            raise ImportFehler(
                f"Ordner {ordner:02d}: Folgen und Tracknummern passen nicht zusammen ({e}). "
                "Anhängen abgelehnt.") from e
        if n_alt + tracks > config.MAX_TRACKS:
            raise ImportFehler(
                f"Ordner {ordner:02d} hat {n_alt} Tracks, mit {tracks} neuen wären es "
                f"{n_alt + tracks}. Das Maximum ist {config.MAX_TRACKS}.")
    return n_alt


def freie_ordner() -> list[int]:
    """Ordner 1–99 ohne MP3. Leere Ordner zählen als frei."""
    frei = []
    for n in range(1, 100):
        d = config.DEST_DIR / f"{n:02d}"
        if not d.is_dir() or not zf.mp3_dateien(d):
            frei.append(n)
    return frei


def vorschlag_zusammenhaengend(anzahl: int, frei: list[int]) -> list[int]:
    """Erster zusammenhängender Block freier Ordner mit `anzahl` Nummern. Sonst leer."""
    if anzahl <= 0:
        return []
    lauf: list[int] = []
    for n in frei:
        if lauf and n != lauf[-1] + 1:
            lauf = []
        lauf.append(n)
        if len(lauf) == anzahl:
            return lauf
    return []


def pruefe_teile_auswahl(plan: dict, auswahl: list[dict]) -> list[dict]:
    """Prüft die Zuordnung Teil → Ordner/Modus. Liefert die bereinigte Liste."""
    teile = plan["teile"]
    if len(auswahl) != len(teile):
        raise ImportFehler(f"{len(teile)} Teile, aber {len(auswahl)} Zielordner angegeben.")
    belegt: set[int] = set()
    ergebnis = []
    for teil in teile:
        eintrag = next((a for a in auswahl if a.get("index") == teil["index"]), None)
        if eintrag is None:
            raise ImportFehler(f"Teil {teil['index'] + 1}: kein Zielordner angegeben.")
        ordner = eintrag.get("ordner")
        if not isinstance(ordner, int) or not 1 <= ordner <= 99:
            raise ImportFehler(f"Teil {teil['index'] + 1}: Ordnernummer muss zwischen 1 und 99 liegen.")
        if ordner in belegt:
            raise ImportFehler(f"Ordner {ordner:02d} ist zweimal gewählt.")
        belegt.add(ordner)
        modus = eintrag.get("modus", "ersetzen")
        n_alt = pruefe_ziel(ordner, modus, teil["tracks"])
        ergebnis.append({"index": teil["index"], "ordner": ordner, "modus": modus, "alt": n_alt})
    return ergebnis


def plan_vorschau_json(plan: dict) -> dict:
    """Vorschau für @designer und die Oberfläche (ohne Serverpfade)."""
    frei = freie_ordner()
    return {
        "plan_id": plan["id"],
        "serie": plan["serie"],
        "musik": plan["musik"],
        "zusammenfassen": plan["zusammenfassen"],
        "zusammenfassen_gesperrt": plan["zusammenfassen_gesperrt"],
        "gesamt_vorher": plan["gesamt_vorher"],
        "gesamt_nachher": plan["gesamt_nachher"],
        "gesamt_obergrenze": plan["gesamt_obergrenze"],
        "kodierungen_sicher": plan["kodierungen_sicher"],
        "kodierungen_offen": plan["kodierungen_offen"],
        "folgen": [
            {"nummer": i + 1, "title": f["title"], "tracks_vorher": f["tracks_vorher"],
             "tracks_nachher": f["tracks_nachher"], "obergrenze": f["obergrenze"],
             "zeitgeschnitten": f["zeitgeschnitten"],
             # Zeitgeschnittene Folgen: Stücke stehen erst beim Import fest
             "titel": [track_titel(Path(plan["originale"][g[0] - 1]["name"]).stem) for g in f["gruppen"] or []]}
            for i, f in enumerate(plan["folgen"])
        ],
        "teile": [
            {"index": t["index"], "folgen": [i + 1 for i in t["folgen"]], "tracks": t["tracks"],
             "obergrenze": t["obergrenze"], "von": t["von"], "bis": t["bis"]}
            for t in plan["teile"]
        ],
        "warnungen": plan["warnungen"],
        "frei": frei,
        "vorschlag": vorschlag_zusammenhaengend(len(plan["teile"]), frei),
    }
