# MakerSlice Web – API-Vertrag

Schnittstelle zwischen dem Pi-Dienst (`makerslice-web`, Python/aiohttp, `127.0.0.1:8095`) und der statischen Oberfläche
(`web/static/`). Aussehen und Texte: `DESIGN.md`. Alle Feldnamen englisch in camelCase, alle Texte für Menschen deutsch und
so formuliert, dass die Oberfläche sie **unverändert** anzeigen kann.

## 1. Grundregeln

| Punkt | Regel |
|---|---|
| Adresse | `https://netzpi.taild99820.ts.net/` über `tailscale serve --bg --https=443 http://127.0.0.1:8095` (nur Tailnet, **nie Funnel**). Der Dienst lauscht nur auf `127.0.0.1:8095`. |
| Pfade | Oberfläche: `/` (index.html), `/static/…`, `/manifest.webmanifest`, `/apple-touch-icon.png`, `/favicon.ico`. API: `/api/…`. Gesundheit: `/healthz`. Alles andere → 404. |
| Format | Anfragen und Antworten `application/json; charset=utf-8`, außer Upload-Körper, Kamerabild, Text-Export und SSE. |
| Zeit | Zeitpunkte als Unix-Sekunden (`float`), Dauern in Sekunden, Temperaturen in °C, Fortschritt `0…1`, Prozentwerte `0…100`. |
| Unbekannt | Felder sind immer vorhanden; unbekannte Werte sind `null` (nicht weggelassen). |
| Caching | `/api/*`: `Cache-Control: no-store`. `/static/*`: `Cache-Control: no-cache` + `ETag` (kleine Dateien, keine Versionierung nötig). |

### 1.1 Zugang und Schutz

1. **Host**: `Host` muss in `allowedHosts` stehen (Vorgabe `netzpi.taild99820.ts.net`, dazu immer `127.0.0.1:<port>` und
   `localhost:<port>`, falls `tailscale serve` den Host umschreibt). Sonst `421 bad_host` – schützt vor DNS-Rebinding.
   Beim ersten Einrichten auf dem Pi prüfen, welchen `Host` `tailscale serve` tatsächlich weitergibt.
2. **Tailscale-Login**: Jede Anfrage außer `/healthz` braucht den Kopf `Tailscale-User-Login`, den `tailscale serve`
   setzt (dazu `Tailscale-User-Name`). Fehlt er → `401 unauthorized` „Nur über Tailscale erreichbar.“ (Seiten bekommen
   denselben Text als `text/plain`). Ist `allowedLogins` gesetzt, wird ein anderer Login mit `403 forbidden` abgewiesen.
   Nur mit dem Startschalter `--dev-user <login>` (lokale Tests) ersetzt der Server einen fehlenden Kopf durch diesen Login.
3. **Schreibende Anfragen** (`POST`, `PUT`, `PATCH`, `DELETE`): `Origin` muss vorhanden sein und genau `publicOrigin`
   entsprechen (Vorgabe `https://netzpi.taild99820.ts.net`; im Entwicklungsmodus auch `http://127.0.0.1:<port>`,
   `http://localhost:<port>`) **und** der Kopf `X-MakerSlice: 1` muss gesetzt sein (erzwingt bei fremden Seiten einen
   CORS-Vorabcheck, den der Server nie erlaubt). Sonst `403 forbidden_origin` „Anfrage von einer fremden Seite abgelehnt.“
   CORS-Köpfe sendet der Server nie.
4. **Sicherheitsköpfe** auf allen Antworten: `Content-Security-Policy: default-src 'self'; img-src 'self' blob: data:;
   connect-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'`,
   `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY`.
5. **Pfade**: IDs sind Großbuchstaben-UUIDs (`^[0-9A-F-]{36}$`) bzw. Upload-IDs `^u[0-9a-f]{16}$`; alles andere → 404.
   Statische Dateien nur aus `web/static/` nach Auflösen des echten Pfads (kein `..`, keine Symlinks nach draußen).
   Druckerdateien (`path`) werden nur an den Drucker weitergereicht, nie auf dem Pi geöffnet.
6. **Drucker-Adressen** (`host`): IPv4/IPv6 oder Hostname, optional `:port`, ohne Schema/Pfad. Abgelehnt werden
   Loopback, `0.0.0.0`, Link-Local (169.254/16, fe80::/10), Multicast und die eigenen Adressen des Pi – auch nach der
   Namensauflösung. Erlaubt: private Netze (10/8, 172.16/12, 192.168/16), Tailnet (100.64/10), `*.local`. Nur
   `--allow-loopback-printers` (Tests mit Simulatoren) erlaubt `127.0.0.1`.
7. **Größen**: JSON-Körper höchstens 64 KB. Upload siehe 7.

### 1.2 Fehlerformat

Jeder Fehler (HTTP ≥ 400) hat diesen Körper:

```json
{ "error": { "code": "wrong_printer_model", "message": "Die Datei wurde für „Bambu Lab A1“ gesliced, nicht für den Snapmaker U1. Bitte für diesen Drucker neu slicen – sonst stimmen Startablauf und Bauraum nicht.", "title": "Falscher Drucker", "field": null, "details": null } }
```

`message` ist immer anzeigefertig. `title` ist der Dialogtitel (bei Befehlen „‹Verb› fehlgeschlagen“, siehe 5), sonst
`null` – dann nimmt die Oberfläche den Titel aus der Tabelle. `field` nennt bei Eingabefehlern das Formularfeld.

