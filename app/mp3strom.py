"""MP3-Bitstrom: Frames lesen, Info-Rahmen erkennen, Strom-Fortsetzung prüfen, global_gain ändern.

Nur MPEG-Layer-III. Reine Funktionen auf Bytes, keine ffmpeg-Aufrufe.

- lies(): alle Audio-Frames mit Position, Format, main_data_begin und global_gain-Feldern.
- fortsetzbar(): kann der Nachfolger als Fortsetzung des Vorgängers dekodiert werden?
  (Nachfolger beginnt mit main_data_begin > 0, Vorgänger ist kein Lavc-Neukodierung.)
- strom_bytes(): Audio-Frames ohne ID3 und ohne Info-Rahmen, als ein Strom.
- gain_stufen_bytes(): global_gain um k Stufen zu 2^(1/4) (= 1,505 dB) verschieben, in-place.
  CRC-Frames und Überlauf (0..255) werfen GainUnsicher; der Aufrufer kodiert dann neu.
"""

from __future__ import annotations

from dataclasses import dataclass, field

BITRATE_V1 = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320]
BITRATE_V2 = [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160]
SAMPLERATE = {3: [44100, 48000, 32000], 2: [22050, 24000, 16000], 0: [11025, 12000, 8000]}
GLOBAL_GAIN_SCHRITT_DB = 20 * 0.25 * 0.30102999566  # 2^(1/4) in dB, ≈ 1,505
ENCODER_LAENGE = 9


class MP3Fehler(Exception):
    pass


class GainUnsicher(MP3Fehler):
    """Gain-Änderung ohne Neukodierung nicht sicher (CRC, Überlauf). Aufrufer kodiert neu."""


@dataclass(frozen=True)
class Rahmen:
    offset: int  # Byte-Position des Headers
    laenge: int  # Frame-Länge in Bytes
    mpeg1: bool
    samples: int  # 1152 (MPEG-1) oder 576 (MPEG-2/2.5)
    kanaele: int
    samplerate: int
    crc: bool
    ist_info: bool  # Xing/Info-Rahmen, kein Audio
    encoder: bytes  # nur bei Info-Rahmen: Encoder-Kennung, z. B. b"Lavc62.28"
    mdb: int  # main_data_begin (0 bei Info-Rahmen)
    gg_bits: tuple[int, ...] = field(default=())  # absolute Bitpositionen der global_gain-Felder


@dataclass(frozen=True)
class Strom:
    rahmen: list[Rahmen]
    ende: int  # Byte-Position nach dem letzten gültigen Frame

    @property
    def audio(self) -> list[Rahmen]:
        return [r for r in self.rahmen if not r.ist_info]

    @property
    def encoder(self) -> bytes:
        return next((r.encoder for r in self.rahmen if r.ist_info), b"")


def _synchsafe(b: bytes) -> int:
    return (b[0] & 0x7F) << 21 | (b[1] & 0x7F) << 14 | (b[2] & 0x7F) << 7 | (b[3] & 0x7F)


