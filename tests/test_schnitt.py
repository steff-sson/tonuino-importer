"""Tests für den Schnitt an stillen Stellen (app/zusammenfassen.py, scripts/bestand_umbauen.py).

Reine Planung mit synthetischen Pegelverläufen (20-ms-Fenster), dazu ffmpeg-Tests mit
kurzen erzeugten Tönen. Läuft mit --basetemp unter ~/tmp/tonuino-schnitt.
"""

import importlib.util
import json
import shutil
from pathlib import Path

import pytest

from app import zusammenfassen as zf
from tests.test_zusammenfassen import braucht_ffmpeg, ton

RATE = 44100
W = zf.SCHNITT_FENSTER
SKRIPT = Path(__file__).resolve().parent.parent / "scripts" / "bestand_umbauen.py"
skript_spec = importlib.util.spec_from_file_location("bestand_umbauen", SKRIPT)
skript = importlib.util.module_from_spec(skript_spec)
skript_spec.loader.exec_module(skript)


def pegel(sekunden: float, laut=-20.0, leise=()):
    """Pegel je Fenster. leise: Liste (von_s, bis_s, dB)."""
    n = int(sekunden * RATE / W)
    werte = [laut] * n
    for von, bis, db in leise:
        for k in range(int(von * RATE / W), min(n, int(bis * RATE / W))):
            werte[k] = db
    return werte


def samples(sekunden: float) -> int:
    return int(round(sekunden * RATE))


def sek(s: int) -> float:
    return s / RATE


# --- Reine Schnittplanung ---------------------------------------------------


def test_schnitt_in_stille_mitte():
    gesamt = samples(360)
    schnitte = zf.plane_schnitte(pegel(360, leise=[(199.5, 200.5, float("-inf"))]), [], gesamt)
    assert len(schnitte) == 2
    assert sek(schnitte[0].ende) == pytest.approx(200.0, abs=0.05)
    assert schnitte[0].ohne_stille is False
    assert schnitte[1].ende == gesamt


def test_keine_stille_leisteste_stelle_im_bereich_180_300():
    gesamt = samples(360)
    schnitte = zf.plane_schnitte(pegel(360, leise=[(255, 265, -30.0)]), [], gesamt)
    assert schnitte[0].ohne_stille is True
    assert 180 <= sek(schnitte[0].ende) <= 300


def test_letzte_stille_im_bereich_gewinnt():
    gesamt = samples(360)
    leise = [(189.5, 190.5, float("-inf")), (284.5, 285.5, float("-inf"))]
    schnitte = zf.plane_schnitte(pegel(360, leise=leise), [], gesamt)
    assert sek(schnitte[0].ende) == pytest.approx(285.0, abs=0.05)
    assert schnitte[0].ohne_stille is False


def test_stille_ausserhalb_180_300_zaehlt_nicht():
    gesamt = samples(360)
    schnitte = zf.plane_schnitte(pegel(360, leise=[(149.5, 150.5, float("-inf"))]), [], gesamt)
    assert schnitte[0].ohne_stille is True
    assert sek(schnitte[0].ende) >= 180


def test_naehtlücke_zaehlt_nicht_als_stille():
    # 40 ms digitale Lücke an der Naht bei 200 s: keine Stille, also Notlösung
    gesamt = samples(360)
    naehte = [samples(200)]
    schnitte = zf.plane_schnitte(pegel(360, leise=[(199.98, 200.02, float("-inf"))]), naehte, gesamt)
    assert schnitte[0].ohne_stille is True
    assert not (199.9 < sek(schnitte[0].ende) < 200.1)


def test_naehtlücke_wird_bei_leisester_stelle_nicht_gewertet():
    # Naht bei 270 s liegt in 180–300 s und ist die leiseste Stelle: sie darf nicht gewählt werden
    gesamt = samples(360)
    naehte = [samples(270)]
    schnitte = zf.plane_schnitte(pegel(360, leise=[(269.98, 270.02, float("-inf"))]), naehte, gesamt)
    assert schnitte[0].ohne_stille is True
    assert not (269.9 < sek(schnitte[0].ende) < 270.1)


def test_stille_ueber_naht_gilt_wenn_ausserhalb_still_genug():
    gesamt = samples(360)
    naehte = [samples(200)]
    schnitte = zf.plane_schnitte(pegel(360, leise=[(199.0, 201.0, float("-inf"))]), naehte, gesamt)
    assert schnitte[0].ohne_stille is False
    assert sek(schnitte[0].ende) == pytest.approx(200.0, abs=0.05)


def test_rest_bis_300_ist_letztes_stueck():
    gesamt = samples(290)
    schnitte = zf.plane_schnitte(pegel(290), [], gesamt)
    assert len(schnitte) == 1
    assert schnitte[0].ende == gesamt and schnitte[0].ohne_stille is False


