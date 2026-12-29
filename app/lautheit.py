"""Lautheit: messen (LUFS, True Peak), Stufen berechnen, Stücke verlustfrei oder neu kodieren.

- messe(pcm): integrierte Lautheit und True Peak einer rohen s16le-Stereo-Datei (ffmpeg ebur128).
- stufen_fuer(lufs): ganzzahlige Stufen zu 2^(1/4) (1,505 dB) auf das Ziel.
- kodiere_stueck(): Ausschnitt aus dem PCM, Gain als volume-Filter, bei Anhebung Limiter auf
  -1 dBFS ohne automatische Pegelanhebung, 192 kbit/s CBR.
- spitze_db(mp3): Sample-Spitze eines fertigen MP3 (volumedetect), für die Entscheidung,
  ob ein Stück verlustfrei angehoben werden darf.
"""

from __future__ import annotations

import math
import re
from pathlib import Path

from . import mp3strom as m
from . import zusammenfassen as zf

ZIEL_LUFS = -18.0
STUFE_DB = m.GLOBAL_GAIN_SCHRITT_DB  # 2^(1/4) in dB
LIMITER_LIN = 10 ** (-1.0 / 20.0)  # -1 dBFS
RATE = 44100
PEAK_OBERGRENZE_DB = -1.0

_RE_LUFS = re.compile(r"Integrated loudness:\s*\n\s*I:\s*(-?\d+(?:\.\d+)?)\s*LUFS")
_RE_TRUE_PEAK = re.compile(r"True peak:\s*\n\s*Peak:\s*(-?\d+(?:\.\d+)?)\s*dBFS")
_RE_MAX = re.compile(r"max_volume:\s*(-?\d+(?:\.\d+)?)\s*dB")


class LautheitFehler(zf.ZusammenfassenFehler):
    pass


def _ffmpeg(args: list[str]) -> tuple[int, str]:
    rc, fehler = zf._lauf(zf.NICE + ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-threads", "1"] + args)
    if zf.abbruch_angefordert():
        raise zf.AbbruchFehler("Abbruch während der Messung")
    return rc, fehler


def messe(pcm: Path) -> tuple[float, float]:
    """(integrierte Lautheit in LUFS, True Peak in dBFS) einer rohen s16le-Stereo-Datei."""
    rc, log = _ffmpeg(["-v", "info", "-f", "s16le", "-ac", "2", "-ar", str(RATE), "-i", str(pcm),
                       "-af", "ebur128=peak=true", "-f", "null", "-"])
    if rc != 0:
        raise LautheitFehler(f"ebur128 rc={rc}: {zf._kurz(log)}")
    lufs = _RE_LUFS.search(log)
    peak = _RE_TRUE_PEAK.search(log)
    if not lufs or not peak:
        raise LautheitFehler("ebur128: Zusammenfassung nicht lesbar")
    return float(lufs.group(1)), float(peak.group(1))


def stufen_fuer(lufs: float) -> int:
    """Ganzzahlige Stufen von 1,505 dB, die auf das Ziel führen."""
    return round((ZIEL_LUFS - lufs) / STUFE_DB)


def spitze_db(mp3: Path) -> float:
    """Sample-Spitze eines MP3 in dBFS (volumedetect, dekodiert)."""
    rc, log = _ffmpeg(["-v", "info", "-i", str(mp3), "-map", "0:a:0", "-af", "volumedetect",
                       "-f", "null", "-"])
    if rc != 0:
        raise LautheitFehler(f"volumedetect rc={rc}: {zf._kurz(log)}")
    treffer = _RE_MAX.search(log)
    if not treffer:
        raise LautheitFehler("volumedetect: keine Spitze gefunden")
    return float(treffer.group(1))


def kodiere_stueck(pcm: Path, start: int, ende: int, ziel: Path, stufen: int) -> float:
    """Kodiert Frames [start, ende) des PCM mit `stufen` Gain-Stufen. Liefert die Dauer (s).

    Anhebung (stufen > 0) bekommt einen Limiter auf -1 dBFS ohne Pegelanhebung. Absenkung nicht.
    """
    pcm, ziel = Path(pcm), Path(ziel)
    if ende <= start:
        raise zf.KodierFehler("leeres Stück")
    if ziel.exists():
        raise zf.KodierFehler(f"{ziel.name} existiert bereits")
    filter_kette = [f"atrim=start_sample={start}:end_sample={ende}", "asetpts=N/SR/TB"]
    if stufen:
        filter_kette.append(f"volume={stufen * STUFE_DB:.4f}dB")
    if stufen > 0:
        filter_kette.append(f"alimiter=latency=1:limit={LIMITER_LIN:.6f}:attack=5:release=50:level=disabled")
        filter_kette.append("asetpts=N/SR/TB")  # latency=1 schreibt am Ende falsche Zeitstempel
    soll = (ende - start) / RATE
    args = zf.NICE + [
        "ffmpeg", "-nostdin", "-v", "error", "-threads", "1",
        "-f", "s16le", "-ar", str(RATE), "-ac", "2", "-i", str(pcm),
        "-af", ",".join(filter_kette),
        "-map_metadata", "-1", "-c:a", "libmp3lame", "-b:a", "192k",
        "-id3v2_version", "0", "-write_xing", "0", str(ziel),
    ]
    try:
        rc, fehler = zf._lauf(args)
        if zf.abbruch_angefordert():
            raise zf.AbbruchFehler("Abbruch während der Kodierung")
        if rc != 0 or fehler:
            raise zf.KodierFehler(f"Stück {ziel.name}: rc={rc} {zf._kurz(fehler)}")
        return zf._pruefe_kodat(ziel, soll)
    except BaseException:
        ziel.unlink(missing_ok=True)
        raise


def gain_bytes(mp3: Path, stufen: int) -> bytes:
    """Verlustfrei angehobene oder abgesenkte Bytes. Wirft m.GainUnsicher, wenn nicht sicher."""
    return m.gain_stufen_bytes(Path(mp3).read_bytes(), stufen)


def db_von_faktor(stufen: int) -> float:
    return stufen * STUFE_DB


def sicher_anhebbar(spitze: float, stufen: int) -> bool:
    """Bleibt die Spitze nach der Anhebung unter -1 dBFS?"""
    return spitze + db_von_faktor(stufen) <= PEAK_OBERGRENZE_DB


def _lin(db: float) -> float:
    return 10 ** (db / 20.0) if math.isfinite(db) else 0.0
