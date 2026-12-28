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

SCHNITT_ARBEIT = Path.home() / "tmp" / "tonuino-schnitt" / "arbeit"


SCHNITT_MERKER = "schnitt"


def _mitte(werte: list[float]) -> float | None:
    if not werte:
        return None
    s = sorted(werte)
    m = len(s) // 2
    return s[m] if len(s) % 2 else (s[m - 1] + s[m]) / 2


def _db(x: float | None) -> str:
    return "–" if x is None else f"{x:.1f} dB"


def _zeile(*zellen) -> str:
    return "| " + " | ".join(str(z) for z in zellen) + " |"


def plane_schnitt_ordner(nummer: int, d_pfad: Path, q_pfad: Path, arbeit: Path) -> dict:
    """Schnittplan eines Ordners. Ändert D und Q nicht.

    Je Folge: stur nach Zeit zerschnittene Folgen werden aus Q neu geschnitten, alle anderen
    behalten ihre jetzigen Stücke aus D (Hardlink, nur neu nummeriert).
    """
    arbeit.mkdir(parents=True, exist_ok=True)
    ij_d = zf.lies_import_json(d_pfad)
    ij_q = zf.lies_import_json(q_pfad)
    if ij_d.get(zf.MERKER) != 1:
        raise zf.PlanFehler("D hat keinen Merker bestandslauf")
    if ij_d.get(SCHNITT_MERKER):
        raise zf.PlanFehler("D ist schon geschnitten")
    ep_d = ij_d.get("episodes") or []
    ep_q = ij_q.get("episodes") or []
    if [e.get("title") for e in ep_d] != [e.get("title") for e in ep_q]:
        raise zf.PlanFehler("Folgentitel oder Folgenzahl in D und Q verschieden")

    originale = zf.mp3_dateien(q_pfad)
    mp3_d = zf.mp3_dateien(d_pfad)
    n = len(originale)
    if n != ij_q.get("total_tracks"):
        raise zf.PlanFehler(f"Q hat {n} Tracks, .import.json nennt {ij_q.get('total_tracks')}")
    zf._pruefe_abdeckung(ep_q, n)
    zf._pruefe_abdeckung(ep_d, len(mp3_d))

    folgen, luecken, warnungen = [], [], []
    nr = 0
    for fi, (eq, ed) in enumerate(zip(ep_q, ep_d)):
        orig = originale[eq["track_start"] - 1:eq["track_end"]]
        if zf.ist_zeitgeschnitten([zf.analysiere(p).dauer for p in orig]):
            pcm = arbeit / f"{nummer:02d}-{fi:02d}.pcm"
            try:
                grenzen, dwarn = zf.decode_folge(orig, pcm)
                fp = zf.plane_folge(pcm, grenzen, arbeit)
            finally:
                pcm.unlink(missing_ok=True)
            erste = nr + 1
            stuecke = []
            for st in fp.stuecke:
                nr += 1
                k = zf.original_index(st.start, grenzen)
                stuecke.append({
                    "nummer": nr, "start": st.start, "ende": st.ende,
                    "datei": zf.build_dest_name(orig[k].stem, nr) + ".mp3",
                    "ohne_stille": st.ohne_stille,
                })
            folgen.append({
                "title": eq["title"], "behalten": False,
                "alt": [eq["track_start"], eq["track_end"]],
                "jetzt": [ed["track_start"], ed["track_end"]],
                "neu": [erste, nr],
                "originale": [p.name for p in orig], "grenzen": grenzen, "gesamt": fp.gesamt,
                "stuecke": stuecke,
                "schnitte_ohne_stille": sum(1 for st in fp.stuecke if st.ohne_stille),
                "luecken_ms": fp.luecken_ms,
                "abstand": fp.abstand,
            })
            luecken += fp.luecken_ms
            warnungen += [f"Folge {eq['title']}: {w}" for w in dwarn]
        else:
            erste = nr + 1
            stuecke = []
            for p in mp3_d[ed["track_start"] - 1:ed["track_end"]]:
                nr += 1
                stuecke.append({"nummer": nr, "datei": zf.build_dest_name(p.stem, nr) + ".mp3",
                                "quelle": p.name, "ohne_stille": None})
            folgen.append({
                "title": eq["title"], "behalten": True,
                "alt": [eq["track_start"], eq["track_end"]],
                "jetzt": [ed["track_start"], ed["track_end"]],
                "neu": [erste, nr], "stuecke": stuecke,
            })

    geschnitten = [f for f in folgen if not f["behalten"]]
    basis = {
        "nummer": nummer,
        "serie": str(ij_d.get("series", "")),
        "tracks_original": n,
        "tracks_jetzt": len(mp3_d),
        "quell_stand": zf.dateien_stand(q_pfad),
        "dest_stand": zf.dateien_stand(d_pfad),
        "fehler": None,
    }
    if not geschnitten:
        return basis | {
            "uebersprungen": "keine Folge mit Zeitschnitt", "tracks_neu": len(mp3_d),
            "folgen_neu": 0, "folgen_gesamt": len(folgen), "folgen": [], "schnitte": 0,
            "schnitte_ohne_stille": 0, "luecken_ms": [], "warnungen": [],
            "abstand": {"schnitte": [], "naehte": []},
        }
    if nr > zf.MAX_TRACKS:
        raise zf.PlanFehler(f"{nr} Tracks nach dem Schnitt, Limit {zf.MAX_TRACKS}")
    return basis | {
        "uebersprungen": None,
        "tracks_neu": nr,
        "folgen_neu": len(geschnitten),
        "folgen_gesamt": len(folgen),
        "schnitte": sum(len(f["stuecke"]) - 1 for f in geschnitten),
        "schnitte_ohne_stille": sum(f["schnitte_ohne_stille"] for f in geschnitten),
        "folgen": folgen,
        "luecken_ms": luecken,
        "warnungen": warnungen,
        "abstand": {
            "schnitte": [w for f in geschnitten for w in (f["abstand"] or {}).get("schnitte", [])],
            "naehte": [w for f in geschnitten for w in (f["abstand"] or {}).get("naehte", [])],
        },
    }