def test_folge_knapp_unter_300_bleibt_ganz():
    gesamt = samples(299.9)
    schnitte = zf.plane_schnitte(pegel(299.9), [], gesamt)
    assert len(schnitte) == 1


def test_einzeltrack_ueber_300_wird_geteilt():
    gesamt = samples(420)
    schnitte = zf.plane_schnitte(pegel(420), [], gesamt)
    assert len(schnitte) == 2
    assert sek(schnitte[0].ende) <= 300
    assert sek(gesamt - schnitte[0].ende) == pytest.approx(420 - sek(schnitte[0].ende), abs=0.01)
    assert schnitte[0].ohne_stille is True


def test_summe_lueckenlos_und_samplegenau():
    gesamt = samples(900)
    leise = [(150, 150.6, float("-inf")), (330, 330.4, float("-inf")), (610, 611, float("-inf"))]
    schnitte = zf.plane_schnitte(pegel(900, leise=leise), [], gesamt)
    assert schnitte[0].start == 0
    assert schnitte[-1].ende == gesamt
    for a, b in zip(schnitte, schnitte[1:]):
        assert a.ende == b.start
    assert sum(s.ende - s.start for s in schnitte) == gesamt
    assert all(s.ende - s.start <= 300 * RATE for s in schnitte)


def test_leere_folge_ist_fehler():
    with pytest.raises(zf.SchnittFehler):
        zf.plane_schnitte([], [], 0)


def test_naht_luecke_misst_ruhige_stelle():
    pe = pegel(1.0, leise=[(0.48, 0.52, float("-inf"))])
    ms = zf.naht_luecken(pe, [samples(0.5)])
    assert ms[0] >= 40


def test_ursprung_der_folge_per_index():
    grenzen = [100, 250, 400]
    assert zf.original_index(0, grenzen) == 0
    assert zf.original_index(99, grenzen) == 0
    assert zf.original_index(100, grenzen) == 1
    assert zf.original_index(399, grenzen) == 2


# --- ffmpeg ------------------------------------------------------------------


@braucht_ffmpeg
def test_decode_folge_grenzen_und_samplegenaue_teile(tmp_path):
    a = ton(tmp_path / "a.mp3", 1.0)
    b = ton(tmp_path / "b.mp3", 0.5, args=("-q:a", "4"))
    pcm = tmp_path / "folge.pcm"
    grenzen, _ = zf.decode_folge([a, b], pcm)
    assert len(grenzen) == 2
    assert grenzen[-1] == pcm.stat().st_size // 4
    assert grenzen[0] > 0 and grenzen[1] > grenzen[0]

    mitte = grenzen[0] // 2
    x = tmp_path / "x.mp3"
    y = tmp_path / "y.mp3"
    dx = zf.kodiere_schnitt(pcm, 0, mitte, x)
    dy = zf.kodiere_schnitt(pcm, mitte, grenzen[-1], y)
    assert dx == pytest.approx(mitte / RATE, abs=0.5)
    assert dx + dy == pytest.approx(grenzen[-1] / RATE, abs=1.0)


