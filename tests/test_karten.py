"""Tests für GET /api/karten: Bearer-Code, Schema, Ordnerprüfung.

Alle Daten sind erfunden. DEST_DIR und DATA_DIR zeigen auf tmp_path.
"""

import json

import pytest
from fastapi.testclient import TestClient

from app import config, kopplung
from app import karten as karten_modul
from app.main import app

ORIGIN = "https://tonuino.example.test"
FOLGEN_OK = [
    {"title": "Erfundenes Beispiel A", "track_start": 1, "track_end": 1},
    {"title": "Erfundenes Beispiel B", "track_start": 2, "track_end": 3},
]


@pytest.fixture
def sd(tmp_path, monkeypatch):
    dest = tmp_path / "sd"
    dest.mkdir()
    monkeypatch.setattr(config, "DEST_DIR", dest)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "PUBLIC_ORIGIN", ORIGIN)
    return dest


@pytest.fixture
def code(sd):
    return kopplung.neuer_code("Test")


@pytest.fixture
def client(sd):
    return TestClient(app)


def ordner(dest, n, anzahl, folgen=None, roh=None, importiert="2026-12-01T10:00:00+00:00"):
    d = dest / f"{n:02d}"
    d.mkdir(parents=True, exist_ok=True)
    for i in range(1, anzahl + 1):
        (d / f"{i:03d} - Erfundene Datei.mp3").write_bytes(b"x")
    if roh is not None:
        (d / ".import.json").write_text(roh, encoding="utf-8")
    elif folgen is not None:
        daten = {
            "series": "Erfundene Serie",
            "imported_at": importiert,
            "source_path": "/srv/nfs/geheim/Quelle",
            "total_tracks": anzahl,
            "episodes": folgen,
        }
        (d / ".import.json").write_text(json.dumps(daten), encoding="utf-8")
    return d


def auth(code):
    return {"Authorization": f"Bearer {code}"}


# ---------- Zugang ----------

def test_ohne_code_401_ohne_daten(client, sd, code):
    ordner(sd, 12, 2, FOLGEN_OK)
    r = client.get("/api/karten")
    assert r.status_code == 401
    assert r.headers["cache-control"] == "no-store"
    assert "ordner" not in r.text


def test_falscher_code_401(client, sd, code):
    ordner(sd, 12, 2, FOLGEN_OK)
    r = client.get("/api/karten", headers=auth("falsch-" + code))
    assert r.status_code == 401
    assert "ordner" not in r.text


def test_ohne_hinterlegten_hash_immer_401(client, sd):
    r = client.get("/api/karten", headers=auth("irgendwas"))
    assert r.status_code == 401


def test_aufgehobener_code_401(client, sd, code):
    kopplung.entfernen(kopplung.geraete()[0]["id"])
    r = client.get("/api/karten", headers=auth(code))
    assert r.status_code == 401


def test_andere_schemata_und_query_codes_401(client, sd, code):
    r = client.get("/api/karten", headers={"Authorization": f"Basic {code}"})
    assert r.status_code == 401
    r = client.get(f"/api/karten?code={code}")
    assert r.status_code == 401


def test_code_wird_vor_dem_dateizugriff_geprueft(client, sd, code, monkeypatch):
    def nicht_erlaubt():
        raise AssertionError("Dateien dürfen ohne gültigen Code nicht gelesen werden")

    monkeypatch.setattr(karten_modul, "build_karten", nicht_erlaubt)
    r = client.get("/api/karten")
    assert r.status_code == 401


def test_nur_get(client, sd, code):
    r = client.post("/api/karten", headers=auth(code))
    assert r.status_code == 405


# ---------- Schema und Antwort ----------

