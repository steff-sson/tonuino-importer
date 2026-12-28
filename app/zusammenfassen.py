"""Kurze Tracks zu Stücken bis 5 Minuten zusammenfassen.

Vier Teile, nur Standardbibliothek und ffmpeg/ffprobe:
- analysiere(): Dauer, feste Bitrate, Bitrate, Abtastrate (ffprobe auf Paketebene)
- plane(): reine Funktion, Folgen und Dauern hinein, Stücke und Von–bis heraus
- kodiere(): Stück mit ffmpeg bauen und prüfen
- umbau_ordner(): SD-Ordner neu bauen und austauschen, fortsetzbar

Genutzt vom Bestandslauf (scripts/bestand_umbauen.py) und später vom Import.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

from natsort import natsorted

from .scanner import build_dest_name

MAX_SEKUNDEN = 300.0
ZIEL_BITRATE = 192_000
ZIEL_ABTASTRATE = 44_100
BITRATE_TOLERANZ = 2_000
TOLERANZ_DAUER = 0.5
EPS = 1e-6
NICE = ["nice", "-n", "10"]
UMBAU_DIR = ".umbau"
ALT_ENDUNG = ".alt"
MERKER = "bestandslauf"


class ZusammenfassenFehler(Exception):
    """Ein Ordner oder Stück lässt sich nicht sicher umbauen."""


class AnalyseFehler(ZusammenfassenFehler):
    pass


class PlanFehler(ZusammenfassenFehler):
    pass


class KodierFehler(ZusammenfassenFehler):
    pass


class QuelleGeaendertFehler(ZusammenfassenFehler):
    pass


class AbbruchFehler(ZusammenfassenFehler):
    pass


# --- Prozesse, Abbruch ---------------------------------------------------

_laufende: set[subprocess.Popen] = set()
_sperre = threading.Lock()
_abbruch = threading.Event()


def abbrechen() -> None:
    """Setzt den Abbruch und beendet laufende ffmpeg/ffprobe-Prozesse. Signal-tauglich."""
    _abbruch.set()
    with _sperre:
        for p in list(_laufende):
            try:
                p.terminate()
            except OSError:
                pass


def abbruch_angefordert() -> bool:
    return _abbruch.is_set()


def _starte(args: list[str], stdout=subprocess.DEVNULL, stderr=None) -> subprocess.Popen:
    if _abbruch.is_set():
        raise AbbruchFehler("Abbruch angefordert")
    p = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr)
    with _sperre:
        _laufende.add(p)
    if _abbruch.is_set():
        p.terminate()
    return p


def _warte(p: subprocess.Popen) -> int:
    try:
        return p.wait()
    finally:
        with _sperre:
            _laufende.discard(p)


def _lauf(args: list[str]) -> tuple[int, str]:
    """Führt einen Befehl ohne Ausgabe aus. Liefert Exit-Code und Fehlertext (stderr)."""
    with tempfile.TemporaryFile() as err:
        rc = _warte(_starte(args, stderr=err))
        err.seek(0)
        return rc, err.read().decode("utf-8", "replace").strip()


def _ausgabe(args: list[str]) -> tuple[int, str]:
    """Führt einen Befehl aus und liefert Exit-Code und stdout."""
    with tempfile.TemporaryFile() as err:
        p = _starte(args, stdout=subprocess.PIPE, stderr=err)
        try:
            out, _ = p.communicate()
        finally:
            with _sperre:
                _laufende.discard(p)
        return p.returncode, out.decode("utf-8", "replace")


# --- Analyse -------------------------------------------------------------


@dataclass(frozen=True)
class Analyse:
    pfad: Path
    dauer: float  # Sekunden, Summe der Frame-Dauern (ohne Xing/Info-Rahmen)
    cbr: bool  # feste Bitrate
    bitrate: float  # Bit pro Sekunde, Mittel über die Frames
    abtastrate: int
    kanaele: int
    album: str | None
    warnungen: tuple[str, ...]


def analysiere(pfad: Path) -> Analyse:
    """Prüft eine MP3 auf Paketebene. Xing/Info-Rahmen zählt ffprobe nicht als Paket."""
    pfad = Path(pfad)
    codec, abtastrate, kanaele, album = _ffprobe_kopf(pfad)
    if codec != "mp3":
        raise AnalyseFehler(f"{pfad.name}: kein MP3 ({codec})")
    pakete = _ffprobe_pakete(pfad)
    if not pakete:
        raise AnalyseFehler(f"{pfad.name}: keine Frames gefunden")

    frames, verworfen = _ohne_fremdbytes(pakete)
    modus = Counter(g for g, _ in pakete).most_common(1)[0][0]
    # Padding-Bit bei 44,1 kHz schwankt die Framegröße um 1 Byte. Das ist kein VBR.
    cbr = all(abs(g - modus) <= 1 for g, _ in frames)
    dauer = sum(d for _, d in frames)
    bytes_gesamt = sum(g for g, _ in frames)

    warnungen = []
    if verworfen:
        warnungen.append("Fremdbytes am Ende verworfen")
    if not cbr:
        warnungen.append("VBR")
    if abtastrate != ZIEL_ABTASTRATE:
        warnungen.append(f"Abtastrate {abtastrate} Hz")
    if kanaele == 1:
        warnungen.append("mono")
    elif kanaele != 2:
        warnungen.append(f"{kanaele} Kanäle")
    if dauer > MAX_SEKUNDEN:
        warnungen.append("über 5 min")

    return Analyse(
        pfad=pfad,
        dauer=dauer,
        cbr=cbr,
        bitrate=bytes_gesamt * 8 / dauer,
        abtastrate=abtastrate,
        kanaele=kanaele,
        album=album,
        warnungen=tuple(warnungen),
    )


FREMDBYTE_MAX = 2


def _ohne_fremdbytes(pakete: list[tuple[int, float]]) -> tuple[list[tuple[int, float]], int]:
    """Verwirft ein bis zwei abweichende Pakete am Dateiende (angehängte Tags, Müll).

    Mehr Ausreißer am Ende sind echte Frames einer VBR-Datei und bleiben drin.
    """
    modus = Counter(g for g, _ in pakete).most_common(1)[0][0]
    frames = list(pakete)
    verworfen = 0
    while len(frames) > 1 and abs(frames[-1][0] - modus) > 1:
        if verworfen == FREMDBYTE_MAX:
            return list(pakete), 0
        frames.pop()
        verworfen += 1
    return frames, verworfen


def _ffprobe_kopf(pfad: Path) -> tuple[str, int, int, str | None]:
    rc, out = _ausgabe([
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=codec_name,sample_rate,channels:format_tags=album:stream_tags=album",
        "-of", "json", str(pfad),
    ])
    if rc != 0:
        raise AnalyseFehler(f"{pfad.name}: ffprobe rc={rc}")
    try:
        daten = json.loads(out)
        strom = daten["streams"][0]
        album = _album(strom) or _album(daten.get("format", {}))
        return (
            strom["codec_name"],
            int(strom["sample_rate"]),
            int(strom["channels"]),
            album,
        )
    except (ValueError, KeyError, IndexError, TypeError) as e:
        raise AnalyseFehler(f"{pfad.name}: Stream-Angaben fehlen ({e})") from e


def _album(abschnitt: dict) -> str | None:
    tags = abschnitt.get("tags", {}) if isinstance(abschnitt, dict) else {}
    for schluessel, wert in tags.items():
        if schluessel.lower() == "album" and isinstance(wert, str):
            return wert
    return None


def _ffprobe_pakete(pfad: Path) -> list[tuple[int, float]]:
    rc, out = _ausgabe([
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "packet=size,duration_time", "-of", "default=nw=1", str(pfad),
    ])
    if rc != 0:
        raise AnalyseFehler(f"{pfad.name}: ffprobe rc={rc}")
    pakete = []
    groesse = dauer = None
    for zeile in out.splitlines():
        if "=" not in zeile:
            continue
        schluessel, _, wert = zeile.partition("=")
        if schluessel == "size":
            groesse = _zahl(wert, int)
        elif schluessel == "duration_time":
            dauer = _zahl(wert, float)
        if groesse is not None and dauer is not None:
            if groesse > 0 and dauer > 0:
                pakete.append((groesse, dauer))
            groesse = dauer = None
    return pakete


def _zahl(text: str, typ):
    try:
        return typ(text)
    except ValueError:
        return None


# --- Planung (rein) ------------------------------------------------------


@dataclass(frozen=True)
class Stueck:
    nummer: int  # neue Tracknummer, 1-basiert
    quellen: tuple[int, ...]  # Quell-Tracknummern, 1-basiert, in Reihenfolge
    aktion: str  # "uebernehmen" | "kodieren"
    dauer: float


@dataclass
class Plan:
    stuecke: list[Stueck]
    folgen: list[dict] = field(default_factory=list)  # title, track_start, track_end (neu)


def plane(
    folgen: list[dict],
    dauern: list[float],
    cbr: list[bool],
    max_sekunden: float = MAX_SEKUNDEN,
    zusammenfassen: bool = True,
) -> Plan:
    """Teilt Tracks in Stücke. Nie über Folgengrenzen, Einzeltrack über Limit bleibt allein.

    folgen: [{"title", "track_start", "track_end"}] mit 1-basierten Tracknummern.
    """
    n = len(dauern)
    if len(cbr) != n:
        raise PlanFehler("cbr und dauern haben unterschiedliche Länge")
    sortiert = _pruefe_abdeckung(folgen, n)

    stuecke: list[Stueck] = []
    neue_folgen: list[dict] = []
    for folge in sortiert:
        erste = len(stuecke) + 1
        nummern = range(folge["track_start"], folge["track_end"] + 1)
        for gruppe in _gruppen(nummern, dauern, max_sekunden, zusammenfassen):
            einzeln = len(gruppe) == 1
            if einzeln:
                aktion = "uebernehmen" if cbr[gruppe[0] - 1] else "kodieren"
            else:
                aktion = "kodieren"
            stuecke.append(Stueck(
                nummer=len(stuecke) + 1,
                quellen=tuple(gruppe),
                aktion=aktion,
                dauer=sum(dauern[q - 1] for q in gruppe),
            ))
        neue_folgen.append({
            "title": folge["title"],
            "track_start": erste,
            "track_end": len(stuecke),
        })
    return Plan(stuecke=stuecke, folgen=neue_folgen)


def _gruppen(nummern, dauern, max_sekunden, zusammenfassen) -> list[list[int]]:
    if not zusammenfassen:
        return [[n] for n in nummern]
    gruppen: list[list[int]] = []
    aktuell: list[int] = []
    summe = 0.0
    for n in nummern:
        d = dauern[n - 1]
        if aktuell and summe + d > max_sekunden + EPS:
            gruppen.append(aktuell)
            aktuell, summe = [], 0.0
        aktuell.append(n)
        summe += d
    if aktuell:
        gruppen.append(aktuell)
    return gruppen


def _pruefe_abdeckung(folgen: list[dict], n: int) -> list[dict]:
    """Prüft, dass die Folgen die Tracks 1..n lückenlos abdecken. Liefert sortierte Folgen."""
    if not folgen:
        raise PlanFehler("keine Folgen")
    for folge in folgen:
        if not isinstance(folge.get("track_start"), int) or not isinstance(folge.get("track_end"), int):
            raise PlanFehler(f"Folge {folge.get('title')!r}: Tracknummern fehlen")
    sortiert = sorted(folgen, key=lambda f: f["track_start"])
    erwartet = 1
    for folge in sortiert:
        a, b = folge["track_start"], folge["track_end"]
        if a != erwartet or b < a:
            raise PlanFehler(
                f"Folge {folge.get('title')!r}: Tracks {a}–{b}, erwartet ab {erwartet}"
            )
        erwartet = b + 1
    if erwartet - 1 != n:
        raise PlanFehler(f"Folgen decken {erwartet - 1} Tracks ab, Ordner hat {n}")
    return sortiert


# --- Kodieren und Prüfen -------------------------------------------------


@dataclass(frozen=True)
class Kodierung:
    ziel: Path
    quell_dauer: float  # Summe der dekodierten Quelldauern
    ziel_dauer: float  # dekodierte Dauer des Ergebnisses
    warnungen: tuple[str, ...]


def kodiere(quellen: list[Path], ziel: Path) -> Kodierung:
    """Hängt Quellen aneinander und kodiert mit 192 kbit/s, 44,1 kHz, stereo.

    Prüft das Ergebnis; bei Verstoß KodierFehler. Dekodierfehler der Quellen sind nur Warnung.
    """
    quellen = [Path(q) for q in quellen]
    ziel = Path(ziel)
    if not quellen:
        raise KodierFehler("keine Quelle")
    if ziel.exists():
        raise KodierFehler(f"{ziel.name} existiert bereits")

    warnungen: list[str] = []
    quell_dauer = 0.0
    try:
        for q in quellen:
            sekunden, fehler = _dekodiere(q)
            quell_dauer += sekunden
            if fehler:
                warnungen.append(f"Quelle {q.name}: {_kurz(fehler)}")

        rc, fehler = _lauf(_kodier_args(quellen, ziel))
        if abbruch_angefordert():
            raise AbbruchFehler("Abbruch während der Kodierung")
        if rc != 0:
            raise KodierFehler(f"ffmpeg rc={rc}: {_kurz(fehler)}")
        if fehler:
            warnungen.append(f"Kodierung: {_kurz(fehler)}")

        ziel_dauer, fehler = _dekodiere(ziel)
        if fehler:
            raise KodierFehler(f"Ergebnis nicht fehlerfrei dekodierbar: {fehler}")
        a = analysiere(ziel)
        if not a.cbr:
            raise KodierFehler("Ergebnis ist nicht fest kodiert")
        if abs(a.bitrate - ZIEL_BITRATE) > BITRATE_TOLERANZ:
            raise KodierFehler(f"Ergebnis mit {a.bitrate / 1000:.1f} kbit/s statt 192")
        if a.abtastrate != ZIEL_ABTASTRATE:
            raise KodierFehler(f"Ergebnis mit {a.abtastrate} Hz statt 44100")
        if abs(ziel_dauer - quell_dauer) > TOLERANZ_DAUER:
            raise KodierFehler(
                f"Dauer weicht ab: Ergebnis {ziel_dauer:.2f} s, Quellen {quell_dauer:.2f} s"
            )
    except BaseException:
        ziel.unlink(missing_ok=True)
        raise

    return Kodierung(ziel=ziel, quell_dauer=quell_dauer, ziel_dauer=ziel_dauer,
                     warnungen=tuple(warnungen))


def _kurz(fehler: str) -> str:
    """Eindeutige ffmpeg-Meldungen ohne Adress-Präfix, höchstens zwei davon."""
    meldungen: list[str] = []
    for zeile in fehler.splitlines():
        text = re.sub(r"^(\[[^\]]*\]\s*)+", "", zeile).strip()  # ffmpeg-Präfixe
        if text and not text.startswith("Last message") and text not in meldungen:
            meldungen.append(text)
    if not meldungen:
        return fehler[:200]
    rest = len(meldungen) - 2
    kopf = "; ".join(meldungen[:2])
    return kopf + (f" (+{rest} weitere)" if rest > 0 else "")


def _kodier_args(quellen: list[Path], ziel: Path) -> list[str]:
    """ffmpeg-Befehl aus dem Handoff (Zeilen 46–54), für eine oder mehrere Quellen."""
    n = len(quellen)
    teile = [
        f"[{i}:a:0]aresample={ZIEL_ABTASTRATE},aformat=sample_fmts=fltp:channel_layouts=stereo[a{i}]"
        for i in range(n)
    ]
    eingaben = "".join(f"[a{i}]" for i in range(n))
    kette = ";".join(teile) + f";{eingaben}concat=n={n}:v=0:a=1[o]"
    args = NICE + ["ffmpeg", "-nostdin", "-v", "error", "-threads", "1"]
    for q in quellen:
        args += ["-i", str(q)]
    args += [
        "-filter_complex", kette,
        "-map", "[o]", "-map_metadata", "-1",
        "-c:a", "libmp3lame", "-b:a", "192k", "-id3v2_version", "0", "-write_xing", "0",
        str(ziel),
    ]
    return args


def _dekodiere(pfad: Path) -> tuple[float, str]:
    """Dekodierte Dauer in Sekunden (Samples gezählt) und Fehlertext ("" = fehlerfrei)."""
    args = NICE + [
        "ffmpeg", "-nostdin", "-v", "error", "-threads", "1", "-i", str(pfad),
        "-map", "0:a:0", "-f", "s16le", "-ac", "2", "-ar", str(ZIEL_ABTASTRATE), "pipe:1",
    ]
    with tempfile.TemporaryFile() as err:
        p = _starte(args, stdout=subprocess.PIPE, stderr=err)
        bytes_gesamt = 0
        try:
            while True:
                block = p.stdout.read(1 << 20)
                if not block:
                    break
                bytes_gesamt += len(block)
        finally:
            p.stdout.close()
            rc = _warte(p)
        err.seek(0)
        fehler = err.read().decode("utf-8", "replace").strip()
    if rc != 0 and not fehler:
        fehler = f"ffmpeg rc={rc}"
    return bytes_gesamt / (4 * ZIEL_ABTASTRATE), fehler


# --- Ordneraustausch -----------------------------------------------------


def umbau_pfade(ordner: Path) -> tuple[Path, Path]:
    """(Neubau in DEST/.umbau/NN, alter Ordner nach Tausch DEST/NN.alt)."""
    ordner = Path(ordner)
    return ordner.parent / UMBAU_DIR / ordner.name, ordner.with_name(ordner.name + ALT_ENDUNG)


def wiederherstellen(ordner: Path) -> None:
    """Bringt einen Ordner nach einem Abbruch in einen sauberen Zustand.

    - NN.alt da, NN fehlt: Tausch halb gelaufen, alten Ordner zurückbenennen.
    - NN.alt und NN da: neuer Ordner steht schon, alten Rest entfernen.
    - .umbau/NN da: unfertiger Neubau, weg damit.
    """
    ordner = Path(ordner)
    neu, alt = umbau_pfade(ordner)
    if alt.exists():
        if ordner.exists():
            shutil.rmtree(alt)
        else:
            os.rename(alt, ordner)
    if neu.exists():
        shutil.rmtree(neu)


def ist_musik(source_path: str) -> bool:
    """Musikalben liegen unter einem Ordner "Musik" im Quellpfad und werden nie zusammengefügt."""
    return "Musik" in Path(source_path).parts


def mp3_dateien(ordner: Path) -> list[Path]:
    """MP3-Dateien eines Ordners, natürlich sortiert nach Name (so zählen die Tracknummern)."""
    dateien = [p for p in Path(ordner).glob("*.mp3") if p.is_file()]
    return natsorted(dateien, key=lambda p: p.name)


def dateien_stand(ordner: Path) -> list[dict]:
    """Name, Größe und mtime_ns aller Dateien im Ordner. Vergleich vor dem Tausch."""
    stand = []
    for p in sorted(Path(ordner).iterdir(), key=lambda x: x.name):
        if p.is_file():
            st = p.stat()
            stand.append({"name": p.name, "groesse": st.st_size, "mtime_ns": st.st_mtime_ns})
    return stand


def lies_import_json(ordner: Path) -> dict:
    pfad = Path(ordner) / ".import.json"
    try:
        daten = json.loads(pfad.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ZusammenfassenFehler(f"{Path(ordner).name}: .import.json nicht lesbar") from e
    if not isinstance(daten, dict):
        raise ZusammenfassenFehler(f"{Path(ordner).name}: .import.json ist kein Objekt")
    return daten


def bestandslauf_erledigt(ordner: Path) -> bool:
    """True, wenn der Bestandslauf diesen Ordner schon umgebaut hat (Merker in .import.json)."""
    try:
        return lies_import_json(ordner).get(MERKER) == 1
    except ZusammenfassenFehler:
        return False


def stueck_dateiname(stueck: Stueck, mp3s: list[Path]) -> str:
    return build_dest_name(mp3s[stueck.quellen[0] - 1].stem, stueck.nummer) + ".mp3"


def umbau_ordner(
    ordner: Path,
    stuecke: list[Stueck],
    folgen: list[dict],
    *,
    stand: list[dict] | None = None,
    zusatz: dict | None = None,
    parallel: int = 2,
    punkt: Callable[[str], None] | None = None,
) -> dict:
    """Baut DEST/NN neu nach Plan und tauscht ihn aus. Bei Fehler bleibt der alte Ordner.

    stand: Dateistand bei der Planung. Weicht der Ordner davon ab, wird nichts getauscht.
    zusatz: Felder für .import.json, die nur der Aufrufer setzt (z. B. Merker "bestandslauf").
    punkt: Prüfhaken, wird mit dem Namen jedes Schritts aufgerufen (für Tests).
    """
    ordner = Path(ordner)
    neu, alt = umbau_pfade(ordner)
    wiederherstellen(ordner)
    if not ordner.is_dir():
        raise ZusammenfassenFehler(f"{ordner.name}: Ordner fehlt")

    soll = stand if stand is not None else dateien_stand(ordner)
    _pruefe_stand(ordner, soll)
    mp3s = mp3_dateien(ordner)
    _pruefe_plan(stuecke, folgen, len(mp3s))
    alt_daten = lies_import_json(ordner)

    def haken(name: str) -> None:
        if punkt is not None:
            punkt(name)

    try:
        ergebnis = _baue(ordner, neu, mp3s, stuecke, folgen, alt_daten, zusatz, parallel)
        _pruefe_stand(ordner, soll)
        os.sync()
        haken("gebaut")
        os.rename(ordner, alt)
        haken("alt_umbenannt")
        os.rename(neu, ordner)
        haken("neu_umbenannt")
    except BaseException:
        wiederherstellen(ordner)
        raise

    shutil.rmtree(alt)
    haken("fertig")
    return ergebnis


def _baue(ordner, neu, mp3s, stuecke, folgen, alt_daten, zusatz, parallel) -> dict:
    neu.parent.mkdir(exist_ok=True)
    neu.mkdir()
    shutil.copymode(ordner, neu)
    _uebertrage_eigentuemer(ordner, neu)

    warnungen: list[str] = []
    pool = ThreadPoolExecutor(max_workers=max(1, parallel))
    futures = {}
    try:
        for st in stuecke:
            if abbruch_angefordert():
                raise AbbruchFehler("Abbruch angefordert")
            quellen = [mp3s[q - 1] for q in st.quellen]
            ziel = neu / stueck_dateiname(st, mp3s)
            if st.aktion == "uebernehmen":
                os.link(quellen[0], ziel)
                if not os.path.samestat(os.stat(quellen[0]), os.stat(ziel)):
                    raise ZusammenfassenFehler(f"Hardlink {ziel.name} zeigt nicht auf die Quelle")
            else:
                futures[pool.submit(_kodiere_stueck, quellen, ziel)] = st
        for f in as_completed(futures):
            warnungen.extend(f.result().warnungen)
    except BaseException:
        for f in futures:
            f.cancel()
        raise
    finally:
        pool.shutdown(wait=True)

    # Fremddateien (keine MP3, keine .import.json) bleiben als Hardlink erhalten
    for p in ordner.iterdir():
        if p.is_file() and p.suffix != ".mp3" and p.name != ".import.json":
            os.link(p, neu / p.name)

    daten = dict(alt_daten)
    daten["episodes"] = [
        {"title": f["title"], "track_start": f["track_start"], "track_end": f["track_end"]}
        for f in folgen
    ]
    daten["total_tracks"] = len(stuecke)
    if zusatz:
        daten.update(zusatz)
    ij = neu / ".import.json"
    ij.write_text(json.dumps(daten, indent=2, ensure_ascii=False), encoding="utf-8")
    shutil.copymode(ordner / ".import.json", ij)
    _uebertrage_eigentuemer(ordner / ".import.json", ij)
    os.sync()

    kodiert = sum(1 for st in stuecke if st.aktion == "kodieren")
    return {
        "ordner": ordner.name,
        "tracks_vorher": len(mp3s),
        "tracks_nachher": len(stuecke),
        "kodiert": kodiert,
        "uebernommen": len(stuecke) - kodiert,
        "warnungen": warnungen,
    }


def _kodiere_stueck(quellen: list[Path], ziel: Path) -> Kodierung:
    erg = kodiere(quellen, ziel)
    shutil.copymode(quellen[0], ziel)
    _uebertrage_eigentuemer(quellen[0], ziel)
    return erg


def _uebertrage_eigentuemer(vorlage: Path, ziel: Path) -> None:
    st = os.stat(vorlage)
    try:
        os.chown(ziel, st.st_uid, st.st_gid)
    except OSError:
        pass  # ohne Recht bleibt der Eigentümer des laufenden Prozesses


def _pruefe_stand(ordner: Path, soll: list[dict]) -> None:
    if dateien_stand(ordner) != soll:
        raise QuelleGeaendertFehler(
            f"{ordner.name}: Ordner hat sich seit der Planung geändert, nichts getauscht"
        )


def _pruefe_plan(stuecke: list[Stueck], folgen: list[dict], n: int) -> None:
    """Quellen: jeder alte Track genau einmal, in Reihenfolge. Folgen: neue Nummern, lückenlos."""
    quellen = [q for st in stuecke for q in st.quellen]
    if quellen != list(range(1, n + 1)):
        raise PlanFehler(f"Stücke decken die {n} Tracks nicht genau einmal in Reihenfolge ab")
    if [st.nummer for st in stuecke] != list(range(1, len(stuecke) + 1)):
        raise PlanFehler("Stücknummern nicht fortlaufend ab 1")
    _pruefe_abdeckung(folgen, len(stuecke))
