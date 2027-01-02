# TonUINO Importer

Web-App zum Importieren von Hörspielen für die TonUINO NFC-Musikbox.

## Tech-Stack

- FastAPI + Jinja2 + HTMX + Tailwind (App-Utilities); Theme: weitzelnet-ui (`make theme` → `theme/weitzelnet/`)
- Keine DB: Dateisystem + `.import.json` pro SD-Ordner
- Docker (Media-Stack, SWAG Reverse Proxy)

## Projekt-Struktur

```
app/
├── main.py          # FastAPI App + Router
├── config.py        # SOURCE_DIR, DEST_DIR, MAX_TRACKS
├── scanner.py       # Quell-Ordner scannen (natsort)
├── importplan.py    # Import-Vorschau: Quelle prüfen (Dauern), Plan mit ID, Teile, Obergrenzen
├── importlauf.py    # Import ausführen: Verbinden, Lautstärke, Schreiben über tausche_ordner
├── zusammenfassen.py # Analyse, Gruppen, Schnittplan, sicherer Ordnertausch
├── nahtlos.py       # Folge lückenlos dekodieren, Schnittlöcher entfernen
├── mp3strom.py      # MP3-Frames lesen, global_gain ändern
├── lautheit.py      # LUFS messen, kodieren mit Limiter
├── kurznamen.py     # Bestand auf 001.mp3 umstellen (nur scripts/kurznamen.py)
├── neubau.py        # Bestandsumbau (nur scripts/bestand_umbauen.py)
├── stuecke.py       # Stück-Regeln für Neubau und Import (gemeinsam)
├── overview.py      # SD-Ordner-Details aus Dateisystem
├── kopplung.py      # Kopplungscodes der TonUINO-App, je Gerät einer: Hashes in DATA_DIR, Prüfung, Origin
├── karten.py        # Liste für die App (GET /api/karten), Prüfung der .import.json
├── render.py        # Jinja2 Helper
└── routers/
    ├── dashboard.py # GET / — Dashboard + SD-Übersicht + Tabellen-Daten
    ├── import_.py   # GET /import, POST /api/import/plan, POST /api/import/start
    ├── sd.py        # GET /sd, GET /sd/{n}
    ├── karten.py    # GET /api/karten (Bearer-Code, ohne Authelia)
    └── koppeln.py   # GET /koppeln, POST /koppeln/code, POST /koppeln/{id}/entfernen
templates/           # Jinja2 Templates
static/              # CSS (Tailwind Output)
```

## Wichtige Pfade

- `/browse/{path}` — File-Browser (HTMX lazy-load)
- `/api/import/plan` — Quelle prüfen (POST, JSON `{paths: [...]}`), Task-ID; Ergebnis `plan_id`
- `/api/import/plan/{id}` — Vorschau als JSON, `/api/import/plan/{id}/vorschau` als HTML
- `/api/import/plan/{id}/optionen` — Schalter „Zusammenfassen“ (POST, JSON `{zusammenfassen}`)
- `/api/import/start` — Start (POST, JSON `{plan_id, teile: [{index, ordner, modus}]}`), 409 bei zweitem Start oder geänderter Quelle
- `/api/import/abbrechen` — laufenden Import abbrechen (POST)
- `/api/import/freie-ordner` — freie Ordner und zusammenhängender Vorschlag (GET)
- `/api/import/progress/{id}` — SSE-Fortschritt (Phasen Prüfen, Verbinden, Lautstärke messen, Schreiben)
- `/api/sd/folders` — Alle 99 Ordner mit Belegungsstatus (GET)
- `/api/sd/{n}/clear` — Ordner-Inhalt löschen (POST)
- `/sd` — SD-Ordner-Übersicht (01-99)
- `/koppeln` — Kopplung mit der TonUINO-App (Authelia). Je Gerät ein Code, einzeln entfernbar. Code nur einmal in der POST-Antwort, Name/Datum/Hash in `DATA_DIR/kopplungen.json`
- `/api/karten` — Liste für die App, nur mit `Authorization: Bearer <code>`; SWAG-Ausnahme mit fester Ziel-URI (siehe Spec in tonuino-sync-app)
- `.github/workflows/docker-build.yml` — CI/CD Pipeline (Docker-Image Build + Push)

## Neue Funktionen

- **scanner.py:** `find_mp3s`, `_scan_single`, `_scan_with_subdirs`, `_scan_flat`, `_get_visible_subdirs` (natsort), `scan_source`, `scan_multiple_sources`
- **overview.py:** `get_populated_folders`, `get_free_folders`, `get_stats`, `clear_folder`
- **Entfernt:** `_normalize_episode`, `_extract_episode_title` — ersetzt durch Dateisystem-basierte Logik

## Features

