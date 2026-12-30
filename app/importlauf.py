"""Import ausführen: Verbinden, Lautstärke messen, Schreiben je Teil über den sicheren Ordnertausch.

Gemeinsame Bausteine mit dem Bestandsumbau (app/neubau.py): nahtlos.decode_folge, lautheit,
stuecke (Stück-Regeln). Der Zielordner wird nie vorher gelöscht: Neubau in .umbau/NN,
Tausch über zusammenfassen.tausche_ordner. Bei Fehler oder Abbruch bleibt der alte Ordner.
"""

from __future__ import annotations

import json
import os
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from . import config
from . import lautheit as lh
from . import nahtlos as nl
from . import stuecke as stk
from . import zusammenfassen as zf
from . import importplan as ip
from .importplan import ImportFehler, PlanVeraltetFehler, quelle_stand
from .scanner import build_dest_name, track_titel

Punkt = Callable[[str, int, int, str], None]
BYTES_PRO_SEKUNDE = 44_100 * 4  # s16le, Stereo
PUFFER_BYTES = 256 * 1024 * 1024
LUFS_UNTERGRENZE = -70.0


def _mount_typ(pfad: Path) -> str | None:
    """Dateisystemtyp des Mountpunkts, der den Pfad enthält (aus /proc/mounts)."""
    ziel = str(Path(pfad).resolve())
    bester, typ = "", None
    try:
        zeilen = Path("/proc/mounts").read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for zeile in zeilen:
        teile = zeile.split()
        if len(teile) < 3:
            continue
        punkt, fstyp = teile[1].replace("\\040", " "), teile[2]
        if (ziel == punkt or ziel.startswith(punkt.rstrip("/") + "/")) and len(punkt) > len(bester):
            bester, typ = punkt, fstyp
    return typ


def pruefe_arbeitsverzeichnis(arbeit: Path, benoetigt: int) -> None:
    """Arbeitsverzeichnis darf kein tmpfs sein und braucht genug freien Platz."""
    arbeit.mkdir(parents=True, exist_ok=True)
    if _mount_typ(arbeit) == "tmpfs":
        raise ImportFehler(
            "Das Arbeitsverzeichnis liegt im RAM (tmpfs). Bitte IMPORT_ARBEIT auf ein Laufwerk legen."
        )
    frei = shutil.disk_usage(arbeit).free
    if frei < benoetigt:
        raise ImportFehler(
            f"Zu wenig Platz im Arbeitsverzeichnis: {frei // (1024 * 1024)} MB frei, "
            f"{benoetigt // (1024 * 1024)} MB nötig."
        )


def benoetigter_platz(plan: dict) -> int:
    """Obergrenze für das dekodierte PCM aller Folgen plus Puffer."""
    sekunden = sum(o["dauer"] for o in plan["originale"])
    return int(sekunden * BYTES_PRO_SEKUNDE * 1.1) + PUFFER_BYTES


def aufraeumen(arbeit: Path | None = None) -> None:
    """Start der App: Arbeitsreste entfernen und halbe Tausche zurückrollen."""
    arbeit = Path(arbeit or config.IMPORT_ARBEIT)
    if arbeit.is_dir():
        for p in arbeit.glob("lauf-*"):
            shutil.rmtree(p, ignore_errors=True)
    for n in range(1, 100):
        ordner = config.DEST_DIR / f"{n:02d}"
        neu, alt = zf.umbau_pfade(ordner)
        if neu.exists() or alt.exists():
            try:
                zf.wiederherstellen(ordner)
            except OSError:
                pass  # bleibt liegen, wird vom Lauf mit Fehlermeldung gemeldet


def pruefe_start(plan_id: str, auswahl: list[dict]) -> tuple[dict, list[dict]]:
    """Vor dem Start: Plan vorhanden, Quelle unverändert, Zielordner passen."""
    plan = ip.hole(plan_id)
    aktuell = quelle_stand([Path(q) for q in plan["quellen"]])
    if aktuell != plan["quelle_stand"]:
        raise PlanVeraltetFehler("Die Quelle hat sich seit der Vorschau geändert. Bitte Vorschau neu laden.")
    return plan, ip.pruefe_teile_auswahl(plan, auswahl)


def fuehre_aus(plan: dict, auswahl: list[dict], punkt: Punkt | None = None) -> dict:
    """Führt den Import für alle Teile aus. Bricht bei Fehler ab; fertige Teile bleiben."""
    arbeit_root = Path(config.IMPORT_ARBEIT)
    pruefe_arbeitsverzeichnis(arbeit_root, benoetigter_platz(plan))
    arbeit = arbeit_root / f"lauf-{uuid.uuid4().hex[:8]}"
    arbeit.mkdir()
    zf.abbruch_zuruecksetzen()
    try:
        messung = _messe(plan, arbeit, punkt)
        teile = []
        for w in auswahl:
            teile.append(_schreibe_teil(plan, plan["teile"][w["index"]], w, messung, arbeit, punkt))
        return {"serie": plan["serie"], "teile": teile,
                "warnungen": plan["warnungen"] + [x for t in teile for x in t["warnungen"]]}
    finally:
        shutil.rmtree(arbeit, ignore_errors=True)