| HTTP | `code` | Typische `message` |
|---|---|---|
| 400 | `invalid` | „Bitte eine IP-Adresse eintragen.“ / „Ungültige Anfrage.“ (`field` gesetzt) |
| 400 | `confirm_required` | „Bitte zuerst bestätigen.“ |
| 401 | `unauthorized` | „Nur über Tailscale erreichbar.“ |
| 403 | `forbidden` / `forbidden_origin` | „Kein Zugriff für ‹login›.“ / „Anfrage von einer fremden Seite abgelehnt.“ |
| 404 | `not_found` | „Drucker nicht gefunden.“ / „Upload nicht gefunden.“ / „Nicht gefunden.“ |
| 409 | `printer_busy` | „Der Drucker druckt gerade. Die Datei kann nur hochgeladen werden.“ |
| 409 | `command_running` | „Es läuft schon ein Befehl für diesen Drucker.“ |
| 409 | `upload_running` | „Es wird schon eine Datei an diesen Drucker gesendet.“ |
| 409 | `plate_required` | „Das Projekt hat ‹n› Platten. Bitte eine wählen.“ (`details.plates`, siehe 7.4) |
| 409 | `not_allowed_now` | „Während eines Drucks nicht möglich.“ / „Nur während eines Drucks möglich.“ |
| 409 | `unsupported` | Text des Treibers, z. B. „Dieser Drucker meldet kein Licht, das sich schalten lässt.“ |
| 413 | `too_large` | „„‹Name›“ ist mit ‹12,3 MB› zu groß (höchstens ‹512 MB›).“ |
| 415 | `not_gcode` | „„‹Name›“ ist kein G-Code. Bitte im Slicer slicen und als G-Code oder geslictes 3MF exportieren.“ |
| 421 | `bad_host` | „Unbekannte Adresse.“ |
| 422 | `wrong_printer_model` | Texte aus `PrintFileCheck` (siehe 7.3) |
| 422 | `out_of_range` | „Erlaubt: 150–300 °C.“ (`field` = `target`) |
| 422 | `no_gcode_in_3mf` | „Die 3MF-Datei enthält keinen gesliceten Druck. Im Slicer erst slicen, dann „Druckplatte gesliced exportieren“ bzw. das Projekt nach dem Slicen sichern.“ |
| 502 | `unreachable` | „Drucker nicht erreichbar: ‹Grund›“ |
| 502 | `rejected` | Meldung des Druckers, z. B. „Der Drucker hat den Befehl nicht bestätigt. …“ |
| 503 | `camera_unavailable` | „Die Kamera liefert kein Bild. Läuft der Drucker und ist er erreichbar?“ |
| 504 | `timeout` | „Der Drucker antwortet nicht (Zeitüberschreitung).“ |
| 500 | `internal` | „Interner Fehler – Details im Journal (journalctl -u makerslice-web).“ |

## 2. Sitzung und Konstanten

`GET /api/session` → 200

```json
{
  "user": { "login": "felix@github", "name": "Felix" },
  "version": "0.1.0",
  "publicOrigin": "https://netzpi.taild99820.ts.net",
  "limits": {
    "maxUploadBytes": 536870912,
    "temperature": { "bed": { "min": 0, "max": 110, "minWhilePrinting": 30 },
                     "tool": { "min": 0, "max": 300, "minWhilePrinting": 150 } },
    "speedPercent": { "min": 30, "max": 150, "step": 10, "warnAbove": 150,
                      "presets": [ { "name": "Leise", "percent": 50 }, { "name": "Normal", "percent": 100 }, { "name": "Schnell", "percent": 125 } ] },
    "speedModes": [ null, "Leise", "Standard", "Sport" ],
    "filesShown": 15
  },
  "preheat": [ { "material": "PLA", "tool": 215, "bed": 60 }, { "material": "PETG", "tool": 240, "bed": 80 }, { "material": "ABS", "tool": 260, "bed": 100 } ],
  "models": [
    { "id": "snapmakerU1", "name": "Snapmaker U1", "shortName": "U1", "defaultKind": "moonraker", "kinds": ["moonraker"] },
    { "id": "kobraS1", "name": "Anycubic Kobra S1", "shortName": "Kobra S1", "defaultKind": "anycubicLAN", "kinds": ["anycubicLAN", "moonraker"] },
    { "id": "bambuP1S", "name": "Bambu Lab P1S", "shortName": "P1S", "defaultKind": "bambuLAN", "kinds": ["bambuLAN"], "serialPrefix": "01P" },
    { "id": "bambuA1", "name": "Bambu Lab A1", "shortName": "A1", "defaultKind": "bambuLAN", "kinds": ["bambuLAN"], "serialPrefix": "039" }
  ],
  "kinds": [
    { "id": "moonraker", "name": "Moonraker (Klipper)", "defaultPort": 7125 },
    { "id": "anycubicLAN", "name": "Anycubic LAN-Modus" },
    { "id": "bambuLAN", "name": "Bambu LAN-Modus" }
  ]
}
```

Die Oberfläche nimmt Grenzen, Vorgaben und Namen **nur** von hier (keine zweite Kopie im JavaScript). Der Server prüft
dieselben Grenzen bei jedem Befehl selbst.

`GET /healthz` (ohne Login) → 200 `{"ok": true}` – nur für lokale Überwachung, verrät nichts.

## 3. Drucker (Konfiguration)

### 3.1 Objekt `Printer`

```json
{
  "id": "6C1F2B8E-0B1A-4C55-9E0A-3F2D1C0B9A87",
  "name": "Snapmaker U1",
  "host": "192.168.68.57",
  "model": "snapmakerU1",
  "modelName": "Snapmaker U1",
  "kind": "moonraker",
  "kindName": "Moonraker (Klipper)",
  "serial": null,
  "hasSecret": false
}
```

- `hasSecret`: ein API-Schlüssel (Moonraker) bzw. Zugangscode (Bambu) ist gespeichert. **Geheimnisse verlassen den Server
  nie.** Der Kobra S1 im LAN-Modus braucht kein Geheimnis (Zugang kommt per Handshake vom Drucker und bleibt im Speicher).
- Gespeichert wird in `printers.json` im selben JSON wie in der App (`PrinterConnection`: `id, name, host, apiKey?,
  model, kind, serial?, remoteHost?`). `remoteHost` aus der App bleibt erhalten, wird aber nicht benutzt.

### 3.2 Endpunkte

