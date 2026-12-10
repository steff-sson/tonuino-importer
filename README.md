# TonUINO Importer

Web-App zum Importieren von Hörspielen für die TonUINO NFC-Musikbox.

## Tech-Stack

- **Backend:** FastAPI + Jinja2 + HTMX
- **Frontend:** weitzelnet-ui (Laufzeit-CSS von ui.weitzelnet.com, Templates per `make theme`) + Tailwind (App-Utilities)
- **Daten:** Dateisystem + `.import.json` (keine DB)
- **Deployment:** Docker (Media-Stack, SWAG Reverse Proxy, kein Port-Exposure)

## MVP-Scope

- 2-Phasen-Flow: Quelle wählen → Import vorbereiten
- Scan & Import von Hörspielen mit Umbenennung
- SSE-Progress (Live-Statusanzeige)
- Von-Bis-Anzeige (aus `.import.json`)
- ≤255 Track-Limit
- File-Browser mit Breadcrumb + List-View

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

MP3s sind bereits komprimiert – `-z` kostet nur CPU. Erster Lauf kopiert alles, Folge-Läufe nur Delta.

## Erreichbarkeit

- **Intern:** `http://<host-ip>:8501` (Port-Exposure)
- **Extern:** `https://<your-domain>` (SWAG + Authelia)

## Architektur-Pläne

- `.opencode/plans/tonuino-importer.md` — Hauptarchitektur
- `.opencode/plans/sd-card-download.md` — SD-Card-Download (entfernt)
- `.opencode/plans/media-stack-swag-sd-cleanup.md` — Media-Stack + SWAG
