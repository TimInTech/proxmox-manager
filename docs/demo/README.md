# Proxmox Manager GIF-Demo — Deterministische Headless-Pipeline

Dieses Verzeichnis enthält die vollständige, reproduzierbare Headless-Pipeline zur pixelgenauen Erstellung des Demo-GIFs und Rohvideos für **Proxmox Manager**.

Die Demo läuft real auf dem PVE-Host (SSH-Alias `pve`) und zeigt ausschließlich lesende Abläufe:
1. **Startansicht**: `pman` aus der Shell starten, VM-/CT-Inventar.
2. **Aktionsmenü (VMID `9000`)**: Start/Stop/Restart/Status/Konsole/Snapshots/IP/SPICE; **Status** mit Health-Zeile (echtes `WARN`: Speicher 95 %).
3. **IP-Info (CT `110`)**: Abfrage per `pct exec` (Adressen pseudonymisiert).
4. **Health-Übersicht (`h`)**: CPU/MEM/DISK/Uptime, OK/WARN/CRIT und Findings.
5. **Wartung (`m`)** und **Helper-Scripts (Community)**: Herkunft, Lizenz, Gefahrenstufen; das Menü wird verlassen, nichts gestartet.
6. **Skriptbare Nutzung**: `pman --list --filter running` und `pman --check --dry-run` mit Exit-Code (nichts gesendet, kein Zustand gespeichert).

Nicht gezeigt: Start des Helper-Scripts samt Bestätigungsschirm. Auf dem Demo-Host blockiert pman den Start, solange der gepinnte Upstream-Stand (`core.func`) nicht zum aktuellen Upstream passt („Start blockiert – nichts wurde ausgeführt“); das gehört in einen Re-Pin-Release, nicht in die Demo.

---

## Architektur

Die Pipeline trennt Session-Steuerung, Datenanonymisierung, Rendering und Verifikation sauber voneinander:

```
┌────────────────────────────────┐
│  Xvfb Headless Display (:99)   │
│  (1280×880, 24-bit TrueColor)  │
│                                │
│   ┌──────────────────────────┐ │
│   │  Frameless Kitty Terminal │ │
│   │  (DejaVu Sans Mono 15.5) │ │
│   │                          │ │
│   │  session_driver.py       │ │
│   │  ├── pexpect PTY driver  │ │
│   │  └── StreamAnonymizer    │ │
│   └──────────┬───────────────┘ │
└──────────────┼─────────────────┘
               │
      ffmpeg x11grab (30 fps)
               │
               ▼
┌────────────────────────────────┐
│ docs/demo/out/                 │
│ ├── proxmox-manager-demo-raw   │ (1280×880, H.264, 30 fps)
│ ├── proxmox-manager-demo.gif   │ (1280×880, 12 fps, dither=none)
│ ├── proxmox-manager-demo.cast  │ (Asciinema v2 Event-Stream, 33 KB)
│ └── pty_stream.log             │ (Anonymisierter Stream-Dump)
└────────────────┬───────────────┘
                 │
       build_player.py
        └── index.html (Interaktiver Vektor-Player mit Kapiteln & Textauswahl)
                 │
       verify_demo.py (Automated Validation)
        ├── OCR (tesseract) in jeder Phase (Zeiten aus demo_markers.json)
        ├── Privacy regex scanner (0 leaks in OCR, PTY, Cast)
        └── ffprobe stream & size checks
```

### 1. Deterministischer Session-Treiber (`session_driver.py`)
- Öffnet über SSH eine echte Shell auf dem PVE (`ssh -tt pve … bash --norc -i`, Prompt `$ `) und tippt die Befehle wie ein Nutzer (`pman`, `pman --list …`, `pman --check --dry-run`).
- Verwendet kein blindes `sleep`-Piping: Eine `pexpect`-Zustandsmaschine wartet auf konkrete Text-Buffer vor jeder Aktion (`h`, Enter, `m`, Cursor-Navigation, Esc, `q`).
- Keine schreibenden Aktionen: Es werden keine Installationen, Services, Reboots oder mutierenden Helper gestartet.

