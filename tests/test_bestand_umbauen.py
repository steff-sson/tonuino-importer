"""Ende-zu-Ende-Tests für scripts/bestand_umbauen.py (liste, umbauen).

Erfundene Serien unter tmp_path, Töne per ffmpeg erzeugt.
"""

import importlib.util
import json
import fcntl
import os
import shutil
import signal
from pathlib import Path

import pytest

from app import config
from app import karten as karten_modul
from app import zusammenfassen as zf
from tests.test_zusammenfassen import F, braucht_ffmpeg, ton

SKRIPT = Path(__file__).resolve().parent.parent / "scripts" / "bestand_umbauen.py"


def _lade_skript():
    spec = importlib.util.spec_from_file_location("bestand_umbauen", SKRIPT)
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


skript = _lade_skript()


@pytest.fixture(autouse=True)
def _zustand_zuruecksetzen():
    zf._abbruch.clear()
    alt = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
    yield
    zf._abbruch.clear()
    for s, h in alt.items():
        signal.signal(s, h)


def _json(pfad, daten):
    pfad.write_text(json.dumps(daten, ensure_ascii=False), encoding="utf-8")


@pytest.fixture
def dest(tmp_path):
    d = tmp_path / "sd"
    d.mkdir()

    # 01: Mehrfolgen-Serie, gemischt (CBR, VBR, mono 22,05 kHz)
    o1 = d / "01"
    o1.mkdir()
    ton(o1 / "001 - Erfunden - 01.mp3", 1.0)
    ton(o1 / "002 - Erfunden - 02.mp3", 1.0, args=("-q:a", "4"))
    ton(o1 / "003 - Erfunden - 03.mp3", 0.9, sr=22050, kanaele=1, args=("-b:a", "64k"))
    ton(o1 / "004 - Erfunden - 04.mp3", 1.0)
    _json(o1 / ".import.json", {
        "series": "Erfundene Serie", "imported_at": "2026-01-01T10:00:00+00:00",
        "source_path": "source/Hörspiele/Erfunden", "total_tracks": 4,
        "episodes": [F("Teil A", 1, 2), F("Teil B", 3, 4)], "erfundenes_feld": 7,
    })

    # 02: Einzelfolge mit VBR
    o2 = d / "02"
    o2.mkdir()
    ton(o2 / "001 - Einzel - 01.mp3", 1.0, args=("-q:a", "4"))
    ton(o2 / "002 - Einzel - 02.mp3", 1.0)
    _json(o2 / ".import.json", {
        "series": "Einzel", "imported_at": "2026-01-01T10:00:00+00:00",
        "source_path": "source/Hörspiele/Einzel", "total_tracks": 2,
        "episodes": [F("Einzel", 1, 2)],
    })

    # 03: Musik, Einzelfolge mit VBR: wird ausgelassen
    o3 = d / "03"
    o3.mkdir()
    ton(o3 / "001 - Album - 01.mp3", 1.0, args=("-q:a", "4"))
    _json(o3 / ".import.json", {
        "series": "Album", "imported_at": "2026-01-01T10:00:00+00:00",
        "source_path": "source/Musik/Album", "total_tracks": 1,
        "episodes": [F("Album", 1, 1)],
    })

    # 04: ohne .import.json, wird ignoriert
    o4 = d / "04"
    o4.mkdir()
    ton(o4 / "001 - Fremd - 01.mp3", 1.0)
    return d


def _stand(d):
    return {str(p.relative_to(d)): (p.stat().st_size, p.stat().st_mtime_ns)
            for p in sorted(d.rglob("*")) if p.is_file()}


@braucht_ffmpeg
def test_liste_veraendert_dest_nicht(dest, tmp_path):
    vorher = _stand(dest)
    plan = tmp_path / "plan.json"
    md = tmp_path / "liste.md"

    assert skript.main(["liste", "--dest", str(dest), "--plan", str(plan), "--markdown", str(md)]) == 0

    assert _stand(dest) == vorher
    daten = json.loads(plan.read_text(encoding="utf-8"))
    nummern = [e["nummer"] for e in daten["ordner"]]
    assert nummern == [1, 2]
    assert {a["nummer"]: a["grund"] for a in daten["ausgelassen"]} == {3: "Musik"}
    e1 = daten["ordner"][0]
    assert e1["zusammenfassen"] is True
    assert e1["tracks_vorher"] == 4
    assert e1["tracks_nachher"] < 4
    assert e1["stand"], "Stand jeder Quelldatei fehlt"
    text = md.read_text(encoding="utf-8")
    assert "## Summen" in text and "## Karten neu schreiben" in text


