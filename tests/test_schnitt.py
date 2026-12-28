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