### 2. In-Stream-Pseudonymisierung (`StreamAnonymizer`)
- Ersetzt sensible Daten im Bytestrom in Echtzeit, bevor sie auf das Terminal gezeichnet werden:
  - Header-Titel: `Proxmox VM/CT Manager` → `PROXMOX MANAGER      ` (längengleich).
  - Node-Name: `Node: pve` → `Node: pve-node-01` (Ausgleich der Padding-Leerzeichen; kein Verrutschen der `║`-Boxgrenze).
  - Private IP-Adressen: Reale `192.168.*`-Adressen werden durch längengleiche RFC-5737-Dokumentations-IPs (`192.0.2.*`) ersetzt.
  - FQDNs: `pve.fritz.box` wird durch `pve-node-01.lan ` ersetzt.
  - SSH-Disconnect-Banner werden im Bytestrom bereinigt.

### 3. Headless Rendering & Geometrie (`build_demo.py`)
- Rendering läuft isoliert in `Xvfb :99 -screen 0 1280x880x24` (hoch genug, dass Logo, Tabelle und Menü ohne Abschneiden passen).
- Rahmenterminal (Kitty) mit `DejaVu Sans Mono` bei `15.5 pt` und `window_padding_width=24` füllt das Canvas exakt aus.
- Keine Skalierungsunschärfe, keine Fensterrahmen, kein Desktop-Hintergrund, keine Terminal-in-Terminal-Verschachtelung.

### 4. Artefakt-Generierung
- **Rohvideo**: `1280×880`, H.264, 30 fps, ca. 60 Sekunden Dauer (abhängig von der Antwortzeit des Hosts).
- **GIF**: `1280×880`, 12 fps, optimierte Palette (`palettegen=max_colors=128:stats_mode=diff`, `paletteuse=dither=none`), Dateigröße ca. 2–3 MB (Ziel < 10 MB).
- **Asciinema Cast**: `docs/demo/out/proxmox-manager-demo.cast` (33 KB NDJSON mit exakten Timestamps und Terminal-Events).

### 5. Interaktiver Web-Vektor-Player (`index.html` / `build_player.py`)
- Standalone HTML5-Webplayer mit integriertem Asciinema-Player v3 (Canvas/WASM-Rendering).
- Vollständige Wiedergabesteuerung: Play/Pause, Timeline-Scrubber, 1x/2x Geschwindigkeit, Vollbild.
- Interaktive Kapitelsprungmarken: Direktes Anspringen von Inventar, Aktionsmenü, Status, IP-Info, Health, Wartung, Helper-Scripts und den beiden Shell-Aufrufen (Kapitel werden aus `demo_markers.json` erzeugt).
- **Freie Textauswahl**: Alle Terminalinhalte können direkt mit der Maus markiert und per Tastatur kopiert werden (`Strg+C`).
- Offline- und Online-fähig: Lädt lokale Vendor-Assets (`vendor/`) oder eingebetteten Cast, funktioniert sowohl via `file://` als auch auf Webservern oder GitHub Pages.

---

## Pipeline ausführen

Die gesamte Generierung inklusive anschließender automatisierter Validierung erfolgt mit einem einzigen Befehl:

```bash
bash docs/demo/build_demo.sh
```

Alternativ direkt per Python:

```bash
python3 docs/demo/build_demo.py
```

---

## Automatisierte Verifikation (`verify_demo.py`)

Das Prüfskript validiert das erzeugte Artefakt objektiv vor Abschluss:

```bash
python3 docs/demo/verify_demo.py
```

### Kriterien & Prüfpunkte:
1. **ffprobe Stream-Validierung**:
   - Rohvideo: Exakt 1280×880, 30 fps, Dauer zwischen 20.0s und 65.0s.
   - GIF: 1280 px Breite, 10–12 fps, Dateigröße < 10 MB.
2. **OCR-Prüfung (`tesseract`)**:
   - Pro Phase (Marker des Treibers + Versatz) wird ein Frame extrahiert und auf ein erwartetes Merkmal geprüft: Titel, Aktionsmenü, `Health: … WARN`, IP-Abfrage, `Findings`, Wartungsmenü, Helper-Scripts, `pman --list`, Exit-Code von `pman --check --dry-run`.
3. **Privacy-Check (Regex)**:
   - Vollständiger Scan der OCR-Texte aller Frames und des gesamten aufgezeichneten PTY-Bytestroms (`pty_stream.log`).
   - Verifiziert 0 Treffer für reale Hostnamen (`Node: pve`, `Host (pve)`, `pve.fritz.box`, `guests on pve`, `pman pve:`; Steuerzeichen werden vor dem Scan entfernt, damit durch Farbcodes getrennte Namen gefunden werden) und RFC1918-IPs (`192.168.*`, `10.*`, `172.16-31.*`).