| Methode und Pfad | Körper | Antwort |
|---|---|---|
| `GET /api/printers` | – | 200 `{"printers": [Printer], "states": {"<id>": PrinterState}}` in gespeicherter Reihenfolge |
| `POST /api/printers` | `PrinterInput` | 201 `{"printer": Printer, "state": PrinterState}` |
| `GET /api/printers/{id}` | – | 200 `{"printer": Printer, "state": PrinterState}` |
| `PUT /api/printers/{id}` | `PrinterInput` | 200 `{"printer": Printer, "state": PrinterState}` – Treiber wird neu verbunden |
| `DELETE /api/printers/{id}` | – | 204 – Treiber getrennt, Protokoll bleibt |
| `POST /api/printers/test` | `PrinterInput` + optional `"id"` | 200 `TestResult` (nur Statusabfrage) |
| `POST /api/printers/{id}/refresh` | – | 200 `{"state": PrinterState}` – „Erneut versuchen“: sofort neu verbinden und abfragen |

`PrinterInput`:

```json
{ "name": "Snapmaker U1", "host": "192.168.68.57", "model": "snapmakerU1", "kind": "moonraker", "serial": null, "apiKey": "…" }
```

- `name` 1–60 Zeichen (leer → Modellname). `host` Pflicht (Regeln 1.1 Nr. 6). `model`/`kind` aus `/api/session`;
  `kind` muss zu `model.kinds` passen. Bambu: `serial` Pflicht, 15 Zeichen `[0-9A-Z]` (großgeschrieben gespeichert).
- `apiKey` (= Zugangscode bei Bambu): **fehlt** → beim Bearbeiten behalten; `null` → löschen; Text → setzen
  (höchstens 128 Zeichen). Bambu braucht einen Zugangscode (8 Ziffern/Zeichen), sonst `400 invalid`, `field: "apiKey"`.
- Eingabefehler: `400 invalid` mit `field` (`name`, `host`, `serial`, `apiKey`, `model`, `kind`).

`TestResult`:

```json
{ "ok": true, "state": "standby", "stateText": "Bereit", "firmware": "1.2.0", "message": "Verbunden – Status: Bereit, Firmware 1.2.0" }
{ "ok": false, "message": "Drucker nicht erreichbar: Zeitüberschreitung" }
```

Mit `id` und ohne `apiKey` nimmt der Test das gespeicherte Geheimnis dieses Druckers.

### 3.3 Speicherung und Sicherung

- Zustandsordner (`StateDirectory=makerslice-web`, Modus 0700): `printers.json` (0600), `log.json` (0600),
  `backups/printers-<JJJJMMTT-hhmmss>.json` (0600; vor **jeder** Änderung die bisherige Fassung, die letzten 10 bleiben),
  `backups/daily/printers-<JJJJ-MM-TT>.json` (0600; eine Kopie je Tag beim ersten Speichern oder spätestens beim täglichen
  Lauf um 03:40, die letzten 7 bleiben). Schreiben immer atomar (temporäre Datei + `fsync` + `rename`).
- Erststart ohne `printers.json`: Liegt `MAKERSLICE_SEED` vor (z. B. `snapmakerU1:moonraker:192.168.68.57`), wird
  dieser eine Drucker angelegt (Name = Modellname). Sonst bleibt die Liste leer.
- Wiederherstellen ist Handarbeit (README): Dienst stoppen, Sicherung nach `printers.json` kopieren, starten.

## 4. Live-Zustand

### 4.1 Objekt `PrinterState`

```json
{
  "id": "6C1F…",
  "connecting": false,
  "online": true,
  "error": null,
  "updatedAt": 1764420000.5,
  "busy": null,
  "capabilities": { "temperatures": true, "light": true, "speed": "percent", "files": true, "uploadOnly": true, "camera": "snapshot" },
  "status": { … PrinterStatus … }
}
```

- `connecting`: noch weder Status noch Fehler (Oberfläche: „Verbinde …“). `online`: letzter Abruf erfolgreich.
  `error`: anzeigefertiger Grund, wenn nicht erreichbar („Drucker nicht erreichbar: …“). `status` bleibt beim
  Ausfall der letzte bekannte Stand (Oberfläche zeigt dann das Offline-Panel, nicht den alten Stand).
- `busy`: Name des gerade laufenden Befehls („Pausieren“, „Bett heizen“ …) oder `null` – für alle Geräte sichtbar.
- `capabilities` (vom Treiber, kann sich mit dem Status ändern):

| Feld | Moonraker (U1, Rinkhals) | Anycubic LAN (Kobra S1) | Bambu LAN (P1S / A1) |
|---|---|---|---|
| `temperatures` | ja | ja (Drucker nimmt sie nur im Druck an) | ja |
| `light` | ja | ja | nur wenn `status.lightOn != null` (A1: nein) |
| `speed` | `"percent"` | `"modes"` | `"modes"` |
| `files` (Liste + Start) | ja | nein | nein |
| `uploadOnly` | ja | ja | ja |
| `camera` | `"snapshot"` | `"flv"` | `"snapshot"` (TLS 6000, braucht Zugangscode) |

### 4.2 Objekt `PrinterStatus` (Spiegel von `PrinterStatus.swift`/`.kt`)

