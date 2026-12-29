import os
from pathlib import Path

SOURCE_DIR = Path(os.environ.get("SOURCE_DIR", "/srv/nfs/hoerspiele"))
DEST_DIR = Path(os.environ.get("DEST_DIR", str(Path(__file__).parent.parent / "sd-card-complete")))
MAX_TRACKS = 255
# Kopplung: Hash des Kopplungscodes liegt außerhalb der SD-Ordner
DATA_DIR = Path(os.environ.get("DATA_DIR", "/app/data"))
# Exakte Origin der öffentlichen Adresse, z. B. https://<your-domain>; ohne Wert wird jede Kopplung abgelehnt
PUBLIC_ORIGIN = os.environ.get("PUBLIC_ORIGIN", "").strip()
# Arbeitsverzeichnis des Imports (dekodiertes PCM). Darf kein tmpfs sein; Standard liegt im Datenvolume.
IMPORT_ARBEIT = Path(os.environ.get("IMPORT_ARBEIT", str(DATA_DIR / "arbeit")))