@braucht_ffmpeg
def test_pegel_erkennt_stille_in_echter_folge(tmp_path):
    a = ton(tmp_path / "a.mp3", 1.0)
    b = ton(tmp_path / "b.mp3", 1.0)
    pcm = tmp_path / "folge.pcm"
    zf.decode_folge([a, b], pcm)
    pe = zf.pegel_aus_pcm(pcm, tmp_path)
    assert len(pe) >= (pcm.stat().st_size // 4) // W - 1
    assert max(pe) > -30  # Ton ist laut
    assert not list(tmp_path.glob("*.pegel.txt"))  # Zwischendatei weg


@braucht_ffmpeg
def test_kodiere_schnitt_prueft_dauer_und_format(tmp_path):
    a = ton(tmp_path / "a.mp3", 1.0)
    pcm = tmp_path / "folge.pcm"
    grenzen, _ = zf.decode_folge([a], pcm)
    ziel = tmp_path / "z.mp3"
    dauer = zf.kodiere_schnitt(pcm, 0, grenzen[0], ziel)
    an = zf.analysiere(ziel)
    assert an.cbr and an.abtastrate == 44100 and an.kanaele == 2
    assert dauer == pytest.approx(grenzen[0] / RATE, abs=0.1)


# --- Ordner-Schnitt (Austausch, Abbruch, Fortsetzen) ----------------------

PUNKTE = ["gebaut", "alt_umbenannt", "neu_umbenannt", "fertig"]


def _zwei_folgen(q: Path, d: Path):
    """Q: zwei Folgen (2 + 1 Originale) mit Merker-Dateien. D: Kopie mit Merker."""
    q.mkdir(parents=True)
    # Zwei Folgen mit je 4 gleich langen Originalen: beide sind zeitgeschnitten (ein Stück je Folge)
    for i in range(1, 9):
        ton(q / f"{i:03d} - Erfunden - {i:02d}.mp3", 1.0)
    ij = {
        "series": "Erfunden", "imported_at": "2026-01-01T10:00:00+00:00",
        "source_path": "source/Hörspiele/Erfunden", "total_tracks": 8,
        "episodes": [
            {"title": "Teil A", "track_start": 1, "track_end": 4},
            {"title": "Teil B", "track_start": 5, "track_end": 8},
        ],
        "erfundenes_feld": "bleibt",
    }
    (q / ".import.json").write_text(json.dumps(ij, ensure_ascii=False), encoding="utf-8")
    d.mkdir(parents=True)
    for i in range(1, 9):
        (d / f"{i:03d} - Erfunden - {i:02d}.mp3").write_bytes((q / f"{i:03d} - Erfunden - {i:02d}.mp3").read_bytes())
    dj = dict(ij, bestandslauf=1)
    (d / ".import.json").write_text(json.dumps(dj, ensure_ascii=False), encoding="utf-8")


def _plan(tmp_path, q, d, nummer=7):
    return skript.plane_schnitt_ordner(nummer, d, q, tmp_path / "arbeit")


@pytest.fixture(autouse=True)
def _abbruch_zuruecksetzen():
    zf._abbruch.clear()
    yield
    zf._abbruch.clear()


@braucht_ffmpeg
def test_plan_zwei_folgen_ein_stueck_je_folge(tmp_path):
    q, d = tmp_path / "Q" / "07", tmp_path / "D" / "07"
    _zwei_folgen(q, d)
    e = _plan(tmp_path, q, d)
    assert e["fehler"] is None
    assert e["tracks_original"] == 8 and e["tracks_neu"] == 2
    assert [f["neu"] for f in e["folgen"]] == [[1, 1], [2, 2]]
    assert all(s["ende"] - s["start"] > 0 for f in e["folgen"] for s in f["stuecke"])
    assert e["folgen"][0]["stuecke"][0]["datei"].startswith("001 - ")
    assert not list((tmp_path / "arbeit").glob("*.pcm"))  # Zwischendateien weg


@braucht_ffmpeg
def test_titelabweichung_ist_fehler(tmp_path):
    q, d = tmp_path / "Q" / "07", tmp_path / "D" / "07"
    _zwei_folgen(q, d)
    ij = json.loads((d / ".import.json").read_text(encoding="utf-8"))
    ij["episodes"][1]["title"] = "Anderer Titel"
    (d / ".import.json").write_text(json.dumps(ij, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(zf.PlanFehler):
        _plan(tmp_path, q, d)


@braucht_ffmpeg
def test_ohne_merker_ist_fehler(tmp_path):
    q, d = tmp_path / "Q" / "07", tmp_path / "D" / "07"
    _zwei_folgen(q, d)
    ij = json.loads((d / ".import.json").read_text(encoding="utf-8"))
    del ij["bestandslauf"]
    (d / ".import.json").write_text(json.dumps(ij, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(zf.PlanFehler):
        _plan(tmp_path, q, d)


@braucht_ffmpeg
def test_ordner_schnitt_erhaelt_felder_und_merker(tmp_path):
    q, d = tmp_path / "Q" / "07", tmp_path / "D" / "07"
    _zwei_folgen(q, d)
    e = _plan(tmp_path, q, d)
    erg = zf.schneide_ordner(
        d, q, e["folgen"], quell_stand=e["quell_stand"], dest_stand=e["dest_stand"],
        arbeit=tmp_path / "arbeit", zusatz={"schnitt": "stille"},
    )
    assert erg["tracks_nachher"] == 2
    ij = json.loads((d / ".import.json").read_text(encoding="utf-8"))
    assert ij["total_tracks"] == 2
    assert ij["erfundenes_feld"] == "bleibt"
    assert ij["bestandslauf"] == 1
    assert ij["schnitt"] == "stille"
    assert [(f["track_start"], f["track_end"]) for f in ij["episodes"]] == [(1, 1), (2, 2)]
    mp3s = zf.mp3_dateien(d)
    assert len(mp3s) == 2
    assert not (d.parent / ".umbau").exists() or not any((d.parent / ".umbau").iterdir())
    assert not (d.parent / "07.alt").exists()


@braucht_ffmpeg
@pytest.mark.parametrize("punkt", PUNKTE)
def test_schnitt_abbruch_an_jedem_punkt(tmp_path, punkt):
    q, d = tmp_path / "Q" / "07", tmp_path / "D" / "07"
    _zwei_folgen(q, d)
    e = _plan(tmp_path, q, d)
    vorher = sorted(p.name for p in d.iterdir())

    def haken(name):
        if name == punkt:
            raise KeyboardInterrupt(name)

    with pytest.raises(KeyboardInterrupt):
        zf.schneide_ordner(
            d, q, e["folgen"], quell_stand=e["quell_stand"], dest_stand=e["dest_stand"],
            arbeit=tmp_path / "arbeit", zusatz={"schnitt": "stille"}, punkt=haken,
        )
    assert not (d.parent / "07.alt").exists()
    neu_steht = punkt in ("neu_umbenannt", "fertig")
    if neu_steht:
        assert len(zf.mp3_dateien(d)) == 2
    else:
        assert sorted(p.name for p in d.iterdir()) == vorher
    # Nach dem Abbruch wieder ausführbar (Wiederanlauf)
    if not neu_steht:
        zf.schneide_ordner(
            d, q, e["folgen"], quell_stand=e["quell_stand"], dest_stand=e["dest_stand"],
            arbeit=tmp_path / "arbeit", zusatz={"schnitt": "stille"},
        )
        assert len(zf.mp3_dateien(d)) == 2


@braucht_ffmpeg
def test_limit_255_wird_geprueft(tmp_path, monkeypatch):
    q, d = tmp_path / "Q" / "07", tmp_path / "D" / "07"
    _zwei_folgen(q, d)
    e = _plan(tmp_path, q, d)
    monkeypatch.setattr(zf, "MAX_TRACKS", 1)
    with pytest.raises(zf.PlanFehler):
        zf.schneide_ordner(
            d, q, e["folgen"], quell_stand=e["quell_stand"], dest_stand=e["dest_stand"],
            arbeit=tmp_path / "arbeit",
        )
    assert not (d.parent / ".umbau").exists() or not any((d.parent / ".umbau").iterdir())


@braucht_ffmpeg
def test_quelle_geaendert_bricht_ab(tmp_path):
    import os
    q, d = tmp_path / "Q" / "07", tmp_path / "D" / "07"
    _zwei_folgen(q, d)
    e = _plan(tmp_path, q, d)
    os.utime(q / "002 - Erfunden - 02.mp3", ns=(1_000_000_000, 1_000_000_000))
    with pytest.raises(zf.QuelleGeaendertFehler):
        zf.schneide_ordner(
            d, q, e["folgen"], quell_stand=e["quell_stand"], dest_stand=e["dest_stand"],
            arbeit=tmp_path / "arbeit",
        )


@braucht_ffmpeg
def test_cli_schnittliste_schneiden_und_fortsetzen(tmp_path):
    q, d = tmp_path / "Q" / "07", tmp_path / "D" / "07"
    _zwei_folgen(q, d)
    plan = tmp_path / "plan.json"
    md = tmp_path / "liste.md"
    arbeit = tmp_path / "arbeit"
    dest, quelle = tmp_path / "D", tmp_path / "Q"
    assert skript.main(["schnittliste", "--dest", str(dest), "--quelle", str(quelle),
                        "--ordner", "07", "--plan", str(plan), "--markdown", str(md),
                        "--arbeit", str(arbeit)]) == 0
    text = md.read_text(encoding="utf-8")
    assert "## Ordner" in text and "Teil A" in text
    assert skript.main(["schneiden", "--dest", str(dest), "--quelle", str(quelle),
                        "--plan", str(plan), "--arbeit", str(arbeit)]) == 0
    assert len(zf.mp3_dateien(d)) == 2
    assert skript.main(["schneiden", "--dest", str(dest), "--quelle", str(quelle),
                        "--plan", str(plan), "--arbeit", str(arbeit)]) == 0
    assert len(zf.mp3_dateien(d)) == 2  # übersprungen, nicht noch einmal geschnitten


@braucht_ffmpeg
def test_cli_titelabweichung_wird_gemeldet_nicht_abgebrochen(tmp_path):
    q, d = tmp_path / "Q" / "07", tmp_path / "D" / "07"
    _zwei_folgen(q, d)
    ij = json.loads((d / ".import.json").read_text(encoding="utf-8"))
    ij["episodes"][0]["title"] = "Falsch"
    (d / ".import.json").write_text(json.dumps(ij, ensure_ascii=False), encoding="utf-8")
    plan = tmp_path / "plan.json"
    assert skript.main(["schnittliste", "--dest", str(tmp_path / "D"), "--quelle", str(tmp_path / "Q"),
                        "--ordner", "07", "--plan", str(plan), "--markdown", str(tmp_path / "m.md"),
                        "--arbeit", str(tmp_path / "arbeit")]) == 0
    daten = json.loads(plan.read_text(encoding="utf-8"))
    assert "Folgentitel" in daten["ordner"][0]["fehler"]