```json
{
  "state": "printing", "stateText": "Druckt",
  "isIdle": false, "isActive": true,
  "stateMessage": null,
  "fileName": "Halter.gcode",
  "progress": 0.42, "printDuration": 3712.0, "remainingSeconds": 5126.0,
  "currentLayer": 12, "totalLayers": 200,
  "bed": { "temperature": 59.8, "target": 60.0 },
  "tools": [ { "temperature": 214.6, "target": 215.0 }, { "temperature": 24.0, "target": 0.0 } ],
  "activeTool": 0,
  "chamber": { "temperature": 31.0, "target": 0.0 },
  "fanPercent": 100.0, "auxFanPercent": null,
  "speedMode": null, "speedPercent": 100.0,
  "lightOn": true,
  "filaments": [ { "present": true, "vendor": "Snapmaker", "type": "PLA", "subType": null, "color": "#FF6A13", "displayName": "Snapmaker PLA" } ],
  "filamentBox": { "temperature": 28.0, "humidity": 31.0, "drying": false, "dryingTarget": null, "dryingRemainingMinutes": null, "activeSlot": null },
  "ace": {
    "mode": "multi", "isMultiMode": true, "swapInProgress": false,
    "units": [ { "index": 0, "model": "ACE Pro 2", "kind": null, "connected": true, "humidity": 31.0, "temperature": 28.0,
                 "drying": false, "dryingTarget": null, "dryingRemainingMinutes": null,
                 "slots": [ { "index": 0, "present": true, "material": "PLA", "color": "#FF6A13" } ] } ],
    "headSlots": [ { "index": 0, "present": true, "material": "PLA", "color": "#FF6A13" }, null, null, null ]
  },
  "purifier": { "mode": "Umluft (Filter)", "exhaustPercent": 0.0, "innerPercent": 60.0, "filterHours": 112.4 },
  "firmware": "1.2.0",
  "needsAuthorization": null,
  "phase": { "step": "printing", "stepIndex": 2, "title": "Druckt Schicht 12 von 200", "detail": "42 %" },
  "recovery": null
}
```

- `state`: `standby | printing | paused | complete | cancelled | error | unknown`; `stateText` = `displayName`
  („Bereit“, „Druckt“, „Pausiert“, „Fertig“, „Abgebrochen“, „Fehler“, „Unbekannt“). `isActive` = printing oder paused.
- `remainingSeconds`: eigene Angabe des Druckers, sonst `printDuration / progress − printDuration` (ab 1 %), nur wenn aktiv.
- `headSlots[k]`: welches ACE-Fach Kopf k speist (`index` = Fach, 0-basiert) – für „Kopf ‹k+1› ← Fach ‹index+1› (‹material›)“.
- `purifier` (U1-Haube) nur bei `power_detected`; `filterHours` = Betriebsstunden des Filterlüfters (Wechsel bei 720 h).
- `phase` aus `PrintPhase.swift`: `step` ∈ `preparing | heating | printing | finishing | done | null`, `stepIndex` 0…4
  oder `null`, Titel/Detail wörtlich wie dort.
- `recovery` aus `PrintRecovery.swift` (nur paused/error und nicht `isIdle`):
  `{ "verdict": "resume" | "checkFirst" | "discard", "title": "Fortsetzen ist sinnvoll", "reasons": ["…"], "steps": ["…"] }`.
- `phase` und `recovery` rechnet **der Server** (Port nach Python, mit Tests); die Oberfläche zeigt sie nur an.

### 4.3 Abfrage

| Methode und Pfad | Antwort |
|---|---|
| `GET /api/printers/{id}/state` | 200 `{"state": PrinterState}` |

Abfragetakt im Server: solange mindestens ein SSE-Client verbunden ist, Moonraker alle 2 s (eine Anfrage
`/printer/objects/query` mit allen Objekten), sonst alle 30 s. MQTT-Drucker (Bambu, Kobra) bleiben verbunden
(Wiederverbinden mit Wartezeit 5 → 10 → 30 → 60 s). Moonraker-Konsolenmeldungen (`/server/gcode_store?count=100`) alle
30 s, solange ein Client verbunden ist.

## 5. Befehle

`POST /api/printers/{id}/command` – Körper `{"command": "<name>", …}` → 200 `{"ok": true, "state": PrinterState}`
(Stand nach dem Befehl), Fehler nach 1.2 mit `title` „‹Titel› fehlgeschlagen“. Je Drucker läuft höchstens ein Befehl
(sonst `409 command_running`). Jeder Befehl wird ins Protokoll geschrieben (Erfolg `info`, Fehler `error` „‹Protokolltext›
fehlgeschlagen: ‹Meldung›“).

| `command` | Felder | Bedingung (sonst `409 not_allowed_now` / `409 unsupported`) | `busy` / Fehlertitel | Protokolltext |
|---|---|---|---|---|
| `pause` | – | state printing | „Pausieren“ | „Druck pausiert“ |
| `resume` | – | state paused | „Fortsetzen“ | „Druck fortgesetzt“ |
| `cancel` | `confirm: true` | state printing/paused/error (nicht `isIdle`) | „Abbrechen“ | „Druck abgebrochen“ |
| `setTemperature` | `heater: "bed" \| "tool"`, `tool: 0…3` (bei tool), `target` (Ganzzahl) | `capabilities.temperatures`; Grenzen siehe unten | „Bett heizen“ / „Düse heizen“ | „Bett auf 60 °C“ / „Düse T1 auf 215 °C“ / „Bett aus“ |
| `heatersOff` | `confirm: true` | nicht aktiv | „Heizungen aus“ | „Heizungen aus“ |
| `preheat` | `material: "PLA" \| "PETG" \| "ABS"` | nicht aktiv | „Vorheizen“ | „Vorheizen PLA“ |
| `light` | `on: bool` | `capabilities.light` | „Licht schalten“ | „Licht an“ / „Licht aus“ |
| `speedMode` | `mode: 1…3` | aktiv, `speed == "modes"` | „Tempo ändern“ | „Tempo Leise“ |
| `speedPercent` | `percent: 30…150` | aktiv, `speed == "percent"` | „Tempo ändern“ | „Tempo 50 %“ |
| `startFile` | `path`, `confirm: true` | `capabilities.files`, nicht aktiv | „Drucken“ | „Druck gestartet: ‹Datei›“ |

Temperaturgrenzen (wie Android `TemperatureDialog`): Bett 0–110 °C, Düse 0–300 °C; **während eines Drucks**
(printing/paused) Bett 30–110 °C, Düse 150–300 °C und kein Ausschalten. Verstoß → `422 out_of_range` „Erlaubt:
‹min›–‹max› °C.“ `preheat` setzt die Düse(n) – alle Werkzeuge mit `target > 0`, sonst das aktive bzw. erste – und das Bett.
Moonraker: `M104 T<n> S<t>`, `M140 S<t>`, `M220 S<p>` (Stufe → 50/100/125 %), Licht wie in der App. Kobra/Bambu: wie
`AnycubicLanClient.kt`/`Bambu.kt`.

