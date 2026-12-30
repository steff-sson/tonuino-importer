import json
from pathlib import Path

from natsort import natsorted

from .config import DEST_DIR
from .zusammenfassen import lies_track_names


def get_sd_folders() -> list[dict]:
    """Scan DEST for all numbered folders (01-99). Returns list with metadata."""
    folders = []
    for n in range(1, 100):
        folder = DEST_DIR / f"{n:02d}"
        if folder.exists():
            mp3s = list(folder.glob("*.mp3"))
            import_data = _load_import_json(folder)
            # Compute display title: series first, fall back to first episode
            display_title = ""
            if import_data:
                display_title = import_data.get("series", "") or ""
                if not display_title:
                    episodes = import_data.get("episodes", [])
                    if episodes:
                        display_title = episodes[0].get("title", "")
            folders.append({
                "number": n,
                "name": f"{n:02d}",
                "track_count": len(mp3s),
                "series": import_data.get("series", "") if import_data else "",
                "display_title": display_title,
                "has_import": import_data is not None,
                "folgen": _folgen(import_data),
            })
    return folders


def get_populated_folders() -> list[dict]:
    """Return only folders that contain tracks, sorted by number."""
    return [f for f in get_sd_folders() if f["track_count"] > 0]


def gruppiere_reihen(folders: list[dict]) -> list[dict]:
    """Aufeinanderfolgende Ordner gleicher Serie zu einer Zeile. Ohne Serie bleibt jeder Ordner allein."""
    zeilen: list[dict] = []
    for f in sorted(folders, key=lambda x: x["number"]):
        letzte = zeilen[-1] if zeilen else None
        if letzte and f["series"] and f["series"] == letzte["series"] and f["number"] == letzte["bis"] + 1:
            letzte["bis"] = f["number"]
            letzte["track_count"] += f["track_count"]
            letzte["ordner"].append(f)
        else:
            zeilen.append({"von": f["number"], "bis": f["number"], "series": f["series"],
                           "track_count": f["track_count"], "ordner": [f]})
    return zeilen


def get_reihe(n: int, folders: list[dict] | None = None) -> dict | None:
    """Die Reihe (mindestens zwei Ordner), zu der Ordner n gehört. Sonst None."""
    folders = get_populated_folders() if folders is None else folders
    for z in gruppiere_reihen(folders):
        if len(z["ordner"]) > 1 and z["von"] <= n <= z["bis"]:
            return {"serie": z["series"], "von": z["von"], "bis": z["bis"]}
    return None


def ordner_uebersicht() -> list[dict]:
    """Belegte Ordner mit Folgen und Reihe, für Zielwahl und Ergebnis im Import."""
    folders = get_populated_folders()
    return [
        {
            "number": f["number"],
            "series": f["series"],
            "track_count": f["track_count"],
            "import_json": f["has_import"],
            "folgen": f["folgen"],
            "reihe": get_reihe(f["number"], folders),
        }
        for f in folders
    ]


def get_folder_detail(n: int) -> dict:
    """Get detail for a single SD folder: tracks + episodes from .import.json."""
    folder = DEST_DIR / f"{n:02d}"
    if not folder.exists():
        return {"number": n, "tracks": [], "episodes": [], "import_data": None}

    mp3s = natsorted(folder.glob("*.mp3"))
    import_data = _load_import_json(folder)

    namen = lies_track_names(import_data, len(mp3s)) or [p.name for p in mp3s]
    tracks = []
    for i, mp3 in enumerate(mp3s, 1):
        tracks.append({"num": i, "name": namen[i - 1] or mp3.name, "size_kb": mp3.stat().st_size // 1024})

    episodes = import_data.get("episodes", []) if import_data else []

    return {
        "number": n,
        "tracks": tracks,
        "episodes": episodes,
        "import_data": import_data,
    }


def get_stats() -> dict:
    """Global stats: folders used, total tracks, total size."""
    folders = get_populated_folders()  # leere Ordner sind frei
    total_tracks = sum(f["track_count"] for f in folders)
    total_size = 0
    for f in folders:
        folder = DEST_DIR / f"{f['number']:02d}"
        for mp3 in folder.glob("*.mp3"):
            total_size += mp3.stat().st_size
    return {
        "folders_used": len(folders),
        "total_tracks": total_tracks,
        "total_size_gb": round(total_size / (1024 ** 3), 2),
    }


def clear_folder(folder_num: int) -> int:
    """Löscht alle MP3s + .import.json im angegebenen SD-Ordner."""
    folder = DEST_DIR / f"{folder_num:02d}"
    if not folder.exists():
        return 0
    count = 0
    for f in folder.glob("*.mp3"):
        f.unlink()
        count += 1
    import_file = folder / ".import.json"
    if import_file.exists():
        import_file.unlink()
    return count


def _folgen(import_data: dict | None) -> list[dict]:
    """Folgen aus .import.json; unvollständige Einträge fallen weg."""
    folgen = []
    for ep in (import_data or {}).get("episodes") or []:
        if isinstance(ep, dict) and {"title", "track_start", "track_end"} <= ep.keys():
            folgen.append({"titel": ep["title"], "von": ep["track_start"], "bis": ep["track_end"]})
    return folgen


def _load_import_json(folder: Path) -> dict | None:
    p = folder / ".import.json"
    if p.exists():
        return json.loads(p.read_text())
    return None
