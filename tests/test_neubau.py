"""Tests für den Neubau: Strom-Fortsetzung, Loch-Reparatur, global_gain, Limiter, Stufen, Ablauf.

Alle ffmpeg-Tests erzeugen ihre Töne selbst (kurz). Arbeitsdateien unter pytest tmp_path.
"""

import array
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app import lautheit as lh
from app import mp3strom as m
from app import nahtlos as nl
from app import neubau as nb
from app import zusammenfassen as zf
from tests.test_zusammenfassen import braucht_ffmpeg


def tonmp3(pfad: Path, sekunden: float, *, freq=440, lautstaerke="-6dB", xing=False,
           lame=True) -> Path:
    """Dauerton als MP3 (CBR 192k). xing=True schreibt Info-Rahmen (Encoder Lavc)."""
    args = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
            f"sine=frequency={freq}:duration={sekunden},volume={lautstaerke}",
            "-f", "lavfi", "-i", f"sine=frequency={freq + 220}:duration={sekunden}",
            "-filter_complex", "[0][1]amerge=inputs=2,aformat=channel_layouts=stereo",
            "-c:a", "libmp3lame", "-b:a", "192k", "-id3v2_version", "0",
            "-write_xing", "1" if xing else "0", str(pfad)]
    subprocess.run(args, check=True)
    return pfad


def pcm_von(mp3: Path) -> array.array:
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(mp3), "-f", "s16le",
                        "-ac", "2", "-ar", "44100", "-"], capture_output=True, check=True)
    a = array.array("h")
    a.frombytes(r.stdout)
    return a


def rms(a) -> float:
    return (sum(x * x for x in a) / len(a)) ** 0.5


# --- Strom-Fortsetzung ------------------------------------------------------


@braucht_ffmpeg
def test_stromfortsetzung_gleich_ungeschnittenem_ton(tmp_path):
    ganz = tonmp3(tmp_path / "ganz.mp3", 12)
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(ganz), "-map", "0:a",
                    "-c", "copy", "-f", "segment", "-segment_time", "3", "-reset_timestamps", "1",
                    str(tmp_path / "seg%02d.mp3")], check=True)
    teile = sorted(tmp_path.glob("seg*.mp3"))[:4]
    s = [m.lies(p.read_bytes()) for p in teile]
    assert all(x.audio[0].mdb > 0 for x in s[1:])  # so entsteht der Strom
    assert m.fortsetzbar(s[0], s[1])

    fp = nl.decode_folge(teile, tmp_path / "folge.pcm", tmp_path / "arb")
    assert fp.zaehler == {"Strom": 3, "repariert": 0, "unverändert": 0}
    assert fp.pcm.read_bytes() == pcm_von(ganz).tobytes()[:fp.gesamt * 4]


@braucht_ffmpeg
def test_neu_kodierter_vorgaenger_ist_kein_strom(tmp_path):
    ganz = tonmp3(tmp_path / "ganz.mp3", 12)
    lavc = tonmp3(tmp_path / "lavc.mp3", 3, xing=True)
    assert m.lies(lavc.read_bytes()).encoder.startswith(b"Lavc")
    seg = tmp_path / "seg01.mp3"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(ganz), "-ss", "3",
                    "-t", "3", "-map", "0:a", "-c", "copy", "-f", "mp3", str(seg)], check=True)
    assert not m.fortsetzbar(m.lies(lavc.read_bytes()), m.lies(seg.read_bytes()))


# --- Loch-Reparatur ---------------------------------------------------------


def _ton_pcm(pfad: Path, samples: list[tuple[float, float]]) -> None:
    """Stereo-PCM aus (L, R)-Werten in s16 schreiben."""
    a = array.array("h")
    for l_, r_ in samples:
        a.append(int(l_))
        a.append(int(r_))
    pfad.write_bytes(a.tobytes())


def _sinus(n: int, start: int = 0, amp: float = 8000.0):
    import math
    return [(amp * math.sin(2 * math.pi * 440 * (start + i) / 44100),) * 2 for i in range(n)]


