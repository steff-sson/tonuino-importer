"""Unit-/Endpunkt-Tests für Quellpfade und HTML-Escaping (ohne Browser, ohne Dateien in DEST).

Benötigt: fastapi, httpx, natsort, jinja2, pydantic (siehe CI-Step "Unit tests").
NAV_ROOT wird pro Test auf ein tmp-Verzeichnis gesetzt; DEST wird nie beschrieben
(Import-Endpunkte werden nur mit Pfaden außerhalb NAV_ROOT aufgerufen, die vorher abgelehnt werden).
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.routers.import_ as import_router
from app import config
from app.main import app


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(import_router, "NAV_ROOT", tmp_path)
    src = tmp_path / "Quelle" / "Hoerspiel"
    src.mkdir(parents=True)
    for i in range(3):
        (src / f"{i:03d}.mp3").write_bytes(b"x" * 16)
    return tmp_path


@pytest.fixture
def client(root):
    # Ohne "with" läuft kein Lifespan (kein DEST-Anlegen beim Test)
    return TestClient(app)


# ---------- Quellpfade ----------

def test_resolve_source_relative_is_under_root(root):
    assert import_router.resolve_source("Quelle/Hoerspiel") == (root / "Quelle" / "Hoerspiel").resolve()


def test_resolve_source_rejects_parent_escape(root):
    with pytest.raises(ValueError):
        import_router.resolve_source("../etc")


def test_resolve_source_rejects_absolute_outside_root(root):
    with pytest.raises(ValueError):
        import_router.resolve_source("/etc")


def test_resolve_source_rejects_symlink_escape(root, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    (outside / "x.mp3").write_bytes(b"x")
    (root / "link").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        import_router.resolve_source("link")


def test_plan_parent_escape_is_400(client):
    resp = client.post("/api/import/plan", json={"paths": ["../"]})
    assert resp.status_code == 400
    assert "außerhalb" in resp.json()["error"]


def test_plan_leere_auswahl_ist_400(client):
    resp = client.post("/api/import/plan", json={"paths": []})
    assert resp.status_code == 400


def test_plan_relative_pfade_liegen_unter_root(root):
    assert import_router.resolve_source("Quelle/Hoerspiel") == (root / "Quelle" / "Hoerspiel").resolve()


def test_start_mit_unbekanntem_plan_ist_409(client):
    resp = client.post("/api/import/start", json={"plan_id": "x", "teile": [{"index": 0, "ordner": 1}]})
    assert resp.status_code == 409
    assert "Vorschau" in resp.json()["error"]


def test_alte_endpunkte_sind_weg(client):
    assert client.post("/api/scan", data={"source": "x"}).status_code == 404
    assert client.post("/api/import/split-start", json={"source": "x"}).status_code == 404


# ---------- HTML-Escaping ----------

def test_browser_escapes_folder_name_with_html(client, root):
    name = "<img src=x onerror=alert(1)>"  # ohne "/", da Dateiname
    (root / name).mkdir()
    resp = client.get("/browse/")
    assert resp.status_code == 200
    assert name not in resp.text
    assert "&lt;img src=x onerror=alert(1)&gt;" in resp.text


def test_browser_pfade_stehen_nur_in_attributen(client, root):
    name = "a'b);alert(1);('\""
    (root / name).mkdir()
    (root / name / "x.mp3").write_bytes(b"x")
    resp = client.get("/browse/")
    assert resp.status_code == 200
    # Kein Inline-JavaScript mit Dateinamen; Pfad und Name nur escaped in Attributen
    assert "onclick" not in resp.text
    assert name not in resp.text
    assert 'value="a&#39;b);alert(1);(&#39;&#34;"' in resp.text


def test_browser_startordner_folgt_source_dir(client, root, monkeypatch):
    monkeypatch.setattr(config, "SOURCE_DIR", root / "Quelle")
    assert 'hx-get="/browse/Quelle"' in client.get("/import").text
    # Der Startordner selbst wird nicht als Ganzes zur Vorschau angeboten, darunter schon
    assert 'data-waehlbar="nein"' in client.get("/browse/Quelle").text
    assert 'data-waehlbar="ja"' in client.get("/browse/Quelle/Hoerspiel").text


def test_browser_startordner_ohne_source_dir_ist_source(client, root, monkeypatch):
    monkeypatch.setattr(config, "SOURCE_DIR", Path("/gibt/es/nicht"))
    assert 'hx-get="/browse/source"' in client.get("/import").text


def test_browser_missing_source_shows_hint_not_404(client, root):
    resp = client.get("/browse/gibt-es-nicht")
    assert resp.status_code == 200
    assert "Verzeichnis nicht gefunden" in resp.text
