"""Tests für /koppeln und POST /koppeln/code, /koppeln/{id}/entfernen.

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


def post_code(client, origin=ORIGIN, name="Handy"):
    headers = {"Origin": origin} if origin is not None else {}
    return client.post("/koppeln/code", headers=headers, json={"name": name})


def entfernen(client, name="Handy", origin=ORIGIN):
    gid = next((g["id"] for g in kopplung.geraete() if g["name"] == name), "unbekannt")
    headers = {"Origin": origin} if origin is not None else {}
    return client.post(f"/koppeln/{gid}/entfernen", headers=headers, follow_redirects=False)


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
    assert not (pfade["data"] / kopplung.GERAETE_DATEI).exists()


def test_ohne_kopplung_kein_entfernen(client, pfade):
    r = client.get("/koppeln")
    assert "Noch kein Gerät gekoppelt" in r.text
    assert "/entfernen" not in r.text


def test_seite_listet_geraete_und_maskiert_namen(client, pfade):
    kopplung.neuer_code("Handy")
    kopplung.neuer_code("<b>Tablet")
    html = client.get("/koppeln").text
    assert html.count("/entfernen") == 2
    assert "&lt;b&gt;Tablet" in html and "<b>Tablet" not in html


def test_warnung_ohne_public_origin(client, pfade, monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_ORIGIN", "")
    r = client.get("/koppeln")
    assert "PUBLIC_ORIGIN ist nicht gesetzt" in r.text


# ---------- Origin ----------

def test_code_ohne_origin_403(client, pfade):
    r = post_code(client, origin=None)
    assert r.status_code == 403
    assert r.headers["cache-control"] == "no-store"
    assert not (pfade["data"] / kopplung.GERAETE_DATEI).exists()


def test_code_fremder_origin_403(client, pfade):
    r = post_code(client, origin=FREMD)
    assert r.status_code == 403
    assert not (pfade["data"] / kopplung.GERAETE_DATEI).exists()


def test_code_origin_mit_anderem_schema_403(client, pfade):
    r = post_code(client, origin="http://tonuino.example.test")
    assert r.status_code == 403


def test_code_ohne_public_origin_403_auch_bei_passendem_origin(client, pfade, monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_ORIGIN", "")
    r = post_code(client, origin=ORIGIN)
    assert r.status_code == 403


def test_entfernen_fremder_origin_403_und_hash_bleibt(client, pfade):
    code = kopplung.neuer_code("Handy")
    r = entfernen(client, origin=FREMD)
    assert r.status_code == 403
    assert client.get("/api/karten", headers=auth(code)).status_code == 200  # Code gilt weiter
    assert (pfade["data"] / kopplung.GERAETE_DATEI).exists()


def test_entfernen_ohne_origin_403(client, pfade):
    kopplung.neuer_code("Handy")
    r = entfernen(client, origin=None)
    assert r.status_code == 403


# ---------- Code erzeugen ----------

def test_code_erzeugen_einmal_in_antwort(client, pfade):
    r = post_code(client)
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    code = r.json()["code"]
    assert len(code) >= 43  # token_urlsafe(32)
    hash_datei = pfade["data"] / kopplung.GERAETE_DATEI
    assert hashlib.sha256(code.encode()).hexdigest() in hash_datei.read_text()
    assert code not in hash_datei.read_text()


def test_hash_datei_0600_und_eigenes_volume(client, pfade):
    post_code(client)
    hash_datei = pfade["data"] / kopplung.GERAETE_DATEI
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


def test_fuenf_geraete_gelten_nebeneinander_und_einzeln_entfernbar(client, pfade):
    codes = {f"Gerät {i}": post_code(client, name=f"Gerät {i}").json()["code"] for i in range(5)}
    assert all(client.get("/api/karten", headers=auth(c)).status_code == 200 for c in codes.values())
    assert entfernen(client, "Gerät 2").status_code == 303
    status = {n: client.get("/api/karten", headers=auth(c)).status_code for n, c in codes.items()}
    assert status.pop("Gerät 2") == 401
    assert set(status.values()) == {200}
    assert os.listdir(pfade["data"]) == [kopplung.GERAETE_DATEI]


@pytest.mark.parametrize("name", ["", "   ", "x" * 41, "handy"])
def test_ungueltiger_oder_doppelter_name_400(client, pfade, name):
    code = post_code(client).json()["code"]
    r = post_code(client, name=name)
    assert r.status_code == 400 and r.json()["fehler"]
    assert client.get("/api/karten", headers=auth(code)).status_code == 200
    assert len(kopplung.geraete()) == 1


def test_bisherige_kopplung_gilt_weiter_und_wird_uebernommen(client, pfade):
    pfade["data"].mkdir()
    alt = pfade["data"] / kopplung.HASH_DATEI
    alt.write_text(hashlib.sha256(b"alter-code").hexdigest() + "\n")
    assert client.get("/api/karten", headers=auth("alter-code")).status_code == 200
    assert "Bisherige Kopplung" in client.get("/koppeln").text
    neu = post_code(client, name="Tablet").json()["code"]
    assert not alt.exists()
    for code in ("alter-code", neu):
        assert client.get("/api/karten", headers=auth(code)).status_code == 200
    entfernen(client, "Bisherige Kopplung")
    assert client.get("/api/karten", headers=auth("alter-code")).status_code == 401
    assert client.get("/api/karten", headers=auth(neu)).status_code == 200


@pytest.mark.parametrize("inhalt", ["kaputt", "{}", '[{"id": "a"}]'])
def test_beschaedigte_liste_sperrt_und_wird_nicht_ueberschrieben(client, pfade, inhalt):
    pfade["data"].mkdir()
    datei = pfade["data"] / kopplung.GERAETE_DATEI
    datei.write_text(inhalt)
    assert client.get("/api/karten", headers=auth("x")).status_code == 401
    assert "nicht lesbar" in client.get("/koppeln").text
    assert post_code(client).status_code == 500
    assert datei.read_text() == inhalt


def test_schreibfehler_ergibt_500_ohne_code(client, pfade, monkeypatch):
    def kaputt(pfad, inhalt):
        raise OSError("Schreiben nicht möglich")

    monkeypatch.setattr(kopplung, "_atomar_schreiben", kaputt)
    r = post_code(client)
    assert r.status_code == 500
    assert r.headers["cache-control"] == "no-store"
    assert "code" not in r.json()


# ---------- Entfernen ----------

def test_entfernen_des_letzten_geraets_sperrt_karten(client, pfade):
    code = post_code(client).json()["code"]
    r = entfernen(client)
    assert r.status_code == 303
    assert r.headers["location"] == "/koppeln"
    assert r.headers["cache-control"] == "no-store"
    assert client.get("/api/karten", headers=auth(code)).status_code == 401


def test_entfernen_ohne_kopplung_ist_ok(client, pfade):
    r = entfernen(client)
    assert r.status_code == 303