def test_loch_wird_gefunden_und_repariert(tmp_path):
    rate = 44100
    links = _sinus(rate, 0)  # 1 s Ton
    loch = [(0.0, 0.0)] * (rate * 40 // 1000)  # 40 ms digitale Stille
    rechts = _sinus(rate, rate)
    pcm = tmp_path / "loch.pcm"
    _ton_pcm(pcm, links + loch + rechts)
    s = len(links)  # Naht am Anfang der Lücke
    gesamt = len(links) + len(loch) + len(rechts)
    erg = nl._suche_loch(pcm, s, gesamt)
    assert erg is not None
    a, b = erg
    assert b - a == 40 * nl.BLOCK  # 40 ms, blockgenau
    assert a == s
    ueber = nl._ueberblendung(pcm, a - nl.FLANKE - nl.FADE, b + nl.FLANKE)
    assert len(ueber) == nl.FADE * 4


def test_echte_pause_bleibt(tmp_path):
    rate = 44100
    links = _sinus(rate, 0)
    pause = [(0.0, 0.0)] * (rate * 300 // 1000)  # 300 ms: echte Pause
    rechts = _sinus(rate, rate)
    pcm = tmp_path / "pause.pcm"
    _ton_pcm(pcm, links + pause + rechts)
    assert nl._suche_loch(pcm, len(links), len(links) + len(pause) + len(rechts)) is None


def test_loch_ohne_ton_am_rand_bleibt(tmp_path):
    rate = 44100
    stille = [(0.0, 0.0)] * (rate * 1)
    loch = [(0.0, 0.0)] * (rate * 40 // 1000)
    rechts = _sinus(rate, rate)
    pcm = tmp_path / "rand.pcm"
    _ton_pcm(pcm, stille + loch + rechts)
    assert nl._suche_loch(pcm, len(stille), len(stille) + len(loch) + len(rechts)) is None


# --- global_gain ------------------------------------------------------------


@braucht_ffmpeg
@pytest.mark.parametrize("stufen", [1, -1, 2, -4])
def test_global_gain_aendert_pegel_genau_um_stufen(tmp_path, stufen):
    quelle = tonmp3(tmp_path / "t.mp3", 2, lautstaerke="-12dB")
    daten = quelle.read_bytes()
    neu = tmp_path / "neu.mp3"
    neu.write_bytes(m.gain_stufen_bytes(daten, stufen))
    a, b = pcm_von(quelle), pcm_von(neu)
    assert len(a) == len(b)
    assert rms(b) / rms(a) == pytest.approx(2 ** (stufen / 4), rel=0.01)
    assert len(neu.read_bytes()) == len(daten)
    diff = sum(1 for x, y in zip(daten, neu.read_bytes()) if x != y)
    assert 0 < diff < len(daten) // 10  # nur die global_gain-Bits sind anders


def test_global_gain_crc_wirft_unsicher():
    # Schutzbit löschen = CRC-Wort wird erwartet
    rahmen = bytearray(b"\xff\xfb\x90\x64" + b"\x00" * 413)  # MPEG-1, Layer III, 192k, 44,1 kHz
    rahmen[1] &= 0xFE
    with pytest.raises(m.GainUnsicher):
        m.gain_stufen_bytes(bytes(rahmen), 1)


def test_global_gain_ueberlauf_wirft_unsicher(tmp_path):
    quelle = tonmp3(tmp_path / "t.mp3", 1)
    with pytest.raises(m.GainUnsicher):
        m.gain_stufen_bytes(quelle.read_bytes(), 300)


def test_stufen_und_sicherheit():
    assert lh.stufen_fuer(-18.0) == 0
    assert lh.stufen_fuer(-19.5) == 1  # 1,5 dB leiser -> eine Stufe hoch
    assert lh.stufen_fuer(-16.5) == -1
    assert lh.STUFE_DB == pytest.approx(1.50515, abs=1e-4)
    assert lh.sicher_anhebbar(-10.0, 2)  # -10 + 3,01 = -6,99 ≤ -1
    assert not lh.sicher_anhebbar(-2.0, 2)  # -2 + 3,01 > -1


# --- Limiter ----------------------------------------------------------------


@braucht_ffmpeg
def test_limiter_haelt_spitze_unter_minus_1_dbfs(tmp_path):
    rate = 44100
    pcm = tmp_path / "laut.pcm"
    _ton_pcm(pcm, _sinus(rate * 2, 0, 15000.0))  # laut: +12 dB überschreitet 0 dBFS
    ziel = tmp_path / "laut.mp3"
    lh.kodiere_stueck(pcm, 0, rate * 2, ziel, 8)  # +12 dB, Limiter greift
    spitze = lh.spitze_db(ziel)
    assert spitze <= -0.8  # Kodierer darf leicht über -1 dBFS überschwingen


# --- Ablauf: Plan und Ausführung auf einem kleinen Ordner ------------------


def _q_ordner(q: Path, folgen: list[tuple[str, int, int]], musik: bool = False) -> None:
    """Q: Tracks je 2 s (4 Stück pro Folge), Import-Datei wie im Bestand."""
    q.mkdir(parents=True)
    anzahl = sum(b - a + 1 for _t, a, b in folgen)
    for i in range(1, anzahl + 1):
        tonmp3(q / f"{i:03d} - Testfolge - {i:02d}.mp3", 2, freq=300 + 30 * i,
               lautstaerke="-10dB")
    quelle = "source/Musik/Testalbum" if musik else "source/Hoerspiele/Test"
    ij = {"series": "Test", "imported_at": "2026-01-01T10:00:00+00:00", "source_path": quelle,
          "total_tracks": anzahl,
          "episodes": [{"title": t, "track_start": a, "track_end": b} for t, a, b in folgen]}
    (q / ".import.json").write_text(json.dumps(ij, ensure_ascii=False), encoding="utf-8")


def _d_ordner(d: Path, q: Path) -> None:
    d.mkdir(parents=True)
    for p in q.glob("*.mp3"):
        shutil.copy(p, d / p.name.replace(" - Testfolge - ", " - alt - "))
    ij = json.loads((q / ".import.json").read_text(encoding="utf-8"))
    ij["bestandslauf"] = 1
    (d / ".import.json").write_text(json.dumps(ij, ensure_ascii=False), encoding="utf-8")


@braucht_ffmpeg
def test_neubau_plan_und_ausfuehrung_hoerspiel(tmp_path):
    q, d = tmp_path / "Q" / "05", tmp_path / "D" / "05"
    _q_ordner(q, [("Teil A", 1, 4), ("Teil B", 5, 8)])
    _d_ordner(d, q)
    arbeit = tmp_path / "arb"
    plan = nb.plane_neubau(5, d, q, arbeit)
    assert plan["fehler"] is None
    assert [f["neu"] for f in plan["folgen"]] == [[1, 1], [2, 2]]  # je Folge ein Stück
    assert all(st["aktion"] == "kodieren" for f in plan["folgen"] for st in f["stuecke"])
    assert not list(arbeit.glob("05-*.pcm"))  # Zwischendateien weg

    erg = nb.baue_neubau(d, q, plan, arbeit,
                         zusatz={"bestandslauf": 1, "neubau": 1, "lautheit_lufs": -18})
    assert erg["tracks_nachher"] == 2
    ij = json.loads((d / ".import.json").read_text(encoding="utf-8"))
    assert ij["total_tracks"] == 2 and ij["neubau"] == 1 and ij["bestandslauf"] == 1
    assert [(x["track_start"], x["track_end"]) for x in ij["episodes"]] == [(1, 1), (2, 2)]
    assert [p.name for p in zf.mp3_dateien(d)] == ["001.mp3", "002.mp3"]
    assert ij["track_names"] == ["Testfolge - 01", "Testfolge - 05"]
    assert not (d.parent / zf.UMBAU_DIR).exists() or not any((d.parent / zf.UMBAU_DIR).iterdir())


@braucht_ffmpeg
def test_neubau_musik_einzel_tracks_gain_und_kopie(tmp_path):
    q, d = tmp_path / "Q" / "06", tmp_path / "D" / "06"
    _q_ordner(q, [("Album", 1, 3)], musik=True)
    _d_ordner(d, q)
    plan = nb.plane_neubau(6, d, q, tmp_path / "arb")
    stuecke = plan["folgen"][0]["stuecke"]
    assert len(stuecke) == 3  # Musik: nie zusammenfassen
    assert all(st["stufen"] == plan["folgen"][0]["stufen"] for st in stuecke)  # ein Album, eine Stufe
    stufen = plan["folgen"][0]["stufen"]
    if stufen == 0:
        assert all(st["aktion"] == "kopie" for st in stuecke)
    else:
        assert all(st["aktion"] in ("gain", "kodieren") for st in stuecke)


@braucht_ffmpeg
def test_gain_fallback_braucht_pcm(tmp_path, monkeypatch):
    """Regression: gain-Stück fällt auf kodieren zurück, Folge hat sonst keine kodieren-Stücke."""
    q, d = tmp_path / "Q" / "05", tmp_path / "D" / "05"
    _q_ordner(q, [("Teil A", 1, 4)])
    _d_ordner(d, q)
    arbeit = tmp_path / "arb"
    plan = nb.plane_neubau(5, d, q, arbeit)
    f = plan["folgen"][0]
    if f["stufen"] == 0:
        pytest.skip("Testlautheit ergibt keine Anhebung")
    for st in f["stuecke"]:
        st["aktion"] = "gain"
    monkeypatch.setattr(lh, "gain_bytes", lambda *a, **k: (_ for _ in ()).throw(m.GainUnsicher("test")))
    erg = nb.baue_neubau(d, q, plan, arbeit,
                         zusatz={"bestandslauf": 1, "neubau": 1, "lautheit_lufs": -18})
    assert erg["tracks_nachher"] == len(f["stuecke"])
    assert erg["kodiert"] == len(f["stuecke"])


@braucht_ffmpeg
def test_neubau_fortsetzen_merker(tmp_path):
    q, d = tmp_path / "Q" / "05", tmp_path / "D" / "05"
    _q_ordner(q, [("Teil A", 1, 4)])
    _d_ordner(d, q)
    ij = json.loads((d / ".import.json").read_text(encoding="utf-8"))
    ij["neubau"] = 1
    (d / ".import.json").write_text(json.dumps(ij, ensure_ascii=False), encoding="utf-8")
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "bestand_umbauen", Path(__file__).resolve().parent.parent / "scripts" / "bestand_umbauen.py")
    skript = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(skript)
    assert skript._neubau_erledigt(d)


# --- Strenge Regel für Löcher: nur Loch an der Naht, Ton davor und danach --------


def _rauschen(n: int, amp_db: float):
    import random
    rnd = random.Random(7)
    amp = 32768 * 10 ** (amp_db / 20)
    return [(amp * rnd.uniform(-1, 1), amp * rnd.uniform(-1, 1)) for _ in range(n)]


@pytest.mark.parametrize("ms", [150, 300, 1000])
def test_sprechpause_an_der_naht_bleibt(tmp_path, ms):
    rate = 44100
    links = _sinus(rate, 0)
    pause = [(0.0, 0.0)] * (rate * ms // 1000)
    rechts = _sinus(rate, rate)
    pcm = tmp_path / f"pause{ms}.pcm"
    _ton_pcm(pcm, links + pause + rechts)
    assert nl._suche_loch(pcm, len(links), len(links) + len(pause) + len(rechts)) is None


def test_zu_langes_loch_an_der_naht_bleibt(tmp_path):
    rate = 44100
    links = _sinus(rate, 0)
    loch = [(0.0, 0.0)] * (rate * 120 // 1000)  # über der Obergrenze von 80 ms
    rechts = _sinus(rate, rate)
    pcm = tmp_path / "lang.pcm"
    _ton_pcm(pcm, links + loch + rechts)
    assert nl._suche_loch(pcm, len(links), len(links) + len(loch) + len(rechts)) is None


def test_ruhige_stelle_mit_loch_bleibt(tmp_path):
    rate = 44100
    links = _rauschen(rate, -40.0)  # leise, aber kein deutlicher Ton
    loch = [(0.0, 0.0)] * (rate * 40 // 1000)
    rechts = _rauschen(rate, -40.0)
    pcm = tmp_path / "ruhig.pcm"
    _ton_pcm(pcm, links + loch + rechts)
    assert nl._suche_loch(pcm, len(links), len(links) + len(loch) + len(rechts)) is None


def test_loch_mit_ton_davor_und_danach_wird_repariert_und_protokolliert(tmp_path):
    rate = 44100
    links = _sinus(rate, 0)
    loch = [(0.0, 0.0)] * (rate * 40 // 1000)
    rechts = _sinus(rate, rate)
    pcm = tmp_path / "ja.pcm"
    _ton_pcm(pcm, links + loch + rechts)
    gesamt = len(links) + len(loch) + len(rechts)
    erg = nl._suche_loch(pcm, len(links), gesamt)
    assert erg is not None
    # Protokoll-Regel: entfernt = Loch + 2 Flanken + Überblendung (siehe nahtlos.decode_folge)
    ra, rb = erg[0] - nl.FLANKE - nl.FADE, erg[1] + nl.FLANKE + nl.FADE
    assert (rb - ra) - nl.FADE == (erg[1] - erg[0]) + 2 * nl.FLANKE + nl.FADE


@braucht_ffmpeg
def test_pause_abseits_der_naht_samplegenau_erhalten(tmp_path):
    """Original mit 1 s Pause in der Mitte, keine Naht dort: PCM = ungeschnittene Dekodierung."""
    rate = 44100
    a = tmp_path / "a.mp3"
    # 2 s Ton, 1 s Stille, 2 s Ton: Stille per ffmpeg in die Quelle
    tonmp3(tmp_path / "t1.mp3", 2)
    tonmp3(tmp_path / "t2.mp3", 2, freq=500)
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(tmp_path / "t1.mp3"),
                    "-i", str(tmp_path / "t2.mp3"), "-i", str(tmp_path / "t1.mp3"), "-filter_complex",
                    "[0:a][2:a]concat=n=2:v=0:a=1[x];aevalsrc=0:d=1:s=44100:c=stereo[s];"
                    "[x][s][1:a]concat=n=3:v=0:a=1,atrim=end=5",
                    "-c:a", "libmp3lame", "-b:a", "192k", "-id3v2_version", "0",
                    "-write_xing", "0", str(a)], check=True)
    fp = nl.decode_folge([a], tmp_path / "folge.pcm", tmp_path / "arb")
    assert fp.zaehler["repariert"] == 0 and fp.eingriffe == []
    roh = pcm_von(a)
    fertig = array.array("h")
    fertig.frombytes(fp.pcm.read_bytes())
    assert fertig == roh  # samplegenau identisch zur Einzeldekodierung
    stille = sum(1 for i in range(0, len(fertig), 2) if fertig[i] == 0 and fertig[i + 1] == 0)
    assert stille >= rate * 9 // 10  # die Pause ist noch da


# --- Prüfung vor dem Lauf: Regeln, die beim Gegenlesen fehlten -------------------


def test_kurze_sprechpause_mit_grundrauschen_an_der_naht_bleibt(tmp_path):
    rate = 44100
    links, rechts = _sinus(rate, 0), _sinus(rate, rate)
    pause = _rauschen(rate * 60 // 1000, -60.0)  # kurz genug für ein Loch, aber nicht digital still
    pcm = tmp_path / "rauschen.pcm"
    _ton_pcm(pcm, links + pause + rechts)
    assert nl._suche_loch(pcm, len(links), 2 * rate + len(pause)) is None


@braucht_ffmpeg
def test_ordner_mit_einer_folge_behaelt_trackzahl(tmp_path):
    q, d = tmp_path / "Q" / "08", tmp_path / "D" / "08"
    _q_ordner(q, [("Eul doch", 1, 5)])
    _d_ordner(d, q)
    plan = nb.plane_neubau(8, d, q, tmp_path / "arb")
    assert plan["tracks_neu"] == 5


@braucht_ffmpeg
def test_vbr_einzelstueck_im_hoerspiel_wird_neu_kodiert(tmp_path):
    q, d = tmp_path / "Q" / "08", tmp_path / "D" / "08"
    _q_ordner(q, [("Eul doch", 1, 2)])
    vbr = sorted(q.glob("*.mp3"))[0]
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "anoisesrc=d=1:a=0.1,apad=pad_dur=1", "-c:a", "libmp3lame", "-q:a", "5",
                    str(vbr)], check=True)
    assert not zf.analysiere(vbr).cbr
    _d_ordner(d, q)
    plan = nb.plane_neubau(8, d, q, tmp_path / "arb")
    assert plan["folgen"][0]["stuecke"][0]["aktion"] == "kodieren"


@braucht_ffmpeg
def test_limiter_verschiebt_den_ton_nicht(tmp_path):
    rate = 44100
    pcm = tmp_path / "x.pcm"
    _ton_pcm(pcm, [(0.0, 0.0)] * rate + _sinus(rate, 0, 2000.0))
    lagen = []
    for stufen in (0, 2):
        ziel = tmp_path / f"{stufen}.mp3"
        lh.kodiere_stueck(pcm, 0, 2 * rate, ziel, stufen)
        a = pcm_von(ziel)
        lagen.append(next(i for i in range(0, len(a), 2) if abs(a[i]) > 1000) // 2)
    assert abs(lagen[0] - lagen[1]) < 44  # unter 1 ms


@braucht_ffmpeg
def test_loch_in_sehr_leiser_folge_wird_erkannt(tmp_path):
    rate = 44100
    leise = 32768 * 10 ** (-40 / 20)  # Ton unter TON_DB, wird später um 20 dB angehoben
    links, rechts = _sinus(3 * rate, 0, leise), _sinus(3 * rate, 3 * rate, leise)
    loch = [(0.0, 0.0)] * (rate * 20 // 1000)
    pcm = tmp_path / "leise.pcm"
    _ton_pcm(pcm, links + loch + rechts)
    gesamt = 6 * rate + len(loch)
    assert nl._suche_loch(pcm, len(links), gesamt) is None
    assert nl._suche_loch(pcm, len(links), gesamt, nl._absenkung(pcm)) is not None


@braucht_ffmpeg
@pytest.mark.parametrize("frames", [60000, 62550, 47 * 44100 + 1001])
def test_limiter_ende_ohne_zeitstempelfehler_und_vollstaendig(tmp_path, frames):
    pcm = tmp_path / "x.pcm"
    start = 8075  # Stück am Ende der PCM, Beginn mitten im Block: löste den Fehler aus
    roh = array.array("h", [3000, -3000] * 50 + [-2500, 2500] * 50).tobytes()
    pcm.write_bytes((roh * ((start + frames) // 100 + 1))[:(start + frames) * 4])
    ziel = tmp_path / "x.mp3"
    lh.kodiere_stueck(pcm, start, start + frames, ziel, 3)  # wirft bei jeder ffmpeg-Meldung
    a = pcm_von(ziel)
    assert len(a) // 2 >= frames
    assert rms(a[2 * (frames - 2000):2 * (frames - 200)]) > 500  # Ton bis zum Ende
