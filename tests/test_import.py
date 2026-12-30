"""Import: Vorschau-Plan, Zusammenfassen, Limit, Anhängen, Ersetzen, Abbruch, Start-Regeln.

Reine Planungstests brauchen kein ffmpeg. Tests mit echten Dateien sind mit braucht_ffmpeg markiert.
Der echte Bestand wird nie benutzt: DEST und Arbeitsverzeichnis liegen in tmp.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config
from app import importlauf as il
from app import importplan as ip
from app import karten as karten_modul
from app import kurznamen
from app import zusammenfassen as zf
from app.main import app
from app.routers import import_ as import_router
from tests.test_neubau import tonmp3
from tests.test_zusammenfassen import braucht_ffmpeg


# --- Helfer ---------------------------------------------------------------


def orig(name: str, dauer: float, cbr: bool = True, abtast: int = 44100, kanal: int = 2,
         pfad: str | None = None) -> dict:
    return {"pfad": pfad or f"/quelle/{name}", "name": name, "dauer": dauer, "cbr": cbr,
            "bitrate": 192000.0, "abtastrate": abtast, "kanaele": kanal, "warnungen": []}


def ungleich(i: int) -> float:
    """Ungleiche Tracklängen (1–7 s in 1,5-s-Schritten), damit die Zeit-Schnitt-Regel nicht greift."""
    return 1.0 + (i % 5) * 1.5


def eingabe(folgen: list[tuple[str, int]], dauer=5.0, musik: bool = False,
            cbr: bool = True) -> dict:
    """Eingabe ohne Platte: je Folge (Titel, Anzahl Tracks). dauer: Zahl oder Funktion(Index)."""
    originale, episoden = [], []
    n = 0
    for titel, anzahl in folgen:
        a = n + 1
        for j in range(anzahl):
            n += 1
            d = dauer(n) if callable(dauer) else dauer
            originale.append(orig(f"{titel}-{j + 1:03d}.mp3", d, cbr))
        episoden.append({"title": titel, "track_start": a, "track_end": n})
    return {"serie": "Test", "quellen": ["/quelle/Test"], "musik": musik, "episoden": episoden,
            "originale": originale, "quelle_stand": []}


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


@pytest.fixture(autouse=True)
def _saubere_umgebung(tmp_path, monkeypatch):
    """DEST und Arbeitsverzeichnis in tmp. Abbruchflag und Planspeicher nach jedem Test zurücksetzen."""
    dest = tmp_path / "dest"
    dest.mkdir()
    monkeypatch.setattr(config, "DEST_DIR", dest)
    monkeypatch.setattr(config, "IMPORT_ARBEIT", tmp_path / "arbeit")
    monkeypatch.setattr(il, "_mount_typ", lambda p: "ext4")  # /tmp ist oft ein RAM-Laufwerk
    ip._plaene.clear()
    yield dest
    zf.abbruch_zuruecksetzen()
    ip._plaene.clear()


@pytest.fixture
def dest(_saubere_umgebung):
    return _saubere_umgebung


@pytest.fixture
def mp3s(tmp_path):
    """Kurze echte MP3s, CBR 192 kbit/s, 44,1 kHz, stereo."""
    d = tmp_path / "mp3"
    d.mkdir()
    eins = d / "eins.mp3"
    tonmp3(eins, 1)
    return d


def ordner_mit_tracks(dest: Path, nummer: int, anzahl: int, vorlage: Path, *, extra: dict | None = None) -> Path:
    """Ordner NN mit `anzahl` MP3s (001 … 00N) und .import.json mit einer Folge."""
    o = dest / f"{nummer:02d}"
    o.mkdir()
    for i in range(1, anzahl + 1):
        shutil.copy(vorlage / "eins.mp3", o / f"{i:03d} - Alt - {i:02d}.mp3")
    daten = {"series": "Alt", "imported_at": "2026-01-01T10:00:00+00:00", "source_path": "/alt",
             "total_tracks": anzahl,
             "episodes": [{"title": "Alt", "track_start": 1, "track_end": anzahl}],
             "bestandslauf": 1}
    daten.update(extra or {})
    (o / ".import.json").write_text(json.dumps(daten, ensure_ascii=False), encoding="utf-8")
    return o


def quelle_mit_folgen(tmp: Path, folgen: dict[str, int], vorlage: Path) -> Path:
    """Quelle mit Unterordnern je Folge (Name → Anzahl Tracks). Tracks sind Kopien von eins.mp3."""
    q = tmp / "quelle" / "Hoerspiel"
    for titel, anzahl in folgen.items():
        (q / titel).mkdir(parents=True)
        for i in range(1, anzahl + 1):
            shutil.copy(vorlage / "eins.mp3", q / titel / f"{i:02d} - Track {i}.mp3")
    return q


def plan_aus_quelle(quelle: Path, zusammenfassen: bool = True) -> dict:
    eing = ip.pruefe_quellen([quelle])
    plan = ip.baue_plan(eing, zusammenfassen=zusammenfassen)
    ip.ablegen(plan, eing)
    return plan


# --- Reine Planung (ohne ffmpeg) -------------------------------------------


def test_sortierung_natsort_bei_folgen(tmp_path):
    """Folge 2 vor Folge 10: natürliche Sortierung, nicht lexikografisch."""
    from app.scanner import _get_visible_subdirs
    base = tmp_path / "s"
    for name in ["Folge 10", "Folge 2", "Folge 1"]:
        (base / name).mkdir(parents=True)
    assert [p.name for p in _get_visible_subdirs(base)] == ["Folge 1", "Folge 2", "Folge 10"]


def test_zusammenfassen_bis_300_sekunden():
    """Stücke wie zf._gruppen mit höchstens 300 s, nie über Folgengrenzen."""
    e = eingabe([("A", 60)], dauer=lambda i: 10.0 + (i % 5) * 1.5)  # 780 s, ungleich lang
    dauern = [o["dauer"] for o in e["originale"]]
    erwartet = len(zf._gruppen(list(range(1, 61)), dauern, 300.0, True))
    plan = ip.baue_plan(e, zusammenfassen=True)
    assert plan["folgen"][0]["tracks_nachher"] == erwartet
    assert 1 < erwartet < 60
    assert plan["folgen"][0]["kodierungen_sicher"] == erwartet


def test_limit_nach_zusammenfassen_gilt_erst_auf_das_ergebnis():
    """400 Tracks: ohne Zusammenfassen über dem Limit (Ablehnung), mit Zusammenfassen darunter."""
    e = eingabe([("Kurz", 400)], dauer=ungleich)
    plan = ip.baue_plan(e, zusammenfassen=True)
    assert plan["folgen"][0]["tracks_nachher"] < 255
    with pytest.raises(ip.ImportFehler, match="Maximum"):
        ip.baue_plan(e, zusammenfassen=False)


def test_einzelne_folge_ueber_limit_wird_klar_abgelehnt():
    with pytest.raises(ip.ImportFehler, match="passt nicht in einen Ordner"):
        ip.baue_plan(eingabe([("Riesig", 300)], dauer=1.0), zusammenfassen=False)


def test_schalter_aus_behaelt_trackzahl():
    e = eingabe([("A", 60)], dauer=ungleich)
    plan = ip.baue_plan(e, zusammenfassen=False)
    assert plan["folgen"][0]["tracks_nachher"] == 60
    assert plan["folgen"][0]["zeitgeschnitten"] is False
    assert plan["zusammenfassen"] is False


def test_musik_zusammenfassen_gesperrt():
    e = eingabe([("Album", 60)], dauer=10.0, musik=True)
    plan = ip.baue_plan(e, zusammenfassen=True)
    assert plan["zusammenfassen"] is False
    assert plan["zusammenfassen_gesperrt"] is True
    assert plan["folgen"][0]["tracks_nachher"] == 60


def test_musik_schalter_an_wird_serverseitig_abgelehnt(dest):
    e = eingabe([("Album", 3)], dauer=10.0, musik=True)
    plan = ip.baue_plan(e, zusammenfassen=False)
    ip.ablegen(plan, e)
    with pytest.raises(ip.ImportFehler, match="Musik"):
        ip.neu_mit_optionen(plan["id"], True)


def test_zeitschnitt_bekommt_obergrenze_statt_fester_zahl():
    """Vier gleich lange Originale (je 2000 s) → nach Zeit zerschnitten, höchstens floor(8000/180)+1 Stücke."""
    plan = ip.baue_plan(eingabe([("Zeit", 4)], dauer=2000.0), zusammenfassen=True)
    f = plan["folgen"][0]
    assert f["zeitgeschnitten"] is True
    assert f["obergrenze"] is True
    assert f["tracks_nachher"] == ip.obergrenze_stuecke(8000.0) == 45
    assert plan["gesamt_obergrenze"] is True


def test_teile_nur_an_folgengrenzen_und_unter_255():
    folgen = [{"title": "1", "tracks_nachher": 200, "obergrenze": False},
              {"title": "2", "tracks_nachher": 200, "obergrenze": False},
              {"title": "3", "tracks_nachher": 10, "obergrenze": False}]
    teile = ip._teile_bilden(folgen)
    assert [t["folgen"] for t in teile] == [[0], [1, 2]]
    assert [t["tracks"] for t in teile] == [200, 210]


def test_vorschlag_zusammenhaengend():
    frei = [1, 2, 5, 6, 7]
    assert ip.vorschlag_zusammenhaengend(3, frei) == [5, 6, 7]
    assert ip.vorschlag_zusammenhaengend(2, frei) == [1, 2]
    assert ip.vorschlag_zusammenhaengend(6, frei) == []


def test_ziel_ersetzen_ueber_limit_abgelehnt(dest):
    with pytest.raises(ip.ImportFehler, match="Maximum"):
        ip.pruefe_ziel(5, "ersetzen", 256)


def test_ziel_anhaengen_voll_abgelehnt(dest):
    o = dest / "05"
    o.mkdir()
    for i in range(1, 251):
        (o / f"{i:03d} - x.mp3").write_bytes(b"")
    (o / ".import.json").write_text(json.dumps({"series": "x", "total_tracks": 250,
                                                 "episodes": [{"title": "x", "track_start": 1, "track_end": 250}]}))
    with pytest.raises(ip.ImportFehler, match="Maximum"):
        ip.pruefe_ziel(5, "anhaengen", 10)


def test_ziel_anhaengen_luecke_abgelehnt(dest):
    o = dest / "05"
    o.mkdir()
    for nr in (1, 3):
        (o / f"{nr:03d} - x.mp3").write_bytes(b"")
    (o / ".import.json").write_text(json.dumps({"series": "x", "episodes": [], "total_tracks": 2}))
    with pytest.raises(ip.ImportFehler, match="Lücken"):
        ip.pruefe_ziel(5, "anhaengen", 1)


@pytest.mark.parametrize("name, nummer", [
    ("001.mp3", 1), ("001 - Titel.mp3", 1), ("012 – Titel.mp3", 12), ("0001.mp3", None), ("Titel.mp3", None)])
def test_track_nummer_kurz_und_alt(name, nummer):
    assert ip.track_nummer(name) == nummer


@pytest.mark.parametrize("folgen", [
    [], None, [{"title": "A", "track_start": 1, "track_end": 1}],
    [{"title": " ", "track_start": 1, "track_end": 2}]], ids=["leer", "fehlt", "lücke", "ohne Namen"])
def test_ohne_vollstaendige_folgenzuordnung_kein_anhaengen_und_kein_schreiben(dest, folgen):
    o = dest / "05"
    o.mkdir()
    for nr in (1, 2):
        (o / f"{nr:03d}.mp3").write_bytes(b"")
    daten = {"series": "x", "total_tracks": 2, "episodes": folgen}
    (o / ".import.json").write_text(json.dumps(daten))
    with pytest.raises(ip.ImportFehler, match="Folgen und Tracknummern"):
        ip.pruefe_ziel(5, "anhaengen", 1)
    assert ip.pruefe_ziel(5, "ersetzen", 1) == 2  # Ersetzen repariert den Ordner
    with pytest.raises(zf.PlanFehler):
        zf._schreibe_ij_datei(o, o, daten)


@braucht_ffmpeg
def test_neu_geschnittene_folge_hat_namen_und_nummern(tmp_path, mp3s, dest):
    q = quelle_mit_folgen(tmp_path, {"Folge 1": 5, "Folge 2": 5}, mp3s)  # gleich lang: Schnitt nach Zeit
    plan = plan_aus_quelle(q)
    assert all(f["zeitgeschnitten"] for f in plan["folgen"])
    il.fuehre_aus(plan, ip.pruefe_teile_auswahl(plan, [{"index": 0, "ordner": 5, "modus": "ersetzen"}]))
    assert zf.lies_import_json(dest / "05")["episodes"] == [
        {"title": "Folge 1", "track_start": 1, "track_end": 1},
        {"title": "Folge 2", "track_start": 2, "track_end": 2}]


def test_ziel_anhaengen_ohne_import_json_abgelehnt(dest):
    o = dest / "05"
    o.mkdir()
    (o / "001 - x.mp3").write_bytes(b"")
    with pytest.raises(ip.ImportFehler, match="keine .import.json"):
        ip.pruefe_ziel(5, "anhaengen", 1)


def test_leere_ordner_zaehlen_als_frei(dest):
    (dest / "03").mkdir()  # leer
    (dest / "04").mkdir()
    (dest / "04" / "001 - x.mp3").write_bytes(b"")  # belegt
    frei = ip.freie_ordner()
    assert 3 in frei
    assert 4 not in frei
    assert 1 in frei  # nicht existierende Ordner sind frei


# --- Quelle, Start-Regeln (mit echten Dateien) -------------------------------


@braucht_ffmpeg
def test_scan_liest_dauern_und_plan_mit_id(tmp_path, mp3s, dest):
    q = quelle_mit_folgen(tmp_path, {"Folge 10": 2, "Folge 2": 1}, mp3s)
    eing = ip.pruefe_quellen([q])
    assert [e["title"] for e in sorted(eing["episoden"], key=lambda e: e["track_start"])] == ["Folge 2", "Folge 10"]
    assert all(o["dauer"] > 0.5 and o["cbr"] for o in eing["originale"])
    plan = ip.baue_plan(eing, zusammenfassen=False)
    assert plan["id"] and plan["gesamt_vorher"] == 3


@braucht_ffmpeg
def test_quelle_geaendert_ist_veraltet(tmp_path, mp3s, dest):
    q = quelle_mit_folgen(tmp_path, {"Folge 1": 1}, mp3s)
    plan = plan_aus_quelle(q)
    neu = q / "Folge 1" / "01 - Track 1.mp3"
    neu.write_bytes(neu.read_bytes() + b"\x00")  # Größe ändert sich
    with pytest.raises(ip.PlanVeraltetFehler, match="Vorschau neu laden"):
        il.pruefe_start(plan["id"], [{"index": 0, "ordner": 5, "modus": "ersetzen"}])


@braucht_ffmpeg
def test_zweiter_start_409_und_quelle_409_per_http(tmp_path, mp3s, dest, monkeypatch):
    q = quelle_mit_folgen(tmp_path, {"Folge 1": 1}, mp3s)
    plan = plan_aus_quelle(q)
    client = TestClient(app)

    # zweiter Start, während ein Import läuft
    assert import_router._import_sperre.acquire(blocking=False)
    try:
        r = client.post("/api/import/start", json={"plan_id": plan["id"],
                                                   "teile": [{"index": 0, "ordner": 5, "modus": "ersetzen"}]})
        assert r.status_code == 409
        assert "läuft bereits" in r.json()["error"]
    finally:
        import_router._import_sperre.release()

    # Quelle geändert → 409 mit Hinweis
    (q / "Folge 1" / "01 - Track 1.mp3").write_bytes(b"x" * 10)
    r = client.post("/api/import/start", json={"plan_id": plan["id"],
                                               "teile": [{"index": 0, "ordner": 5, "modus": "ersetzen"}]})
    assert r.status_code == 409
    assert "Vorschau neu laden" in r.json()["error"]


def test_unbekannter_plan_ist_409(dest):
    client = TestClient(app)
    r = client.post("/api/import/start", json={"plan_id": "gibtsnicht",
                                               "teile": [{"index": 0, "ordner": 5, "modus": "ersetzen"}]})
    assert r.status_code == 409


# --- Schreiben (echte MP3s, ffmpeg) ------------------------------------------


@braucht_ffmpeg
def test_import_neu_schreibt_natsort_und_karte_passt(tmp_path, mp3s, dest):
    q = quelle_mit_folgen(tmp_path, {"Folge 10": 1, "Folge 2": 1}, mp3s)
    plan = plan_aus_quelle(q, zusammenfassen=False)
    auswahl = ip.pruefe_teile_auswahl(plan, [{"index": 0, "ordner": 5, "modus": "ersetzen"}])
    erg = il.fuehre_aus(plan, auswahl)
    ziel = dest / "05"
    assert sorted(p.name for p in ziel.glob("*.mp3")) == ["001.mp3", "002.mp3"]
    ij = json.loads((ziel / ".import.json").read_text(encoding="utf-8"))
    assert [(e["title"], e["track_start"], e["track_end"]) for e in ij["episodes"]] == [
        ("Folge 2", 1, 1), ("Folge 10", 2, 2)]
    assert ij["total_tracks"] == 2
    assert ij["track_names"] == ["Track 1", "Track 1"]
    assert erg["teile"][0]["tracks_nachher"] == 2
    karte = karten_modul.build_karten()
    assert any(o["nummer"] == 5 and o["tracks"] == 2 for o in karte["ordner"])


@braucht_ffmpeg
@pytest.mark.parametrize("kurz", [False, True], ids=["alte Namen", "kurze Namen"])
def test_anhaengen_laesst_bestehendes_bitgleich(tmp_path, mp3s, dest, kurz):
    alt = ordner_mit_tracks(dest, 5, 2, mp3s, extra={"zusatz": "bleibt"})
    if kurz:
        kurznamen.benenne_um(alt)
    vorher = [(sha(p), p.stat().st_mtime_ns) for p in zf.mp3_dateien(alt)]
    q = quelle_mit_folgen(tmp_path, {"Neu": 1}, mp3s)
    plan = plan_aus_quelle(q, zusammenfassen=False)
    auswahl = ip.pruefe_teile_auswahl(plan, [{"index": 0, "ordner": 5, "modus": "anhaengen"}])
    il.fuehre_aus(plan, auswahl)

    nachher = zf.mp3_dateien(dest / "05")
    assert [p.name for p in nachher] == ["001.mp3", "002.mp3", "003.mp3"]
    assert [(sha(p), p.stat().st_mtime_ns) for p in nachher[:2]] == vorher
    ij = json.loads((dest / "05" / ".import.json").read_text(encoding="utf-8"))
    assert ij["total_tracks"] == 3
    assert ij["track_names"] == ["Alt - 01", "Alt - 02", "Track 1"]
    assert [(e["title"], e["track_start"], e["track_end"]) for e in ij["episodes"]] == [
        ("Alt", 1, 2), ("Neu", 3, 3)]
    assert ij["zusatz"] == "bleibt" and ij["bestandslauf"] == 1
    assert ij["series"] == "Alt"


@braucht_ffmpeg
def test_ersetzen_bei_fehler_bleibt_unveraendert(tmp_path, mp3s, dest):
    alt = ordner_mit_tracks(dest, 5, 2, mp3s)
    vorher = {p.name: sha(p) for p in alt.iterdir() if p.is_file()}
    kaputt = tmp_path / "kaputt.mp3"
    kaputt.write_bytes(b"kein mp3" * 50)
    plan = {"id": "t", "serie": "X", "quellen": [str(tmp_path)], "musik": False, "zusammenfassen": False,
            "originale": [orig("kaputt.mp3", 1.0, pfad=str(kaputt))],
            "folgen": [{"title": "Kaputt", "track_start": 1, "track_end": 1, "dauer": 1.0,
                        "zeitgeschnitten": False, "tracks_vorher": 1, "tracks_nachher": 1,
                        "obergrenze": False, "gruppen": [[1]], "kodierungen_sicher": 0,
                        "kodierungen_offen": 1}],
            "teile": [{"index": 0, "folgen": [0], "tracks": 1, "obergrenze": False,
                       "von": "Kaputt", "bis": "Kaputt"}],
            "warnungen": [], "quelle_stand": []}
    with pytest.raises(zf.ZusammenfassenFehler):
        il.fuehre_aus(plan, [{"index": 0, "ordner": 5, "modus": "ersetzen", "alt": 2}])
    nachher = {p.name: sha(p) for p in alt.iterdir() if p.is_file()}
    assert nachher == vorher
    assert not (dest / "05.alt").exists()
    assert not (dest / ".umbau").exists() or not any((dest / ".umbau").iterdir())


@braucht_ffmpeg
def test_abbruch_laesst_zielordner_unveraendert(tmp_path, mp3s, dest):
    alt = ordner_mit_tracks(dest, 5, 1, mp3s)
    vorher = {p.name: sha(p) for p in alt.iterdir() if p.is_file()}
    q = quelle_mit_folgen(tmp_path, {"Neu": 2}, mp3s)
    plan = plan_aus_quelle(q, zusammenfassen=False)
    auswahl = ip.pruefe_teile_auswahl(plan, [{"index": 0, "ordner": 5, "modus": "ersetzen"}])

    def punkt(phase, *_):
        if phase == "Schreiben":
            zf.abbrechen()

    with pytest.raises(zf.AbbruchFehler):
        il.fuehre_aus(plan, auswahl, punkt)
    assert {p.name: sha(p) for p in alt.iterdir() if p.is_file()} == vorher
    assert not any(p.name.startswith("lauf-") for p in config.IMPORT_ARBEIT.glob("*"))


@braucht_ffmpeg
def test_aufteilen_auf_zwei_ordner_mit_lokaler_nummerierung(tmp_path, mp3s, dest, monkeypatch):
    q = quelle_mit_folgen(tmp_path, {"Folge 1": 2, "Folge 2": 2}, mp3s)
    echt = ip._teile_bilden
    monkeypatch.setattr(ip, "_teile_bilden", lambda folgen, limit=255: echt(folgen, limit=2))
    plan = plan_aus_quelle(q, zusammenfassen=False)
    assert len(plan["teile"]) == 2
    auswahl = ip.pruefe_teile_auswahl(plan, [{"index": 0, "ordner": 5, "modus": "ersetzen"},
                                             {"index": 1, "ordner": 6, "modus": "ersetzen"}])
    il.fuehre_aus(plan, auswahl)
    for ordner, titel in ((5, "Folge 1"), (6, "Folge 2")):
        ij = json.loads((dest / f"{ordner:02d}" / ".import.json").read_text(encoding="utf-8"))
        assert ij["episodes"] == [{"title": titel, "track_start": 1, "track_end": 2}]
        assert ij["total_tracks"] == 2
        assert ij["track_names"] == ["Track 1", "Track 2"]


@braucht_ffmpeg
def test_mehrere_teile_pruefen_zielordner_doppelt_abgelehnt(tmp_path, mp3s, dest):
    q = quelle_mit_folgen(tmp_path, {"Folge 1": 1}, mp3s)
    plan = plan_aus_quelle(q)
    with pytest.raises(ip.ImportFehler, match="zweimal"):
        ip.pruefe_teile_auswahl({**plan, "teile": plan["teile"] * 2},
                                [{"index": 0, "ordner": 5, "modus": "ersetzen"},
                                 {"index": 0, "ordner": 5, "modus": "ersetzen"}])


# --- Arbeitsverzeichnis, Start-Aufräumen -------------------------------------


def test_arbeit_im_tmpfs_wird_abgelehnt(tmp_path, monkeypatch):
    monkeypatch.setattr(il, "_mount_typ", lambda p: "tmpfs")
    with pytest.raises(ip.ImportFehler, match="RAM"):
        il.pruefe_arbeitsverzeichnis(tmp_path / "a", 1)


def test_zu_wenig_platz_wird_vorher_abgelehnt(tmp_path):
    with pytest.raises(ip.ImportFehler, match="Zu wenig Platz"):
        il.pruefe_arbeitsverzeichnis(tmp_path / "a", 10 ** 15)


def test_start_aufraeumen_entfernt_reste(dest, tmp_path, monkeypatch):
    arbeit = tmp_path / "arbeit"
    (arbeit / "lauf-abc").mkdir(parents=True)
    (arbeit / "lauf-abc" / "rest.pcm").write_bytes(b"x")
    # halber Tausch: 05.alt da, 05 fehlt → zurückrollen
    (dest / "05.alt").mkdir()
    (dest / "05.alt" / "001 - x.mp3").write_bytes(b"")
    il.aufraeumen(arbeit)
    assert not (arbeit / "lauf-abc").exists()
    assert (dest / "05").is_dir()
    assert not (dest / "05.alt").exists()


@braucht_ffmpeg
def test_ersetzen_laesst_kein_umbau_verzeichnis_zurueck(tmp_path, mp3s, dest):
    """Regression: nach Erfolg darf .umbau nicht als leerer Ordner stehen (grsync)."""
    ordner_mit_tracks(dest, 5, 1, mp3s)
    q = quelle_mit_folgen(tmp_path, {"Neu": 1}, mp3s)
    plan = plan_aus_quelle(q, zusammenfassen=False)
    auswahl = ip.pruefe_teile_auswahl(plan, [{"index": 0, "ordner": 5, "modus": "ersetzen"}])
    il.fuehre_aus(plan, auswahl)
    assert not (dest / ".umbau").exists()
    assert not (dest / "05.alt").exists()
