"""Neubau eines SD-Ordners aus dem Snapshot in einem Durchgang.

plane_neubau(): reine Planung aus Q (Snapshot). Liest Q, dekodiert nahtlos, misst Lautheit,
legt Stücke, Aktion (kopie | gain | kodieren) und Stufen fest. Schreibt nur einen Plan.
baue_neubau(): führt den Plan aus, tauscht den Ordner in D aus (tausche_ordner).

Regeln:
- Musik (source_path mit Ordner "Musik"): Stück = Track, Lautheit je Album (ganzer Ordner).
  VBR-Tracks werden neu kodiert, CBR-Tracks verlustfrei angehoben oder abgesenkt.
- Ordner mit nur einer Folge: Trackzahl bleibt ebenfalls. VBR wird überall neu kodiert.
- Hörspiel mit mehreren Folgen: Folge stur nach Zeit zerschnitten (nahtlos.Schnitt) → Schnitt an stillen Stellen;
  sonst zusammenfassen bis 300 s. Lautheit je Folge.
- Stufe 0: Original unverändert kopieren. Einzel-Original mit Stufe != 0: global_gain,
  bei Anhebung nur, wenn die Spitze unter -1 dBFS bleibt. Sonst neu kodieren mit Limiter.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from . import lautheit as lh
from . import mp3strom as m
from . import nahtlos as nl
from . import zusammenfassen as zf
from .scanner import build_dest_name

MAX_STUFEN_WARNUNG = 8  # ab hier Warnung: große Anhebung oder Absenkung


class NeubauFehler(zf.ZusammenfassenFehler):
    pass


def _ist_musik(ij: dict) -> bool:
    return zf.ist_musik(str(ij.get("source_path", "")))


def _gruppen_stuecke(orig_zahl: int, dauern: list[float], grenzen: list[int], einzeln: bool,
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


def plane_neubau(nummer: int, d_pfad: Path, q_pfad: Path, arbeit: Path) -> dict:
    """Plan für einen Ordner. Ändert D und Q nicht."""
    arbeit.mkdir(parents=True, exist_ok=True)
    ij_q = zf.lies_import_json(q_pfad)
    ij_d = zf.lies_import_json(d_pfad)
    musik = _ist_musik(ij_q)
    ep_q = ij_q.get("episodes") or []
    einzeln = musik or len(ep_q) == 1  # Trackzahl bleibt
    originale = zf.mp3_dateien(q_pfad)
    n = len(originale)
    if n != ij_q.get("total_tracks"):
        raise NeubauFehler(f"Q hat {n} Tracks, .import.json nennt {ij_q.get('total_tracks')}")
    zf._pruefe_abdeckung(ep_q, n)
    analysen = [zf.analysiere(p) for p in originale]
    dauern = [a.dauer for a in analysen]

    # Phase 1: alle Folgen dekodieren, Lautheit messen
    dekodiert = []
    for fi, e in enumerate(sorted(ep_q, key=lambda x: x["track_start"])):
        a, b = e["track_start"], e["track_end"]
        orig = originale[a - 1:b]
        pcm = arbeit / f"{nummer:02d}-{fi:02d}.pcm"
        fp = nl.decode_folge(orig, pcm, arbeit)
        dekodiert.append((e, a, b, orig, fp))

    if musik:
        album = arbeit / f"{nummer:02d}-album.pcm"
        album.unlink(missing_ok=True)
        with open(album, "wb") as out:
            for _e, _a, _b, _o, fp in dekodiert:
                with open(fp.pcm, "rb") as fh:
                    shutil.copyfileobj(fh, out)
        lufs_album, tp_album = lh.messe(album)
        album.unlink(missing_ok=True)
        gruppen_lufs = {i: (lufs_album, tp_album) for i in range(len(dekodiert))}
    else:
        gruppen_lufs = {i: lh.messe(fp.pcm) for i, (_e, _a, _b, _o, fp) in enumerate(dekodiert)}

    # Phase 2: Stücke und Aktionen
    folgen: list[dict] = []
    nr = 0
    warnungen: list[str] = []
    for i, (e, a, b, orig, fp) in enumerate(dekodiert):
        lufs, tp = gruppen_lufs[i]
        if lufs < -70:
            stufen, warn_lufs = 0, f"Folge {e['title']}: Lautheit {lufs} LUFS, keine Anhebung"
            warnungen.append(warn_lufs)
        else:
            stufen = lh.stufen_fuer(lufs)
        if abs(stufen) > MAX_STUFEN_WARNUNG:
            warnungen.append(f"Folge {e['title']}: {stufen} Stufen ({stufen * lh.STUFE_DB:.1f} dB)")
        dauern_folge = dauern[a - 1:b]
        zeitgeschnitten = (not einzeln) and zf.ist_zeitgeschnitten(dauern_folge)
        bereiche = _gruppen_stuecke(len(orig), dauern_folge, fp.grenzen, einzeln, zeitgeschnitten,
                                    fp.pcm, arbeit)
        erste = nr + 1
        stuecke = []
        for st in bereiche:
            nr += 1
            k = st["orig"]
            einzel = (len(st.get("gruppe", [st["orig"]])) == 1
                      and st["start"] == (fp.grenzen[k - 1] if k > 0 else 0)
                      and st["ende"] == fp.grenzen[k])
            name_stem = orig[k].stem
            eintrag = {"nummer": nr, "start": st["start"], "ende": st["ende"],
                       "datei": build_dest_name(name_stem, nr) + ".mp3",
                       "ohne_stille": st["ohne_stille"], "stufen": stufen}
            if einzel:
                quelle = orig[k]
                eintrag["quelle"] = quelle.name
                ana = analysen[a - 1 + k]
                if not ana.cbr:
                    eintrag["aktion"] = "kodieren"
                elif stufen == 0:
                    eintrag["aktion"] = "kopie"
                elif stufen < 0 or lh.sicher_anhebbar(lh.spitze_db(quelle), stufen):
                    eintrag["aktion"] = "gain"
                else:
                    eintrag["aktion"] = "kodieren"
            else:
                eintrag["aktion"] = "kodieren"
            stuecke.append(eintrag)
        d_folge = _d_folge_zaehlen(ij_d, e["title"])
        folgen.append({
            "title": e["title"], "alt": [a, b], "neu": [erste, nr],
            "originale": [p.name for p in orig], "grenzen": fp.grenzen, "gesamt": fp.gesamt,
            "naehte": [{"pos": x.pos, "art": x.art} for x in fp.naehte],
            "roh_gesamt": fp.roh_gesamt, "eingriffe": fp.eingriffe,
            "zaehler": fp.zaehler, "lufs": lufs, "tp": tp, "stufen": stufen,
            "zeitgeschnitten": zeitgeschnitten, "stuecke": stuecke,
            "d_tracks": d_folge, "warnungen": fp.warnungen,
        })
        warnungen += [f"Folge {e['title']}: {w}" for w in fp.warnungen]
        if d_folge is not None and d_folge != nr - erste + 1:
            warnungen.append(f"Folge {e['title']}: {nr - erste + 1} Tracks neu, {d_folge} in D")

    if nr > zf.MAX_TRACKS:
        raise NeubauFehler(f"{nr} Tracks nach dem Neubau, Limit {zf.MAX_TRACKS}")
    for p in arbeit.glob(f"{nummer:02d}-*.pcm"):
        p.unlink(missing_ok=True)
    return {
        "nummer": nummer,
        "serie": str(ij_q.get("series", "")),
        "musik": musik,
        "tracks_original": n,
        "tracks_jetzt": len(zf.mp3_dateien(d_pfad)),
        "tracks_neu": nr,
        "folgen": folgen,
        "warnungen": warnungen,
        "quell_stand": zf.dateien_stand(q_pfad),
        "dest_stand": zf.dateien_stand(d_pfad),
        "fehler": None,
    }


def _d_folge_zaehlen(ij_d: dict, titel: str) -> int | None:
    for e in ij_d.get("episodes") or []:
        if e.get("title") == titel:
            return e["track_end"] - e["track_start"] + 1
    return None


def baue_neubau(ordner: Path, q_pfad: Path, plan: dict, arbeit: Path, *,
                zusatz: dict | None = None, punkt=None) -> dict:
    """Führt den Plan aus und tauscht den Ordner in D aus. Bei Fehler bleibt der alte Ordner."""
    ordner, q_pfad, arbeit = Path(ordner), Path(q_pfad), Path(arbeit)
    arbeit.mkdir(parents=True, exist_ok=True)
    alt_daten = zf.lies_import_json(ordner)
    anzahl = sum(len(f["stuecke"]) for f in plan["folgen"])
    if anzahl > zf.MAX_TRACKS:
        raise zf.PlanFehler(f"{ordner.name}: {anzahl} Tracks, Limit {zf.MAX_TRACKS}")
    zf._pruefe_stand(q_pfad, plan["quell_stand"])

    def bauen(neu: Path) -> dict:
        neu.parent.mkdir(exist_ok=True)
        neu.mkdir()
        shutil.copymode(ordner, neu)
        zf._uebertrage_eigentuemer(ordner, neu)
        kodiert = 0
        warnungen: list[str] = []
        for f in plan["folgen"]:
            orig = [q_pfad / name for name in f["originale"]]
            # gain kann auf kodieren zurückfallen (GainUnsicher) und braucht dann die PCM ebenfalls
            braucht_pcm = any(st["aktion"] in ("kodieren", "gain") for st in f["stuecke"])
            pcm = arbeit / f"{ordner.name}-{f['alt'][0]:03d}.pcm"
            try:
                if braucht_pcm:
                    fp = nl.decode_folge(orig, pcm, arbeit)
                    if fp.grenzen != f["grenzen"]:
                        raise zf.QuelleGeaendertFehler(
                            f"{ordner.name}: Originale weichen von der Planung ab ({f['title']})")
                    warnungen += fp.warnungen
                for st in f["stuecke"]:
                    ziel = neu / st["datei"]
                    quelle = q_pfad / st["quelle"] if "quelle" in st else None
                    if st["aktion"] == "kopie":
                        shutil.copyfile(quelle, ziel)
                    elif st["aktion"] == "gain":
                        try:
                            ziel.write_bytes(lh.gain_bytes(quelle, st["stufen"]))
                        except m.GainUnsicher:
                            lh.kodiere_stueck(pcm, st["start"], st["ende"], ziel, st["stufen"])
                            kodiert += 1
                    else:
                        lh.kodiere_stueck(pcm, st["start"], st["ende"], ziel, st["stufen"])
                        kodiert += 1
            finally:
                pcm.unlink(missing_ok=True)
        zf._pruefe_stand(q_pfad, plan["quell_stand"])
        neue_folgen = [{"title": f["title"], "track_start": f["neu"][0], "track_end": f["neu"][1]}
                       for f in plan["folgen"]]
        zf._schreibe_import(ordner, neu, alt_daten, neue_folgen, anzahl, zusatz)
        zf._uebernimm_fremd(ordner, neu)
        os.sync()
        return {"ordner": ordner.name, "tracks_nachher": anzahl, "kodiert": kodiert,
                "warnungen": warnungen}

    return zf.tausche_ordner(ordner, bauen, stand=plan["dest_stand"], punkt=punkt)
