import os
import re
import unicodedata
from pathlib import Path

from natsort import natsorted


LEADING_NUM = re.compile(r"^\d{1,4}\s*[-–]\s*")
FAT32_SANITIZE = re.compile(r'[<>:"/\\|?*]')


def find_mp3s(path: Path) -> list[Path]:
    """rglob *.mp3, filter @eaDir and non-file entries (Synology NAS metadata)."""
    return [
        p for p in path.rglob("*.mp3")
        if "@eaDir" not in p.parts and p.is_file()
    ]


def _get_visible_subdirs(path: Path) -> list[Path]:
    """Return visible subdirectories, excluding hidden, @eaDir, and non-directories."""
    return natsorted(
        [d for d in path.iterdir()
         if d.is_dir() and not d.name.startswith('.') and d.name != '@eaDir'],
        key=lambda d: str(d)
    )


def _scan_single(source: Path, start_num: int = 1) -> dict:
    """Core scan logic: detect subdirs, build tracks + episodes.

    Returns dict with keys: tracks, total, episodes.
    Global track numbering starts at start_num.
    """
    subdirs = _get_visible_subdirs(source)

    if subdirs:
        return _scan_with_subdirs(source, subdirs, start_num)
    else:
        return _scan_flat(source, start_num)


def _scan_with_subdirs(source: Path, subdirs: list[Path], start_num: int) -> dict:
    """Rule 1: each subdir = one episode."""
    tracks = []
    episodes = []
    global_num = start_num

    for subdir in subdirs:
        ep_start = global_num
        mp3s = natsorted(find_mp3s(subdir))
        if not mp3s:
            continue  # empty subdir — skip silently
        for mp3 in mp3s:
            tracks.append({
                "src": str(mp3),
                "src_name": mp3.name,
                "dest_preview": build_dest_name(global_num),
                "titel": track_titel(mp3.stem),
                "global_num": global_num,
            })
            global_num += 1
        episodes.append({
            "title": subdir.name,
            "track_start": ep_start,
            "track_end": global_num - 1,
        })

    return {"tracks": tracks, "total": len(tracks), "episodes": episodes}


def _scan_flat(source: Path, start_num: int) -> dict:
    """Rule 2: no subdirs — all MP3s = one episode."""
    mp3s = natsorted(find_mp3s(source))
    if not mp3s:
        return {"tracks": [], "total": 0, "episodes": []}

    tracks = []
    for i, mp3 in enumerate(mp3s, start_num):
        tracks.append({
            "src": str(mp3),
            "src_name": mp3.name,
            "dest_preview": build_dest_name(i),
            "titel": track_titel(mp3.stem),
            "global_num": i,
        })

    return {
        "tracks": tracks,
        "total": len(tracks),
        "episodes": [{
            "title": source.name,
            "track_start": start_num,
            "track_end": start_num + len(tracks) - 1,
        }],
    }


def scan_source(source: Path) -> dict:
    """Scan SOURCE directory for mp3 files.

    - Has subdirs → each subdir = one episode (Rule 1)
    - No subdirs → all MP3s = one episode, title = source.name (Rule 2)
    """
    if not source.exists():
        raise FileNotFoundError(f"Pfad nicht gefunden: {source}")
    if not source.is_dir():
        raise NotADirectoryError(f"Kein Verzeichnis: {source}")

    result = _scan_single(source, 1)
    return {
        "series": source.name,
        **result,
    }


def scan_multiple_sources(sources: list[Path]) -> dict:
    """Scan multiple source directories. Each processed through Rule 1/2, merged."""
    if not sources:
        raise ValueError("Keine Quellverzeichnisse angegeben")
    for s in sources:
        if not s.exists():
            raise FileNotFoundError(f"Pfad nicht gefunden: {s}")
        if not s.is_dir():
            raise NotADirectoryError(f"Kein Verzeichnis: {s}")

    series = _common_parent_name(sources)
    all_tracks = []
    all_episodes = []
    offset = 1

    for s in natsorted(sources, key=lambda p: str(p)):
        result = _scan_single(s, offset)
        all_tracks.extend(result["tracks"])
        all_episodes.extend(result["episodes"])
        offset = len(all_tracks) + 1

    return {
        "series": series,
        "tracks": all_tracks,
        "total": len(all_tracks),
        "episodes": all_episodes,
    }


def _common_parent_name(paths: list[Path]) -> str:
    """Return the common parent directory name for a list of paths."""
    if len(paths) == 1:
        return paths[0].parent.name if paths[0].parent != paths[0] else paths[0].name
    parents = [p.resolve() for p in paths]
    common = Path(os.path.commonpath([str(p) for p in parents]))
    return common.name if common.name else parents[0].parent.name


def build_dest_name(global_num: int) -> str:
    """Dateiname auf der SD-Karte. Mit langen Namen startet die Box bei vielen Tracks nicht."""
    return f"{global_num:03d}.mp3"


def track_titel(src_stem: str) -> str:
    """Lesbarer Name für track_names: ohne führende Nummer."""
    rest = LEADING_NUM.sub("", src_stem) or src_stem
    rest = FAT32_SANITIZE.sub("-", rest)
    return unicodedata.normalize("NFC", rest)
