"""Tests für /koppeln und POST /koppeln/code, /koppeln/aufheben.

Erfundene Werte. DATA_DIR und DEST_DIR zeigen auf tmp_path.
"""

import hashlib
import os
import re
import stat

import pytest
from fastapi.testclient import TestClient

from app import config, kopplung
from app.main import app

ORIGIN = "https://tonuino.example.test"
FREMD = "https://fremd.example.test"


@pytest.fixture
def pfade(tmp_path, monkeypatch):
    dest = tmp_path / "sd"
    dest.mkdir()
    data = tmp_path / "data"
    monkeypatch.setattr(config, "DEST_DIR", dest)
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "PUBLIC_ORIGIN", ORIGIN)
    return {"dest": dest, "data": data}


@pytest.fixture
def client(pfade):
    return TestClient(app)


def post_code(client, origin=ORIGIN):
    headers = {"Origin": origin} if origin is not None else {}
    return client.post("/koppeln/code", headers=headers)


def auth(code):
    return {"Authorization": f"Bearer {code}"}


# ---------- Seite ----------

def test_seite_laedt_keine_fremden_skripte(client, pfade):
    r = client.get("/koppeln")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    assert not re.search(r"<script[^>]*\ssrc=", r.text, re.I)
    assert "unpkg" not in r.text
    assert "lucide.min.js" not in r.text
    assert "htmx" not in r.text


def test_seite_hat_knopf_und_kopierfallback(client, pfade):
    r = client.get("/koppeln")
    assert "Code erzeugen und kopieren" in r.text
    assert "Kopieren" in r.text


def test_oeffnen_aendert_nichts(client, pfade):
    client.get("/koppeln")
    client.get("/koppeln")
    assert not (pfade["data"] / kopplung.HASH_DATEI).exists()


def test_ohne_kopplung_kein_aufheben(client, pfade):
    r = client.get("/koppeln")
    assert "Noch keine Kopplung" in r.text
    assert "Kopplung aufheben" not in r.text


def test_mit_kopplung_warnt_vor_ersetzen_und_bietet_aufheben(client, pfade):
    kopplung.neuer_code()
    r = client.get("/koppeln")
    assert "ersetzt" in r.text
    assert "Kopplung aufheben" in r.text


def test_warnung_ohne_public_origin(client, pfade, monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_ORIGIN", "")
    r = client.get("/koppeln")
    assert "PUBLIC_ORIGIN ist nicht gesetzt" in r.text


# ---------- Origin ----------

def test_code_ohne_origin_403(client, pfade):
    r = post_code(client, origin=None)
    assert r.status_code == 403
    assert r.headers["cache-control"] == "no-store"
    assert not (pfade["data"] / kopplung.HASH_DATEI).exists()


def test_code_fremder_origin_403(client, pfade):
    r = post_code(client, origin=FREMD)
    assert r.status_code == 403
    assert not (pfade["data"] / kopplung.HASH_DATEI).exists()


def test_code_origin_mit_anderem_schema_403(client, pfade):
    r = post_code(client, origin="http://tonuino.example.test")
    assert r.status_code == 403


def test_code_ohne_public_origin_403_auch_bei_passendem_origin(client, pfade, monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_ORIGIN", "")
    r = post_code(client, origin=ORIGIN)
    assert r.status_code == 403


def test_aufheben_fremder_origin_403_und_hash_bleibt(client, pfade):
    code = kopplung.neuer_code()
    r = client.post("/koppeln/aufheben", headers={"Origin": FREMD}, follow_redirects=False)
    assert r.status_code == 403
    assert client.get("/api/karten", headers=auth(code)).status_code == 200  # Code gilt weiter
    assert (pfade["data"] / kopplung.HASH_DATEI).exists()


def test_aufheben_ohne_origin_403(client, pfade):
    kopplung.neuer_code()
    r = client.post("/koppeln/aufheben", follow_redirects=False)
    assert r.status_code == 403


# ---------- Code erzeugen ----------

def test_code_erzeugen_einmal_in_antwort(client, pfade):
    r = post_code(client)
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    code = r.json()["code"]
    assert len(code) >= 43  # token_urlsafe(32)
    hash_datei = pfade["data"] / kopplung.HASH_DATEI
    assert hash_datei.read_text().strip() == hashlib.sha256(code.encode()).hexdigest()
    assert code not in hash_datei.read_text()


def test_hash_datei_0600_und_eigenes_volume(client, pfade):
    post_code(client)
    hash_datei = pfade["data"] / kopplung.HASH_DATEI
    assert stat.S_IMODE(os.stat(hash_datei).st_mode) == 0o600
    assert hash_datei.parent == pfade["data"]
    assert not any(pfade["dest"].rglob("*"))  # nichts im SD-Ordner


def test_code_wird_nicht_erneut_angezeigt(client, pfade):
    code = post_code(client).json()["code"]
    r = client.get("/koppeln")
    assert code not in r.text


def test_code_nicht_in_logs(client, pfade, caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    code = post_code(client).json()["code"]
    assert code not in caplog.text


def test_erzeugter_code_liest_karten(client, pfade):
    code = post_code(client).json()["code"]
    r = client.get("/api/karten", headers=auth(code))
    assert r.status_code == 200


def test_neuer_code_ersetzt_alten(client, pfade):
    alt = post_code(client).json()["code"]
    neu = post_code(client).json()["code"]
    assert alt != neu
    assert client.get("/api/karten", headers=auth(alt)).status_code == 401
    assert client.get("/api/karten", headers=auth(neu)).status_code == 200
    assert sorted(os.listdir(pfade["data"])) == [kopplung.HASH_DATEI]


def test_schreibfehler_ergibt_500_ohne_code(client, pfade, monkeypatch):
    def kaputt(pfad, inhalt):
        raise OSError("Schreiben nicht möglich")

    monkeypatch.setattr(kopplung, "_atomar_schreiben", kaputt)
    r = post_code(client)
    assert r.status_code == 500
    assert r.headers["cache-control"] == "no-store"
    assert "code" not in r.json()


# ---------- Aufheben ----------

def test_aufheben_entfernt_hash_und_sperrt_karten(client, pfade):
    code = post_code(client).json()["code"]
    r = client.post("/koppeln/aufheben", headers={"Origin": ORIGIN}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/koppeln"
    assert r.headers["cache-control"] == "no-store"
    assert not (pfade["data"] / kopplung.HASH_DATEI).exists()
    assert client.get("/api/karten", headers=auth(code)).status_code == 401


def test_aufheben_ohne_kopplung_ist_ok(client, pfade):
    r = client.post("/koppeln/aufheben", headers={"Origin": ORIGIN}, follow_redirects=False)
    assert r.status_code == 303
