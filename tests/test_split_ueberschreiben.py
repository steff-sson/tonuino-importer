"""Split-Import ohne Überschreiben in belegte Ordner wird vorab abgelehnt.

Erfundene Dateinamen. Ziel ist tmp_path; die Tests kopieren nur dorthin.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest

from app import importer


@pytest.fixture
def sd(tmp_path, monkeypatch):
    dest = tmp_path / "sd"
    dest.mkdir()
    monkeypatch.setattr(importer, "DEST_DIR", dest)
    quelle = tmp_path / "quelle"
    quelle.mkdir()
    mp3s = []
    for i in range(1, 5):
        p = quelle / f"Erfundene Datei {i}.mp3"
        p.write_bytes(b"neu" + bytes([i]))
        mp3s.append(p)
    return dest, quelle, mp3s


def chunks():
    return [
        {"folder_number": 1, "track_start": 1, "track_end": 2, "track_count": 2,
         "episodes": [{"title": "Erfundene Folge A", "track_start": 1, "track_end": 2}]},
        {"folder_number": 2, "track_start": 3, "track_end": 4, "track_count": 2,
         "episodes": [{"title": "Erfundene Folge B", "track_start": 3, "track_end": 4}]},
    ]


def belegen(dest, n):
    d = dest / f"{n:02d}"
    d.mkdir(parents=True, exist_ok=True)
    (d / "001 - alt.mp3").write_bytes(b"alt")
    (d / ".import.json").write_text('{"series": "Alt"}', encoding="utf-8")
    return d


def run(quelle, mp3s, chunk_liste, overwrite=False):
    # Eigener Thread: Im Gesamtlauf kann im Haupt-Thread ein Event-Loop laufen (Playwright in test_smoke)
    def _lauf():
        return asyncio.run(importer.run_split_import(
            quelle, chunk_liste, "test", None, overwrite, mp3s
        ))

    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(_lauf).result()


def test_belegter_ordner_ohne_ueberschreiben_wird_abgelehnt(sd):
    dest, quelle, mp3s = sd
    d = belegen(dest, 1)
    with pytest.raises(ValueError, match="01 enthält bereits 1 Track") as info:
        run(quelle, mp3s, chunks()[:1])
    assert "überschreiben" in str(info.value)
    assert sorted(p.name for p in d.iterdir()) == [".import.json", "001 - alt.mp3"]
    assert (d / ".import.json").read_text(encoding="utf-8") == '{"series": "Alt"}'


def test_ablehnung_passiert_bevor_irgendetwas_kopiert_wird(sd):
    dest, quelle, mp3s = sd
    belegen(dest, 2)  # zweiter Chunk ist belegt, der erste wäre frei
    with pytest.raises(ValueError, match="02 enthält bereits"):
        run(quelle, mp3s, chunks())
    d1 = dest / "01"
    assert not d1.exists() or not any(d1.glob("*.mp3"))


def test_mit_ueberschreiben_darf_belegter_ordner_ersetzt_werden(sd):
    dest, quelle, mp3s = sd
    d = belegen(dest, 1)
    result = run(quelle, mp3s, chunks()[:1], overwrite=True)
    assert result["total_tracks"] == 4
    assert not (d / "001 - alt.mp3").exists()
    assert len(list(d.glob("*.mp3"))) == 2
    assert '"Alt"' not in (d / ".import.json").read_text(encoding="utf-8")


def test_leere_zielordner_ohne_ueberschreiben_gehen(sd):
    dest, quelle, mp3s = sd
    result = run(quelle, mp3s, chunks())
    assert [f["folder_number"] for f in result["folders"]] == [1, 2]
    assert len(list((dest / "01").glob("*.mp3"))) == 2
    assert len(list((dest / "02").glob("*.mp3"))) == 2
