# TonUINO Importer

Web-App zum Importieren von Hörspielen für die TonUINO NFC-Musikbox.

## Tech-Stack

- **Backend:** FastAPI + Jinja2 + HTMX
- **Frontend:** weitzelnet-ui (Laufzeit-CSS von ui.weitzelnet.com, Templates per `make theme`) + Tailwind (App-Utilities)
- **Daten:** Dateisystem + `.import.json` (keine DB)
- **Deployment:** Docker (Media-Stack, SWAG Reverse Proxy, kein Port-Exposure)

## MVP-Scope

- Quelle wählen → Vorschau → Import mit Fortschritt
- Kurze Tracks zu Stücken bis 5 Minuten zusammenfassen (abschaltbar), alte Schnittlöcher entfernen
- Gleiche Lautstärke (−18 LUFS), feste Bitrate
- Von-Bis-Anzeige (aus `.import.json`), höchstens 255 Tracks je Ordner, sonst Aufteilung
- File-Browser mit Mehrfachauswahl

`ffmpeg` mit `libmp3lame` ist nötig (im Image enthalten). Zwischendateien liegen in `IMPORT_ARBEIT` (Standard `DATA_DIR/arbeit`, mehrere GB, kein tmpfs).

## Starten

```bash
# Dev
make install
make dev

# Docker (Media-Stack, eingebunden im Root-Projekt ~/docker)
cd ~/docker
docker compose pull tonuino-importer
docker compose up -d tonuino-importer

# Manueller Rebuild ohne Cache (z. B. für Security-Updates)
gh workflow run docker-build.yml
```

## SD-Karte synchronisieren (grsync)

Nach dem Import liegt das Ergebnis in `./tonuino/sd-card-complete/` (Ordner `01`–`99`, je MP3s + `.import.json`). Diese Struktur per grsync/rsync auf die SD-Karte (SMB) schieben:

**grsync-Einstellungen (Push, local → remote):**
- Aktivieren: Preserve time (`-t`), Delete on destination (`--delete`), Transfer whole file (`-W`), Partial transfers (`--partial`)
- Other options: `--size-only --info=progress2`
- Deaktivieren: Kompression (`-z`), Checksum (`-c`), Permissions/Owner (SD = FAT32)

**Achtung bei `--size-only`:** Der Lautstärkeangleich ändert Dateien, ohne ihre Größe zu ändern. Wird ein Ordner mit gleichen Dateinamen neu importiert, den Ordner auf der SD-Karte vorher löschen, sonst bleibt dort die alte Fassung.

MP3s sind bereits komprimiert – `-z` kostet nur CPU. Erster Lauf kopiert alles, Folge-Läufe nur Delta.

## Erreichbarkeit

- **Intern:** `http://<host-ip>:8501` (Port-Exposure)
- **Extern:** `https://<your-domain>` (SWAG + Authelia)

## Architektur-Pläne

- `.opencode/plans/tonuino-importer.md` — Hauptarchitektur
- `.opencode/plans/sd-card-download.md` — SD-Card-Download (entfernt)
- `.opencode/plans/media-stack-swag-sd-cleanup.md` — Media-Stack + SWAG