Fehlt `confirm: true` bei `cancel`, `heatersOff` oder `startFile` → `400 confirm_required`.

## 6. Dateien auf dem Drucker

`GET /api/printers/{id}/files` → 200

```json
{ "files": [ { "path": "Halter.gcode", "name": "Halter.gcode", "size": 12345678, "modified": 1764419000.0 } ], "total": 42 }
```

Neueste zuerst, höchstens 200 Einträge (`total` = alle). Nur bei `capabilities.files` (sonst `409 unsupported` „Dieser
Drucker zeigt seine Dateien nicht an.“). Starten über den Befehl `startFile` (5). **Löschen gibt es nicht.**

## 7. Datei senden

Zwei Strecken mit eigenem Fortschritt: **Browser → Pi** (langsam, Tailscale über DERP-Relays) und **Pi → Drucker**
(schnell, Heimnetz). Der Browser schickt so wenig wie möglich, der Pi erledigt den Rest selbst – nach dem Hochladen kann
die Seite geschlossen werden.

### 7.1 Ablauf in der Oberfläche

1. Datei wählen (`.gcode .gco .g .3mf`). Andere Endung → Dialog „Datei nicht geeignet“ (ohne Server).
2. **3MF im Browser lesen** (nur Zentralverzeichnis per `Blob.slice`, dann die kleinen Dateien `Metadata/slice_info.config`,
   `Metadata/plate_<n>.json` und `Metadata/plate_<n>.png`; entpacken mit `DecompressionStream('deflate-raw')`). Ergebnis
   ist eine Plattenliste (`Plate`, 7.4). Mehrere Platten mit G-Code → Blatt „Platte wählen“. Keine Platte mit G-Code →
   Dialog mit `no_gcode_in_3mf`-Text.
3. **Vorabprüfung im Browser**: G-Code: die ersten 400 000 und die letzten 60 000 Bytes nach `; printer_model = ` durchsuchen
   (wie `BambuPackage.info`). 3MF: `printer_model_id` der Platte. Mit diesen Angaben `POST /api/uploads/check` (7.2).
   Lehnt der Server ab, endet der Ablauf mit dessen Dialog – **bevor** etwas hochgeladen wird.
4. Dialog „„‹Name›“ senden?“ (DESIGN 3.5) → Modus `print` oder `upload`.
5. **Packen**: G-Code wird mit `CompressionStream('gzip')` gepackt (Fortschritt über die gelesenen Bytes:
   „Komprimieren … ‹n› %“). Bei einem 3MF wird – wenn `DecompressionStream('deflate-raw')` verfügbar ist und der Eintrag
   `Metadata/plate_<n>.gcode` „stored“ oder „deflate“ ist (kein ZIP64) – **nur dieser G-Code** entpackt und gleich wieder
   gzip-gepackt (`type=gcode`, `source=3mf`). Sonst geht das ganze 3MF ungepackt (`encoding=identity`, `type=3mf`,
   `plate=<n>`) hoch und der Pi entpackt. Ohne `CompressionStream` geht der G-Code ungepackt hoch.
   Das Ergebnis ist ein `Blob` (Safari kann keine Streams hochladen).
6. **Hochladen** mit `XMLHttpRequest` (wegen `upload.onprogress`): `POST /api/uploads?…` (7.3), Körper = Blob.
   Anzeige „Zum Pi hochladen … ‹n› % · ‹2,1› von ‹6,3 MB›“, Knopf „Abbrechen“ (`xhr.abort()`).
7. Antwort 201 mit `UploadJob` → weiter mit SSE-Ereignissen `upload` (bzw. `GET /api/uploads/{id}` jede Sekunde, wenn SSE
   nicht läuft): „An den Drucker senden … ‹n› %“ → „Druck wird gestartet …“ → fertig/Fehler.

### 7.2 Vorabprüfung

`POST /api/uploads/check`

```json
{ "printerId": "6C1F…", "name": "Halter.3mf", "type": "3mf", "mode": "print", "size": 8123456,
  "plate": 2, "printerModel": "Snapmaker U1", "modelId": null }
```

→ 200 `{"ok": true, "printerFileName": "Halter_plate2.gcode", "canPrint": true}` oder Fehler: `413 too_large`,
`415 not_gcode`, `422 wrong_printer_model`, `409 printer_busy` (nur bei `mode: "print"`; `canPrint: false` in 200, wenn
`mode: "upload"`), `409 upload_running`, `404 not_found`, `502 unreachable` (Drucker offline – nur bei `mode: "print"`).
Die Prüfung ist eine Vorschau; der Server prüft beim Upload erneut am echten Inhalt.

### 7.3 Hochladen

`POST /api/uploads?printer=<id>&name=<Dateiname>&type=gcode|3mf&encoding=gzip|identity&mode=print|upload&confirm=1[&plate=<n>][&size=<entpackte Bytes>][&source=3mf]`

- Körper: die Bytes (`Content-Type: application/octet-stream`), `Content-Length` Pflicht. **Kein** `Content-Encoding`
  (damit nichts dazwischen entpackt); die Packung steht in `encoding`.
- `confirm=1` Pflicht bei `mode=print` (sonst `400 confirm_required`).
- Der Pi liest den Körper in Blöcken zu 64 KB, entpackt gzip dabei Block für Block (`zlib.decompressobj(wbits=31)`) und
  schreibt in eine temporäre Datei unter `CacheDirectory` (`/var/cache/makerslice-web/uploads/<id>/` – **nicht** `/tmp`,
  das auf dem Pi im RAM liegt). Grenzen: Körper und entpackter Inhalt je höchstens `limits.maxUploadBytes`; Überschreitung
  bricht sofort ab (`413 too_large`), unvollständiges gzip → `400 invalid` „Die Datei kam unvollständig an. Bitte erneut
  senden.“
