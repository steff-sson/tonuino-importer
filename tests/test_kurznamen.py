"""Bestand auf kurze Namen umstellen: nur Namen ändern sich, wiederholbar, bei Fehlern bleibt alles."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import pytest

from app import config, karten, kurznamen
from app import zusammenfassen as zf

spec = importlib.util.spec_from_file_location(
    "kurznamen_skript", Path(__file__).resolve().parent.parent / "scripts" / "kurznamen.py")
skript = importlib.util.module_from_spec(spec)
spec.loader.exec_module(skript)


@pytest.fixture
def dest(tmp_path, monkeypatch):
    d = tmp_path / "sd"
    monkeypatch.setattr(config, "DEST_DIR", d)
    for sonder in ("advert", "mp3"):
        (d / sonder).mkdir(parents=True)
        (d / sonder / "0001 - lang.mp3").write_bytes(b"x")
    for n, anzahl in ((1, 3), (2, 12)):
        o = d / f"{n:02d}"
        o.mkdir()
        for i in range(1, anzahl + 1):
            p = o / f"{i:03d} - 16 - Größe - {i:02d}.mp3"
            p.write_bytes(bytes([n, i]) * 50)
            os.utime(p, ns=(10**18 + i, 10**18 + i))
        (o / "cover.jpg").write_bytes(b"bild")
        (o / ".import.json").write_text(json.dumps({
            "series": f"Serie {n}", "imported_at": "2026-01-01T10:00:00+00:00", "total_tracks": anzahl,
            "episodes": [{"title": "A", "track_start": 1, "track_end": anzahl, "zusatz": 1}], "neubau": 1}))
    (d / "03").mkdir()
    return d


def zustand(d: Path) -> dict:
    return {str(p.relative_to(d)): (p.stat().st_ino, p.stat().st_mtime_ns)
            for p in d.rglob("*") if p.is_file()}


def test_ohne_ausfuehren_aendert_nichts(dest, capsys):
    vorher = zustand(dest)
    assert skript.main(["--dest", str(dest)]) == 0
    assert zustand(dest) == vorher
    assert "Umzubenennen: 15 Tracks in 2 Ordnern" in capsys.readouterr().out


def test_umbenennen_erhaelt_inhalt_zeit_und_karten_und_ist_wiederholbar(dest, capsys):
    vorher = zustand(dest)
    daten = zf.lies_import_json(dest / "02")
    liste = karten.build_karten()["ordner"]
    assert skript.main(["--dest", str(dest), "--ausfuehren"]) == 0
    nachher = zustand(dest)
    for i in range(1, 13):
        assert nachher[f"02/{i:03d}.mp3"] == vorher[f"02/{i:03d} - 16 - Größe - {i:02d}.mp3"]
    assert len(nachher) == len(vorher)
    assert nachher["02/cover.jpg"] == vorher["02/cover.jpg"]
    assert nachher["advert/0001 - lang.mp3"] == vorher["advert/0001 - lang.mp3"]
    assert zf.lies_import_json(dest / "02") == {
        **daten, "track_names": [f"16 - Größe - {i:02d}" for i in range(1, 13)]}
    assert karten.build_karten()["ordner"] == liste
    assert not (dest / ".umbau").exists()

    assert skript.main(["--dest", str(dest), "--ausfuehren"]) == 0
    assert zustand(dest) == nachher
    assert "bereits kurz: 2" in capsys.readouterr().out


def test_nur_waehlt_ordner(dest):
    assert skript.main(["--dest", str(dest), "--nur", "1", "--ausfuehren"]) == 0
    assert (dest / "01" / "001.mp3").exists() and not (dest / "02" / "001.mp3").exists()


@pytest.mark.parametrize("stoerung", ["luecke", "anzahl", "kurz_ohne_titel", "unterordner"])
def test_unstimmiger_ordner_bleibt_und_wird_gemeldet(dest, stoerung):
    o = dest / "01"
    erster = o / "001 - 16 - Größe - 01.mp3"
    if stoerung == "luecke":
        erster.unlink()
    elif stoerung == "anzahl":
        (o / "004 - mehr.mp3").write_bytes(b"x")
    elif stoerung == "kurz_ohne_titel":
        erster.rename(o / "001.mp3")
    else:
        (o / "unter").mkdir()
    vorher = {k: v for k, v in zustand(dest).items() if k.startswith("01/")}
    assert skript.main(["--dest", str(dest), "--ausfuehren"]) == 1
    assert {k: v for k, v in zustand(dest).items() if k.startswith("01/")} == vorher
    assert (dest / "02" / "001.mp3").exists()  # die übrigen Ordner laufen weiter


def test_halber_tausch_wird_zuerst_zurueckgerollt(dest):
    (dest / "01").rename(dest / "01.alt")
    assert skript.main(["--dest", str(dest)]) == 1
    assert skript.main(["--dest", str(dest), "--ausfuehren"]) == 0
    assert (dest / "01" / "003.mp3").exists() and not (dest / "01.alt").exists()
    assert kurznamen.pruefe(dest / "01")[0] == "fertig"
