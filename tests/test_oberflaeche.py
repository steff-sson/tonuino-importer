"""Daten hinter der Oberfläche: Reihen, leere Ordner, Ordnerinhalt, Vorschau-HTML, Abbruch.

DEST liegt immer in tmp; MP3s sind leere Platzhalter (nichts wird dekodiert).
"""

from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from app import config, kurznamen, overview
from app import importlauf as il
from app import importplan as ip
from app import zusammenfassen as zf
from app.main import app
from app.routers import import_ as import_router
from tests.test_import import eingabe


@pytest.fixture(autouse=True)
def dest(tmp_path, monkeypatch):
    d = tmp_path / "dest"
    d.mkdir()
    monkeypatch.setattr(config, "DEST_DIR", d)
    monkeypatch.setattr(overview, "DEST_DIR", d)
    ip._plaene.clear()
    yield d
    ip._plaene.clear()
    zf.abbruch_zuruecksetzen()


def ordner(dest, nummer: int, serie: str, tracks: int = 2, folgen=None):
    o = dest / f"{nummer:02d}"
    o.mkdir()
    for i in range(1, tracks + 1):
        (o / f"{i:03d} - x.mp3").touch()
    daten = {"series": serie, "imported_at": "2026-01-01T00:00:00+00:00", "total_tracks": tracks,
             "episodes": folgen or [{"title": f"Folge {nummer}", "track_start": 1, "track_end": tracks}]}
    (o / ".import.json").write_text(json.dumps(daten), encoding="utf-8")


def zeilen():
    return [(z["von"], z["bis"], z["series"]) for z in overview.gruppiere_reihen(overview.get_populated_folders())]


def test_reihe_nur_bei_gleicher_serie_in_aufeinanderfolgenden_ordnern(dest):
    for n, serie in [(16, "TKKG"), (17, "TKKG"), (18, "TKKG"), (19, "Conni"), (20, "TKKG"), (22, "TKKG")]:
        ordner(dest, n, serie)
    assert zeilen() == [(16, 18, "TKKG"), (19, 19, "Conni"), (20, 20, "TKKG"), (22, 22, "TKKG")]
    assert overview.get_reihe(17) == {"serie": "TKKG", "von": 16, "bis": 18}
    assert overview.get_reihe(19) is None
    assert overview.get_reihe(22) is None


def test_ordner_ohne_serie_bilden_keine_reihe(dest):
    ordner(dest, 1, "")
    ordner(dest, 2, "")
    assert [z[:2] for z in zeilen()] == [(1, 1), (2, 2)]


def test_leere_ordner_zaehlen_als_frei(dest):
    ordner(dest, 1, "A")
    (dest / "25").mkdir()
    assert overview.get_stats()["folders_used"] == 1
    client = TestClient(app)
    folders = client.get("/api/sd/folders").json()["folders"]
    assert folders[24]["occupied"] is False
    html = client.get("/").text
    assert "1 Ordner belegt, 98 frei" in html


def test_uebersicht_zeigt_jeden_ordner_als_eigene_zeile(dest):
    for n in range(16, 22):
        ordner(dest, n, "TKKG Junior")
    html = TestClient(app).get("/").text
    assert "16–21" not in html
    assert all(html.count(f'<a href="/sd/{n}"') == 1 for n in range(16, 22))


def test_ordnerseite_warnt_beim_leeren_eines_teils(dest):
    ordner(dest, 16, "TKKG Junior")
    ordner(dest, 17, "TKKG Junior")
    ordner(dest, 30, "Conni")
    client = TestClient(app)
    html = client.get("/sd/17").text
    assert "Teil 2 von 2" in html
    assert "gehört zur Reihe" in html and "16–17" in html
    assert "gehört zur Reihe" not in client.get("/sd/30").text


def test_ordnerinhalt_fuer_zielwahl(dest):
    ordner(dest, 7, "Conni", tracks=3, folgen=[{"title": "A", "track_start": 1, "track_end": 3}])
    f = TestClient(app).get("/api/sd/folders").json()["folders"][6]
    assert f["series"] == "Conni"
    assert f["folgen"] == [{"titel": "A", "von": 1, "bis": 3}]
    assert f["reihe"] is None


def _plan(musik=False, folgen=(("Folge 1", 3),)):
    eing = eingabe(list(folgen), musik=musik)
    plan = ip.baue_plan(eing, zusammenfassen=True)
    ip.ablegen(plan, eing)
    return plan


def test_vorschau_html_hat_einen_schalter_und_zielordner_mit_inhalt(dest):
    ordner(dest, 1, "Alt")
    (dest / "02").mkdir()
    plan = _plan()
    html = TestClient(app).get(f"/api/import/plan/{plan['id']}/vorschau").text
    assert html.count('type="checkbox"') == 1
    assert 'value="2" selected>02 (frei)' in html  # leerer Ordner ist frei und vorgeschlagen
    assert "01 · Alt · 2 Tracks" in html
    assert 'id="ordner-daten"' in html


def test_ordnerseite_zeigt_titel_aus_track_names(dest):
    ordner(dest, 1, "Alt")
    ordner(dest, 2, "Neu")
    kurznamen.benenne_um(dest / "02")
    ij = dest / "02" / ".import.json"
    ij.write_text(json.dumps({**json.loads(ij.read_text()), "track_names": ["Das <Schloss>", ""]}))
    client = TestClient(app)
    assert "001 - x.mp3" in client.get("/sd/1").text  # ohne track_names: Dateiname
    html = client.get("/sd/2").text
    assert "Das &lt;Schloss&gt;" in html and "002.mp3" in html


def test_ordnerseite_zeigt_zuordnung_auch_bei_einer_folge(dest):
    ordner(dest, 1, "Alt", tracks=3)
    html = TestClient(app).get("/sd/1").text
    assert "Folge 1" in html and "001–003" in html


def test_vorschau_zeigt_lesbare_titel(dest):
    plan = _plan(folgen=(("Folge 1", 3),), musik=True)
    client = TestClient(app)
    assert client.get(f"/api/import/plan/{plan['id']}").json()["folgen"][0]["titel"] == [
        "Folge 1-001", "Folge 1-002", "Folge 1-003"]
    assert "<li>Folge 1-002</li>" in client.get(f"/api/import/plan/{plan['id']}/vorschau").text


def test_vorschau_html_musik_gesperrt_mit_begruendung(dest):
    plan = _plan(musik=True)
    html = TestClient(app).get(f"/api/import/plan/{plan['id']}/vorschau").text
    assert "Gesperrt: Die Quelle liegt unter „Musik“" in html
    assert "disabled" in html


def test_abbruch_gilt_nur_fuer_den_laufenden_import(dest, monkeypatch):
    """Nach einem abgebrochenen Import muss die nächste Prüfung wieder laufen."""
    plan = _plan()

    def abgebrochen(plan, auswahl, punkt):
        zf.abbrechen()
        raise zf.AbbruchFehler("Abbruch angefordert")

    monkeypatch.setattr(il, "fuehre_aus", abgebrochen)
    monkeypatch.setattr(il, "pruefe_start", lambda pid, auswahl: (plan, auswahl))
    r = TestClient(app).post("/api/import/start",
                             json={"plan_id": plan["id"], "teile": [{"index": 0, "ordner": 1}]})
    assert r.status_code == 202
    ende = time.monotonic() + 5
    while import_router._tasks[r.json()["task_id"]]["status"] == "running" or import_router._import_sperre.locked():
        assert time.monotonic() < ende
        time.sleep(0.01)
    assert zf.abbruch_angefordert() is False
