"""Unit-/Endpunkt-Tests für Quellpfade und HTML-Escaping (ohne Browser, ohne Dateien in DEST).

Benötigt: fastapi, httpx, natsort, jinja2, pydantic (siehe CI-Step "Unit tests").
NAV_ROOT wird pro Test auf ein tmp-Verzeichnis gesetzt; DEST wird nie beschrieben
(Import-Endpunkte werden nur mit Pfaden außerhalb NAV_ROOT aufgerufen, die vorher abgelehnt werden).
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.routers.import_ as import_router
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


def test_scan_relative_path_from_browser_finds_mp3s(client):
    # Genau der Wert, den selectFolder() aus dem Browser schickt (relativ zu NAV_ROOT)
    resp = client.post("/api/scan", data={"source": "Quelle/Hoerspiel"})
    assert resp.status_code == 200
    assert "Keine MP3-Dateien" not in resp.text
    assert "3</dd>" in resp.text  # Tracks: 3


def test_scan_parent_escape_is_rejected(client):
    resp = client.post("/api/scan", data={"source": "../"})
    assert resp.status_code == 200
    assert "außerhalb" in resp.text
    assert "Serie:" not in resp.text


def test_import_start_parent_escape_is_400(client):
    resp = client.post("/api/import/start", json={"source": "../x", "sd_folder": 1})
    assert resp.status_code == 400


def test_split_start_parent_escape_is_400(client):
    resp = client.post("/api/import/split-start", json={"source": "../x"})
    assert resp.status_code == 400


def test_resolve_import_request_makes_relative_paths_absolute(root):
    class Req:
        source = "Quelle/Hoerspiel"
        paths = ["Quelle/Hoerspiel"]

    source, paths = import_router._resolve_import_request(Req())
    expected = str((root / "Quelle" / "Hoerspiel").resolve())
    assert str(source) == expected
    assert paths == [expected]


# ---------- HTML-Escaping ----------

def test_browser_escapes_folder_name_with_html(client, root):
    name = "<img src=x onerror=alert(1)>"  # ohne "/", da Dateiname
    (root / name).mkdir()
    resp = client.get("/browse/")
    assert resp.status_code == 200
    assert name not in resp.text
    assert "&lt;img src=x onerror=alert(1)&gt;" in resp.text


def test_browser_onclick_is_js_safe_for_quotes(client, root):
    name = "a'b);alert(1);('"
    (root / name).mkdir()
    resp = client.get("/browse/")
    assert resp.status_code == 200
    # Pfad landet als JSON-String mit ' im Attribut, kein rohes ' das die JS-Zeichenkette beendet
    assert "onclick='selectFolder(" in resp.text
    assert "\\u0027" in resp.text
    assert "selectFolder('a'b" not in resp.text


def test_browser_missing_source_shows_hint_not_404(client, root):
    resp = client.get("/browse/gibt-es-nicht")
    assert resp.status_code == 200
    assert "Verzeichnis nicht gefunden" in resp.text
