"""Tests: Auswahl je Folge (stur zeitgeschnitten), Notlösung ab 180 s, Abstand, Behalten im Schnitt."""

import hashlib
import json

import pytest

from app import zusammenfassen as zf
from tests.test_schnitt import RATE, pegel, sek, samples, skript
from tests.test_zusammenfassen import braucht_ffmpeg, ton


@pytest.mark.parametrize("laengen, erwartet", [
    ([300.0] * 4, True),
    ([300.0, 300.5, 299.2, 301.0], True),
    ([300.0, 301.0, 300.0, 301.0], True),  # genau ±1 s zählt
    ([300.0] * 4 + [100.0], True),  # 4 von 5 = 80 %
    ([300.0] * 3, False),  # zu wenige Originale
    ([300.0] * 3 + [100.0], False),  # 3 von 4 = 75 %
    ([300.0, 302.0, 304.0, 306.0], False),  # keine zwei im ±1-s-Cluster
    ([], False),
])
def test_zeitschnitt_regel(laengen, erwartet):
    assert zf.ist_zeitgeschnitten(laengen) is erwartet


def test_notloesung_ab_180_s_findet_leise_stelle():
    gesamt = samples(360)
    schnitte = zf.plane_schnitte(pegel(360, leise=[(185, 186, -30.0)]), [], gesamt)
    assert schnitte[0].ohne_stille is True
    assert 185 <= sek(schnitte[0].ende) <= 186


def test_notloesung_nicht_vor_180_s():
    gesamt = samples(360)
    schnitte = zf.plane_schnitte(pegel(360, leise=[(150, 170, -30.0)]), [], gesamt)
    assert schnitte[0].ohne_stille is True
    assert sek(schnitte[0].ende) >= 180


def test_abstand_schnitt_leiser_als_median():
    # 20 s Musik bei -20 dB, am Schnitt bei 10 s eine Lücke bei -50 dB, die das ganze 300-ms-Fenster deckt
    pe = pegel(20, leise=[(9.8, 10.2, -50.0)])
    erg = zf.schnitt_abstand(pe, [samples(10.0)], [])
    assert erg["schnitte"][0] > 20
    assert erg["naehte"] == []


def test_abstand_naht_gleich_laut_ist_nahe_null():
    pe = pegel(20)
    erg = zf.schnitt_abstand(pe, [], [samples(5.0)])
    assert len(erg["naehte"]) == 1
    assert abs(erg["naehte"][0]) < 0.5