- Danach, noch vor der Antwort: Inhalt prüfen (G-Code-Kopf/-Ende wie 7.1 Nr. 3; ein ZIP-Körper mit `type=gcode` →
  `415 not_gcode`), bei `type=3mf` die Platte als Datei herausziehen (streamend aus dem ZIP), Modellprüfung (7.5).
- Antwort **201** `{"job": UploadJob}` im Zustand `queued`/`sending`; der Pi sendet dann selbstständig weiter.
- Fehler nach 1.2; die temporären Dateien werden in jedem Fall gelöscht, außer bei `409 plate_required` (7.4).
- Je Drucker ein Auftrag gleichzeitig (`409 upload_running`), insgesamt höchstens zwei.

### 7.4 Platten (`Plate`) und Plattenwahl

```json
{ "index": 2, "hasGcode": true, "seconds": 4800, "filaments": ["PLA", "PETG"], "printerModel": "Snapmaker U1", "modelId": null,
  "thumbnail": "/api/uploads/u0123456789abcdef/plates/2.png", "problem": null }
```

`problem` ist der Prüftext, wenn die Platte für ein anderes Modell gesliced ist; `hasGcode: false` → „nicht gesliced“.
Kommt ein 3MF mit mehreren Platten ohne `plate` an, antwortet der Server `409 plate_required` mit
`details: {"jobId": "u…", "plates": [Plate]}` und hält die Datei 10 Minuten bereit:

| Methode und Pfad | Körper | Antwort |
|---|---|---|
| `POST /api/uploads/{id}/plate` | `{"plate": 2, "mode": "print", "confirm": true}` | 200 `{"job": UploadJob}` – weiter wie 7.3 |
| `GET /api/uploads/{id}/plates/{n}.png` | – | `image/png` aus dem 3MF (nur solange die Datei bereitliegt) |

### 7.5 Modellprüfung (Port von `PrintFileCheck.kt`)

- G-Code ohne `; printer_model = …` (oder leer) wird nicht geprüft und gesendet.
- Passt das Modell nicht: `422 wrong_printer_model` „Die Datei wurde für „‹Modell›“ gesliced, nicht für den
  ‹Druckermodell›. Bitte für diesen Drucker neu slicen – sonst stimmen Startablauf und Bauraum nicht.“
  Regeln: U1 = enthält „snapmaker“ und das Wort „u1“; Kobra S1 = „kobra s1“; P1S = „bambu“ und „p1s“; A1 = „bambu“ und
  das Wort „a1“ (nicht „a1 mini“).
- Bambu-3MF: `printer_model_id` muss passen (C12 = P1S, N2S = A1), sonst „Die 3MF-Datei ist für „‹Name oder Modell-ID ‹id››“
  gesliced, nicht für den ‹Modell›. Bitte in Bambu Studio für diesen Drucker neu slicen.“
- Anders als in der Android-App sind geslicte 3MF für **alle** Drucker erlaubt: Für Moonraker und Kobra wird der G-Code der
  Platte gesendet, für Bambu wird daraus eine `.gcode.3mf` gebaut (wie `BambuPackage.make`, `printer_model_id` des Ziels,
  MD5 beim Schreiben berechnet, alles über temporäre Dateien).

### 7.6 Auftrag `UploadJob`

```json
{
  "id": "u0123456789abcdef", "printerId": "6C1F…", "printerName": "Snapmaker U1",
  "sourceName": "Halter.3mf", "printerFileName": "Halter_plate2.gcode", "plate": 2, "mode": "print",
  "state": "sending", "bytesTotal": 23068672, "bytesSent": 9437184, "progress": 0.41,
  "text": "An den Drucker senden … 41 %", "error": null,
  "createdAt": 1764420000.0, "finishedAt": null
}
```

- `state`: `needsPlate → queued → sending → starting → done` bzw. `failed` / `cancelled`. `starting` nur bei `mode: print`
  (Bambu/Kobra: Startbefehl per MQTT und Bestätigung abwarten). `progress` gilt für die Strecke Pi → Drucker.
- `text` (anzeigefertig): „Wartet …“, „An den Drucker senden … ‹n› %“, „Druck wird gestartet …“, „Druck gestartet:
  ‹Datei›“, „Hochgeladen: ‹Datei›“, „Senden abgebrochen.“, bei Fehler die Meldung.
- `error`: `{code, message}` wie 1.2 (z. B. `unreachable`, `rejected`).
- Dateiname auf dem Drucker: Grundname ohne Endung, erlaubt `[A-Za-z0-9 ._()+\-äöüÄÖÜß]`, Rest → `_`, höchstens 80 Zeichen,
  bei einer Platte `_plate<n>`, Endung `.gcode` (Moonraker/Kobra) bzw. `.gcode.3mf` (Bambu). Gleichnamige Dateien auf dem
  Drucker werden überschrieben (Moonraker lehnt das für die gerade gedruckte Datei selbst ab).
- Protokoll: Erfolg „Druck gestartet: ‹Datei›“ bzw. „Hochgeladen: ‹Datei›“ (`info`), Fehler „Senden fehlgeschlagen:
  ‹Meldung›“ (`error`).

| Methode und Pfad | Antwort |
|---|---|
| `GET /api/uploads` | 200 `{"jobs": [UploadJob]}` – laufende und die letzten 10 beendeten (1 h im Speicher) |
| `GET /api/uploads/{id}` | 200 `{"job": UploadJob}` |
| `DELETE /api/uploads/{id}` | 200 `{"job": UploadJob}` – bricht ab (`cancelled`), solange nicht `starting`/`done`; löscht die temporären Dateien |

## 8. Kamera