def _album(plan: dict) -> bool:
    """Lautheit je Auswahl (ein Wert) bei Musik oder nur einer Folge, sonst je Folge."""
    return plan["musik"] or len(plan["folgen"]) == 1


def _messe(plan: dict, arbeit: Path, punkt: Punkt | None) -> dict:
    """Folge für Folge dekodieren und messen. Liefert {folge_index: {lufs, tp, stufen}}."""
    folgen = plan["folgen"]
    n = len(folgen)
    album = _album(plan)
    albumpcm = arbeit / "album.pcm"
    if album:
        albumpcm.touch()
    gemessen: dict[int, tuple[float, float]] = {}
    for fi, f in enumerate(folgen):
        if punkt:
            punkt("Verbinden", fi + 1, n, f["title"])
        pcm = arbeit / f"folge-{fi:03d}.pcm"
        fp = nl.decode_folge(_originale(plan, f), pcm, arbeit)
        try:
            if album:
                with open(albumpcm, "ab") as out, open(fp.pcm, "rb") as src:
                    shutil.copyfileobj(src, out)
            else:
                if punkt:
                    punkt("Lautstärke messen", fi + 1, n, f["title"])
                gemessen[fi] = lh.messe(fp.pcm)
        finally:
            fp.pcm.unlink(missing_ok=True)
    if album:
        if punkt:
            punkt("Lautstärke messen", n, n, plan["serie"])
        try:
            lufs_tp = lh.messe(albumpcm)
        finally:
            albumpcm.unlink(missing_ok=True)
        gemessen = {fi: lufs_tp for fi in range(n)}

    ergebnis = {}
    for fi in range(n):
        lufs, tp = gemessen[fi]
        stufen = 0 if lufs < LUFS_UNTERGRENZE else lh.stufen_fuer(lufs)
        ergebnis[fi] = {"lufs": lufs, "tp": tp, "stufen": stufen}
    return ergebnis


def _originale(plan: dict, f: dict) -> list[Path]:
    return [Path(o["pfad"]) for o in plan["originale"][f["track_start"] - 1:f["track_end"]]]


def _bereich(grenzen: list[int], lokal: list[int]) -> tuple[int, int]:
    """Sample-Bereich einer Gruppe lokaler 0-basierter Originalindizes."""
    start = grenzen[lokal[0] - 1] if lokal[0] > 0 else 0
    return start, grenzen[lokal[-1]]


def _stuecke_folge(plan: dict, f: dict, messung: dict, pcm: Path, arbeit: Path) -> tuple[list[dict], list[str]]:
    """Stücke einer Folge mit Aktion. Dekodiert nur, wenn ein Stück die PCM braucht."""
    originale = plan["originale"][f["track_start"] - 1:f["track_end"]]
    stufen = messung["stufen"]
    orig_pfade = _originale(plan, f)
    warnungen: list[str] = []

    if f["zeitgeschnitten"]:
        fp = nl.decode_folge(orig_pfade, pcm, arbeit)
        warnungen += fp.warnungen
        bereiche = stk.gruppen_bereiche(len(orig_pfade), [o["dauer"] for o in originale], fp.grenzen,
                                        False, True, fp.pcm, arbeit)
        stuecke = [{"aktion": "kodieren", "stufen": stufen, "start": b["start"], "ende": b["ende"],
                    "quelle": None, "titel": track_titel(orig_pfade[b["orig"]].stem)} for b in bereiche]
        return stuecke, warnungen

    stuecke = []
    fuer_pcm = []  # (stueck, lokale Gruppe) für Stücke mit Bereich aus der PCM
    for g in f["gruppen"]:
        lokal = [q - f["track_start"] for q in g]
        if len(g) == 1:
            o = originale[lokal[0]]
            quelle = orig_pfade[lokal[0]]
            aktion = stk.aktion_einzel(o["cbr"], stufen, quelle,
                                       format_ok=(o["abtastrate"] == zf.ZIEL_ABTASTRATE and o["kanaele"] == 2))
            eintrag = {"aktion": aktion, "stufen": stufen, "quelle": quelle,
                       "titel": track_titel(quelle.stem), "start": None, "ende": None}
        else:
            eintrag = {"aktion": "kodieren", "stufen": stufen, "quelle": None,
                       "titel": track_titel(orig_pfade[lokal[0]].stem), "start": None, "ende": None}
        stuecke.append(eintrag)
        fuer_pcm.append((eintrag, lokal))

    if stk.braucht_pcm(stuecke) or any(len(g) > 1 for g in f["gruppen"]):
        fp = nl.decode_folge(orig_pfade, pcm, arbeit)
        warnungen += fp.warnungen
        for eintrag, lokal in fuer_pcm:
            eintrag["start"], eintrag["ende"] = _bereich(fp.grenzen, lokal)
    return stuecke, warnungen


