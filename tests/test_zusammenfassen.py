"""Tests für app/zusammenfassen.py: Planung, Analyse, Kodierung, Ordneraustausch.

Alle Töne sind erzeugt (ffmpeg lavfi). Arbeitsdaten nur unter tmp_path.
Ohne ffmpeg/ffprobe werden die ffmpeg-Tests übersprungen, die Planung läuft immer.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from app import config
from app import karten as karten_modul
from app import kurznamen
from app import zusammenfassen as zf
from app.scanner import build_dest_name, track_titel
from app.zusammenfassen import PlanFehler, Stueck

braucht_ffmpeg = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
    reason="ffmpeg/ffprobe fehlt",
)


@pytest.fixture(autouse=True)
def _abbruch_zuruecksetzen():
    zf._abbruch.clear()
    yield
    zf._abbruch.clear()


def F(titel, a, b):
    return {"title": titel, "track_start": a, "track_end": b}


def ton(pfad: Path, sekunden=1.0, sr=44100, kanaele=2, args=("-b:a", "192k"), xing=False) -> Path:
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={sekunden}",
        "-ac", str(kanaele), "-ar", str(sr), "-c:a", "libmp3lame", *args,
        "-id3v2_version", "0",
    ]
    if not xing:
        cmd += ["-write_xing", "0"]
    cmd.append(str(pfad))
    subprocess.run(cmd, check=True)
    return pfad


# --- Planung (rein, ohne ffmpeg) ------------------------------------------


def test_einzeltrack_cbr_wird_uebernommen():
    p = zf.plane([F("A", 1, 1)], [10.0], [True])
    assert p.stuecke == [Stueck(1, (1,), "uebernehmen", 10.0)]
    assert p.folgen == [{"title": "A", "track_start": 1, "track_end": 1}]


def test_einzeltrack_vbr_wird_kodiert():
    p = zf.plane([F("A", 1, 1)], [10.0], [False])
    assert p.stuecke == [Stueck(1, (1,), "kodieren", 10.0)]


def test_track_ueber_fuenf_minuten_bleibt_allein():
    p = zf.plane([F("A", 1, 3)], [100.0, 320.0, 50.0], [True, True, True])
    assert [s.quellen for s in p.stuecke] == [(1,), (2,), (3,)]
    assert [s.aktion for s in p.stuecke] == ["uebernehmen"] * 3


def test_genau_300_sekunden_passen_noch_zusammen():
    p = zf.plane([F("A", 1, 2)], [150.0, 150.0], [False, False])
    assert len(p.stuecke) == 1
    assert p.stuecke[0].quellen == (1, 2)
    assert p.stuecke[0].dauer == 300.0


def test_301_sekunden_werden_getrennt():
    p = zf.plane([F("A", 1, 2)], [150.0, 150.5], [True, True])
    assert [s.quellen for s in p.stuecke] == [(1,), (2,)]


def test_nie_ueber_folgengrenze():
    p = zf.plane([F("A", 1, 2), F("B", 3, 4)], [100.0] * 4, [True] * 4)
    assert [s.quellen for s in p.stuecke] == [(1, 2), (3, 4)]
    assert p.folgen == [
        {"title": "A", "track_start": 1, "track_end": 1},
        {"title": "B", "track_start": 2, "track_end": 2},
    ]


def test_eine_folge_wird_aufgefuellt_bis_300():
    p = zf.plane([F("A", 1, 6)], [60.0] * 6, [True] * 6)
    assert [s.quellen for s in p.stuecke] == [(1, 2, 3, 4, 5), (6,)]
    assert [s.aktion for s in p.stuecke] == ["kodieren", "uebernehmen"]
    assert p.folgen == [{"title": "A", "track_start": 1, "track_end": 2}]


def test_vbr_allein_ohne_zusammenfassen_bleibt_gleiche_zahl():
    p = zf.plane([F("A", 1, 2)], [60.0, 60.0], [True, False], zusammenfassen=False)
    assert [s.aktion for s in p.stuecke] == ["uebernehmen", "kodieren"]
    assert len(p.stuecke) == 2
    assert p.folgen == [{"title": "A", "track_start": 1, "track_end": 2}]


def test_vbr_in_gruppe_wird_kodiert():
    p = zf.plane([F("A", 1, 2)], [60.0, 60.0], [False, True])
    assert p.stuecke == [Stueck(1, (1, 2), "kodieren", 120.0)]


def test_ohne_zusammenfassen_bleibt_trackzahl_gleich():
    p = zf.plane([F("A", 1, 5)], [10.0] * 5, [True] * 5, zusammenfassen=False)
    assert len(p.stuecke) == 5
    assert all(s.aktion == "uebernehmen" for s in p.stuecke)


def test_luecke_in_folgen_ist_fehler():
    with pytest.raises(PlanFehler):
        zf.plane([F("A", 1, 2), F("B", 4, 5)], [10.0] * 5, [True] * 5)


def test_folgen_decken_nicht_alle_tracks_ab():
    with pytest.raises(PlanFehler):
        zf.plane([F("A", 1, 2)], [10.0] * 3, [True] * 3)


def test_cbr_und_dauern_unterschiedlich_lang():
    with pytest.raises(PlanFehler):
        zf.plane([F("A", 1, 2)], [10.0, 10.0], [True])


def test_dateiname_kurz_und_titel_lesbar():
    assert build_dest_name(3) == "003.mp3"
    assert track_titel("007 - Erfunden - 01") == "Erfunden - 01"
    assert track_titel("007 - 16 - Erfunden") == "16 - Erfunden"  # nur die Tracknummer fällt weg
    assert track_titel("001") == "001"


def test_track_titel_aus_json_sonst_aus_dateinamen():
    kurz = [Path("001.mp3"), Path("002.mp3")]
    lang = [Path("001 - A.mp3"), Path("002 - B.mp3")]
    assert zf.track_titel_liste(kurz, {"track_names": ["X", "Y"]}) == ["X", "Y"]
    assert zf.track_titel_liste(lang, {}) == ["A", "B"]
    assert zf.track_titel_liste(lang, {"track_names": ["nur einer"]}) == ["A", "B"]


@braucht_ffmpeg
def test_erneutes_zusammenfassen_mit_kurzen_namen_behaelt_titel(ordner):
    assert kurznamen.benenne_um(ordner) == "umbenennen"
    assert [p.name for p in zf.mp3_dateien(ordner)] == [f"{i:03d}.mp3" for i in range(1, 5)]
    plan = _plan(ordner)
    zf.umbau_ordner(ordner, plan.stuecke, plan.folgen)
    daten = zf.lies_import_json(ordner)
    assert [p.name for p in zf.mp3_dateien(ordner)] == ["001.mp3", "002.mp3", "003.mp3"]
    assert daten["track_names"] == ["Erfunden - 01", "Erfunden - 03", "Erfunden - 04"]
    assert daten["total_tracks"] == 3


def test_ein_oder_zwei_ausreisser_am_ende_sind_fremdbytes():
    pakete = [(626, 0.026)] * 10 + [(300, 0.026)]
    frames, verworfen = zf._ohne_fremdbytes(pakete)
    assert verworfen == 1 and len(frames) == 10
    pakete = [(626, 0.026)] * 10 + [(300, 0.026), (120, 0.026)]
    frames, verworfen = zf._ohne_fremdbytes(pakete)
    assert verworfen == 2 and len(frames) == 10


def test_viele_abweichende_frames_am_ende_bleiben_vbr():
    # Mehr als zwei Ausreißer am Ende sind echte VBR-Frames und werden nicht verworfen
    pakete = [(626, 0.026)] * 10 + [(104, 0.026)] * 5
    frames, verworfen = zf._ohne_fremdbytes(pakete)
    assert verworfen == 0 and len(frames) == 15


def test_kurz_entfernt_ffmpeg_praefixe_und_dubletten():
    text = (
        "[mp3float @ 0x1] Header missing\n"
        "[aist#0:0/mp3 @ 0x2] [dec:mp3float @ 0x3] Error submitting packet to decoder: x\n"
        "[mp3float @ 0x1] Header missing\n"
        "Last message repeated 1 times"
    )
    kurz = zf._kurz(text)
    assert kurz == "Header missing; Error submitting packet to decoder: x"
    assert "0x" not in kurz


# --- Analyse (ffprobe) ------------------------------------------------------


@braucht_ffmpeg
def test_xing_rahmen_zaehlt_nicht(tmp_path):
    mit = zf.analysiere(ton(tmp_path / "mit.mp3", 3, xing=True))
    ohne = zf.analysiere(ton(tmp_path / "ohne.mp3", 3, xing=False))
    assert mit.cbr and ohne.cbr
    assert mit.dauer == pytest.approx(ohne.dauer, abs=1e-6)
    assert abs(mit.bitrate - 192_000) <= 2_000
    assert mit.warnungen == ()


@braucht_ffmpeg
def test_vbr_wird_erkannt(tmp_path):
    a = zf.analysiere(ton(tmp_path / "v.mp3", 3, args=("-q:a", "4")))
    assert not a.cbr
    assert "VBR" in a.warnungen


@braucht_ffmpeg
def test_fremdbytes_am_ende_machen_cbr_nicht_zu_vbr(tmp_path):
    p = ton(tmp_path / "c.mp3", 3)
    ohne = zf.analysiere(p)
    with open(p, "ab") as f:
        f.write(b"\x00" * 300)
    mit = zf.analysiere(p)
    assert mit.cbr
    assert mit.dauer == pytest.approx(ohne.dauer, abs=0.05)


@braucht_ffmpeg
def test_abtastrate_und_mono_werden_gemeldet(tmp_path):
    a = zf.analysiere(ton(tmp_path / "m.mp3", 1, sr=22050, kanaele=1, args=("-b:a", "64k")))
    assert a.cbr
    assert a.abtastrate == 22050
    assert a.kanaele == 1
    assert "mono" in a.warnungen
    assert "Abtastrate 22050 Hz" in a.warnungen


# --- Kodierung --------------------------------------------------------------


@braucht_ffmpeg
def test_kodiere_mischt_bitraten_und_abtastraten(tmp_path):
    a = ton(tmp_path / "a.mp3", 1.2, sr=44100, args=("-b:a", "320k"))
    b = ton(tmp_path / "b.mp3", 0.8, sr=48000, kanaele=1, args=("-b:a", "128k"))
    ziel = tmp_path / "ziel.mp3"
    erg = zf.kodiere([a, b], ziel)
    an = zf.analysiere(ziel)
    assert an.cbr
    assert an.abtastrate == 44100
    assert an.kanaele == 2
    assert abs(an.bitrate - 192_000) <= 2_000
    assert erg.quell_dauer == pytest.approx(2.0, abs=0.1)
    assert abs(erg.ziel_dauer - erg.quell_dauer) <= zf.TOLERANZ_DAUER


@braucht_ffmpeg
def test_kodiere_einzelquelle(tmp_path):
    a = ton(tmp_path / "a.mp3", 1.0, args=("-q:a", "4"))
    ziel = tmp_path / "ziel.mp3"
    zf.kodiere([a], ziel)
    assert zf.analysiere(ziel).cbr


@braucht_ffmpeg
def test_kodiere_lehnt_vorhandenes_ziel_ab(tmp_path):
    a = ton(tmp_path / "a.mp3", 1.0)
    ziel = tmp_path / "ziel.mp3"
    ziel.write_bytes(b"x")
    with pytest.raises(zf.KodierFehler):
        zf.kodiere([a], ziel)
    assert ziel.read_bytes() == b"x"


# --- Ordneraustausch --------------------------------------------------------

ORIGINAL_JSON = {
    "series": "Erfundene Serie",
    "imported_at": "2026-01-01T10:00:00+00:00",
    "source_path": "source/Hörspiele/Erfunden",
    "total_tracks": 4,
    "episodes": [F("Erfundene A", 1, 2), F("Erfundene B", 3, 3), F("Erfundene C", 4, 4)],
    "erfundenes_zusatzfeld": "bleibt",
}


@pytest.fixture
def ordner(tmp_path):
    """Ordner 07 mit vier Tracks: CBR, VBR, CBR mono 22,05 kHz, VBR allein."""
    dest = tmp_path / "sd"
    d = dest / "07"
    d.mkdir(parents=True)
    ton(d / "001 - Erfunden - 01.mp3", 1.0)
    ton(d / "002 - Erfunden - 02.mp3", 1.0, args=("-q:a", "4"))
    ton(d / "003 - Erfunden - 03.mp3", 0.9, sr=22050, kanaele=1, args=("-b:a", "64k"))
    ton(d / "004 - Erfunden - 04.mp3", 1.1, args=("-q:a", "4"))
    (d / ".import.json").write_text(json.dumps(ORIGINAL_JSON, ensure_ascii=False), encoding="utf-8")
    return d


def _plan(d: Path):
    mp3s = zf.mp3_dateien(d)
    analysen = [zf.analysiere(p) for p in mp3s]
    folgen = zf.lies_import_json(d)["episodes"]
    return zf.plane(folgen, [a.dauer for a in analysen], [a.cbr for a in analysen])


def _kein_umbau_rest(dest: Path) -> bool:
    """.umbau darf nach dem Lauf nur noch leer existieren (entfernt das Skript)."""
    umbau = dest / ".umbau"
    return not umbau.exists() or not any(umbau.iterdir())


def _zustand(d: Path):
    return {p.name: p.read_bytes() for p in sorted(d.iterdir()) if p.is_file()}


@braucht_ffmpeg
def test_ordner_umbau_erhaelt_zusatzfelder_und_bildet_stuecke(ordner):
    vorher = _zustand(ordner)
    stand = zf.dateien_stand(ordner)
    plan = _plan(ordner)
    original_uebernommen = vorher["003 - Erfunden - 03.mp3"]

    erg = zf.umbau_ordner(ordner, plan.stuecke, plan.folgen, stand=stand,
                          zusatz={"bestandslauf": 1})

    assert erg["tracks_vorher"] == 4
    assert erg["tracks_nachher"] == 3
    assert erg["kodiert"] == 2
    assert erg["uebernommen"] == 1

    daten = json.loads((ordner / ".import.json").read_text(encoding="utf-8"))
    assert daten["total_tracks"] == 3
    assert daten["track_names"] == ["Erfunden - 01", "Erfunden - 03", "Erfunden - 04"]
    assert daten["episodes"] == [
        {"title": "Erfundene A", "track_start": 1, "track_end": 1},
        {"title": "Erfundene B", "track_start": 2, "track_end": 2},
        {"title": "Erfundene C", "track_start": 3, "track_end": 3},
    ]
    assert daten["erfundenes_zusatzfeld"] == "bleibt"
    assert daten["series"] == "Erfundene Serie"
    assert daten["bestandslauf"] == 1

    mp3s = zf.mp3_dateien(ordner)
    assert len(mp3s) == 3
    kodiert_1 = zf.analysiere(mp3s[0])
    assert kodiert_1.cbr and kodiert_1.abtastrate == 44100 and kodiert_1.kanaele == 2
    assert zf.analysiere(mp3s[2]).cbr
    assert mp3s[1].read_bytes() == original_uebernommen  # Hardlink: gleicher Inhalt
    assert _kein_umbau_rest(ordner.parent)
    assert not (ordner.parent / "07.alt").exists()


@braucht_ffmpeg
def test_quelle_geaendert_bricht_ohne_tausch_ab(ordner):
    stand = zf.dateien_stand(ordner)
    plan = _plan(ordner)
    vorher = _zustand(ordner)
    datei = ordner / "002 - Erfunden - 02.mp3"
    os.utime(datei, ns=(1_000_000_000, 1_000_000_000))

    with pytest.raises(zf.QuelleGeaendertFehler):
        zf.umbau_ordner(ordner, plan.stuecke, plan.folgen, stand=stand)

    assert _kein_umbau_rest(ordner.parent)
    assert not (ordner.parent / "07.alt").exists()
    assert {k: v for k, v in _zustand(ordner).items() if k != ".import.json"} == {
        k: v for k, v in vorher.items() if k != ".import.json"
    }


@braucht_ffmpeg
@pytest.mark.parametrize("punkt", ["gebaut", "alt_umbenannt", "neu_umbenannt", "fertig"])
def test_abbruch_an_jedem_punkt_des_austauschs(ordner, punkt):
    stand = zf.dateien_stand(ordner)
    plan = _plan(ordner)
    vorher = _zustand(ordner)

    def haken(name):
        if name == punkt:
            raise KeyboardInterrupt(name)

    with pytest.raises(KeyboardInterrupt):
        zf.umbau_ordner(ordner, plan.stuecke, plan.folgen, stand=stand, punkt=haken)

    # Vor dem Umbenennen zurück auf Original, danach steht der neue Ordner
    neu_steht = punkt in ("neu_umbenannt", "fertig")
    assert not (ordner.parent / "07.alt").exists()
    assert _kein_umbau_rest(ordner.parent) or not any((ordner.parent / ".umbau").iterdir())
    if neu_steht:
        assert len(zf.mp3_dateien(ordner)) == 3
    else:
        assert _zustand(ordner) == vorher

    if not neu_steht:
        erg = zf.umbau_ordner(ordner, plan.stuecke, plan.folgen, stand=stand)
        assert erg["tracks_nachher"] == 3
        assert len(zf.mp3_dateien(ordner)) == 3


@braucht_ffmpeg
def test_wiederanlauf_nach_halbem_tausch_rollt_zurueck(ordner):
    stand = zf.dateien_stand(ordner)
    plan = _plan(ordner)
    vorher = _zustand(ordner)
    # Absturz nach dem ersten Umbenennen: NN.alt da, NN fehlt, Neubau liegt unfertig daneben
    zf.umbau_pfade(ordner)[0].parent.mkdir()
    (zf.umbau_pfade(ordner)[0]).mkdir()
    (zf.umbau_pfade(ordner)[0] / "halb.mp3").write_bytes(b"x")
    os.rename(ordner, ordner.with_name("07.alt"))

    erg = zf.umbau_ordner(ordner, plan.stuecke, plan.folgen, stand=stand)

    assert erg["tracks_nachher"] == 3
    assert not ordner.with_name("07.alt").exists()
    assert _kein_umbau_rest(ordner.parent)


@braucht_ffmpeg
def test_wiederanlauf_nach_tausch_vor_loeschen_raeumt_alt_weg(ordner):
    stand = zf.dateien_stand(ordner)
    plan = _plan(ordner)
    zf.umbau_ordner(ordner, plan.stuecke, plan.folgen, stand=stand, zusatz={"bestandslauf": 1})
    # Absturz nach dem Tausch: alter Ordner liegt noch als NN.alt
    alt = ordner.with_name("07.alt")
    alt.mkdir()
    (alt / "rest.mp3").write_bytes(b"x")

    zf.wiederherstellen(ordner)

    assert not alt.exists()
    assert zf.bestandslauf_erledigt(ordner)
    assert len(zf.mp3_dateien(ordner)) == 3


@braucht_ffmpeg
def test_karten_akzeptiert_ergebnis(ordner, monkeypatch):
    stand = zf.dateien_stand(ordner)
    plan = _plan(ordner)
    zf.umbau_ordner(ordner, plan.stuecke, plan.folgen, stand=stand, zusatz={"bestandslauf": 1})
    monkeypatch.setattr(config, "DEST_DIR", ordner.parent)

    karte = karten_modul.build_karten()

    assert [e["nummer"] for e in karte["ordner"]] == [7]
    assert karte["ordner"][0]["folgen"] == [
        {"titel": "Erfundene A", "von": 1, "bis": 1},
        {"titel": "Erfundene B", "von": 2, "bis": 2},
        {"titel": "Erfundene C", "von": 3, "bis": 3},
    ]
    assert karte["fehler"] == []
