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

Nach dem Import liegt das Ergebnis in `./tonuino/sd-card-complete/`: Ordner `01`–`99` mit `001.mp3`, `002.mp3` … und `.import.json`, dazu `advert` und `mp3`. Die lesbaren Titel stehen nur in `.import.json` (`track_names`). Mit langen Dateinamen blieb die Box bei rund 5000 Tracks stumm.

Nicht kopieren, solange ein Import läuft.

**grsync-Einstellungen (Push, local → remote):**
- Aktivieren: Preserve time (`-t`), Delete on destination (`--delete`), Transfer whole file (`-W`)
- Weitere Optionen: `--modify-window=1 --inplace --exclude=.import.json --exclude=.umbau --info=progress2`
- Deaktivieren: Size only, Partial transfers, Kompression (`-z`), Checksum (`-c`), Permissions/Owner (SD = FAT32)

Als Befehl, erst mit `--dry-run` prüfen:

```bash
rsync -rtW --delete --modify-window=1 --inplace --exclude=.import.json --exclude=.umbau \
  --info=progress2 ./tonuino/sd-card-complete/ /pfad/zur/sd-karte/
```

**Kein `--size-only`:** `001.mp3` heißt nach einem neuen Import genauso wie vorher. Sind alte und neue Datei zufällig gleich groß, bliebe der alte Titel auf der Karte. Verglichen wird deshalb nach Größe und Zeit; `--modify-window=1` gleicht die grobe Zeitauflösung von FAT aus.

**Nach einem Abbruch** denselben Lauf noch einmal starten.

**Leere SD-Karte:** `advert` und `mp3` müssen zuerst auf die Karte, sonst kommt der Startton spät (gemessen 6,3 s statt 0,3 s). rsync kopiert sonst `01`–`99` zuerst. Also zwei Läufe:
1. Mit den zusätzlichen Optionen `--include=/advert/*** --include=/mp3/*** --exclude=*` (im Terminal in Anführungszeichen setzen)
2. Ohne diese Optionen

**Alte Karte mit langen Namen:** neu formatieren und wie eine leere Karte bespielen, nicht darüber kopieren.

**Nach jedem Bespielen:** Box einschalten und auf den Startton achten. Kommt keiner, **keine Hörspielkarte auflegen**.

**Alle Dateien gelten als geändert (Zeitumstellung):** FAT speichert Ortszeit ohne Zeitzone. Je nach System, das die Karte einbindet, sind nach der Umstellung alle Zeiten um eine Stunde verschoben. Zeigt der Probelauf fast alle Dateien, obwohl kaum etwas neu ist, einmal mit `--checksum` kopieren: rsync vergleicht dann den Inhalt, überträgt nur echte Änderungen und korrigiert die Zeiten. Das liest die ganze Karte und dauert entsprechend. Danach wieder ohne `--checksum`. Nicht `--modify-window=3601` nehmen, das übersieht neue Dateien gleicher Größe innerhalb einer Stunde.

## Erreichbarkeit

- **Intern:** `http://<host-ip>:8501` (Port-Exposure)
- **Extern:** `https://<your-domain>` (SWAG + Authelia)

## Architektur-Pläne

- `.opencode/plans/tonuino-importer.md` — Hauptarchitektur
- `.opencode/plans/sd-card-download.md` — SD-Card-Download (entfernt)
- `.opencode/plans/media-stack-swag-sd-cleanup.md` — Media-Stack + SWAG