def _schreibe_teil(plan: dict, teil: dict, wahl: dict, messung: dict, arbeit: Path,
                   punkt: Punkt | None) -> dict:
    nummer = wahl["ordner"]
    modus = wahl["modus"]
    n_alt = wahl["alt"] if modus == "anhaengen" else 0
    ordner = config.DEST_DIR / f"{nummer:02d}"
    erstellt = not ordner.is_dir()
    if erstellt:
        ordner.mkdir(parents=True)
    zaehler_start = n_alt
    stand = zf.dateien_stand(ordner)
    gesamt_stuecke = sum(plan["folgen"][fi]["tracks_nachher"] for fi in teil["folgen"])
    nz = len(plan["folgen"])
    warnungen: list[str] = []
    kodiert_summe = [0]
    neue_folgen: list[dict] = []
    zaehler = [zaehler_start]
    namen: list[str] = []

    def bauen(neu: Path) -> dict:
        neu.parent.mkdir(exist_ok=True)
        neu.mkdir()
        shutil.copymode(ordner, neu)
        zf._uebertrage_eigentuemer(ordner, neu)
        alt_daten = zf.lies_import_json(ordner) if (ordner / ".import.json").exists() else {}
        if modus == "anhaengen" and n_alt:
            vorhanden = zf.mp3_dateien(ordner)
            namen.extend(zf.track_titel_liste(vorhanden, alt_daten))
            for nr, p in enumerate(vorhanden, 1):
                os.link(p, neu / build_dest_name(nr))  # Inhalt bleibt bitgleich, alte Namen werden kurz
        zf._uebernimm_fremd(ordner, neu)
        for fi in teil["folgen"]:
            f = plan["folgen"][fi]
            if zf.abbruch_angefordert():
                raise zf.AbbruchFehler("Abbruch angefordert")
            if punkt:
                punkt("Schreiben", fi + 1, nz, f["title"])
            pcm = arbeit / f"schreib-{fi:03d}.pcm"
            try:
                stuecke, w = _stuecke_folge(plan, f, messung[fi], pcm, arbeit)
                warnungen.extend(w)
                start_folge = zaehler[0] + 1
                for st in stuecke:
                    zaehler[0] += 1
                    ziel = neu / build_dest_name(zaehler[0])
                    quelle = st["quelle"]
                    if stk.schreibe_stueck(st, pcm if pcm.exists() else None, quelle, ziel):
                        kodiert_summe[0] += 1
                    namen.append(st["titel"])
                    if zaehler[0] > config.MAX_TRACKS:
                        raise ImportFehler(f"Ordner {nummer:02d}: mehr als {config.MAX_TRACKS} Tracks.")
                neue_folgen.append({"title": f["title"], "track_start": start_folge,
                                    "track_end": zaehler[0]})
            finally:
                pcm.unlink(missing_ok=True)
        _schreibe_ij(ordner, neu, alt_daten, plan, neue_folgen, namen, modus, n_alt)
        os.sync()
        return {"ordner": ordner.name, "tracks_nachher": zaehler[0]}

    try:
        zf.tausche_ordner(ordner, bauen, stand=stand)
    except BaseException:
        if erstellt:
            try:
                ordner.rmdir()  # nur wenn leer; belegte Ordner bleiben unangetastet
            except OSError:
                pass
        raise
    return {"ordner": nummer, "modus": modus, "tracks_nachher": zaehler[0],
            "neu": zaehler[0] - n_alt, "kodiert": kodiert_summe[0],
            "folgen": [f["title"] for f in neue_folgen], "warnungen": warnungen}


def _schreibe_ij(ordner: Path, neu: Path, alt_daten: dict, plan: dict, neue_folgen: list[dict],
                 namen: list[str], modus: str, n_alt: int) -> None:
    """.import.json des Neubaus. Zusatzfelder bleiben erhalten."""
    daten = dict(alt_daten)
    if modus == "anhaengen" and n_alt:
        alte = alt_daten.get("episodes") or []
        daten["episodes"] = list(alte) + neue_folgen
    else:
        daten["series"] = plan["serie"]
        daten["source_path"] = "; ".join(plan["quellen"])
        daten["episodes"] = neue_folgen
    daten["total_tracks"] = len(namen)
    daten["track_names"] = namen
    daten["imported_at"] = datetime.now(timezone.utc).isoformat()
    ij = neu / ".import.json"
    ij.write_text(json.dumps(daten, indent=2, ensure_ascii=False), encoding="utf-8")
    alt_ij = ordner / ".import.json"
    if alt_ij.exists():
        shutil.copymode(alt_ij, ij)
        zf._uebertrage_eigentuemer(alt_ij, ij)