| Methode und Pfad | Antwort |
|---|---|
| `GET /api/printers/{id}/camera.jpg` | 200 `image/jpeg` (neuestes Bild), Köpfe `ETag: "<nr>"`, `X-Frame-Time: <unix>`; 304 bei `If-None-Match` mit derselben Nummer; 204, solange noch kein Bild da ist (bis 10 s nach dem ersten Abruf); `503 camera_unavailable` danach oder bei Fehler; `409 unsupported` ohne Schnappschuss-Kamera |
| `GET /api/printers/{id}/camera.flv` | nur `camera: "flv"` (Kobra S1): leitet den FLV-Strom des Druckers durch (`video/x-flv`), höchstens ein Zuschauer je Drucker (`409 unsupported` „Die Kamera wird schon angezeigt.“). Die Oberfläche zeigt ihn, wenn der Browser es kann, sonst „Die Kobra-Kamera lässt sich in diesem Browser nicht abspielen.“ |

- Die Oberfläche fragt das nächste Bild erst an, wenn das vorige geladen ist, frühestens 1 s danach (natürliche Bremse über
  langsame Relays), und nur solange die Live-Ansicht sichtbar ist (`visibilitychange`).
- Der Server holt Bilder nur auf Abruf: U1 (Moonraker) – solange in den letzten 15 s ein Abruf kam, alle 5 s
  `camera.start_monitor` über den Moonraker-**WebSocket** (`{"domain":"lan","interval":0}`), Bild per GET
  `/server/files/camera/monitor.jpg` (höchstens eines je Sekunde, ein Abruf gleichzeitig); andere Moonraker-Drucker:
  `snapshot_url` aus `/server/webcams/list`. Bambu: TLS-Verbindung auf 6000 (80-Byte-Anmeldung, 16-Byte-Kopf + JPEG) offen,
  solange abgerufen wird, 15 s danach getrennt.
- Je Drucker liegt **nur das neueste Bild** im Speicher (höchstens 2 MB, größere werden verworfen).

## 9. Protokoll

`LogEntry`: `{ "id": 812, "time": 1764420000.1, "level": "info" | "warning" | "error", "message": "Druck fertig: Halter.gcode", "source": "Snapmaker U1", "printerId": "6C1F…" }`

| Methode und Pfad | Antwort |
|---|---|
| `GET /api/log[?printer=<id>][&minLevel=warning][&limit=500]` | 200 `{"entries": [LogEntry]}` – neueste zuerst |
| `GET /api/log.txt[?printer=<id>]` | `text/plain; charset=utf-8`, `Content-Disposition: attachment; filename="makerslice-protokoll.txt"`; Zeilen `29.11.2026 14:05:09  Fehler  ‹Quelle›  ‹Meldung›` |
| `DELETE /api/log` | 204 – leert das ganze Protokoll („für alle Geräte“) |

- Höchstens 500 Einträge (wie die App), gespeichert in `log.json` (gebündelt höchstens alle 5 s geschrieben).
- Einträge des Servers (wie `PrinterManager.swift`): Statuswechsel „Druck läuft: ‹Datei›“ (info), „Druck fertig: ‹Datei›“
  (info), „Druck pausiert[: ‹Meldung›]“ (warning), „Druck abgebrochen“ (warning), „Druckfehler[: ‹Meldung›]“ (error);
  „Nicht erreichbar: ‹Grund›“ (warning, nur beim Übergang), „Verbindung wiederhergestellt“ (info); Befehle (5) und
  Uploads (7.6); Moonraker-Konsole mit Quelle „‹Name› · Konsole“ (`!!` → error, „warn“ → warning, doppelte werden über Zeit
  und Text zusammengeführt); Dienststart „MakerSlice Web gestartet (Version ‹v›)“ mit Quelle „MakerSlice“.
- „Ungesehene Fehler“ (Badge) rechnet die Oberfläche: Fehler der letzten 24 h nach `logSeenUntil` (localStorage).

## 10. Live-Ereignisse (Server-Sent Events)

`GET /api/events` → `text/event-stream`, `Cache-Control: no-store`. Der Server schickt zuerst `retry: 3000` und dann:

| `event:` | `data:` (JSON) | Wann |
|---|---|---|
| `hello` | `{"printers": [Printer], "states": {"<id>": PrinterState}, "uploads": [UploadJob], "lastLogId": 812, "serverTime": 1764420000.0}` | sofort nach dem Verbinden (vollständiger Stand) |
| `state` | `PrinterState` | bei jeder Änderung, je Drucker höchstens einmal pro Sekunde |
| `printers` | `{"printers": [Printer]}` | nach Anlegen/Ändern/Entfernen |
| `upload` | `UploadJob` | bei jedem Zustandswechsel, Fortschritt höchstens 4× pro Sekunde |
| `log` | `LogEntry` | jeder neue Eintrag |
| `logCleared` | `{}` | nach `DELETE /api/log` |

- Alle 15 s eine Kommentarzeile `: ping` (hält die Verbindung über Tailscale offen).
- Höchstens 8 gleichzeitige SSE-Verbindungen; die älteste wird dann geschlossen. Jede Verbindung hat eine begrenzte
  Warteschlange (64 Ereignisse); läuft sie voll, wird die Verbindung geschlossen und der Client verbindet neu (bekommt
  wieder `hello`).
- Die Oberfläche verbindet beim Start und bei `visibilitychange` → sichtbar neu, wenn die Verbindung weg ist.

## 11. Betrieb (verbindlich für den Server)

- **Speicher**: Der Dienst misst alle 10 s seinen RSS (`/proc/self/statm`). Über `rssLimitMB` (150) schreibt er
  „Speichergrenze überschritten (‹n› MB) – Neustart durch systemd“ ins Journal und beendet sich mit Code 75
  (`Restart=on-failure`). Ziel im Betrieb < 120 MB: Upload, Entpacken, 3MF und Bambu-Paket nur über Dateien in Blöcken
  ≤ 1 MB, nur ein Kamerabild je Drucker, begrenzte Warteschlangen, keine schweren Objekte je Anfrage.
- **Protokollierung**: nur stdout/stderr ins Journal (`journalctl -u makerslice-web`), keine eigenen Logdateien.
  Geheimnisse (API-Schlüssel, Zugangscodes, Anycubic-Zugang) erscheinen nie im Journal.
