#!/usr/bin/env python3
"""Bestand umbauen: kurze Tracks in den SD-Ordnern zu Stücken bis 5 min zusammenfassen.

liste    Plan erstellen. DEST wird nicht verändert.
           bestand_umbauen.py liste --dest D --plan P.json --markdown M.md
umbauen  P.json ausführen. Fortsetzbar, Sperre gegen zweiten Lauf.
           bestand_umbauen.py umbauen --dest D --plan P.json [--nur 45,46]
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import re
import shutil
import signal
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import neubau as nb  # noqa: E402
from app import zusammenfassen as zf  # noqa: E402

ANALYSE_PARALLEL = 3
KODIER_PARALLEL = 2
RESERVE_BYTES = 1024**3
BYTES_PRO_SEKUNDE = 192_000 // 8  # Ausgabe mit 192 kbit/s, grobe Platzschätzung
EXIT_FEHLER = 1
EXIT_BENUTZUNG = 2
EXIT_ABBRUCH = 130


def _ordner(dest: Path):
    for n in range(1, 100):
        pfad = dest / f"{n:02d}"
        if pfad.is_dir():
            yield n, pfad


def _album_konflikte(folgen: list, analysen: list[zf.Analyse]) -> list[str]:
    """Folgen, deren Tracks verschiedene Album-Tags haben (Zuordnung prüfen)."""
    konflikte = []
    for f in folgen:
        albums = {a.album for a in analysen[f["track_start"] - 1:f["track_end"]] if a.album}
        if len(albums) > 1:
            konflikte.append(f["title"])
    return konflikte


def _warnungen(pfad: Path, analysen: list[zf.Analyse], konflikte: list[str]) -> list[str]:
    zaehler = Counter(w for a in analysen for w in a.warnungen)
    hinweise = [f"{w}: {n} Tracks" for w, n in zaehler.items()]
    for titel in konflikte:
        hinweise.append(f"zwei Album-Tags in Folge „{titel}“, PRÜFEN")
    for p in sorted(pfad.iterdir(), key=lambda x: x.name):
        if p.is_file() and p.suffix != ".mp3" and p.name != ".import.json":
            hinweise.append(f"Fremddatei (bleibt erhalten): {p.name}")
    return hinweise


def _eintrag(n: int, pfad: Path, ij: dict, folgen: list, mp3s: list[Path],
             analysen: list[zf.Analyse], plan: zf.Plan | None, fehler: str | None,
             zusammen: bool, mehrfolge: bool, musik: bool) -> dict:
    konflikte = _album_konflikte(folgen, analysen)
    stuecke = plan.stuecke if plan else []
    kodier_sek = sum(st.dauer for st in stuecke if st.aktion == "kodieren")
    return {
        "nummer": n,
        "serie": str(ij.get("series", "")),
        "quelle": str(ij.get("source_path", "")),
        "mehrfolge": mehrfolge,
        "musik": musik,
        "zusammenfassen": zusammen,
        "aendert": bool(plan) and (len(stuecke) != len(mp3s) or kodier_sek > 0),
        "tracks_vorher": len(mp3s),
        "tracks_nachher": len(stuecke),
        "folgen_alt": [{"title": f.get("title", ""), "track_start": f["track_start"],
                        "track_end": f["track_end"]} for f in folgen],
        "folgen": plan.folgen if plan else [],
        "stuecke": [{"nummer": st.nummer, "quellen": list(st.quellen), "aktion": st.aktion,
                     "dauer": round(st.dauer, 3)} for st in stuecke],
        "kodier_sekunden": round(kodier_sek, 3),
        "vbr_tracks": sum(1 for a in analysen if not a.cbr),
        "stand": zf.dateien_stand(pfad),
        "album_konflikte": konflikte,
        "warnungen": _warnungen(pfad, analysen, konflikte),
        "fehler": fehler,
    }


def plane_bestand(dest: Path) -> dict:
    """Liest alle Ordner und baut den Plan. Ändert nichts an DEST."""
    ordner, ausgelassen, erledigt = [], [], []
    with ThreadPoolExecutor(max_workers=ANALYSE_PARALLEL) as pool:
        for n, pfad in _ordner(dest):
            if not (pfad / ".import.json").is_file():
                continue
            try:
                ij = zf.lies_import_json(pfad)
            except zf.ZusammenfassenFehler as e:
                ausgelassen.append({"nummer": n, "grund": str(e)})
                continue
            if ij.get(zf.MERKER) == 1:
                erledigt.append(n)
                continue
            folgen = ij.get("episodes")
            if not isinstance(folgen, list) or not folgen:
                ausgelassen.append({"nummer": n, "grund": "keine Folgen"})
                continue
            mp3s = zf.mp3_dateien(pfad)
            if not mp3s:
                continue

            quelle = str(ij.get("source_path", ""))
            musik = zf.ist_musik(quelle)
            mehrfolge = len(folgen) > 1
            try:
                analysen = list(pool.map(zf.analysiere, mp3s))
            except zf.ZusammenfassenFehler as e:
                ordner.append(_eintrag(n, pfad, ij, folgen, mp3s, [], None, f"Analyse: {e}",
                                       False, mehrfolge, musik))
                continue

            vbr = any(not a.cbr for a in analysen)
            if not mehrfolge and (musik or not vbr):
                grund = "Musik" if musik else "einzelne Folge ohne VBR"
                ausgelassen.append({"nummer": n, "grund": grund})
                continue

            zusammen = mehrfolge and not musik
            try:
                plan = zf.plane(folgen, [a.dauer for a in analysen], [a.cbr for a in analysen],
                                zusammenfassen=zusammen)
                fehler = None
            except zf.PlanFehler as e:
                plan, fehler = None, str(e)
            ordner.append(_eintrag(n, pfad, ij, folgen, mp3s, analysen, plan, fehler,
                                   zusammen, mehrfolge, musik))
    return {
        "erstellt": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dest": str(dest.resolve()),
        "ordner": ordner,
        "ausgelassen": ausgelassen,
        "bereits_umgebaut": erledigt,
    }


def _summen(plan: dict) -> dict:
    mf = [e for e in plan["ordner"] if e["mehrfolge"] and not e["fehler"]]
    einzel = [e for e in plan["ordner"] if not e["mehrfolge"] and not e["fehler"]]
    mf_stuecke = [st for e in mf for st in e["stuecke"]]
    return {
        "ordner_mf": len(mf),
        "folgen_mf": sum(len(e["folgen_alt"]) for e in mf),
        "vorher_mf": sum(e["tracks_vorher"] for e in mf),
        "nachher_mf": sum(e["tracks_nachher"] for e in mf),
        "zusammen_stuecke": sum(1 for st in mf_stuecke if len(st["quellen"]) > 1),
        "zusammen_tracks": sum(len(st["quellen"]) for st in mf_stuecke if len(st["quellen"]) > 1),
        "vbr_einzeln": sum(1 for st in mf_stuecke if len(st["quellen"]) == 1 and st["aktion"] == "kodieren"),
        "uebernommen": sum(1 for st in mf_stuecke if st["aktion"] == "uebernehmen"),
        "stunden": sum(st["dauer"] for st in mf_stuecke if st["aktion"] == "kodieren") / 3600,
        "ordner_einzel": len(einzel),
        "vbr_einzel": sum(sum(1 for st in e["stuecke"] if st["aktion"] == "kodieren") for e in einzel),
        "einzel_aendern": sum(1 for e in einzel if e["aendert"]),
        "stunden_alle": sum(e["kodier_sekunden"] for e in plan["ordner"] if not e["fehler"]) / 3600,
        "fehler": [e for e in plan["ordner"] if e["fehler"]],
    }


def schreibe_markdown(plan: dict, plan_pfad: Path, md_pfad: Path) -> None:
    s = _summen(plan)
    zeilen = [
        "# Bestand umbauen: Von–bis-Liste",
        "",
        f"Stand: {plan['erstellt']} (UTC). Ziel: `{plan['dest']}`. Plan: `{plan_pfad}`.",
        "`liste` hat nichts verändert.",
        "",
        "## Summen (Mehrfolgen-Ordner)",
        "",
        "| Kennzahl | Wert |",
        "|---|---|",
        f"| Ordner | {s['ordner_mf']} |",
        f"| Folgen | {s['folgen_mf']} |",
        f"| Tracks vorher | {s['vorher_mf']} |",
        f"| Tracks nachher | {s['nachher_mf']} |",
        f"| Zusammengefügte Stücke | {s['zusammen_stuecke']} (aus {s['zusammen_tracks']} Tracks) |",
        f"| Einzelne VBR-Tracks neu kodiert | {s['vbr_einzeln']} |",
        f"| Unverändert übernommen | {s['uebernommen']} |",
        f"| Stunden zu kodieren | {s['stunden']:.2f} |",
        "",
        "## Einzelordner mit VBR (ohne Zusammenfassen)",
        "",
        f"{s['einzel_aendern']} Ordner, {s['vbr_einzel']} Tracks neu kodiert. "
        f"Stunden insgesamt zu kodieren (alle Ordner): {s['stunden_alle']:.2f}.",
        "",
        "## Ordner",
        "",
        "| Nr. | Serie | Folgen | Tracks vorher | Tracks nachher | Hinweis |",
        "|---|---|---|---|---|---|",
    ]
    for e in plan["ordner"]:
        hinweis = "FEHLER: " + e["fehler"] if e["fehler"] else ("" if e["aendert"] else "ohne Änderung")
        if not e["mehrfolge"] and not e["fehler"] and e["aendert"]:
            hinweis = "nur VBR"
        zeilen.append(
            f"| {e['nummer']:02d} | {e['serie']} | {len(e['folgen_alt'])} | "
            f"{e['tracks_vorher']} | {e['tracks_nachher']} | {hinweis} |"
        )

    zeilen += [
        "",
        "## Folgen",
        "",
        "| Ordner | Folge | Von–bis alt | Von–bis neu | Tracks vorher → nachher | Hinweis |",
        "|---|---|---|---|---|---|",
    ]
    karten = []
    for e in plan["ordner"]:
        if e["fehler"] or not e["aendert"]:
            continue
        geaendert = False
        for alt, neu in zip(e["folgen_alt"], e["folgen"]):
            if (alt["track_start"], alt["track_end"]) != (neu["track_start"], neu["track_end"]):
                geaendert = True
            vorher = alt["track_end"] - alt["track_start"] + 1
            nachher = sum(1 for st in e["stuecke"]
                          if neu["track_start"] <= st["nummer"] <= neu["track_end"])
            hinweis = "PRÜFEN: zwei Album-Tags" if alt["title"] in e["album_konflikte"] else ""
            zeilen.append(
                f"| {e['nummer']:02d} | {alt['title']} | {alt['track_start']}–{alt['track_end']} | "
                f"{neu['track_start']}–{neu['track_end']} | {vorher} → {nachher} | {hinweis} |"
            )
        if geaendert:
            karten.append(e)

    # Eine Karte je Hörspiel: Ordner mit gleichem Seriennamen zählen als eine Serie
    def _serien(eintraege):
        gruppen: dict[str, list[int]] = {}
        for e in eintraege:
            gruppen.setdefault(e["serie"], []).append(e["nummer"])
        return gruppen

    karten_serien = _serien(karten)
    zeilen += ["", "## Karten neu schreiben (je Serie)", ""]
    if karten_serien:
        zeilen += [f"- {s} (Ordner {', '.join(f'{n:02d}' for n in nr)})" for s, nr in karten_serien.items()]
    else:
        zeilen.append("keine")
    zeilen += ["", f"Anzahl Serien: {len(karten_serien)} (Grenze: höchstens 23)", "",
               "## Übrige Mehrfolgen-Serien", ""]
    rest = [e for e in plan["ordner"] if e["mehrfolge"] and e["serie"] not in karten_serien and not e["fehler"]]
    rest_serien = _serien(rest)
    zeilen += [f"- {s} (Ordner {', '.join(f'{n:02d}' for n in nr)})" for s, nr in rest_serien.items()] or ["keine"]

    zeilen += ["", "## Warnungen je Ordner", ""]
    warn = [e for e in plan["ordner"] if e["warnungen"] or e["fehler"]]
    for e in warn:
        teile = ([f"FEHLER: {e['fehler']}"] if e["fehler"] else []) + e["warnungen"]
        zeilen.append(f"- {e['nummer']:02d} {e['serie']}: " + "; ".join(teile))
    if not warn:
        zeilen.append("keine")

    zeilen += ["", "## Ausgelassen", ""]
    gruende = Counter(a["grund"] for a in plan["ausgelassen"])
    zeilen += [f"- {g}: {n}" for g, n in gruende.items()] or ["keine"]
    zeilen += ["", f"Bereits mit Merker umgebaut (übersprungen): {len(plan['bereits_umgebaut'])}", ""]
    md_pfad.write_text("\n".join(zeilen), encoding="utf-8")


def cmd_liste(args) -> int:
    dest = Path(args.dest)
    if not dest.is_dir():
        print(f"Ziel fehlt: {dest}", file=sys.stderr)
        return EXIT_BENUTZUNG
    plan = plane_bestand(dest)
    Path(args.plan).write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")
    schreibe_markdown(plan, Path(args.plan), Path(args.markdown))
    s = _summen(plan)
    print(f"Ordner {s['ordner_mf']}, Folgen {s['folgen_mf']}, Tracks {s['vorher_mf']} → {s['nachher_mf']}")
    print(f"Plan: {args.plan}  Liste: {args.markdown}")
    return 0


def _pruefe_werkzeuge() -> None:
    for werkzeug in ("ffmpeg", "ffprobe", "nice"):
        if shutil.which(werkzeug) is None:
            raise SystemExit(f"{werkzeug} fehlt")
    enc = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True)
    if "libmp3lame" not in enc.stdout:
        raise SystemExit("ffmpeg ohne libmp3lame")


def _erwartet_bytes(eintrag: dict) -> int:
    return int(eintrag["kodier_sekunden"] * BYTES_PRO_SEKUNDE)


def cmd_umbauen(args) -> int:
    dest = Path(args.dest)
    plan_pfad = Path(args.plan)
    if not dest.is_dir():
        print(f"Ziel fehlt: {dest}", file=sys.stderr)
        return EXIT_BENUTZUNG
    plan = json.loads(plan_pfad.read_text(encoding="utf-8"))
    if plan["dest"] != str(dest.resolve()):
        print(f"Plan gehört zu {plan['dest']}, nicht zu {dest.resolve()}", file=sys.stderr)
        return EXIT_BENUTZUNG
    nur = {int(x) for x in args.nur.split(",") if x.strip()} if args.nur else None

    lock = open(f"{plan_pfad}.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("Ein Lauf ist bereits aktiv (Sperre belegt).", file=sys.stderr)
        return EXIT_BENUTZUNG

    _pruefe_werkzeuge()

    def _signal(nr, _rahmen):
        print(f"\nSignal {nr}: Abbruch, laufende Kodierung wird beendet.", flush=True)
        zf.abbrechen()

    signal.signal(signal.SIGINT, _signal)
    signal.signal(signal.SIGTERM, _signal)

    # Wiederanlauf: halb getauschte Ordner zuerst in einen sauberen Zustand bringen
    for n in range(1, 100):
        zf.wiederherstellen(dest / f"{n:02d}")

    alle = [e for e in plan["ordner"] if e["aendert"] and not e["fehler"]]
    if nur is not None:
        unbekannt = nur - {e["nummer"] for e in alle}
        if unbekannt:
            print(f"Nicht im Plan oder ohne Änderung: {sorted(unbekannt)}", file=sys.stderr)
        alle = [e for e in alle if e["nummer"] in nur]

    bedarf = sum(_erwartet_bytes(e) for e in alle)
    frei = shutil.disk_usage(dest).free
    if frei < bedarf + RESERVE_BYTES:
        print(f"Zu wenig Platz: frei {frei / 1e9:.1f} GB, nötig ca. {bedarf / 1e9:.1f} GB + Reserve",
              file=sys.stderr)
        return EXIT_BENUTZUNG

    print(f"{len(alle)} Ordner, ca. {bedarf / 1e9:.1f} GB neu, frei {frei / 1e9:.1f} GB", flush=True)
    ok, fehler, uebersprungen = [], [], []
    abgebrochen = False
    gesamt_start = time.monotonic()
    for i, e in enumerate(alle, 1):
        if zf.abbruch_angefordert():
            abgebrochen = True
            break
        nr = e["nummer"]
        pfad = dest / f"{nr:02d}"
        if zf.bestandslauf_erledigt(pfad):
            uebersprungen.append(nr)
            print(f"[{i}/{len(alle)}] Ordner {nr:02d}: bereits umgebaut, übersprungen", flush=True)
            continue
        stuecke = [zf.Stueck(nummer=s["nummer"], quellen=tuple(s["quellen"]),
                             aktion=s["aktion"], dauer=s["dauer"]) for s in e["stuecke"]]
        start = time.monotonic()
        try:
            erg = zf.umbau_ordner(pfad, stuecke, e["folgen"], stand=e["stand"],
                                  zusatz={zf.MERKER: 1}, parallel=KODIER_PARALLEL)
        except zf.AbbruchFehler:
            abgebrochen = True
            print(f"[{i}/{len(alle)}] Ordner {nr:02d}: abgebrochen, Ordner bleibt unverändert", flush=True)
            break
        except Exception as ex:  # noqa: BLE001  – ein Ordner darf den Lauf nicht stoppen
            fehler.append((nr, f"{type(ex).__name__}: {ex}"))
            print(f"[{i}/{len(alle)}] Ordner {nr:02d}: FEHLER, Ordner bleibt alt: {ex}", flush=True)
            continue
        ok.append(erg)
        dauer = time.monotonic() - start
        print(f"[{i}/{len(alle)}] Ordner {nr:02d} {e['serie']}: "
              f"{erg['tracks_vorher']} → {erg['tracks_nachher']} Tracks, "
              f"{erg['kodiert']} kodiert, {dauer:.0f} s", flush=True)
        for w in erg["warnungen"]:
            print(f"    Warnung: {w}", flush=True)

    umbau_dir = dest / zf.UMBAU_DIR
    if umbau_dir.is_dir():
        try:
            umbau_dir.rmdir()
        except OSError:
            print(f"{umbau_dir} nicht leer, bitte prüfen", file=sys.stderr)

    print(f"\nZusammenfassung: fertig {len(ok)}, übersprungen {len(uebersprungen)}, "
          f"Fehler {len(fehler)}, Laufzeit {(time.monotonic() - gesamt_start) / 60:.1f} min")
    for nr, text in fehler:
        print(f"  Fehler Ordner {nr:02d}: {text}")
    if abgebrochen:
        return EXIT_ABBRUCH
    return EXIT_FEHLER if fehler else 0


# --- Schnitt an stillen Stellen ----------------------------------------------





def _db(x: float | None) -> str:
    return "–" if x is None else f"{x:.1f} dB"


def _signale_setzen() -> None:
    def _signal(nr, _rahmen):
        print(f"\nSignal {nr}: Abbruch, laufende Kodierung wird beendet.", flush=True)
        zf.abbrechen()

    signal.signal(signal.SIGINT, _signal)
    signal.signal(signal.SIGTERM, _signal)


# --- Neubau aus dem Snapshot in einem Durchgang --------------------------------

NEUBAU_MERKER = "neubau"
NEUBAU_ARBEIT = Path.home() / "tmp" / "tonuino-final" / "arbeit"


def _neubau_erledigt(pfad: Path) -> bool:
    try:
        return zf.lies_import_json(pfad).get(NEUBAU_MERKER) == 1
    except zf.ZusammenfassenFehler:
        return False


def _ordner_liste(quelle: Path) -> list[int]:
    nummern = []
    for p in sorted(quelle.iterdir()):
        if p.is_dir() and re.fullmatch(r"\d{2}", p.name) and (p / ".import.json").is_file():
            nummern.append(int(p.name))
    return nummern


def _db(x: float | None) -> str:
    return "–" if x is None else f"{x:+.1f} dB"


def schreibe_neubau_markdown(plan: dict, plan_pfad: Path, md_pfad: Path) -> None:
    ok = [e for e in plan["ordner"] if not e.get("fehler")]
    summe_orig = sum(e["tracks_original"] for e in ok)
    summe_neu = sum(e["tracks_neu"] for e in ok)
    zeilen = [
        "# Neubau aus dem Snapshot: Liste",
        "",
        f"Stand: {plan['erstellt']} (UTC). D: `{plan['dest']}`. Q: `{plan['quelle']}`. "
        f"Plan: `{plan_pfad}`. `neubau-liste` hat nichts verändert.",
        "",
        f"Summen: {len(ok)} Ordner ohne Fehler, Tracks Original {summe_orig} → neu {summe_neu}, "
        f"Fehler {len(plan['ordner']) - len(ok)}.",
        "",
        "Stufen: 1 Stufe = 1,505 dB (2^(1/4)). Aktion je Stück: kopie (unverändert), gain "
        "(global_gain, verlustfrei), kodieren (neu, mit Limiter bei Anhebung). LUFS = vorher, "
        "aus der Q-Dekodierung.",
        "",
        "## Ordner",
        "",
        "| Nr. | Serie | Tracks Original | Tracks jetzt | Tracks neu | Folgen | LUFS vorher (Mittel) | "
        "Stufen (Mittel) | kopie | gain | kodieren |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for e in plan["ordner"]:
        if e.get("fehler"):
            zeilen.append(f"| {e['nummer']:02d} | **FEHLER**: {e['fehler']} |||||||||")
            continue
        stuecke = [st for f in e["folgen"] for st in f["stuecke"]]
        aktionen = [st["aktion"] for st in stuecke]
        lufs = [f["lufs"] for f in e["folgen"]]
        stufen = [f["stufen"] for f in e["folgen"]]
        zeilen.append(
            f"| {e['nummer']:02d} | {e['serie']} | {e['tracks_original']} | {e['tracks_jetzt']} | "
            f"{e['tracks_neu']} | {len(e['folgen'])} | {sum(lufs) / len(lufs):.1f} | "
            f"{sum(stufen) / len(stufen):+.1f} | {aktionen.count('kopie')} | "
            f"{aktionen.count('gain')} | {aktionen.count('kodieren')} |"
        )
    zeilen += ["", "## Folgen", "",
               "| Ordner | Folge | Von–bis alt (Q) | Von–bis neu | Tracks | LUFS vorher | Stufen | "
               "dB | Nähte Strom | repariert | unverändert | Hinweis |",
               "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    aenderungen = []
    for e in ok:
        for f in e["folgen"]:
            z = f["zaehler"]
            hinweis = []
            if f["zeitgeschnitten"]:
                hinweis.append("Schnitt")
            if f.get("d_tracks") is not None and f["d_tracks"] != f["neu"][1] - f["neu"][0] + 1:
                hinweis.append(f"Trackzahl D {f['d_tracks']}")
            alt, neu = f["alt"], f["neu"]
            zeilen.append(
                f"| {e['nummer']:02d} | {f['title']} | {alt[0]}–{alt[1]} | {neu[0]}–{neu[1]} | "
                f"{neu[1] - neu[0] + 1} | {f['lufs']:.1f} | {f['stufen']:+d} | "
                f"{_db(f['stufen'] * 1.50515)} | {z['Strom']} | {z['repariert']} | "
                f"{z['unverändert']} | {'; '.join(hinweis) or '–'} |"
            )
        if any(f["alt"] != f["neu"] for f in e["folgen"]) or any(
                f["neu"][1] - f["neu"][0] + 1 != f["alt"][1] - f["alt"][0] + 1 for f in e["folgen"]):
            aenderungen.append(f"{e['nummer']:02d} {e['serie']}")
    zeilen += ["", "## Karten neu schreiben (Von–bis ändert sich gegenüber Q)", ""]
    zeilen += [f"- {a}" for a in aenderungen] or ["keine"]
    zeilen += ["", "## Warnungen", ""]
    warn = [e for e in plan["ordner"] if e.get("warnungen") or e.get("fehler")]
    for e in warn:
        teile = ([f"FEHLER: {e['fehler']}"] if e.get("fehler") else []) + e.get("warnungen", [])[:5]
        if len(e.get("warnungen", [])) > 5:
            teile.append(f"+{len(e['warnungen']) - 5} weitere")
        zeilen.append(f"- {e['nummer']:02d} {e.get('serie', '')}: " + "; ".join(teile))
    if not warn:
        zeilen.append("keine")
    md_pfad.write_text("\n".join(zeilen) + "\n", encoding="utf-8")


def cmd_neubau_liste(args) -> int:
    dest, quelle = Path(args.dest), Path(args.quelle)
    arbeit = Path(args.arbeit)
    if not dest.is_dir() or not quelle.is_dir():
        print("D oder Q fehlt", file=sys.stderr)
        return EXIT_BENUTZUNG
    arbeit.mkdir(parents=True, exist_ok=True)
    nummern = _ordner_liste(quelle) if args.ordner == "alle" else [
        int(x) for x in args.ordner.split(",") if x.strip()]
    ordner = []
    for n in nummern:
        try:
            e = nb.plane_neubau(n, dest / f"{n:02d}", quelle / f"{n:02d}", arbeit)
        except (zf.ZusammenfassenFehler, OSError) as ex:
            ordner.append({"nummer": n, "serie": "", "fehler": str(ex), "folgen": [],
                           "warnungen": [], "tracks_original": 0, "tracks_jetzt": 0,
                           "tracks_neu": 0})
            print(f"Ordner {n:02d}: FEHLER: {ex}", flush=True)
            continue
        ordner.append(e)
        print(f"Ordner {n:02d}: {e['tracks_original']} → {e['tracks_neu']} Tracks, "
              f"{len(e['folgen'])} Folgen", flush=True)
    plan = {
        "erstellt": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dest": str(dest.resolve()),
        "quelle": str(quelle.resolve()),
        "ordner": ordner,
    }
    Path(args.plan).write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")
    schreibe_neubau_markdown(plan, Path(args.plan), Path(args.markdown))
    print(f"Plan: {args.plan}  Liste: {args.markdown}")
    return 0


def cmd_neubau(args) -> int:
    dest, quelle = Path(args.dest), Path(args.quelle)
    plan_pfad, arbeit = Path(args.plan), Path(args.arbeit)
    if not dest.is_dir() or not quelle.is_dir():
        print("D oder Q fehlt", file=sys.stderr)
        return EXIT_BENUTZUNG
    plan = json.loads(plan_pfad.read_text(encoding="utf-8"))
    if plan["dest"] != str(dest.resolve()) or plan["quelle"] != str(quelle.resolve()):
        print("Plan gehört zu anderen Pfaden", file=sys.stderr)
        return EXIT_BENUTZUNG
    nur = {int(x) for x in args.nur.split(",") if x.strip()} if args.nur else None

    lock = open(f"{plan_pfad}.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("Ein Lauf ist bereits aktiv (Sperre belegt).", file=sys.stderr)
        return EXIT_BENUTZUNG

    _pruefe_werkzeuge()
    arbeit.mkdir(parents=True, exist_ok=True)
    _signale_setzen()
    for n in sorted(nur) if nur is not None else range(1, 100):  # parallele Läufe: nur eigene Ordner
        zf.wiederherstellen(dest / f"{n:02d}")

    alle = [e for e in plan["ordner"] if not e["fehler"]]
    if nur is not None:
        alle = [e for e in alle if e["nummer"] in nur]
    alle = [e for e in alle if not _neubau_erledigt(dest / f"{e['nummer']:02d}")]

    bedarf = sum(p.stat().st_size for e in alle for p in (quelle / f"{e['nummer']:02d}").glob("*.mp3"))
    frei_d = shutil.disk_usage(dest).free
    frei_a = shutil.disk_usage(arbeit).free
    pcm_max = max((f["gesamt"] * 4 * 2 for e in alle for f in e["folgen"]), default=0)
    if frei_d < bedarf + RESERVE_BYTES or frei_a < pcm_max + RESERVE_BYTES:
        print(f"Zu wenig Platz: D frei {frei_d / 1e9:.1f} GB (nötig ca. {bedarf / 1e9:.1f}), "
              f"Arbeit frei {frei_a / 1e9:.1f} GB (nötig ca. {pcm_max / 1e9:.1f})", file=sys.stderr)
        return EXIT_BENUTZUNG

    print(f"{len(alle)} Ordner, Q ca. {bedarf / 1e9:.1f} GB, Arbeit bis {pcm_max / 1e9:.1f} GB",
          flush=True)
    ok, fehler = [], []
    abgebrochen = False
    start_gesamt = time.monotonic()
    for i, e in enumerate(alle, 1):
        if zf.abbruch_angefordert():
            abgebrochen = True
            break
        nr = e["nummer"]
        start = time.monotonic()
        try:
            erg = nb.baue_neubau(
                dest / f"{nr:02d}", quelle / f"{nr:02d}", e, arbeit,
                zusatz={"bestandslauf": 1, NEUBAU_MERKER: 1, "lautheit_lufs": nb.lh.ZIEL_LUFS},
            )
        except zf.AbbruchFehler:
            abgebrochen = True
            print(f"[{i}/{len(alle)}] Ordner {nr:02d}: abgebrochen, Ordner bleibt unverändert",
                  flush=True)
            break
        except Exception as ex:  # noqa: BLE001 – ein Ordner darf den Lauf nicht stoppen
            fehler.append((nr, f"{type(ex).__name__}: {ex}"))
            print(f"[{i}/{len(alle)}] Ordner {nr:02d}: FEHLER, Ordner bleibt alt: {ex}", flush=True)
            continue
        ok.append(erg)
        print(f"[{i}/{len(alle)}] Ordner {nr:02d} {e['serie']}: {e['tracks_original']} → "
              f"{erg['tracks_nachher']} Tracks, {erg['kodiert']} kodiert, "
              f"{time.monotonic() - start:.0f} s", flush=True)
        for w in erg["warnungen"][:3]:
            print(f"    Warnung: {w}", flush=True)

    umbau_dir = dest / zf.UMBAU_DIR
    if umbau_dir.is_dir():
        try:
            umbau_dir.rmdir()
        except OSError:
            print(f"{umbau_dir} nicht leer, bitte prüfen", file=sys.stderr)
    print(f"\nZusammenfassung: fertig {len(ok)}, Fehler {len(fehler)}, "
          f"Laufzeit {(time.monotonic() - start_gesamt) / 60:.1f} min")
    for nr, text in fehler:
        print(f"  Fehler Ordner {nr:02d}: {text}")
    if abgebrochen:
        return EXIT_ABBRUCH
    return EXIT_FEHLER if fehler else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="befehl", required=True)

    p_liste = sub.add_parser("liste", help="Plan erstellen, DEST nicht ändern")
    p_liste.add_argument("--dest", required=True, help="SD-Ordner, z. B. .../sd-card-complete")
    p_liste.add_argument("--plan", required=True, help="Ausgabe P.json")
    p_liste.add_argument("--markdown", required=True, help="Ausgabe M.md")
    p_liste.set_defaults(func=cmd_liste)

    p_umb = sub.add_parser("umbauen", help="P.json ausführen")
    p_umb.add_argument("--dest", required=True, help="SD-Ordner, muss zum Plan passen")
    p_umb.add_argument("--plan", required=True, help="P.json aus 'liste'")
    p_umb.add_argument("--nur", default="", help="Nur diese Ordner, z. B. 45,46")
    p_umb.set_defaults(func=cmd_umbauen)


    p_nl = sub.add_parser("neubau-liste", help="Neubau-Plan aus dem Snapshot, nichts ändern")
    p_nl.add_argument("--dest", required=True, help="D: aktueller SD-Bestand")
    p_nl.add_argument("--quelle", required=True, help="Q: Snapshot")
    p_nl.add_argument("--ordner", default="alle", help="alle oder z. B. 04,23")
    p_nl.add_argument("--plan", required=True)
    p_nl.add_argument("--markdown", required=True)
    p_nl.add_argument("--arbeit", default=str(NEUBAU_ARBEIT))
    p_nl.set_defaults(func=cmd_neubau_liste)

    p_nb = sub.add_parser("neubau", help="Neubau-Plan ausführen (tauscht Ordner in D aus)")
    p_nb.add_argument("--dest", required=True)
    p_nb.add_argument("--quelle", required=True)
    p_nb.add_argument("--plan", required=True)
    p_nb.add_argument("--nur", default="", help="Nur diese Ordner, z. B. 41,48")
    p_nb.add_argument("--arbeit", default=str(NEUBAU_ARBEIT))
    p_nb.set_defaults(func=cmd_neubau)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
