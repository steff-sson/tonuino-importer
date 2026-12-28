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


def _gemischt(tmp_path):
    """Q: Folge A = 4 gleich lange Originale (zeitgeschnitten), Folge B = 2 ungleiche (behalten)."""
    q, d = tmp_path / "Q" / "07", tmp_path / "D" / "07"
    q.mkdir(parents=True)
    namen = ["001 - Erfunden - 01.mp3", "002 - Erfunden - 02.mp3", "003 - Erfunden - 03.mp3",
             "004 - Erfunden - 04.mp3", "005 - Erfunden - 05.mp3", "006 - Erfunden - 06.mp3"]
    dauern = [1.0, 1.0, 1.0, 1.0, 0.5, 2.0]
    for name, s in zip(namen, dauern):
        ton(q / name, s)
    ij = {
        "series": "Erfunden", "imported_at": "2026-01-01T10:00:00+00:00",
        "source_path": "source/Hörspiele/Erfunden", "total_tracks": 6,
        "episodes": [
            {"title": "Teil A", "track_start": 1, "track_end": 4},
            {"title": "Teil B", "track_start": 5, "track_end": 6},
        ],
    }
    (q / ".import.json").write_text(json.dumps(ij, ensure_ascii=False), encoding="utf-8")
    d.mkdir(parents=True)
    for name in namen:
        (d / name).write_bytes((q / name).read_bytes() + b"D")  # D unterscheidet sich von Q
    (d / ".import.json").write_text(
        json.dumps(dict(ij, bestandslauf=1), ensure_ascii=False), encoding="utf-8")
    return q, d


@braucht_ffmpeg
def test_gemischt_behaltene_folge_bitgleich_und_lueckenlos(tmp_path):
    q, d = _gemischt(tmp_path)
    arbeit = tmp_path / "arbeit"
    e = skript.plane_schnitt_ordner(7, d, q, arbeit)
    assert e["fehler"] is None and e["uebersprungen"] is None
    assert [f["behalten"] for f in e["folgen"]] == [False, True]
    assert e["folgen_neu"] == 1 and e["folgen_gesamt"] == 2
    assert e["tracks_neu"] == 3
    assert e["folgen"][1]["jetzt"] == [5, 6] and e["folgen"][1]["neu"] == [2, 3]

    erg = zf.schneide_ordner(
        d, q, e["folgen"], quell_stand=e["quell_stand"], dest_stand=e["dest_stand"],
        arbeit=arbeit, zusatz={"schnitt": "stille"},
    )
    assert erg["tracks_nachher"] == 3
    ij = json.loads((d / ".import.json").read_text(encoding="utf-8"))
    assert [(x["track_start"], x["track_end"]) for x in ij["episodes"]] == [(1, 1), (2, 3)]
    assert ij["total_tracks"] == 3 and ij["bestandslauf"] == 1 and ij["schnitt"] == "stille"
    mp3s = zf.mp3_dateien(d)
    assert [p.name[:3] for p in mp3s] == ["001", "002", "003"]
    # Behaltene Stücke sind bitgleich zu den D-Dateien vor dem Schnitt
    alt_5 = (q / "005 - Erfunden - 05.mp3").read_bytes() + b"D"
    alt_6 = (q / "006 - Erfunden - 06.mp3").read_bytes() + b"D"
    assert hashlib.sha256(mp3s[1].read_bytes()).digest() == hashlib.sha256(alt_5).digest()
    assert hashlib.sha256(mp3s[2].read_bytes()).digest() == hashlib.sha256(alt_6).digest()


@braucht_ffmpeg
def test_ordner_ohne_zeitgeschnittene_folge_wird_uebersprungen(tmp_path):
    q, d = _gemischt(tmp_path)
    # Drei Folgen zu je zwei Originalen: keine erreicht die Mindestzahl von 4
    episoden = [{"title": "Teil A", "track_start": 1, "track_end": 2},
                {"title": "Teil B", "track_start": 3, "track_end": 4},
                {"title": "Teil C", "track_start": 5, "track_end": 6}]
    for pfad in (q, d):
        ij = json.loads((pfad / ".import.json").read_text(encoding="utf-8"))
        ij["episodes"] = episoden
        (pfad / ".import.json").write_text(json.dumps(ij, ensure_ascii=False), encoding="utf-8")
    e = skript.plane_schnitt_ordner(7, d, q, tmp_path / "arbeit")
    assert e["uebersprungen"]
    assert e["folgen"] == [] and e["tracks_neu"] == 6 and e["folgen_gesamt"] == 3