- **Dateisystem-basierte Episoden-Erkennung:** Unterordner = Episoden (mit von‑bis), flache Ordner = ein Block (kein von‑bis). Kein Regex.
- **Multi-Source-Auswahl:** Checkboxen im File-Browser → mehrere Ordner als eine Quelle importieren
- **Auto-Split:** Quelle mit >255 Tracks (nach dem Zusammenfassen) automatisch auf mehrere Ordner verteilen (Episoden-Grenzen respektiert)
- **Split-Ordnerwahl:** User wählt Zielordner pro Chunk via Dropdown (freie Ordner hintereinander sind vorgeschlagen)
- **Ordner leeren:** Button in SD-Detailansicht zum Löschen aller Tracks eines Ordners
- **Belegter Zielordner:** Inhalt wird gezeigt, Wahl „Anhängen“ oder „Ersetzen“. Der alte Ordner bleibt, bis der neue fertig ist
- **Zusammenfassen:** kurze Tracks zu Stücken bis 300 s, nie über Folgengrenzen; Schalter in der Vorschau, bei Quelle „Musik“ gesperrt. Stur nach Zeit zerschnittene Folgen werden an leisen Stellen neu geschnitten
- **Nähte:** Schnittlöcher (digitale Stille bis 80 ms, Ton davor und danach) werden entfernt, echte Pausen bleiben (`nahtlos.py`)
- **Lautheit:** immer −18 LUFS je Folge bzw. Album, möglichst verlustfrei über `global_gain` (`lautheit.py`, `mp3strom.py`); VBR wird zu CBR 192k
- **Kurze Dateinamen:** Tracks heißen auf der SD immer `NNN.mp3` (`build_dest_name`), sonst bleibt die Box bei vielen Tracks stumm. Lesbare Titel stehen in `.import.json` unter `track_names` (Eintrag 1 = `001.mp3`, Länge = `total_tracks`). Alte Ordner mit `001 - Titel.mp3` werden weiter gelesen; beim Anhängen werden sie auf kurze Namen umgestellt. Titel immer über `zf.track_titel_liste` lesen, nie aus `p.stem`. `advert` und `mp3` bleiben unberührt
- **Folgenzuordnung ist Pflicht:** `episodes` in `.import.json` nennt zu jeder Folge Namen, erste und letzte Tracknummer und deckt alle Tracks lückenlos ab. `zf.pruefe_zuordnung` erzwingt das bei jedem Schreiben; sonst wird abgebrochen und der alte Ordner bleibt
- **Mobile-First:** Responsive Tabellen mit `overflow-x-auto`, `line-clamp-3`, 44px Touch-Targets

## Coding-Konventionen

- Python: venv, keine globalen pip-Installs
- HTMX: `hx-get`, `hx-post`, `hx-swap="innerHTML"`, `hx-target`
- Tailwind: Utilities der App (Farben über Theme-Tokens), keine inline styles
- SSE: `StreamingResponse` mit `text/event-stream`

## Scripts

- `scripts/bestand_umbauen.py` — einmaliger Bestandsumbau (12/2026): `neubau-liste` plant aus einem Snapshot, `neubau` führt aus. Nicht parallel zur laufenden App starten, ihr Aufräumen beim Start rollt halbe Tausche zurück.
- `scripts/kurznamen.py` — Bestand einmalig auf kurze Namen umstellen: `--dest D` prüft nur, `--ausfuehren` benennt um (Hardlinks, Inhalt und Änderungszeit bleiben, wiederholbar). Erst nach dem Deployment der Version mit `track_names`; nicht während Import, App-Start oder Kopieren auf die SD-Karte.

## Deployment

- **Media-Stack:** `/home/stef/docker/media/docker-compose.yml` (im Root-Projekt `~/docker` eingebunden → `cd ~/docker && docker compose up -d tonuino-importer`)
- **Image:** python-alpine-Basis; CI baut ohne Cache mit frischer Basis, manueller Rebuild `gh workflow run docker-build.yml`
- **SWAG:** `<your-domain>` (Authelia-geschützt)
- **Kein Port-Exposure** (außer Dev)
- **Volumes:**
  - `Hoerspiele:/source:ro` (NFS-Volume)
  - `./tonuino/sd-card-complete:/app/sd-card-complete`
  - Arbeitsverzeichnis für `IMPORT_ARBEIT` (muss `stef` gehören)
  - `./tonuino/data:/app/data` (Kopplungs-Hashes; Verzeichnis vor dem Start als `stef` anlegen, sonst gehört es root)
- **Env:** `PUBLIC_ORIGIN=https://<your-domain>` (exakte Origin für `/koppeln`-POSTs; ohne Wert 403), `DATA_DIR` (Standard `/app/data`), `IMPORT_ARBEIT` (Zwischendateien, Standard `DATA_DIR/arbeit`; mehrere GB je Import, kein tmpfs)
- **CI/CD:** GitHub Actions (`.github/workflows/docker-build.yml`) — Push auf `master` → Build + Push nach `ghcr.io/steff-sson/tonuino-importer` (Tags: `latest`, `sha-<commit>`, `master`)
- **Registry:** `ghcr.io/steff-sson/tonuino-importer` (public, anonym pullbar)
- **Server:** Media-Stack `docker-compose.yml` nutzt `image: ghcr.io/steff-sson/tonuino-importer:latest`
- **Auto-Update:** Watchtower (optional, noch nicht installiert)

## Features (entfernt)

- SD-Card-Download (ZIP + FSA) — wurde entfernt, User löst extern
- SD-Sync (`rsync`/`POST /api/sync`) — wurde entfernt, User synchronisiert extern mit grsync. Einstellungen in `README.md`; **nie `--size-only`**, bei Einheitsnamen bliebe ein gleich großer alter Titel auf der Karte
- **SD-Ordner-Übersicht:** Im Dashboard integriert (`#sd`), zeigt Tabelle belegter Ordner (Nr. | Hörspiel | Tracks). `/sd` redirected auf `/#sd`.