def schreibe_schnitt_markdown(plan: dict, plan_pfad: Path, md_pfad: Path) -> None:
    zeilen = [
        "# Schnitt an stillen Stellen: Liste",
        "",
        f"Stand: {plan['erstellt']} (UTC). D: `{plan['dest']}`. Q: `{plan['quelle']}`. "
        f"Plan: `{plan_pfad}`.",
        "`schnittliste` hat nichts verändert.",
        "",
        "Regel: Eine Folge wird nur neu geschnitten, wenn sie stur nach Zeit zerschnitten ist "
        "(mind. 4 Originale, mind. 80 % davon gleich lang ±1 s). Alle anderen Folgen behalten "
        "ihre jetzigen Stücke aus D.",
        "Abstand = dB unter dem mittleren Pegel der Folge (positiv = leiser). Naht = 300 ms vor "
        "der Nahtzone.",
        "",
        "## Ordner",
        "",
        "| Nr. | Serie | Tracks Original | Tracks jetzt | Tracks neu | Folgen neu / gesamt | Schnitte | "
        "ohne Stille | Anteil ohne Stille | Abstand Schnitt | Abstand Naht |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for e in plan["ordner"]:
        if e.get("fehler"):
            zeilen.append(_zeile(f"{e['nummer']:02d}", f"**FEHLER**: {e['fehler']}",
                                 "–", "–", "–", "–", "–", "–", "–", "–", "–"))
            continue
        if e.get("uebersprungen"):
            zeilen.append(_zeile(f"{e['nummer']:02d}",
                                 f"{e['serie']} (übersprungen: {e['uebersprungen']})",
                                 e["tracks_original"], e["tracks_jetzt"], e["tracks_neu"],
                                 f"0 / {e['folgen_gesamt']}", "–", "–", "–", "–", "–"))
            continue
        anteil = f"{e['schnitte_ohne_stille'] / e['schnitte'] * 100:.0f} %" if e["schnitte"] else "–"
        ab = e["abstand"]
        zeilen.append(_zeile(
            f"{e['nummer']:02d}", e["serie"], e["tracks_original"], e["tracks_jetzt"],
            e["tracks_neu"], f"{e['folgen_neu']} / {e['folgen_gesamt']}", e["schnitte"],
            e["schnitte_ohne_stille"], anteil, _db(_mitte(ab["schnitte"])),
            _db(_mitte(ab["naehte"])),
        ))

    zeilen += ["", "## Folgen", "",
               "| Ordner | Folge | Status | Von–bis Original | Von–bis jetzt | Von–bis neu | "
               "Schnitte | ohne Stille | Abstand Schnitt | Abstand Naht |",
               "|---|---|---|---|---|---|---|---|---|---|"]
    for e in plan["ordner"]:
        if e.get("fehler") or e.get("uebersprungen"):
            continue
        for f in e["folgen"]:
            von_bis = (f"{f['alt'][0]}–{f['alt'][1]}", f"{f['jetzt'][0]}–{f['jetzt'][1]}",
                       f"{f['neu'][0]}–{f['neu'][1]}")
            if f["behalten"]:
                zeilen.append(_zeile(f"{e['nummer']:02d}", f["title"], "unverändert", *von_bis,
                                     "–", "–", "–", "–"))
                continue
            ab = f["abstand"] or {"schnitte": [], "naehte": []}
            zeilen.append(_zeile(
                f"{e['nummer']:02d}", f["title"], "neu geschnitten", *von_bis,
                len(f["stuecke"]) - 1, f["schnitte_ohne_stille"],
                _db(_mitte(ab["schnitte"])), _db(_mitte(ab["naehte"])),
            ))

    zeilen += ["", "## Nahtlücken (ms, Digitalstille um jede Naht, nur neu geschnittene Folgen)", ""]
    for e in plan["ordner"]:
        if e.get("fehler") or e.get("uebersprungen"):
            continue
        s = sorted(e["luecken_ms"])
        if s:
            zeilen.append(f"- {e['nummer']:02d}: min {s[0]}, Median {s[len(s) // 2]}, "
                          f"max {s[-1]} ms, n={len(s)}, ohne Lücke {sum(1 for x in s if x == 0)}")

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


def cmd_schnittliste(args) -> int:
    dest, quelle = Path(args.dest), Path(args.quelle)
    arbeit = Path(args.arbeit)
    if not dest.is_dir() or not quelle.is_dir():
        print("D oder Q fehlt", file=sys.stderr)
        return EXIT_BENUTZUNG
    arbeit.mkdir(parents=True, exist_ok=True)
    nummern = [int(x) for x in args.ordner.split(",") if x.strip()]
    ordner = []
    for n in nummern:
        try:
            e = plane_schnitt_ordner(n, dest / f"{n:02d}", quelle / f"{n:02d}", arbeit)
        except (zf.ZusammenfassenFehler, OSError) as ex:
            ordner.append({
                "nummer": n, "serie": "", "fehler": str(ex), "uebersprungen": None,
                "folgen": [], "folgen_neu": 0, "folgen_gesamt": 0, "warnungen": [],
                "luecken_ms": [], "schnitte": 0, "schnitte_ohne_stille": 0,
                "tracks_original": 0, "tracks_jetzt": 0, "tracks_neu": 0,
                "abstand": {"schnitte": [], "naehte": []},
            })
            print(f"Ordner {n:02d}: FEHLER: {ex}", flush=True)
            continue
        ordner.append(e)
        if e["uebersprungen"]:
            print(f"Ordner {n:02d}: übersprungen ({e['uebersprungen']})", flush=True)
        else:
            print(f"Ordner {n:02d}: {e['tracks_original']} → {e['tracks_neu']} Tracks, "
                  f"{e['folgen_neu']} von {e['folgen_gesamt']} Folgen neu, "
                  f"{e['schnitte_ohne_stille']} von {e['schnitte']} Schnitten ohne Stille",
                  flush=True)
    plan = {
        "erstellt": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dest": str(dest.resolve()),
        "quelle": str(quelle.resolve()),
        "ordner": ordner,
    }
    Path(args.plan).write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")
    schreibe_schnitt_markdown(plan, Path(args.plan), Path(args.markdown))
    print(f"Plan: {args.plan}  Liste: {args.markdown}")
    return 0


def cmd_schneiden(args) -> int:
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
    for n in range(1, 100):
        zf.wiederherstellen(dest / f"{n:02d}")

    alle = [e for e in plan["ordner"] if not e["fehler"] and not e.get("uebersprungen")]
    if nur is not None:
        alle = [e for e in alle if e["nummer"] in nur]
    alle = [e for e in alle if not _schnitt_erledigt(dest / f"{e['nummer']:02d}")]

    bedarf = sum(st["ende"] - st["start"] for e in alle for f in e["folgen"] if not f["behalten"] for st in f["stuecke"])
    bedarf = bedarf / zf.ZIEL_ABTASTRATE * BYTES_PRO_SEKUNDE
    pcm_max = max((f["gesamt"] * 4 for e in alle for f in e["folgen"] if not f["behalten"]), default=0)
    frei_d = shutil.disk_usage(dest).free
    frei_a = shutil.disk_usage(arbeit).free
    if frei_d < bedarf + RESERVE_BYTES or frei_a < pcm_max + RESERVE_BYTES:
        print(f"Zu wenig Platz: D frei {frei_d / 1e9:.1f} GB (nötig ca. {bedarf / 1e9:.1f}), "
              f"Arbeit frei {frei_a / 1e9:.1f} GB (nötig ca. {pcm_max / 1e9:.1f})", file=sys.stderr)
        return EXIT_BENUTZUNG

    print(f"{len(alle)} Ordner, ca. {bedarf / 1e9:.1f} GB neu, Arbeit bis {pcm_max / 1e9:.1f} GB", flush=True)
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
            erg = zf.schneide_ordner(
                dest / f"{nr:02d}", quelle / f"{nr:02d}", e["folgen"],
                quell_stand=e["quell_stand"], dest_stand=e["dest_stand"], arbeit=arbeit,
                zusatz={SCHNITT_MERKER: "stille"},
            )
        except zf.AbbruchFehler:
            abgebrochen = True
            print(f"[{i}/{len(alle)}] Ordner {nr:02d}: abgebrochen, Ordner bleibt unverändert", flush=True)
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


def _schnitt_erledigt(pfad: Path) -> bool:
    try:
        return zf.lies_import_json(pfad).get(SCHNITT_MERKER) == "stille"
    except zf.ZusammenfassenFehler:
        return False


def _signale_setzen() -> None:
    def _signal(nr, _rahmen):
        print(f"\nSignal {nr}: Abbruch, laufende Kodierung wird beendet.", flush=True)
        zf.abbrechen()

    signal.signal(signal.SIGINT, _signal)
    signal.signal(signal.SIGTERM, _signal)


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

    p_sl = sub.add_parser("schnittliste", help="Schnittplan für geteilte Ordner, nichts ändern")
    p_sl.add_argument("--dest", required=True, help="D: aktueller SD-Bestand (mit Merker)")
    p_sl.add_argument("--quelle", required=True, help="Q: unveränderte Originale")
    p_sl.add_argument("--ordner", required=True, help="z. B. 04,23")
    p_sl.add_argument("--plan", required=True, help="Ausgabe P.json")
    p_sl.add_argument("--markdown", required=True, help="Ausgabe M.md")
    p_sl.add_argument("--arbeit", default=str(SCHNITT_ARBEIT), help="Arbeitsverzeichnis (PCM)")
    p_sl.set_defaults(func=cmd_schnittliste)

    p_sc = sub.add_parser("schneiden", help="Schnittplan ausführen")
    p_sc.add_argument("--dest", required=True)
    p_sc.add_argument("--quelle", required=True)
    p_sc.add_argument("--plan", required=True)
    p_sc.add_argument("--nur", default="", help="Nur diese Ordner, z. B. 04,39")
    p_sc.add_argument("--arbeit", default=str(SCHNITT_ARBEIT), help="Arbeitsverzeichnis (PCM)")
    p_sc.set_defaults(func=cmd_schneiden)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