def _kopf(daten: bytes, i: int) -> dict | None:
    """Liest einen MPEG-Audio-Header bei i. None, wenn kein gültiger Layer-III-Header."""
    h = daten[i:i + 4]
    if len(h) < 4 or h[0] != 0xFF or (h[1] & 0xE0) != 0xE0:
        return None
    version = (h[1] >> 3) & 3  # 3 = MPEG-1, 2 = MPEG-2, 0 = MPEG-2.5, 1 = reserviert
    layer = (h[1] >> 1) & 3  # 1 = Layer III
    if version == 1 or layer != 1:
        return None
    br_idx, sr_idx = h[2] >> 4, (h[2] >> 2) & 3
    if br_idx in (0, 15) or sr_idx == 3:
        return None
    mpeg1 = version == 3
    bitrate = (BITRATE_V1 if mpeg1 else BITRATE_V2)[br_idx] * 1000
    samplerate = SAMPLERATE[version][sr_idx]
    samples = 1152 if mpeg1 else 576
    pad = (h[2] >> 1) & 1
    laenge = (samples // 8) * bitrate // samplerate + pad
    return {
        "mpeg1": mpeg1,
        "samples": samples,
        "samplerate": samplerate,
        "kanaele": 1 if (h[3] >> 6) == 3 else 2,
        "crc": (h[1] & 1) == 0,  # Schutzbit 0 = CRC-Wort folgt
        "laenge": laenge,
    }


def _seiteninfo(daten: bytes, kopf: dict, side: int) -> tuple[int, tuple[int, ...]]:
    """main_data_begin und Bitpositionen der global_gain-Felder eines Frames."""
    mono = kopf["kanaele"] == 1
    if kopf["mpeg1"]:
        mdb = (daten[side] << 1) | (daten[side + 1] >> 7)
        granulen = 2
        start = 18 if mono else 20  # 9 Bit mdb + Private + SCFSI
    else:
        mdb = daten[side]
        granulen = 1
        start = 9 if mono else 10  # 8 Bit mdb + Private
    kanaele = kopf["kanaele"]
    basis = side * 8 + start
    bits = []
    for g in range(granulen):
        for c in range(kanaele):
            feld = basis + (g * kanaele + c) * 59  # part2_3_length 12, big_values 9, global_gain 8
            bits.append(feld + 21)
    return mdb, tuple(bits)


def _seitengroesse(kopf: dict) -> int:
    mono = kopf["kanaele"] == 1
    if kopf["mpeg1"]:
        return 17 if mono else 32
    return 9 if mono else 17


def _encoder(daten: bytes, i: int, kopf: dict) -> bytes | None:
    """Encoder-Kennung, wenn der Frame ein Xing/Info-Rahmen ist (sonst None).

    Die Marke steht direkt hinter der Seiteninfo (Header + optionales CRC + Seiteninfo).
    """
    tag = i + 4 + (2 if kopf["crc"] else 0) + _seitengroesse(kopf)
    if daten[tag:tag + 4] not in (b"Xing", b"Info"):
        return None
    return daten[tag + 120:tag + 120 + ENCODER_LAENGE].rstrip(b"\x00 ")


def _resync(daten: bytes, start: int, limit: int = 65536) -> int | None:
    """Nächster gültiger Header ab `start`, dessen Nachfolger ebenfalls gültig ist."""
    n = len(daten)
    for j in range(start, min(n - 4, start + limit)):
        kopf = _kopf(daten, j)
        if kopf is None:
            continue
        nach = j + kopf["laenge"]
        if nach + 4 > n or _kopf(daten, nach) is not None:
            return j
    return None


def lies(daten: bytes) -> Strom:
    """Liest alle Frames einer MP3. Müll zwischen Frames wird übersprungen (Resync)."""
    i = 0
    if daten[:3] == b"ID3" and len(daten) >= 10:
        i = 10 + _synchsafe(daten[6:10])
    rahmen: list[Rahmen] = []
    n = len(daten)
    while i + 4 <= n:
        kopf = _kopf(daten, i)
        if kopf is None or i + kopf["laenge"] > n:
            j = _resync(daten, i + 1)
            if j is None:
                break
            i = j
            continue
        laenge = kopf["laenge"]
        side = i + 4 + (2 if kopf["crc"] else 0)
        enc = _encoder(daten, i, kopf) if not rahmen else None
        if enc is not None:
            rahmen.append(Rahmen(i, laenge, kopf["mpeg1"], kopf["samples"], kopf["kanaele"],
                                 kopf["samplerate"], kopf["crc"], True, enc, 0))
        else:
            mdb, bits = _seiteninfo(daten, kopf, side)
            rahmen.append(Rahmen(i, laenge, kopf["mpeg1"], kopf["samples"], kopf["kanaele"],
                                 kopf["samplerate"], kopf["crc"], False, b"", mdb, bits))
        i += laenge
    return Strom(rahmen=rahmen, ende=i)


def fortsetzbar(vorgaenger: Strom, nachfolger: Strom) -> bool:
    """Kann der Nachfolger als Fortsetzung des Vorgängers dekodiert werden?"""
    a, b = vorgaenger.audio, nachfolger.audio
    if not a or not b:
        return False
    if vorgaenger.encoder.startswith(b"Lavc"):
        return False  # neu kodiert: eigener Strom, kein Bit-Reservoir von außen
    v, n = a[-1], b[0]
    if (v.mpeg1, v.samples, v.kanaele, v.samplerate) != (n.mpeg1, n.samples, n.kanaele, n.samplerate):
        return False
    return n.mdb > 0


def strom_bytes(daten: bytes, strom: Strom) -> bytes:
    """Audio-Frames ohne ID3 und ohne Info-Rahmen, hintereinander."""
    return b"".join(daten[r.offset:r.offset + r.laenge] for r in strom.audio)


def _lese8(buf: bytearray, bitpos: int) -> int:
    byte, bit = divmod(bitpos, 8)
    w = (buf[byte] << 8) | buf[byte + 1]
    return (w >> (16 - bit - 8)) & 0xFF


def _schreibe8(buf: bytearray, bitpos: int, wert: int) -> None:
    byte, bit = divmod(bitpos, 8)
    w = (buf[byte] << 8) | buf[byte + 1]
    shift = 16 - bit - 8
    w = (w & ~(0xFF << shift)) | (wert << shift)
    buf[byte] = (w >> 8) & 0xFF
    buf[byte + 1] = w & 0xFF


def gain_stufen_bytes(daten: bytes, stufen: int, strom: Strom | None = None) -> bytes:
    """Verschiebt global_gain jedes Granule/Kanals um `stufen`. Ergebnis hat gleiche Länge.

    Jede Stufe ist ein Faktor 2^(1/4) auf die Amplitude (1,505 dB). Alles andere bleibt Byte
    für Byte gleich (ID3, Cover, Info-Rahmen, Huffman-Daten). Wirft GainUnsicher bei
    CRC-Frames oder wenn ein Wert außerhalb 0..255 läge.
    """
    if stufen == 0:
        return bytes(daten)
    strom = strom or lies(daten)
    if not strom.audio:
        raise MP3Fehler("keine Audio-Frames")
    buf = bytearray(daten)
    for r in strom.audio:
        if r.crc:
            raise GainUnsicher("CRC-Schutz")
        for bitpos in r.gg_bits:
            neu = _lese8(buf, bitpos) + stufen
            if not 0 <= neu <= 255:
                raise GainUnsicher("global_gain außerhalb 0..255")
            _schreibe8(buf, bitpos, neu)
    return bytes(buf)