- **Keine Benachrichtigungen** (Telegram o. Ä.) – das macht netzpi selbst.
- **Aufräumen**: beim Start `CacheDirectory/uploads/*` löschen; beendete Aufträge nach 1 h aus dem Speicher.
- Abhängigkeiten nur Python-Standardbibliothek + `python3-aiohttp` (3.11). MQTT ist ein kleiner eigener asyncio-Client
  (Port von `Mqtt.kt`: MQTT 3.1.1, QoS 0, PUBACK für QoS 1, Ping alle 30 s), AES-128-CBC für den Kobra-Handshake reines
  Python – `python3-paho-mqtt` wird nicht gebraucht (keine zusätzlichen Threads je Verbindung).

## 12. Festlegungen bei der Umsetzung

Wo der Vertrag offen war, gilt Folgendes (Server-Stand 0.1.0):

| Punkt | Festlegung |
|---|---|
| Adressen (1.1 Nr. 6) | Öffentliche Adressen werden ebenfalls abgelehnt („Nur Adressen im Heimnetz oder im Tailnet sind erlaubt.“), dazu die eigenen Adressen des Pi (Linux: `/proc/net/fib_trie`, `/proc/net/if_inet6`). Geprüft beim Anlegen, Ändern und Testen. Adressen, die ein Kobra über sich meldet (Steuer-URL, Broker, Upload, Kamera), benutzt der Server immer mit der eingetragenen Adresse – er folgt einem Drucker nie zu einem anderen Rechner. |
| Moonraker-Abfrage | Zusätzlich zu den App-Objekten `fan` (→ `fanPercent`) und `led cavity_led` (→ `lightOn`, U1-Kammerlicht). Firmware einmal je Verbindung aus `/printer/info` (`software_version`). |
| Konsole | `/server/gcode_store` wird alle 30 s gelesen, auch ohne verbundene Oberfläche (sonst fehlen Fehler aus der Zeit ohne Zuschauer); nur Einträge neuer als der letzte gesehene, doppelte (Zeit + Text) werden zusammengeführt. Eigene Notizen der MQTT-Treiber („Verbunden mit …“, „Verbindung zum Drucker getrennt“) kommen mit Quelle ‹Name› ins Protokoll. |
| Protokoll | Zusätzlich „Drucker hinzugefügt: ‹Name›“ / „Drucker entfernt: ‹Name›“ (Quelle „MakerSlice“) und „Senden abgebrochen: ‹Datei›“ (warning). Ein Statuswechsel-Eintrag entfällt, wenn derselbe Text für diesen Drucker in den letzten 60 s schon eingetragen wurde (z. B. „Druck pausiert“ nach dem Befehl Pausieren). „Nicht erreichbar: ‹Grund›“ ohne das doppelte „Drucker nicht erreichbar:“. |
| Befehle | `resume` außerhalb einer Pause: `409 not_allowed_now` „Nur bei einem pausierten Druck möglich.“; `speedPercent` außerhalb 30–150: `422 out_of_range` „Erlaubt: 30–150 %.“ (`field: "percent"`); falsche Tempo-Art: `409 unsupported`. Offline oder ohne Status: `502 unreachable` mit dem letzten Grund. Protokolltext Düse: „Düse auf ‹t› °C“ bei einem Werkzeug, „Düse T‹k+1› auf ‹t› °C“ bei mehreren (wie die App), „… aus“ bei 0. Zeitlimit je Befehl 150 s (Kobra-Abbrechen fragt mehrmals nach). |
| Kobra-Zeiten | `print_time` und `remain_time` des Kobra sind Minuten; `printDuration` wird daraus in Sekunden umgerechnet. |
| Datei senden | Dateiname auf dem Drucker: `_plate<n>` immer, wenn die Datei aus einem 3MF stammt (auch bei nur einer Platte), damit Vorabprüfung, Browser-Entpacken und Pi-Entpacken denselben Namen liefern. Höchstens zwei Aufträge gleichzeitig: sonst `409 upload_running` „Es werden schon zwei Dateien gesendet. Bitte warten, bis eine fertig ist.“ Die Vorabprüfung prüft `printerModel` (alle Drucker) und `modelId` (nur Bambu). Bei `mode=print` lehnt auch der Upload selbst einen druckenden (`409 printer_busy`) oder nicht erreichbaren Drucker (`502 unreachable`) ab, bevor gelesen wird. |
| Upload-Körper | Ohne `Content-Length` (falls ein Proxy chunked weiterreicht) nimmt der Server den Körper ebenfalls an; die Größengrenze gilt weiter. Die Oberfläche sendet `Content-Length` immer. |
| Plattenwahl | `POST /api/uploads/{id}/plate` mit einer Platte für ein anderes Modell → `422 wrong_printer_model`, der Auftrag bleibt in `needsPlate` (andere Platte wählbar). Andere Fehler beenden den Auftrag (`failed`). Ein Auftrag in `needsPlate` lässt sich mit `DELETE` abbrechen. |
| Bambu | Kamera nur mit Zugangscode (`camera: null` sonst). Läuft beim Senden schon ein Druck, wird nie dessen Datei überschrieben (`‹Name›_‹Zeit›.gcode.3mf`). Ein abgebrochener Auftrag stoppt auch den FTPS-Upload im Hintergrund. FTPS mit TLS 1.2 (Sitzungsübernahme für den Datenkanal zuverlässig). |
| Kamera | `503 camera_unavailable` trägt, wenn bekannt, den Grund des Treibers als `message` (z. B. „Drucker nicht erreichbar: …“). Das letzte Bild wird nach 15 s ohne Abruf verworfen. Moonraker-Bilder werden nur weitergegeben, wenn sie sich geändert haben (gleiche Bytes → gleiche `ETag`). |
| SSE | `state` wird nur gesendet, wenn sich außer `updatedAt` etwas geändert hat. Verbindet sich die erste Oberfläche, fragt der Server alle Drucker sofort neu ab. |
