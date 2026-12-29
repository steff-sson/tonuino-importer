"""Folge als durchgehendes PCM dekodieren: Ströme fortsetzen, Löcher an Nähten reparieren.

decode_folge(originale, ziel, arbeit) liefert eine rohe s16le-Stereo-Datei (44,1 kHz), die
Grenzen je Original, die Nähte mit Art ("Strom", "unverändert", "repariert") und Zähler.

- Tracks, die sich als Strom fortsetzen lassen (mp3strom.fortsetzbar), werden als EIN Strom
  dekodiert. Dann gibt es an dieser Naht kein Bit-Reservoir-Loch.
- An jeder Naht wird geprüft: fast stiller Bereich (<= 80 ms, darin digitale Stille, Ton davor
  und danach) gilt als Loch. Es wird samt Flanken (2 ms) entfernt und mit 10 ms Überblendung verbunden.
  Längere Stille bleibt. Eingegriffen wird nur an Nähten.
"""

from __future__ import annotations

import math
import shutil
from array import array
from dataclasses import dataclass, field
from pathlib import Path

from . import lautheit as lh
from . import mp3strom as m
from . import zusammenfassen as zf

RATE = 44100
BLOCK = 44  # 1 ms
FENSTER_BLOECKE = 400  # ±400 ms um jede Naht für die Prüfung
FADE = 441  # 10 ms Überblendung
FLANKE = 88  # 2 ms Ein-/Ausschwingflanke, wird mit entfernt
QUIET_DB = -50.0  # ruhig: 1-ms-Block unter -50 dBFS
TON_DB = -35.0  # deutlicher Ton: 1-ms-Block über -35 dBFS
DIGITAL_DB = -75.0  # Schnittloch enthält digitale Stille, Sprechpausen haben Grundrauschen
LEISE_LUFS = -30.0  # darunter wandern QUIET_DB und TON_DB mit der Lautheit nach unten
LEISE_MAX_DB = 20.0  # höchstens so weit; QUIET_DB bleibt damit über DIGITAL_DB
LOCH_MAX_MS = 80  # Obergrenze: Encoder-Delay + 1–2 verlorene Frames (siehe Messung)
TON_NACHBAR_MS = 100  # Ton muss unmittelbar davor und danach liegen

STROM = "Strom"
UNVERAENDERT = "unverändert"
REPARIERT = "repariert"


class NahtFehler(zf.ZusammenfassenFehler):
    pass


@dataclass(frozen=True)
class Naht:
    pos: int  # Sample-Position (Stereo-Frames) in der fertigen PCM
    art: str


@dataclass
class FolgePcm:
    pcm: Path
    gesamt: int  # Stereo-Frames, fertiges PCM
    roh_gesamt: int  # Stereo-Frames vor den Eingriffen
    grenzen: list[int]  # Ende je Original, kumulativ, nach Reparatur
    naehte: list[Naht]  # zwischen den Originalen, len = len(grenzen) - 1
    zaehler: dict = field(default_factory=lambda: {STROM: 0, REPARIERT: 0, UNVERAENDERT: 0})
    warnungen: list[str] = field(default_factory=list)
    eingriffe: list[dict] = field(default_factory=list)  # Position im fertigen PCM, entfernte ms


def _dekodiere(eingabe: list[str], ziel: Path) -> int:
    """ffmpeg-Dekodierung nach rohem PCM. Liefert die Zahl der Stereo-Frames."""
    args = zf.NICE + ["ffmpeg", "-nostdin", "-v", "error", "-threads", "1"] + eingabe + [
        "-map", "0:a:0", "-f", "s16le", "-ac", "2", "-ar", str(RATE), str(ziel),
    ]
    rc, fehler = zf._lauf(args)
    if zf.abbruch_angefordert():
        raise zf.AbbruchFehler("Abbruch während des Dekodierens")
    if rc != 0:
        raise NahtFehler(f"Dekodieren rc={rc}: {zf._kurz(fehler)}")
    return ziel.stat().st_size // 4


def _kopiere(quelle, ziel, n: int) -> None:
    """n Bytes aus dem offenen Eingang in den Ausgang kopieren."""
    while n > 0:
        block = quelle.read(min(n, 1 << 20))
        if not block:
            raise NahtFehler("PCM kürzer als erwartet")
        ziel.write(block)
        n -= len(block)


def _runs(stroeme: list[m.Strom]) -> list[list[int]]:
    laeufe: list[list[int]] = [[0]]
    for k in range(1, len(stroeme)):
        a, b = stroeme[k - 1], stroeme[k]
        if (a.audio and b.audio and a.audio[0].samplerate == RATE and b.audio[0].samplerate == RATE
                and m.fortsetzbar(a, b)):
            laeufe[-1].append(k)
        else:
            laeufe.append([k])
    return laeufe


@dataclass(frozen=True)
class Befund:
    a: int  # Anfang des ruhigen Bereichs (Frames, Rohstrom)
    b: int  # Ende, exklusiv
    laenge_ms: int
    ton_vor: bool
    ton_nach: bool
    min_db: float = -120.0  # leisester 1-ms-Block im ruhigen Bereich