def test_gueltiger_code_200_mit_exaktem_schema(client, sd, code):
    ordner(sd, 12, 3, FOLGEN_OK)
    r = client.get("/api/karten", headers=auth(code))
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    j = r.json()
    assert set(j) == {"schema", "stand", "ordner", "fehler"}
    assert j["schema"] == 1
    assert j["stand"].endswith("Z")
    assert j["ordner"] == [{
        "nummer": 12,
        "serie": "Erfundene Serie",
        "importiert": "2026-12-01T10:00:00Z",
        "tracks": 3,
        "folgen": [
            {"titel": "Erfundenes Beispiel A", "von": 1, "bis": 1},
            {"titel": "Erfundenes Beispiel B", "von": 2, "bis": 3},
        ],
    }]
    assert j["fehler"] == []


def test_importiert_wird_utc_z_und_bei_defektem_datum_null(client, sd, code):
    ordner(sd, 12, 1, FOLGEN_OK[:1], importiert="2026-12-01T11:00:00+01:00")
    ordner(sd, 13, 1, FOLGEN_OK[:1], importiert="kaputt")
    j = client.get("/api/karten", headers=auth(code)).json()
    werte = {o["nummer"]: o["importiert"] for o in j["ordner"]}
    assert werte == {12: "2026-12-01T10:00:00Z", 13: None}


def test_tracks_ist_mp3_anzahl_nicht_angabe_aus_json(client, sd, code):
    d = ordner(sd, 22, 3, FOLGEN_OK[:1])
    data = json.loads((d / ".import.json").read_text(encoding="utf-8"))
    data["total_tracks"] = 99
    (d / ".import.json").write_text(json.dumps(data), encoding="utf-8")
    j = client.get("/api/karten", headers=auth(code)).json()
    assert j["ordner"][0]["tracks"] == 3


def test_keine_serverpfade_in_der_antwort(client, sd, code):
    ordner(sd, 12, 2, FOLGEN_OK)
    r = client.get("/api/karten", headers=auth(code))
    assert "geheim" not in r.text
    assert "source_path" not in r.text
    assert str(sd) not in r.text


def test_defekte_ordner_nur_in_fehler_rest_bleibt(client, sd, code):
    ordner(sd, 12, 3, FOLGEN_OK)
    ordner(sd, 13, 1, roh="{kaputt")                                  # JSON defekt
    ordner(sd, 15, 2)                                                 # ohne .import.json
    ordner(sd, 16, 3, [{"title": "A", "track_start": 2, "track_end": 1}])  # von > bis
    ordner(sd, 17, 2, [{"title": 5, "track_start": 1, "track_end": 2}])    # Titel kein Text
    ordner(sd, 18, 2, [{"title": "A", "track_start": True, "track_end": 2}])  # bool ist kein int
    ordner(sd, 19, 2, roh=json.dumps({"series": "S", "episodes": "keine Liste"}))
    ordner(sd, 20, 256, FOLGEN_OK[:1])                                # über 255 Tracks
    ordner(sd, 21, 2, FOLGEN_OK[:1])                                  # gültig, nach defekten
    (sd / "14").mkdir()                                               # leer: fehlt einfach
    j = client.get("/api/karten", headers=auth(code)).json()

    assert [o["nummer"] for o in j["ordner"]] == [12, 21]
    assert [f["nummer"] for f in j["fehler"]] == [13, 15, 16, 17, 18, 19, 20]
    for f in j["fehler"]:
        assert set(f) == {"nummer", "grund"}
        assert isinstance(f["grund"], str) and f["grund"]
        assert "/" not in f["grund"]
        assert "\\" not in f["grund"]


def test_ordnung_nach_nummer_und_nur_01_bis_99(client, sd, code):
    ordner(sd, 30, 1, FOLGEN_OK[:1])
    ordner(sd, 4, 1, FOLGEN_OK[:1])
    j = client.get("/api/karten", headers=auth(code)).json()
    assert [o["nummer"] for o in j["ordner"]] == [4, 30]


def test_fehlerhafte_json_mit_grund_ohne_pfad(client, sd, code):
    d = ordner(sd, 13, 1, roh="{kaputt")
    j = client.get("/api/karten", headers=auth(code)).json()
    assert j["fehler"] == [{"nummer": 13, "grund": "import.json defekt"}]
    assert str(d) not in json.dumps(j)