@braucht_ffmpeg
def test_umbauen_fuehrt_plan_aus_und_setzt_merker(dest, tmp_path):
    plan = tmp_path / "plan.json"
    md = tmp_path / "liste.md"
    skript.main(["liste", "--dest", str(dest), "--plan", str(plan), "--markdown", str(md)])

    assert skript.main(["umbauen", "--dest", str(dest), "--plan", str(plan)]) == 0

    for nr in (1, 2):
        assert zf.bestandslauf_erledigt(dest / f"{nr:02d}")
    daten01 = json.loads((dest / "01" / ".import.json").read_text(encoding="utf-8"))
    assert daten01["erfundenes_feld"] == 7
    assert daten01["total_tracks"] == len(zf.mp3_dateien(dest / "01"))
    # Alle Tracks in 01 sind CBR (kodierte Stücke 192 kbit/s, übernommene unverändert)
    for p in zf.mp3_dateien(dest / "01"):
        assert zf.analysiere(p).cbr
    assert len(zf.mp3_dateien(dest / "02")) == 2
    assert not (dest / ".umbau").exists() or not any((dest / ".umbau").iterdir())
    assert not any(p.name.endswith(".alt") for p in dest.iterdir())
    # Musik unangetastet
    assert [p.name for p in (dest / "03").glob("*.mp3")] == ["001 - Album - 01.mp3"]


@braucht_ffmpeg
def test_fortsetzen_ueberspringt_fertige_ordner(dest, tmp_path, capsys):
    plan = tmp_path / "plan.json"
    skript.main(["liste", "--dest", str(dest), "--plan", str(plan), "--markdown", str(tmp_path / "m.md")])
    assert skript.main(["umbauen", "--dest", str(dest), "--plan", str(plan)]) == 0
    capsys.readouterr()

    assert skript.main(["umbauen", "--dest", str(dest), "--plan", str(plan)]) == 0

    ausgabe = capsys.readouterr().out
    assert ausgabe.count("bereits umgebaut, übersprungen") == 2


@braucht_ffmpeg
def test_geaenderte_quelle_fehler_nur_dieser_ordner(dest, tmp_path):
    plan = tmp_path / "plan.json"
    skript.main(["liste", "--dest", str(dest), "--plan", str(plan), "--markdown", str(tmp_path / "m.md")])
    alt_02 = sorted(p.name for p in (dest / "02").iterdir())
    os.utime(dest / "02" / "001 - Einzel - 01.mp3", ns=(1_000_000_000, 1_000_000_000))

    assert skript.main(["umbauen", "--dest", str(dest), "--plan", str(plan)]) == 1

    assert sorted(p.name for p in (dest / "02").iterdir()) == alt_02
    assert not zf.bestandslauf_erledigt(dest / "02")
    assert zf.bestandslauf_erledigt(dest / "01")
    assert not (dest / ".umbau").exists()


@braucht_ffmpeg
def test_nur_filter(dest, tmp_path):
    plan = tmp_path / "plan.json"
    skript.main(["liste", "--dest", str(dest), "--plan", str(plan), "--markdown", str(tmp_path / "m.md")])

    assert skript.main(["umbauen", "--dest", str(dest), "--plan", str(plan), "--nur", "2"]) == 0

    assert zf.bestandslauf_erledigt(dest / "02")
    assert not zf.bestandslauf_erledigt(dest / "01")


@braucht_ffmpeg
def test_sperre_gegen_zweiten_lauf(dest, tmp_path):
    plan = tmp_path / "plan.json"
    skript.main(["liste", "--dest", str(dest), "--plan", str(plan), "--markdown", str(tmp_path / "m.md")])
    with open(f"{plan}.lock", "w") as sperre:
        fcntl.flock(sperre, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert skript.main(["umbauen", "--dest", str(dest), "--plan", str(plan)]) == 2
    assert not zf.bestandslauf_erledigt(dest / "01")


@braucht_ffmpeg
def test_karten_akzeptiert_umgebaute_ordner(dest, tmp_path, monkeypatch):
    plan = tmp_path / "plan.json"
    skript.main(["liste", "--dest", str(dest), "--plan", str(plan), "--markdown", str(tmp_path / "m.md")])
    skript.main(["umbauen", "--dest", str(dest), "--plan", str(plan)])
    monkeypatch.setattr(config, "DEST_DIR", dest)

    karte = karten_modul.build_karten()

    nummern = sorted(e["nummer"] for e in karte["ordner"])
    assert {1, 2} <= set(nummern)  # 03 (Musik) bleibt unverändert auf der Karte
    assert [f["bis"] for f in karte["ordner"][0]["folgen"]][-1] == karte["ordner"][0]["tracks"]
    assert not [f for f in karte["fehler"] if f["nummer"] in (1, 2)]