def _absenkung(pcm: Path) -> float:
    """dB, um die die Schwellen für sehr leise Folgen sinken (sie werden später angehoben)."""
    lufs, _tp = lh.messe(pcm)
    if not -70 < lufs < LEISE_LUFS:
        return 0.0
    return min(LEISE_MAX_DB, lh.ZIEL_LUFS - lufs)


def _naht_befund(pcm: Path, s: int, gesamt: int, absenkung: float = 0.0) -> Befund | None:
    """Ruhiger Bereich, der die Naht s berührt. None, wenn keiner da ist oder das Fenster endet."""
    fenster = FENSTER_BLOECKE * BLOCK
    lo, hi = s - fenster, s + fenster
    if lo < 0 or hi > gesamt:
        return None
    with open(pcm, "rb") as fh:
        fh.seek(lo * 4)
        roh = fh.read((hi - lo) * 4)
    werte = array("h")
    werte.frombytes(roh)
    nb = (hi - lo) // BLOCK
    db = []
    for b in range(nb):
        seg = werte[b * BLOCK * 2:(b + 1) * BLOCK * 2]
        ms = sum(x * x for x in seg) / len(seg)
        db.append(10 * math.log10(ms / 32768.0 ** 2 + 1e-12))
    mitte = (s - lo) // BLOCK  # Blockgrenze an der Naht
    ruhig = [d < QUIET_DB - absenkung for d in db]
    if not (ruhig[mitte - 1] or ruhig[mitte]):
        return None
    k = mitte if ruhig[mitte] else mitte - 1
    l = k
    while l - 1 >= 0 and ruhig[l - 1]:
        l -= 1
    r = k
    while r + 1 < nb and ruhig[r + 1]:
        r += 1
    if l < TON_NACHBAR_MS or r + 1 + TON_NACHBAR_MS > nb:
        return None  # Ton-Fenster liegt außerhalb des Prüfbereichs
    vor = max(db[l - TON_NACHBAR_MS:l])
    nach = max(db[r + 1:r + 1 + TON_NACHBAR_MS])
    return Befund(a=lo + l * BLOCK, b=lo + (r + 1) * BLOCK, laenge_ms=r - l + 1,
                  ton_vor=vor > TON_DB - absenkung,
                  ton_nach=nach > TON_DB - absenkung,
                  min_db=min(db[l:r + 1]))


def _suche_loch(pcm: Path, s: int, gesamt: int, absenkung: float = 0.0) -> tuple[int, int] | None:
    """Eingriff nur bei Loch: direkt an der Naht, höchstens LOCH_MAX_MS, digitale Stille darin,
    Ton davor UND danach.

    Liefert (a, b) des ruhigen Bereichs in Frames. Ruhige Stellen und Sprechpausen bleiben.
    """
    befund = _naht_befund(pcm, s, gesamt, absenkung)
    if befund is None or befund.laenge_ms > LOCH_MAX_MS:
        return None
    if not (befund.ton_vor and befund.ton_nach) or befund.min_db > DIGITAL_DB:
        return None
    return befund.a, befund.b


def _ueberblendung(pcm: Path, ra: int, b: int) -> bytes:
    """10 ms Überblendung: Ende vor dem Loch (ab ra) und Anfang nach dem Loch (ab b)."""
    with open(pcm, "rb") as fh:
        fh.seek(ra * 4)
        a = array("h")
        a.frombytes(fh.read(FADE * 4))
        fh.seek(b * 4)
        c = array("h")
        c.frombytes(fh.read(FADE * 4))
    out = array("h", bytes(FADE * 4))
    for i in range(FADE):
        w = i / FADE
        for ch in (0, 1):
            v = round(a[2 * i + ch] * (1 - w) + c[2 * i + ch] * w)
            out[2 * i + ch] = max(-32768, min(32767, v))
    return out.tobytes()


def decode_folge(originale: list[Path], ziel: Path, arbeit: Path) -> FolgePcm:
    """Dekodiert alle Originale einer Folge zu einem PCM mit Grenzen, Nähten und Zählern."""
    ziel, arbeit = Path(ziel), Path(arbeit)
    arbeit.mkdir(parents=True, exist_ok=True)
    daten = [Path(p).read_bytes() for p in originale]
    stroeme = [m.lies(d) for d in daten]
    roh = arbeit / f"{ziel.stem}.roh.pcm"
    teil = arbeit / f"{ziel.stem}.teil.pcm"
    roh.unlink(missing_ok=True)

    ends: list[int] = []  # Ende je Original im Rohstrom (Frames)
    arten: list[str] = []  # Art der Naht vor dem Original k
    warnungen: list[str] = []
    pos = 0
    with open(roh, "wb") as fout:
        for lauf in _runs(stroeme):
            als_strom = len(lauf) > 1
            if als_strom:
                spf = stroeme[lauf[0]].audio[0].samples
                strom_datei = arbeit / f"{ziel.stem}.strom.mp3"
                with open(strom_datei, "wb") as fh:
                    for k in lauf:
                        fh.write(m.strom_bytes(daten[k], stroeme[k]))
                erwartet = sum(len(stroeme[k].audio) for k in lauf) * spf
                n = _dekodiere(["-f", "mp3", "-i", str(strom_datei)], teil)
                strom_datei.unlink(missing_ok=True)
                if n != erwartet:
                    warnungen.append(f"Lauf {lauf}: Strom {n} statt {erwartet} Frames, einzeln")
                    als_strom = False
            if als_strom:
                with open(teil, "rb") as fh:
                    shutil.copyfileobj(fh, fout)
                teil.unlink(missing_ok=True)
                start = pos
                summe = 0
                for j, k in enumerate(lauf):
                    summe += len(stroeme[k].audio) * spf
                    ends.append(start + summe)
                    arten.append(UNVERAENDERT if j == 0 else STROM)
                pos = start + n
            else:
                for k in lauf:
                    n = _dekodiere(["-i", str(originale[k])], teil)
                    with open(teil, "rb") as fh:
                        shutil.copyfileobj(fh, fout)
                    teil.unlink(missing_ok=True)
                    pos += n
                    ends.append(pos)
                    arten.append(UNVERAENDERT)
    gesamt = pos
    if gesamt == 0:
        raise NahtFehler("Folge hat keine Samples")
    roh_gesamt = gesamt

    # Nähte prüfen. Reparaturen: (ra, rb) = Bereich, der durch die Überblendung ersetzt wird
    reps: list[tuple[int, int, int]] = []
    absenkung = _absenkung(roh) if len(ends) > 1 else 0.0
    for k in range(1, len(ends)):
        loch = _suche_loch(roh, ends[k - 1], gesamt, absenkung)
        if loch is None:
            continue
        a, b = loch
        ap, bp = a - FLANKE, b + FLANKE
        ra, rb = ap - FADE, bp + FADE
        if ra < 0 or rb > gesamt:
            warnungen.append(f"Naht {k}: Loch am Rand, nicht repariert")
            continue
        if reps and ra < reps[-1][1]:
            warnungen.append(f"Naht {k}: überlappt die vorige Reparatur, nicht repariert")
            continue
        reps.append((ra, rb, k))

    pcm_neu = ziel
    pcm_neu.unlink(missing_ok=True)
    with open(roh, "rb") as fin, open(pcm_neu, "wb") as fout:
        prev = 0
        for ra, rb, _k in reps:
            fin.seek(prev * 4)
            _kopiere(fin, fout, (ra - prev) * 4)
            fout.write(_ueberblendung(roh, ra, rb - FADE))
            prev = rb
        fin.seek(prev * 4)
        shutil.copyfileobj(fin, fout)
    roh.unlink(missing_ok=True)

    def neu_pos(p: int) -> int:
        """Position im Rohstrom -> Position im fertigen PCM."""
        abzug = 0
        for ra, rb, _k in reps:
            if p >= rb:
                abzug += (rb - ra) - FADE
            elif p >= ra:
                return ra - abzug
            else:
                break
        return p - abzug

    gesamt_neu = pcm_neu.stat().st_size // 4
    entfernt = sum((rb - ra) - FADE for ra, rb, _k in reps)
    if roh_gesamt - entfernt != gesamt_neu:
        raise NahtFehler(f"Längenprotokoll stimmt nicht: {roh_gesamt} - {entfernt} != {gesamt_neu}")
    eingriffe = []
    for ra, rb, k in reps:
        a_, b_ = ra + FADE + FLANKE, rb - FADE - FLANKE  # Loch ohne Flanken
        # entfernt = Loch + 2 Flanken (je 2 ms) + 10 ms Überblendung (Mischung ersetzt 10 ms)
        eingriffe.append({
            "pos": neu_pos(ra), "naht": k,
            "loch_ms": round((b_ - a_) * 1000 / RATE, 2),
            "flanke_ms": round(2 * FLANKE * 1000 / RATE, 2),
            "ueberblendung_ms": round(FADE * 1000 / RATE, 2),
            "entfernt_ms": round(((rb - ra) - FADE) * 1000 / RATE, 2),
        })
    reparierte = {k for _, _, k in reps}
    naehte: list[Naht] = []
    zaehler = {STROM: 0, REPARIERT: 0, UNVERAENDERT: 0}
    for k in range(1, len(ends)):
        art = REPARIERT if k in reparierte else arten[k]
        zaehler[art] += 1
        naehte.append(Naht(pos=neu_pos(ends[k - 1]), art=art))
    grenzen = [neu_pos(e) for e in ends]
    grenzen[-1] = gesamt_neu
    return FolgePcm(pcm=pcm_neu, gesamt=gesamt_neu, roh_gesamt=roh_gesamt, grenzen=grenzen,
                    naehte=naehte, zaehler=zaehler, warnungen=warnungen, eingriffe=eingriffe)
