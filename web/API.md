# MakerSlice Web – API-Vertrag

Schnittstelle zwischen dem Pi-Dienst (`makerslice-web`, Python/aiohttp, `127.0.0.1:8095`) und der statischen Oberfläche
(`web/static/`). Aussehen und Texte: `DESIGN.md`. Alle Feldnamen englisch in camelCase, alle Texte für Menschen deutsch und
so formuliert, dass die Oberfläche sie **unverändert** anzeigen kann.

Abschnitte 1–12: Version 0.1 (Drucker-Zentrale, fertig). Abschnitte 13–20: **Version 0.2** – Entdecken, Bibliothek und
Import, Slicen in der Cloud, Livestream teilen, Auffälligkeiten und Meldungen, 3D-Vorschau; dazu Modulaufteilung und
Dateibesitz für die parallele Umsetzung (13.2). Wo 0.2 eine Regel aus 1–12 ändert, steht das dort mit Verweis.

## 1. Grundregeln

| Punkt | Regel |
|---|---|
| Adresse | `https://netzpi.taild99820.ts.net/` über `tailscale serve --bg --https=443 http://127.0.0.1:8095` (nur Tailnet, **nie Funnel**). Der Dienst lauscht nur auf `127.0.0.1:8095`. Ab 0.2 zusätzlich der getrennte, nur lesende Zuschauer-Listener `127.0.0.1:8096`, öffentlich über Funnel `https://netzpi.taild99820.ts.net:8443/live/<token>/` – **nur solange eine Freigabe aktiv ist** (17). Der Hub (8095/443) bleibt immer nur im Tailnet. |
| Pfade | Oberfläche: `/` (index.html), `/static/…`, `/static/v/<Version>/…` (dieselben Dateien, siehe Caching), `/manifest.webmanifest`, `/apple-touch-icon.png`, `/favicon.ico`. API: `/api/…`. Gesundheit: `/healthz`. Alles andere → 404. Ab 0.2 zusätzlich `/static/live/preview3d.js` und `/static/live/three.module.min.js` (feste Zuordnung auf `web/live/preview3d.js` bzw. `web/live/vendor/three.module.min.js`, 19.6). Testshop: `/shop/` (27.5). |
| Format | Anfragen und Antworten `application/json; charset=utf-8`, außer Upload-Körper, Kamerabild, Text-Export und SSE. |
| Zeit | Zeitpunkte als Unix-Sekunden (`float`), Dauern in Sekunden, Temperaturen in °C, Fortschritt `0…1`, Prozentwerte `0…100`. |
| Unbekannt | Felder sind immer vorhanden; unbekannte Werte sind `null` (nicht weggelassen). |
| Caching | `/api/*`: `Cache-Control: no-store`. `/` und `/static/*`: `Cache-Control: no-cache` + `ETag` (der Browser fragt jedes Mal nach, 304 bei gleichem `If-None-Match`). `/static/v/<Version>/*` (`assets.py`): dieselben Dateien unter einer Adresse, die sich mit jeder Dateiänderung ändert; mit der aktuellen Version `Cache-Control: private, max-age=31536000, immutable` (der Browser behält sie ohne Nachfrage), mit einer alten Version `no-cache`. `<Version>` = 12 Hex-Stellen aus Pfad, Größe und Änderungszeit aller Dateien in `web/static/` und der zwei geteilten Dateien aus `web/live/` (höchstens einmal je Sekunde neu bestimmt). `index.html` wird mit den versionierten Adressen für `css/` und `js/` ausgeliefert; Module, Worker, Datendateien und der 3D-Renderer folgen, weil die Skripte sie relativ adressieren (`import.meta.url`) – **kein Skript darf eine absolute `/static/…`-Adresse enthalten** (Test). Ausnahmen ab 0.2: `/api/img` (`private, max-age=86400`, 14.4) und `…/preview.bin` (`private, no-cache` + `ETag`, 19.5). |
| Kompression | Textdateien (`.js`, `.css`, `.html`, `.json`, `.svg`, `.webmanifest`) gehen als `Content-Encoding: gzip` raus, wenn der Browser es annimmt: je Datei einmal gepackt und im Speicher gehalten (erneuert, wenn sich Größe oder Änderungszeit ändern), eigene `ETag` (`…-gz`), `Vary: Accept-Encoding`; mit `Range` oder ohne gzip die Datei unverändert. JSON- und Textantworten der API ab 1 KB ebenso (`compress_middleware` in `app.py`); nicht: Bilder, Dateien, der Ereignisstrom (10), Antworten mit eigener `ETag` oder eigener Kompression. Gemessen 2026-12-18: erster Seitenaufruf 557 → 192 KB, jeder weitere 1 Anfrage statt 49. |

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
   Statische Dateien nur aus `web/static/` nach Auflösen des echten Pfads (kein `..`, keine Symlinks nach draußen,
   keine Datei und kein Ordner, deren Name mit einem Punkt beginnt).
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

Neue Codes ab 0.2 (Texte wörtlich, Platzhalter in ‹›):

| HTTP | `code` | Typische `message` |
|---|---|---|
| 409 | `login_required` | „MakerWorld gibt Modelle nur angemeldet heraus. Unter Einstellungen → MakerWorld-Konto mit dem Bambu-Konto anmelden.“ |
| 409 | `not_configured` | „Cloud-Slicing ist nicht eingerichtet (Einstellungen → Profi-Slicing).“ |
| 409 | `workflow_missing` | „Im Repository fehlt der Workflow „cloud-slice.yml“ (auf dem gewählten Branch).“ |
| 409 | `unsupported_printer` | „Für den ‹Bambu Lab P1S› hat der Cloud-Slicer noch keine Profile. In Bambu Studio slicen und die Datei senden.“ |
| 409 | `item_busy` | „„‹Name›“ wird gerade benutzt (Import, Slicen oder Senden). Bitte warten.“ |
| 409 | `slice_running` | „Es wird schon ein Modell in der Cloud geslict. Bitte warten, bis es fertig ist.“ |
| 409 | `share_unavailable` | „Teilen geht nur während eines Drucks.“ |
| 413 | `library_full` | „In der Bibliothek ist kein Platz mehr frei (2 GB), auch nach dem Löschen alter Einträge. Bitte Einträge löschen.“ |
| 422 | `too_many_filaments` | „Das Projekt nutzt ‹6› Filamente, der ‹Snapmaker U1› hat ‹4› Druckköpfe.“ |
| 429 | `rate_limited` | „Zu viele Versuche – bitte ‹15› Minuten warten.“ |
| 502 | `portal_failed` | „‹MakerWorld› antwortet nicht wie erwartet (HTTP ‹503›).“ / „‹Printables› ist nicht erreichbar: ‹Grund›“ |
| 502 | `cloud_denied` | „GitHub verweigert den Zugriff. Token prüfen: Rechte „Contents“ und „Actions“ (Lesen & Schreiben) für das Repository.“ |
| 502 | `cloud_failed` | `result.json.error` bzw. „Der Cloud-Lauf ist fehlgeschlagen (‹conclusion›).“ + Zeilenumbruch + Lauf-URL; „GitHub-Fehler ‹code›: ‹message›“ |
| 502 | `bambu_rejected` | Texte aus `BambuCloud.kt` `error()`: „E-Mail oder Passwort falsch.“, „Der Code stimmt nicht oder ist abgelaufen.“, „Die Anmeldung ist abgelaufen. Bitte neu anmelden.“, „Bambu Lab hat die Anfrage abgelehnt (HTTP 403). Später noch einmal versuchen.“, „Bambu Lab meldet: ‹text›“, „Bambu Lab antwortet nicht wie erwartet (HTTP ‹code›).“ |
| 504 | `timeout` | zusätzlich „Der Cloud-Slicer hat nicht rechtzeitig geantwortet.“ |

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

Ab 0.2: `"version": "0.2.0"` und zusätzlich `"features": { "discover": …, "library": …, "cloud": …, "share": …,
"alerts": …, "preview": … }` – Inhalt je Teil in 13.4. Jeder Teil liefert seinen Block selbst (`session(app)`, 13.2).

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
| `light` | nur mit LED `cavity_led` (U1), d. h. `status.lightOn != null` | ja | nur wenn `status.lightOn != null` (A1: nein) |
| `speed` | `"percent"` | `"modes"` | `"modes"` |
| `files` (Liste + Start) | ja | nein | nein |
| `uploadOnly` | ja | ja | ja |
| `camera` | `"snapshot"` | `"flv"` | `"snapshot"` (TLS 6000, braucht Zugangscode) |

**Kobra S1 mit Rinkhals (Art `moonraker`, seit 2026-12-19).** Die Community-Firmware Rinkhals bringt Moonraker auf Port
7125 vor Anycubics Klipper-Nachbau GoKlipper. Unterschiede zum U1, die der Treiber berücksichtigt: GoKlipper antwortet
auf unbekannte Objekte mit `{}` statt sie wegzulassen – leere Objekte gelten als nicht vorhanden (ein Kopf, kein ACE,
keine Haube, keine Kamera-KI). Das Licht des S1 ist kein Klipper-Objekt, sondern das Moonraker-Power-Gerät
`chamber_light`: ein Gerät mit „light“ im Namen wird beim ersten Status einmal gesucht, `light` ist dann `true` und
`lightOn` der zuletzt gesetzte Zustand (die Geräteliste wird nicht abgefragt; am Touchscreen Geschaltetes sieht
MakerSlice nicht). Verlauf: GoKlipper bucht durchgelaufene Drucke als `cancelled`; der neueste Auftrag folgt
`print_stats` („complete“ mit gleichem Dateinamen), ältere zählen als `completed`, wenn MakerSlice „Druck fertig“ für
die Datei höchstens 10 Minuten vor oder nach dem Ende protokolliert hat. Kamera: der relative `snapshot_url` aus `/server/webcams/list`
(`/webcam/?action=snapshot`) wird gegen Port 80 des Druckers aufgelöst, nicht gegen Moonraker; ohne Webcam-Eintrag
bleibt `monitor.jpg` (U1). Die Dateien aus Anycubic Slicer Next tragen nur `filament_weight_total` – das zählt als Kopf 1
(eine Spule): Rollen-Füllstand, Düsenverschleiß, Materialkosten und Bericht wie beim U1 mit einem Kopf; das Material
kommt aus der Auswahl auf der Seite (`loaded`), weil Klipper keines meldet. Ohne ACE-Daten zeigt die Oberfläche eine
Spule (Kopf 0) statt „ACE Pro“. Druckstart über Moonraker (`print=true` beim Hochladen, `/printer/print/start`) ist am
echten S1 noch nicht geprüft.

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
- Neu in 0.2 (immer vorhanden, sonst `null`): `"z": 2.4` (Moonraker: `gcode_move.gcode_position[2]`, für die
  3D-Vorschau), `"klippyState": "ready" | "shutdown" | "error" | "startup"` und `"klippyMessage"` (Moonraker: Objekt
  `webhooks` → `state`, `state_message`; `webhooks` kommt in `QUERY_OBJECTS`). Andere Treiber: `null`.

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
| `excludeObject` | `name` (aus `status.objects`), `confirm: true` | Druck läuft/pausiert, Klipper `exclude_object`, nicht das letzte Objekt | „Objekt abbrechen“ | „Objekt nicht weiter gedruckt: ‹Name›“ |
| `startPrefs` | `prefs: {flow?, shaper?, timelapse?: bool}` | nur Snapmaker U1 | „Startoptionen“ | „Vor jedem Druck: Fluss kalibrieren, …“ |

Temperaturgrenzen (wie Android `TemperatureDialog`): Bett 0–110 °C, Düse 0–300 °C; **während eines Drucks**
(printing/paused) Bett 30–110 °C, Düse 150–300 °C und kein Ausschalten. Verstoß → `422 out_of_range` „Erlaubt:
‹min›–‹max› °C.“ `preheat` setzt die Düse(n) – alle Werkzeuge mit `target > 0`, sonst das aktive bzw. erste – und das Bett.
Moonraker: `M104 T<n> S<t>`, `M140 S<t>`, `M220 S<p>` (Stufe → 50/100/125 %), Licht wie in der App. Kobra/Bambu: wie
`AnycubicLanClient.kt`/`Bambu.kt`.

Fehlt `confirm: true` bei `cancel`, `heatersOff` oder `startFile` → `400 confirm_required`.

### Spule je Kopf, Wartung, Kamera-KI, Vorschau (2026-12-13)

- **Spule wählen:** `POST /api/library/{id}/send` und Befehl `startFile` nehmen `"headMap": [Spule für Datei-Kopf 0, 1, 2, 3]`
  (U1). Vor dem Start setzt der Treiber die ganze Tabelle mit `SET_PRINT_EXTRUDER_MAP` (sonst die Identität). Zwei
  druckende Datei-Köpfe auf derselben Spule → `400 invalid` (`field: "headMap"`). Füllstand und Verschleiß zählen
  auf die tatsächlich benutzten Köpfe. `…/check` liefert dafür `filamentNeeds` und `fileMaterials`.
- **Startprüfung einer Druckerdatei:** `GET /api/printers/{id}/files/check?path=` → `objectWarnings` (Objekte
  übereinander), `calibrationWarnings` (neue Düse ungemessen, zu feucht), `filamentNeeds`, `fileMaterials`, `cost`
  (nur Material) und `printCost` (5.6).
- **Wartung:** `PrinterState.maintenance` = `[{id, title, detail, due, what, head?}]`; Befehl
  `{"command": "maintenance", "what": "nozzle" | "clean" | "lube", "head"}` setzt einen Zähler zurück.
- **Kamera-KI (U1):** `PrinterStatus.defect` = `{main, noodle, clean_bed, residue, nozzle: {enable, sensitivity}}`;
  Befehl `{"command": "defectDetection", "kind": "main" | "noodle" | "clean_bed" | "residue", "enable"?, "sensitivity"?: "high" | "low"}`.
- **Vorschau eines Bibliotheks-G-Codes:** `GET /api/library/{id}/preview` → `{"preview": {state, key, url?, text?}}`
  (baut einmal, Parser/Cache/Sperre wie 19.1), `GET /api/library/{id}/preview.bin?key=` → MSPV.
- **Düsenposition:** `PrinterStatus.x` / `y` (mm) – die Live-Vorschau markiert die Düse und die Bahn, die sie druckt.
- **Restzeit (Moonraker):** aus der Slicer-Schätzung der Datei (`estimated_time`) ohne die Zeit vor der ersten
  Schicht, mit wachsendem Fortschritt nach dem echten Tempo korrigiert.

### Farbwechsel nach Höhe (`POST /api/slice`)

`"colorChanges": [{"z": mm, "head": 0…3}]` (höchstens 8, Höhe 0,1–1000 mm) – nur für ein einzelnes STL/OBJ (auch mit
einem platzierten Objekt): der Server schneidet das Modell an jeder Höhe waagerecht (geschlossene Schnittflächen) und
gibt OrcaSlicer die Scheiben als Teile eines Objekts mit eigenem Kopf. Bei 3MF oder mehreren Objekten `400 invalid`
(`field: "colorChanges"`). `supportHead` gilt jetzt auch für Mehrfarb-3MF (Kontaktschicht der Stützen).

### Rollen-Füllstand (`spool`, Snapmaker U1; Kobra S1 mit Rinkhals: eine Spule auf Kopf 0)

`{"command": "spool", "head": 0…3, "grams": 0…5000 | null}` setzt, was auf der Rolle eines Kopfes ist (neue Rolle,
Schätzwert); `null` = nicht mehr mitzählen. Geht auch offline. `PrinterState.spools` = je Kopf
`{"grams", "setAt", "used"}` oder `null`. Endet ein Druck (complete / cancelled / error), zieht MakerSlice den Verbrauch
je Kopf aus den Metadaten der Datei ab (Moonraker `filament_weight`, ohne sie `filament_weight_total` als Kopf 1), abgebrochene Drucke anteilig nach Fortschritt;
derselbe Druck nur einmal. Protokoll: „Filament verbraucht: Kopf 1 77 g (noch ≈ 923 g)“.
`POST /api/library/{id}/check` liefert zusätzlich `filamentNeeds` (g je Kopf aus dem G-Code-Kopf) und
`spoolWarnings` (Texte, wenn eine gezählte Rolle mit 10 % Reserve nicht reicht). `PrinterStatus.replenish` /
`replenishIgnoresColor`: automatisches Nachladen des U1 (an / ignoriert die Farbe).

### 5.6 Druckkosten und Kalkulation (`costs.py`, seit 2026-12-16)

**Druckkosten = Material + Strom.** Material = Gramm je Kopf × Preis der Rolle dieses Kopfes (`{"command": "spool", "head",
"price": €/kg | null}`, ohne Preis der Richtwert fürs Material: PLA/PETG 20 €, Glow 35 €, sonst `spools.PRICE_PER_KG`).
Strom = Druckstunden × mittlere Leistung des Druckers beim Drucken (W) / 1000 × Strompreis (€/kWh). Richtwerte:
Snapmaker U1 150 W, Kobra S1 120 W, Bambu 110 W, sonst 120 W; Strompreis 0,35 €/kWh. Geplante Kosten rechnen mit der
Druckzeit des Slicers, ein beendeter Druck mit der Zeit, in der der Drucker damit beschäftigt war: Klipper
`print_stats.total_duration` (mit Aufheizen vor der ersten Extrusion und Pausen – die Heizungen laufen), Kobra seine
Druckzeit, Bambu (meldet keine) die Uhr des Hubs vom gesehenen Start bis zum Ende.

**Kalkulation (seit 2026-12-16, `costs.calculation`).** Darauf rechnet der Hub, was ein Druck wirklich kostet und was man
dafür etwa verlangen müsste:

- Maschine = Druckstunden × Maschinensatz; Maschinensatz = Anschaffungspreis / Lebensdauer + Verschleiß je Stunde.
  Je Drucker, Richtwerte: Anschaffung Snapmaker U1 899 €, Kobra S1 400 €, Bambu 700 €, sonst 600 €; Lebensdauer
  5000 Druckstunden; Verschleiß 0,10 €/h (Düsen – Glow schleift –, PEI-Platten, Riemen, Lüfter, Wartung). U1:
  899 / 5000 + 0,10 = 0,2798 ≈ 0,28 € je Druckstunde.
- Fehldrucke = (Material + Strom + Maschine) × Fehldruck-Zuschlag (Richtwert 10 %).
- Arbeit = Arbeitslohn × (Rüsten je Druck + Handgriffe je Teil × Teile) / 60 (Richtwerte 20 €/h, 10 min, 0,5 min;
  Teile wie `parts`, sonst 1).
- **Selbstkosten** = Material + Strom + Maschine + Fehldrucke + Arbeit; **Preisvorschlag** = Selbstkosten + Aufschlag
  (Selbstkosten × Aufschlag, Richtwert 30 %).
- Jeder Teil wird auf 2 Stellen gerundet, jede Summe ist die Summe der gerundeten Teile (kaufmännisch, `costs.cents`:
  ein halber Cent geht nach oben, 4,175 → 4,18 – auch Material, Strom und Maschine im Kostenbuch); je Teil = gerundete
  Summe / Teile.
- Nur mit Material **und** Druckzeit: fehlt eines, sind `scrap`, `labour`, `selbstkosten`, `markup` und `preis` `null`
  (ein Preis ohne Material oder ohne Maschine wäre zu niedrig); `machine` gibt es, sobald die Druckzeit bekannt ist.

Objekt `PrintCost` (Euro auf 2 Stellen; `total`/`perPart` bleiben Material + Strom wie bisher, die Seite rechnet nichts
nach). Beispiel U1, 74,5 g PETG, 7 h, 3 Teile, alle Richtwerte:

```json
{ "total": 1.86, "material": 1.49, "electricity": 0.37, "kWh": 1.05, "watts": 150, "kwhPrice": 0.35, "hours": 7.0,
  "parts": 3, "perPart": 0.62,
  "machine": 1.96, "machineRate": 0.2798, "scrap": 0.38, "scrapPercent": 10, "labour": 3.83, "labourMinutes": 11.5,
  "labourPerHour": 20, "selbstkosten": 8.03, "markup": 2.41, "markupPercent": 30, "preis": 10.44,
  "selbstkostenPerPart": 2.68, "preisPerPart": 3.48 }
```

- `material` `null` = Gramm unbekannt (z. B. Bambu), `electricity`/`kWh`/`hours`/`machine` `null` = Druckzeit unbekannt;
  beides unbekannt → kein `PrintCost` (`null`). `parts`/`perPart` und `selbstkostenPerPart`/`preisPerPart` nur bei mehr
  als einem Teil auf der Platte: jedes Objekt/jede Kopie aus `EXCLUDE_OBJECT_DEFINE` im G-Code, wobei ein Objekt, das zu
  mindestens 60 % auf einem größeren mit anderem Namen liegt (Einleger/Schrift auf seinem Körper), mit diesem ein Teil
  ist; ohne Definitionen beim Slicen die platzierten Objekte, wenn alle mit einem Kopf drucken; unbekannt → fehlt.
- `machineRate` (€/h, 4 Stellen), `scrapPercent`, `labourPerHour`, `labourMinutes`, `markupPercent`: womit gerechnet
  wurde (für die Aufschlüsselung).
- Geliefert in `SliceJob.result.printCost` (16.5), `POST /api/library/{id}/check` → `printCost` (G-Code, Zeit aus
  `estimate.seconds`) und `GET /api/printers/{id}/files/check` → `printCost` (Zeit aus Moonraker `estimated_time`).
  `cost` (nur Material, Zahl) steht daneben (Slicen und Bibliothek: wie bisher).
- Anzeige nach dem Slicen, im Senden- und im Start-Dialog: „Druckkosten ≈ 1,86 € (Material 1,49 € + Strom 0,37 €) · je
  Teil ≈ 0,62 €“ und darunter eine Zeile „Selbstkosten ≈ 8,03 € · Preisvorschlag ≈ 10,44 € · je Teil ≈ 2,68 € / 3,48 €“.
  Antippen klappt den Weg dorthin auf (Material, Strom, Maschine mit Druckzeit in h/min × Satz auf 4 Stellen,
  Fehldrucke, Arbeit, Selbstkosten, Aufschlag, Preisvorschlag, je Teil; am Rechner auch als Tooltip). Nach dem Slicen
  bleibt offen/zu für die Sitzung; Senden- und Start-Dialog beginnen immer zugeklappt. Ohne Kalkulation nur die erste
  Zeile.

**Einstellungen.** Je Drucker `watts` (10…2000 W), `purchasePrice` (0…20.000 €), `lifetimeHours` (100…100.000 h),
`wearPerHour` (0…5 €/h); für alle Drucker `kwhPrice` (0,01…2 €/kWh), `scrapPercent` (0…100), `labourPerHour`
(0…200 €/h), `setupMinutes` (0…240), `partMinutes` (0…60), `markupPercent` (0…500). Zu jedem Wert `…Default`
(Richtwert in Gebrauch) und `…Typical` (der Richtwert). `PrinterState.costs` = alle Werte dieses Druckers und des Hubs,
dazu `machineRate` und `amortisation`:

```json
{ "watts": 150, "wattsDefault": true, "wattsTypical": 150, "purchasePrice": 899, "purchasePriceDefault": true,
  "purchasePriceTypical": 899, "lifetimeHours": 5000, "…": "…", "wearPerHour": 0.1, "machineRate": 0.2798,
  "amortisation": { "hours": 125.0, "amount": 22.48, "price": 899, "percent": 2.5 },
  "kwhPrice": 0.35, "kwhPriceDefault": true, "kwhPriceTypical": 0.35, "scrapPercent": 10, "labourPerHour": 20,
  "setupMinutes": 10, "partMinutes": 0.5, "markupPercent": 30 }
```

`amortisation` = abgeschrieben: Druckstunden dieses Druckers / Lebensdauer × Anschaffungspreis (höchstens der ganze
Preis, `percent` höchstens 100). Nur das Gerät – der Verschleiß geht in Düsen und Platten, nicht in die Abschreibung.
Die Druckstunden zählt `costs.json` je Drucker mit (`busySeconds`, jeder gebuchte Druck mit seiner Gesamtdauer); anders
als die Einträge wird diese Zahl nie gekürzt. Ältere `costs.json` ohne `busySeconds`: beim Laden die Summe der
Einträge.

| Methode und Pfad | Antwort |
|---|---|
| `GET /api/costs[?printerId=]` | 200 `{"kwhPrice", "kwhPriceDefault", "kwhPriceTypical", "scrapPercent", …, "markupPercentTypical", "printers": {id: {"watts", …, "wearPerHourTypical", "machineRate", "amortisation"}}, "summary": Summary}` – oben die Werte für alle Drucker, unter `printers` die je Drucker; `summary` für einen Drucker oder alle; unbekannter Drucker `404` |
| `PUT /api/costs` (nur Besitzer) | Körper mit beliebigen der Hub-Werte (`{"kwhPrice": 0.32, "markupPercent": 40}`) und/oder `{"printerId", …}` mit Drucker-Werten (`watts`, `purchasePrice`, `lifetimeHours`, `wearPerHour`); `null` = zurück zum Richtwert → 200 wie `GET`. Falscher Wert (außerhalb der Grenzen, Text, `true`, NaN) → `400 invalid` mit `field` = Name des Werts („Bitte 0,01 bis 2 € pro kWh.“, „Bitte 10 bis 2000 W.“, „Bitte 0 bis 20.000 €.“, „Bitte 100 bis 100.000 Druckstunden.“, „Bitte 0 bis 5 € pro Druckstunde.“, „Bitte 0 bis 100 %.“, „Bitte 0 bis 200 € pro Stunde.“, „Bitte 0 bis 240 Minuten.“, „Bitte 0 bis 60 Minuten.“, „Bitte 0 bis 500 %.“); kein bekannter Wert im Körper `400`; Drucker-Werte ohne gültigen/bekannten `printerId` `404`; es wird erst gespeichert, wenn alles stimmt (eine Schreibung). SSE `state` danach mit neuem `costs` (Hub-Werte: alle Drucker). Protokoll je Wert, z. B. „Strompreis: 0,32 €/kWh“, „Strom beim Drucken: 140 W“, „Anschaffungspreis: 899 € (Richtwert)“, „Lebensdauer: 5.000 Druckstunden“, „Verschleiß: 0,10 € je Druckstunde“, „Fehldrucke: +10 %“, „Arbeitslohn: 20 € pro Stunde“, „Rüsten: 10 min je Druck“, „Handgriffe: 0,5 min je Teil“, „Aufschlag: 30 %“ |

Oberfläche: Drucker → „Filament & Kalibrierung“ → **„Druckkosten & Kalkulation“**: „Dieser Drucker“ (Strom beim
Drucken, Anschaffungspreis, Lebensdauer, Verschleiß; darunter „Maschine ≈ 0,28 € je Druckstunde (Anschaffung ÷
Lebensdauer + Verschleiß)“ und „Abgeschrieben: 22 € von 899 € (3 %) · 125 Druckstunden“) und „Für alle Drucker“
(Strompreis, Fehldrucke, Arbeitslohn, Rüsten je Druck, Handgriffe je Teil, Aufschlag). Jede Zeile mit einer kurzen
Erklärung, „Richtwert“ unter dem Wert, Ändern per Eingabedialog (nur Besitzer; „-“ = Richtwert; Strompreis auch in Cent).

**Kostenbuch.** Endet ein Druck (complete / cancelled / error – dort, wo auch der Rollen-Füllstand abzieht), schreibt der
Hub einen Eintrag nach `costs.json` im Zustandsverzeichnis (0600, atomar, höchstens 1000 Einträge, älteste fallen weg;
dasselbe Ende nur einmal – gleicher `key` binnen 10 min, ein Nachdruck derselben Datei ist ein eigener Druck; kosten
Material und Strom unter 1 Cent, z. B. beim Aufheizen abgebrochen, kein Eintrag):

```json
{ "printerId": "6C1F…", "file": "plate.gcode", "start": 1765870000, "end": 1765895200, "status": "completed",
  "seconds": 25200, "grams": [74.5, 0.0, 0.0, 0.0], "material": 1.49, "kWh": 1.05, "electricity": 0.37,
  "machine": 1.96, "machineRate": 0.2798, "total": 3.82, "key": "plate.gcode|420|complete" }
```

**Strom im Kostenbuch (seit 16.12.2026, 25.2):** `electricity` ist, was der Strom dieses Drucks wirklich gekostet hat –
je Viertelstunde Börsenpreis × 1,19 + Abgaben, Sonnenstrom 0, Akkustrom nach seiner Herkunft. Nur ohne Börsenpreis für
eine Viertelstunde gilt dort der feste Strompreis `kwhPrice`. `kWh` bleibt Druckzeit × Watt.

`grams` = tatsächlich verbraucht je Kopf (mitgezählt bzw. Datei × Fortschritt wie beim Füllstand), `status` wie im
Moonraker-Verlauf (`completed | cancelled | error`), `end` = als der Hub das Ende sah (war der Drucker da nicht
erreichbar: der letzte Abruf, der ihn drucken sah, bei Klipper plus die `total_duration` bis zum Ende), `start` =
`end` − `seconds`. `machine` = `seconds` × `machineRate` (der Satz beim Druckende, danach fest). **`total` = Material +
Strom + Maschine** – die Selbstkosten ohne Fehldruck-Zuschlag, Arbeit und Aufschlag (die hängen nicht am einzelnen
Druck). Protokoll: „Kosten des Drucks ≈ 3,82 € (Material 1,49 € + Strom 0,37 € + Maschine 1,96 €)“ – bewusst nicht
„Druckkosten“, das vor dem Druck nur Material + Strom ist.

Einträge von vor der Kalkulation (ohne `machine`, `costs.json` Version 1) bekommen beim ersten Start des Hubs einmalig
ihren Maschinenanteil: `seconds` × Maschinensatz des Druckers zu diesem Zeitpunkt (Richtwert, solange nichts
eingetragen ist), `total` wird um ihn erhöht; danach gespeichert (Version 2) und fest. Gibt es den Drucker nicht mehr,
bleibt `machine` `null` (zählt 0). In die Abschreibung zählen sie über ihre `seconds` ohnehin.

- `GET /api/printers/{id}/history` (8) gibt jedem Auftrag `cost` = `{"total", "material", "electricity", "machine",
  "kWh", "grams", "seconds", "status"}` oder `null` (gleiche Datei, Ende des Druckers höchstens 15 min neben dem Ende im
  Kostenbuch, nächstes Paar zuerst; laufende Aufträge ohne Ende haben keine Kosten) und zusätzlich `"summary"`.
- `Summary` = `{"month": Monat, "previous": Vormonat}`, je `{"label": "Dezember", "year": 2026, "month": 12, "count": 18,
  "total": 20.44, "material": 9.80, "electricity": 2.54, "machine": 8.10, "kWh": 7.26}` (Ortszeit des Hubs, nach
  Druckende; `total` = Material + Strom + Maschine).
- Verlauf in der Oberfläche: je Zeile „≈ 3,82 €“ (Tooltip: Material + Strom + Maschine), oben „Dezember: 20,44 € für 18
  Drucke (Material 9,80 € + Strom 2,54 € + Maschine 8,10 €)“, darunter grau der Vormonat und klein „Material + Strom +
  Maschine, ohne Fehldrucke, Arbeit und Aufschlag“; ohne Eintrag im Monat „Dezember: noch keine Kosten erfasst“.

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
| `GET /api/printers/{id}/history` | 200 `{"jobs": [{file, status, start, end, printSeconds, totalSeconds, filamentMm, exists, layers, reasons[], cost, good, canMarkGood}], "summary": Summary}` – letzte 30 Druckaufträge (Moonraker-Verlauf); `reasons`: Warnungen/Fehler/Meldungen dieses Druckers von 4 min vor bis 1 min nach dem Ende abgebrochener oder fehlgeschlagener Aufträge; `cost` und `summary` aus dem Kostenbuch (5.6); `good`: als „Gut geworden“ gemerkt, `canMarkGood`: fertig und der G-Code liegt in der Bibliothek (21). `409 unsupported` ohne Verlauf. |
| `POST /api/printers/{id}/history/good` | Body `{"file": "<Pfad aus dem Verlauf>", "end": <Ende des Auftrags>, "good": true\|false}` → 200 `{"good": true, "label"}` bzw. `{"good": false}` – „Gut geworden“ / „Zurücknehmen“ (21.3); `409 not_finished` für Aufträge, die nicht fertig im Verlauf stehen; `404 no_settings`, wenn die gedruckte Fassung nicht in der Bibliothek liegt oder keine Slicer-Einstellungen hat (Kalibrier-Tests) |
| `GET /api/printers/{id}/camera.jpg` | 200 `image/jpeg` (neuestes Bild), Köpfe `ETag: "<nr>"`, `X-Frame-Time: <unix>`; 304 bei `If-None-Match` mit derselben Nummer; 204, solange noch kein Bild da ist (bis 10 s nach dem ersten Abruf); `503 camera_unavailable` danach oder bei Fehler; `409 unsupported` ohne Schnappschuss-Kamera |
| `GET /api/printers/{id}/camera.flv` | nur `camera: "flv"` (Kobra S1): leitet den FLV-Strom des Druckers durch (`video/x-flv`), höchstens ein Zuschauer je Drucker (`409 unsupported` „Die Kamera wird schon angezeigt.“). Die Oberfläche zeigt ihn, wenn der Browser es kann, sonst „Die Kobra-Kamera lässt sich in diesem Browser nicht abspielen.“ |

- Die Oberfläche fragt das nächste Bild erst an, wenn das vorige geladen ist, frühestens 0,2 s danach (≈ 5 Bilder/s;
  natürliche Bremse über langsame Relays; unverändert → 304), und nur solange die Live-Ansicht sichtbar ist (`visibilitychange`).
- Der Server holt Bilder nur auf Abruf: U1 (Moonraker) – solange in den letzten 15 s ein Abruf kam, alle 5 s
  `camera.start_monitor` über den Moonraker-**WebSocket** (`{"domain":"lan","interval":0}`), Bild per GET
  `/server/files/camera/monitor.jpg` (höchstens 5 je Sekunde, ein Abruf gleichzeitig); andere Moonraker-Drucker:
  `snapshot_url` aus `/server/webcams/list`. Bambu: TLS-Verbindung auf 6000 (80-Byte-Anmeldung, 16-Byte-Kopf + JPEG) offen,
  solange abgerufen wird, 15 s danach getrennt.
- Je Drucker liegt **nur das neueste Bild** im Speicher (höchstens 2 MB, größere werden verworfen).

## 9. Protokoll

`LogEntry`: `{ "id": 812, "time": 1764420000.1, "level": "info" | "warning" | "error", "message": "Druck fertig: Halter.gcode", "source": "Snapmaker U1", "printerId": "6C1F…", "alert": null }`

`alert` (neu in 0.2): bei Einträgen der Auffälligkeiten-Erkennung die Ereignisart (`"error"`, `"stall"` …, 18.1), sonst
`null`. Alte Einträge in `log.json` ohne das Feld werden mit `null` gelesen.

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
| `library` | `{"items": [LibraryItem], "usedBytes": n, "maxBytes": n}` | 0.2: nach jeder Änderung der Bibliothek (15) |
| `import` | `ImportJob` | 0.2: Zustandswechsel, Fortschritt höchstens 4× pro Sekunde (15.5) |
| `sliceJob` | `SliceJob` | 0.2: Zustandswechsel, sonst höchstens alle 2 s (16.5) |
| `share` | `Share` | 0.2: Anlegen, Ändern, Ende, Zuschauerzahl (17.2) |
| `funnel` | `FunnelState` | 0.2: wenn sich gewünschter oder bestätigter Zustand ändert (17.4) |
| `preview` | `PreviewState` | 0.2: wenn sich der Vorschau-Zustand eines Druckers ändert (19.5) |

`hello` bekommt ab 0.2 zusätzlich `"features": {"imports": [ImportJob], "sliceJobs": [SliceJob], "shares": [Share],
"funnel": FunnelState}` (jeder Teil liefert seinen Eintrag über `snapshot(app)`, 13.2).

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
- **Kein eigener Telegram-Code.** Ab 0.2 gehen Meldungen nur als Dateien in netzpis Spool-Ordner (18.3); netzpi sendet.
- **Aufräumen**: beim Start `CacheDirectory/uploads/*` löschen; beendete Aufträge nach 1 h aus dem Speicher. Ab 0.2
  auch `CacheDirectory/{cloud,import,preview/tmp}/*`; Speicherbudgets in 13.5.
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

---

# Version 0.2

## 13. Überblick, Modulaufteilung, gemeinsame Regeln

### 13.1 Teile

| Teil | Kurz | Abschnitt |
|---|---|---|
| A Entdecken | MakerWorld und Printables direkt durchsuchen, Modelldetails, Portal-Liste, Bildproxy | 14 |
| B Bibliothek | Modelle und G-Code auf dem Pi (2 GB), Import von MakerWorld/Printables, eigene Dateien hochladen, Bambu-Konto für MakerWorld | 15 |
| C Cloud-Slicing | echter OrcaSlicer auf GitHub Actions wie in der App, Einstellungen mit Token-Ablauf, Senden über 7 | 16 |
| D Livestream teilen | öffentlicher, nur lesender Zuschauer-Link je Druck über Funnel 8443, getrennter Listener 8096 | 17 |
| E Meldungen | Auffälligkeiten während des Drucks erkennen, ins Protokoll und in netzpis Telegram-Spool | 18 |
| F 3D-Vorschau | „So wird es fertig“ aus dem G-Code des laufenden Drucks, im Hub und im Zuschauer-Link | 19 |

### 13.2 Modulaufteilung und Dateibesitz

Ziel: Backend und Oberfläche (und mehrere Backend-Teile untereinander) arbeiten **parallel, ohne dieselbe Datei zu
ändern**. Dafür gibt es je Seite einen kleinen Integrationsschritt (**B0**, **F0**), der zuerst läuft und alle gemeinsam
genutzten Dateien einmal anfasst. Danach ändert jeder Teil nur seine eigenen Dateien. Wer eine gemeinsame Datei nach B0/F0
doch ändern muss, meldet das dem Koordinator, statt sie selbst zu ändern.

**Backend** (`web/server/makerslice_web/`), neue Pakete:

| Datei | Teil | Aufgabe |
|---|---|---|
| `features.py` | B0 | Liste der Teile; je Teil optional `setup(app)` (Routen), `service(app)` (asynchroner Generator für `cleanup_ctx`), `session(app) -> dict` (Block in `/api/session` → `features.<name>`), `snapshot(app) -> dict` (Einträge in `hello.features`) |
| `outbound.py` | B0 | eine `aiohttp.ClientSession` fürs Internet (13.3), `get_json()`, `post_json()`, `download_to(url, path, limit, progress)`, Host-Regeln, `User-Agent: MakerSlice-Web/0.2` |
| `vault.py` | B0 | Geheimnisse in `state_dir/secrets/` (Ordner 0700, Dateien 0600, atomar): `read(name)`, `write(name, bytes)`, `delete(name)`; nie ins Journal |
| `discover/` (`__init__.py`, `makerworld.py`, `printables.py`, `images.py`, `text.py`, `portals.py`) | A | 14 |
| `bambu_account.py` | B | Port von `BambuCloud.kt` (Login E-Mail-Code/Passwort/2FA), Token-Speicher, Kopfzeilen für MakerWorld (15.6) |
| `library/` (`__init__.py`, `store.py`, `imports.py`, `routes.py`) | B | 15 |
| `cloud/` (`__init__.py`, `github.py`, `orcajob.py`, `mesh3mf.py`, `jobs.py`, `routes.py`) | C | 16 |
| `share/` (`__init__.py`, `store.py`, `funnel.py`, `viewer.py`, `limits.py`, `routes.py`) | D | 17 |
| `alerts/` (`__init__.py`, `detector.py`, `spool.py`, `shrink.py`, `routes.py`) | E | 18 |
| `preview/` (`__init__.py`, `parser.py`, `fetch.py`, `cache.py`, `routes.py`) | F | 19 |

Gemeinsame Backend-Dateien – **nur B0** ändert sie (danach eingefroren):

| Datei | Änderung in B0 |
|---|---|
| `app.py` | Teile aus `features.py` einhängen (Routen, `cleanup_ctx`, Session-Blöcke, `hello.features`); Ausnahmen beim Caching (`/api/img`, `preview.bin`); feste Zuordnung `/static/live/preview3d.js` → `web/live/preview3d.js` und `/static/live/three.module.min.js` → `web/live/vendor/three.module.min.js` (seit 2026-12-18 in `assets.py`, `LIVE_FILES`; gilt auch unter `/static/v/<Version>/live/…`); `VERSION = "0.2.0"` in `__init__.py` |
| `config.py` | neue Felder 13.6 |
| `constants.py` | bleibt unverändert; neue Konstanten liegen in den Teilen (und kommen über `session(app)` in `features`) |
| `hub.py` | Beobachter-Haken 13.7 (`observers`, `last_command`, `offline_since`, `capture_picture()`, `watch_camera()`) |
| `status.py`, `drivers/moonraker.py` | `z`, `klippyState`, `klippyMessage`; `webhooks` in `QUERY_OBJECTS` (4.2) |
| `eventlog.py` | Feld `alert` (9), `add(…, alert=None)` |
| `uploads.py` | `submit_local()` (13.7) – Senden einer Datei, die schon auf dem Pi liegt |
| `drivers/base.py` | leere Standard-Methoden `download_gcode()` und `stat_gcode()` (19.1); die echten Methoden in `drivers/moonraker.py`/`drivers/bambu.py` schreibt danach **F** (nur hinzufügen, nichts Bestehendes ändern) |
| `deploy/makerslice-web.service`, `deploy-netzpi.sh` | `ReadWritePaths=-/var/spool/netzpi-meldungen`, neue Umgebungsvariablen, Funnel-Units (17.4) einspielen und `makerslice-funnel.path` aktivieren; die Dateien `deploy/makerslice-funnel.*` selbst schreibt **D** |
| `tests/support.py`, `tests/fake_moonraker.py` | Ports für Zuschauer-Listener (Tests: 28096), Fake-GitHub/Fake-Portale; `/server/files/gcodes/…` und `/server/files/metadata` im Fake-Moonraker (F darf dort danach eigene Routen **hinzufügen**) |

Tests: jeder Teil eine eigene Datei `tests/test_discover.py`, `test_library.py`, `test_cloud.py`, `test_share.py`,
`test_alerts.py`, `test_preview.py` (+ Fixtures in `tests/fixtures/<teil>/`). Den Bambu-Simulator
(`tools/virtualprinters/bambu_p1s_sim.py`) darf F um FTPS `RETR`/`SIZE`/`MDTM` **erweitern** (nur hinzufügen).

**Oberfläche** (`web/static/`, `web/live/`), neue Dateien:

| Datei | Teil | Inhalt |
|---|---|---|
| `js/views/discover.js`, `js/views/model.js`, `css/discover.css` | A | Tab „Entdecken“, Portal-Menü, Modelldetail-Blatt |
| `js/views/library.js`, `js/views/item.js`, `js/libupload.js`, `css/library.css` | B | Tab „Bibliothek“, Eintrag-Blatt, Hochladen, Senden aus der Bibliothek |
| `js/views/account.js` | B | Einstellungen → MakerWorld-Konto |
| `js/views/slice.js`, `js/views/cloudsetup.js`, `css/slice.css` | C | Slicen-Blatt, Einstellungen → Profi-Slicing |
| `js/views/share.js`, `css/share.css` | D | Panel „Livestream teilen“, Blatt, Einstellungen → Freigaben |
| `web/live/index.html`, `web/live/live.js`, `web/live/live.css` | D | öffentliche Zuschauerseite (eigene Dateien, keine aus `web/static`) |
| `js/views/alerts.js` | E | Einstellungen → Meldungen |
| `web/live/preview3d.js`, `web/live/vendor/three.module.min.js`, `web/live/vendor/three-LICENSE.txt`, `js/views/preview.js`, `css/preview.css` | F | 3D-Renderer (eine Quelle für Hub und Zuschauerseite), Panel im Druckerdetail |

Gemeinsame Oberflächen-Dateien – **nur F0** ändert sie (danach eingefroren):

| Datei | Änderung in F0 |
|---|---|
| `js/app.js` | Routen und Tab-Leiste mit vier Einträgen (DESIGN 2), Aufruf der neuen Views über feste Funktionsnamen (DESIGN 2.1) |
| `js/store.js` | `onEvent(name, fn)` für neue SSE-Ereignisse, `store.features` aus `hello.features` |
| `js/views/settings.js` | Abschnitte, die `settingsRows()` aus `cloudsetup.js`, `account.js`, `alerts.js`, `share.js`, `library.js` einsetzen |
| `js/views/detail.js` | Einsatzstellen für `previewPanel(printer, state)` (preview.js) und `sharePanel(printer, state)` (share.js) |
| `js/send.js` | `sendLocal({printer, item, plate})`: Bestätigung und Fortschrittskarte wie 7.1, aber ohne Browser-Upload (`POST /api/library/{id}/send`) |
| `index.html` | neue Symbole (DESIGN 1.6), `<link>` der neuen CSS-Dateien |
| `css/app.css` | gemeinsame neue Bausteine (Raster-Karte, NavRow, Bildkarussell, Kopierfeld) |
| `tests/mock_api.py` | Routen 14–19 als Attrappe (eine Funktion je Teil, die Teile füllen sie danach selbst) |

Stubs: B0/F0 legen jede neue Datei der Tabellen mit leerem Rumpf an (`setup(app)` ohne Routen, Views, die
„Kommt bald“ zeigen), damit alles von Anfang an lädt.

Reihenfolge: B0 und F0 zuerst (untereinander parallel – sie teilen keine Datei). Danach die Teile A–F auf beiden Seiten
parallel; die Oberfläche arbeitet bis zum fertigen Backend gegen `tests/mock_api.py`. Arbeiten nur zwei Agenten (einer
fürs Backend, einer für die Oberfläche), macht jeder zuerst sein B0/F0 und danach die Teile in beliebiger Reihenfolge.
`README.md` (Umfang, Aufbau, Einstellungen, Betrieb) ergänzt das Backend am Ende; Abweichungen vom Vertrag trägt das
Backend in einen neuen Abschnitt „21. Festlegungen bei der Umsetzung (0.2)“ hier ein, die Oberfläche in DESIGN.md 7.

### 13.3 Ausgehende Verbindungen (Internet)

| Regel | Wert |
|---|---|
| Wer | nur `outbound.py` (eine Sitzung, `trust_env=False`, TLS-Prüfung an, keine Cookies gespeichert) |
| API-Hosts (fest) | `makerworld.com`, `api.bambulab.com`, `bambulab.com`, `api.printables.com`, `files.printables.com`, `api.github.com`, `api.energy-charts.info` (Börsenstrompreise, 23.1; CO₂ des Stromnetzes, 25.3), `api-e.ecoflow.com` (EcoFlow-Speicher, 24.3), `api.tibber.com` (Tibber-Preise, 26), `api-m.sandbox.paypal.com` (Testshop, 27; `api-m.paypal.com` erlaubt, aber noch unbenutzt) |
| Bild-Hosts (fest, 14.4) | `makerworld.bblmw.com`, `public-cdn.bblmw.com`, `media.printables.com` |
| Signierte Download-Links (MakerWorld-Datei, GitHub-Artefakt) | jeder `https`-Host, **ohne** Authorization/Cookie, nur wenn alle aufgelösten Adressen öffentlich sind (nicht privat, Loopback, Link-Local, Tailnet 100.64/10, Pi-eigene) |
| Weiterleitungen | API-Aufrufe `allow_redirects=False`; Downloads folgen höchstens 5 Weiterleitungen selbst und schicken dabei nie Zugangsdaten mit |
| Zeitlimits | Verbinden 10 s, API-Aufruf 30 s, Download: 60 s ohne Daten bricht ab |
| Größen | JSON-Antworten ≤ 4 MB (gelesen in Blöcken), Bilder ≤ 1,5 MB, Dateien ≤ `limits.maxUploadBytes` (512 MB) |
| Speicher | Downloads immer in Blöcken ≤ 64 KB auf die Platte (`CacheDirectory/import/<id>/`), nie ganz im RAM |
| Journal | URL ohne Query (Signaturen!), HTTP-Code, Größe – nie Token, Cookies, Kopfzeilen |

### 13.4 `GET /api/session` → `features`

```json
"features": {
  "discover": { "sources": [ {"id": "all", "name": "Alle"}, {"id": "makerWorld", "name": "MakerWorld"}, {"id": "printables", "name": "Printables"} ],
                "orders": [ {"id": "relevance", "name": "Relevanz"}, {"id": "popular", "name": "Beliebt"}, {"id": "newest", "name": "Neu"}, {"id": "rating", "name": "Bewertung"} ],
                "defaultOrder": "popular", "pageSize": 30, "portals": [ PortalGroup ] },
  "library":  { "maxBytes": 2147483648, "maxFileBytes": 536870912, "extensions": [".stl", ".3mf", ".obj", ".gcode", ".gco", ".g"] },
  "cloud":    { "printers": ["snapmakerU1", "kobraS1"], "maxModelBytes": 78643200,
                "qualities": [ {"id": "draft", "name": "Schnell", "layerHeight": 0.28, "hint": "Schnell: kürzere Druckzeit, sichtbare Schichten."},
                               {"id": "standard", "name": "Standard", "layerHeight": 0.2, "hint": "Standard: gute Balance aus Zeit und Aussehen."},
                               {"id": "fine", "name": "Fein", "layerHeight": 0.12, "hint": "Fein: glatte Oberfläche, dauert deutlich länger."} ],
                "infillPatterns": [ {"id": "lines", "name": "Linien"}, {"id": "grid", "name": "Gitter"}, {"id": "triangles", "name": "Dreiecke"}, {"id": "cubic", "name": "Kubisch"}, {"id": "gyroid", "name": "Gyroid"} ],
                "supports": [ {"id": "off", "name": "Aus"}, {"id": "buildPlateOnly", "name": "Nur vom Druckbett"}, {"id": "everywhere", "name": "Überall"} ],
                "plateTypes": [ {"id": "Textured PEI Plate", "name": "Strukturierte PEI-Platte"}, {"id": "High Temp Plate", "name": "Glatte PEI-Platte"}, {"id": "Cool Plate", "name": "Cool Plate (glatt, kalt)"}, {"id": "Engineering Plate", "name": "Engineering Plate"} ],
                "materials": ["PLA", "PETG", "ABS", "ASA", "TPU", "PLA-CF", "PETG-CF", "PA"],
                "wallLoops": {"min": 1, "max": 10}, "infill": {"min": 0, "max": 100, "step": 5},
                "defaults": { "quality": "standard", "wallLoops": 2, "infillDensity": 15, "infillPattern": "grid", "support": "off", "brim": false, "plateType": "Textured PEI Plate" } },
  "share":    { "maxViewers": 3, "endGraceSeconds": 3600, "maxLifetimeSeconds": 172800, "publicOrigin": "https://netzpi.taild99820.ts.net:8443" },
  "alerts":   { "groups": [ {"id": "failures", "name": "Fehler und Abbruch", "detail": "Druckfehler, Abbruch, Not-Aus, Klipper aus, Drucker nicht erreichbar, Kamera-Verdacht auf Fehldruck"},
                            {"id": "pauses", "name": "Pause und Filament", "detail": "Unerwartete Pause, Filament leer oder verheddert, multiACE-Fehler"},
                            {"id": "watch", "name": "Stillstand und Temperatur", "detail": "15 Minuten kein Fortschritt, Kamerabild steht still, Düse oder Bett weicht ab"},
                            {"id": "finished", "name": "Druck fertig", "detail": "Wenn ein Druck fertig ist"} ] },
  "preview":  { "maxSegments": 300000 }
}
```

Werte sind Vorgaben des Servers; die Oberfläche hat keine eigene Kopie (Regel aus 2).

### 13.5 Speicher und Budgets (Pi 3, Ziel < 120 MB RSS)

| Wo | Grenze | Regel |
|---|---|---|
| `StateDirectory/library/` | 2 GB (`MAKERSLICE_LIBRARY_MB=2048`) | Dateien + Titelbilder; älteste zuerst löschen (15.2) |
| `CacheDirectory/img/` | 40 MB, 4000 Dateien | Bild-LRU auf der Platte, Index im Speicher (≤ 1 MB) |
| `CacheDirectory/preview/` | 64 MB fertige Vorschauen + 1 G-Code zur Zeit (≤ 512 MB, danach gelöscht) | LRU nach mtime |
| `CacheDirectory/import/`, `cloud/`, `uploads/` | vorübergehend, je Auftrag ein Ordner | beim Start und nach jedem Auftrag gelöscht |
| RAM je Bild/Antwort | ≤ 1,5 MB / ≤ 4 MB | nur gestreamt; nie Modell- oder G-Code-Dateien ganz im Speicher |
| Kindprozesse | Vorschau-Parser (19), STL→3MF (16.4), Bild verkleinern (18.3) | je einer gleichzeitig, eigener RSS-Wächter 64 MB (Parser, Bild) bzw. 96 MB (STL→3MF), Zeitlimit 10 min; laufen mit `Nice=5` des Dienstes (kleiner geht nicht: `SystemCallFilter=~@resources` sperrt `setpriority` – gewollt) |

Gestartet werden Kindprozesse mit `sys.executable -I -B -m makerslice_web.<teil>.<modul> …` (Argumente: Pfade,
keine Daten über die Kommandozeile).

### 13.6 Neue Einstellungen (`config.py`)

| Variable | Schalter | Vorgabe |
|---|---|---|
| `MAKERSLICE_LIBRARY_MB` | `--library-mb` | 2048 |
| `MAKERSLICE_VIEWER_LISTEN` | `--viewer-listen` | `127.0.0.1:8096` (nur Loopback; Tests 28096) |
| `MAKERSLICE_VIEWER_ORIGIN` | `--viewer-origin` | `https://netzpi.taild99820.ts.net:8443` |
| `MAKERSLICE_SPOOL_DIR` | `--spool-dir` | `/var/spool/netzpi-meldungen` |
| `MAKERSLICE_FUNNEL_STATE` | `--funnel-state` | `/run/makerslice-funnel/state` (vom Root-Helfer geschrieben, 17.4) |
| `MAKERSLICE_CLOUD_REPO` | `--cloud-repo` | `fxkoch/3D-PrinterApp` (Vorgabe beim ersten Einrichten) |
| – | `--test-endpoints <json>` | **nur mit `--dev-user`**: Basis-URLs für Fake-GitHub, Fake-MakerWorld, Fake-Printables, Fake-Bambu-API, Fake-PayPal (`paypal`, 27) (Tests), z. B. `{"github": "http://127.0.0.1:28700"}`; im Betrieb ohne Wirkung |

Abgeleitet: `library_dir = state_dir/library`, `live_dir = WEB_DIR/live`, `funnel_wanted = state_dir/funnel/wanted`.

### 13.7 Haken für die Teile (B0)

| Haken | Form | Wer nutzt ihn |
|---|---|---|
| `PrinterHub.observers` | Liste von `fn(rt: Runtime, event: str)`; `event` = `"status"` (nach jedem erfolgreichen Abruf, auch ohne Änderung), `"failed"` (nach einem fehlgeschlagenen), `"removed"`. Synchron im Abfrage-Takt aufgerufen; ein Beobachter darf nicht warten (Arbeit als Task) und eine Ausnahme darin wird geloggt, nicht weitergereicht | E, D, F |
| `Runtime.last_command` | `(command, time.time())` des letzten Befehls über den Hub, sonst `None` | E (eigene Pause ist nicht „unerwartet“) |
| `Runtime.offline_since` | Zeit des ersten fehlgeschlagenen Abrufs nach einem erfolgreichen, sonst `None` | E |
| `Runtime.was_active` | Zustand war beim letzten erfolgreichen Abruf `printing`/`paused` | E, D |
| `await PrinterHub.capture_picture(pid, timeout=12.0) -> bytes \| None` | weckt die Kamera (`Feed.touch()`), wartet auf ein Bild, gibt das neueste JPEG zurück | E (Bild zur Meldung) |
| `PrinterHub.watch_camera(pid) -> Feed \| None` | `Feed.touch()` und das Feed-Objekt (nur `picture()`, `frame_time`) | D (Zuschauer) |
| `await UploadManager.submit_local(printer_id, path, *, name, type, mode, plate=None, source_label)` | wie 7.3 ab „Inhalt prüfen“, aber die Quelle ist eine Datei auf dem Pi; der Manager legt einen **Hardlink** (sonst Kopie in 1-MB-Blöcken) in seinen Auftragsordner und löscht nie die Quelle. Gleiche Fehler wie 7.3 (`409 plate_required` mit `details.plates`, `422 wrong_printer_model` …) | B (Bibliothek → Drucker), C (Ergebnis → Drucker über die Bibliothek) |

## 14. Entdecken (MakerWorld und Printables)

### 14.1 Recherche (App-Code und echte Leseanfragen am 30.11.2026)

**So macht es die App:** `ModelSearch.swift` (`PrintablesClient`, `MakerWorld.searchPath/parseSearch`), `MakerWorld.swift`
(`designPath`, `downloadPath`, lenientes Parsen), `MakerWorldBrowser.swift` (alle MakerWorld-Aufrufe laufen per
`fetch()` **im angemeldeten WKWebView**, also mit den Cookies der Seite), `DiscoverView.swift` (Quelle Alle/MakerWorld/
Printables, Sortierung, Ergebnisse abwechselnd gemischt), `ModelDetailView.swift` (Printables: Dateien; MakerWorld:
Druckprofile = „instances“), `Portals.swift` (Portal-Liste), `PortalSession.swift` (Cookies 60 Tage aufheben).

**Ohne Browser geprüft** (normales HTTPS, `User-Agent: MakerSlice-Web/0.2`, keine Cookies):

| Anfrage | Ergebnis |
|---|---|
| `GET https://makerworld.com/api/v1/search-service/select/design2?keyword=cable%20holder&offset=0&limit=5` | **200** JSON `{total, hits: [Design]}` – kein Cloudflare-Hindernis, keine Anmeldung nötig |
| `GET https://makerworld.com/api/v1/search-service/select/design/nav?navKey=Trending&offset=0&limit=5` | **200** `{total, hits}` (leere Suche = „Trending“, wie die App) |
| Sortierung `&orderBy=downloadCount` / `&orderBy=likeCount` | wirkt (andere Reihenfolge) |
| Sortierung `&orderBy=createTime` (wie die App für „Neu“) | **ohne Wirkung** (gleiche Reihenfolge wie Relevanz; auch `publishTime`, `latest` probiert) → der Server sortiert die Seite zusätzlich selbst nach `createTime` absteigend |
| `GET https://makerworld.com/api/v1/design-service/design/1139210` | **200** (190 KB) mit `title`, `summary` (HTML), `license`, `licenseDescriptionInfo{title,content}`, `designCreator{name}`, `coverUrl`, `designExtension.design_pictures[{url}]`, `likeCount`, `downloadCount`, `paidSetting{isPaid}`, `defaultInstanceId`, `instances[]` |
| Profil (`instances[i]`) | `id` (= Download-ID), `title`, `isDefault`, `cover`, `pictures[]`, `prediction` (s), `weight` (g), `instanceFilaments[{type,color,usedG}]`, `needAms`, `extention.modelInfo.f3mf.size` (Bytes), `extention.modelInfo.plates[]` (Anzahl Platten), `extention.modelInfo.compatibility{devProductName: "A1"}` |
| `GET https://makerworld.com/api/v1/design-service/instance/1141263/f3mf?type=download` | **403** `{"code":1,"error":"Please log in to download models."}` – **Download braucht ein Bambu-Konto** (auch mit falschem `Authorization: Bearer` 403) |
| Bilder `https://makerworld.bblmw.com/…png` | 200, Original 1,46 MB; mit `?x-oss-process=image/resize,w_400` **9 KB webp** (`w_200` 4 KB, `w_800` 18 KB) |
| Printables GraphQL `POST https://api.printables.com/graphql/` `searchPrints2(query, limit, offset, ordering: best_match\|popular\|latest\|rating)` | **200**, alle vier Sortierungen und leere Suche (popular) gehen |
| Printables `print(id) { name summary description license{name abbreviation} user{publicUsername} images{filePath} likesCount downloadCount stls{id name fileSize} gcodes{id name fileSize} slas{…} otherFiles{…} }` | **200**; `stls` enthält auch `.3mf`/`.f3d` (nur `.stl .3mf .obj` sind druckbar), `gcodes` sind fertige G-Codes |
| `mutation getDownloadLink(id, printId, fileType: stl\|gcode, source: model_detail) { ok output { link ttl } }` | **200** ohne Konto, `link` = `https://files.printables.com/…` (ttl 86400) |
| Download dieses Links (kleines STL, 607 884 B) | **200** `binary/octet-stream`, `Content-Disposition: attachment; filename="…"`, Bytes = `fileSize` |
| Printables-Bilder `https://media.printables.com/<filePath>` | Original 2,4 MB; Vorschau `…/<ordner>/thumbs/inside/640x480/<endung>/<name>.webp` 20 KB, `1280x960` 56 KB |

Folgerung: **Suche und Details** beider Portale direkt vom Pi, ohne Anmeldung. **Printables-Downloads** ohne Konto.
**MakerWorld-Downloads** nur mit Bambu-Konto → Login nach `BambuCloud.kt` (15.6). Die Rohantworten der Recherche liegen
unter `/private/tmp/claude-501/-Users-Felix/1013002d-a58a-45c3-a817-a7f7aa554e15/scratchpad/web2/research/` (für
Test-Fixtures kürzen; keine Personendaten außer öffentlichen Autorennamen).

### 14.2 Endpunkte

| Methode und Pfad | Antwort |
|---|---|
| `GET /api/discover/search?q=<text>&source=all\|makerWorld\|printables&order=relevance\|popular\|newest\|rating&page=<0…>` | 200 `{"results": [SearchResult], "notes": ["MakerWorld: …"], "more": true}` |
| `GET /api/discover/models/makerWorld/{id}` (`^[0-9]{1,12}$`) | 200 `{"model": ModelDetail}` |
| `GET /api/discover/models/printables/{id}` (`^[0-9]{1,12}$`) | 200 `{"model": ModelDetail}` |
| `GET /api/img?src=<URL>&w=200\|400\|800` | Bild (14.4) |

Suche: `q` ≤ 100 Zeichen (getrimmt), je Quelle `pageSize` 30 Treffer ab `page × 30`; beide Quellen parallel, jede mit
eigenem Zeitlimit (15 s); fällt eine aus, kommt die andere trotzdem und `notes` nennt den Grund („MakerWorld: ‹Meldung›“,
Text aus `portal_failed`). Ergebnisse abwechselnd gemischt (MakerWorld, Printables, …) wie `DiscoverView.interleave`.
`more`: mindestens eine Quelle lieferte eine volle Seite. Leere Suche: MakerWorld „Trending“ (Sortierung egal),
Printables `popular`.

Abbildung der Sortierung: Printables `relevance → best_match` (leer: `popular`), `popular → popular`, `newest → latest`,
`rating → rating`. MakerWorld `relevance → ohne orderBy`, `popular → orderBy=downloadCount`, `newest → orderBy=createTime`
(+ eigene Sortierung, 14.1), `rating → orderBy=likeCount`.

Nur kostenlose Modelle: Printables ohne `price`/`premium`; MakerWorld ohne `is_point_redeemable == true` und ohne
`nsfw == true`; im Detail `paidSetting.isPaid == true` → `paid: true`, Profile nicht ladbar.

`SearchResult`:

```json
{ "source": "makerWorld", "id": "1139210", "title": "NEW A1 & A1 Mini Cable Spring (Holder)", "author": "HugoWhite",
  "image": "/api/img?src=https%3A%2F%2Fmakerworld.bblmw.com%2F…png&w=400", "likes": 4027, "downloads": 20446,
  "pageUrl": "https://makerworld.com/de/models/1139210" }
```

Printables: `pageUrl` = `https://www.printables.com/model/<id>-<slug>`, Bild aus `image.filePath` (`media.printables.com`).

`ModelDetail`:

```json
{ "source": "makerWorld", "id": "1139210", "title": "…", "author": "HugoWhite",
  "license": { "name": "Standard Digital File License", "text": "You shall not share, sub-license, sell …" },
  "description": "A1/A1 Mini Cable Spring Holder\n\nYour printer cable is dragging …",
  "images": [ "/api/img?src=…&w=800" ], "likes": 4027, "downloads": 20446, "pageUrl": "https://makerworld.com/de/models/1139210",
  "paid": false, "note": null,
  "profiles": [ { "id": "1141263", "title": "A1 & A1 Mini - 3 Sizes", "isDefault": false, "image": "/api/img?src=…&w=200",
                  "seconds": 6456, "plates": 3, "grams": 26.0, "materials": ["PLA #DDE5ED"], "printerName": "A1",
                  "size": 1145499, "needAms": false } ],
  "files": [] }
```

- `description`: Klartext aus dem HTML (`text.py`): Tags entfernt, `<p>`/`<br>`/`<h*>` → Zeilenumbrüche, `<li>` → „• “,
  Entitäten aufgelöst, Leerzeilen zusammengefasst, höchstens 6000 Zeichen. Die Oberfläche zeigt nur Text (`textContent`).
- `images`: höchstens 12 (MakerWorld `designExtension.design_pictures`, sonst `coverUrl`; Printables `images`).
- `license.text`: MakerWorld `licenseDescriptionInfo.content` (≤ 1500 Zeichen), Printables `null`; Name Printables
  `license.name` (z. B. „Creative Commons — Attribution — Share Alike“).
- Printables `files`: `[{ "id": "1760367", "name": "klamma-cable-clip-medium-ribbed.stl", "size": 607884, "format": "stl" | "3mf" | "obj" | "gcode", "fileType": "stl" | "gcode", "printable": true }]`
  aus `stls` (`fileType: "stl"`, nicht druckbare wie `.f3d` mit `printable: false` am Ende) und `gcodes`
  (`fileType: "gcode"`, `format: "gcode"`); `profiles: []`.
- MakerWorld `files: []`; `note` z. B. „Kostenpflichtig – nur auf MakerWorld erhältlich.“

### 14.3 Upstream-Aufrufe (für `discover/`)

| Zweck | Aufruf |
|---|---|
| MakerWorld Suche | `GET https://makerworld.com/api/v1/search-service/select/design2?keyword=<q>&offset=<o>&limit=30[&orderBy=…]`, `Accept: application/json` |
| MakerWorld leer | `GET https://makerworld.com/api/v1/search-service/select/design/nav?navKey=Trending&offset=<o>&limit=30` |
| MakerWorld Detail | `GET https://makerworld.com/api/v1/design-service/design/<id>` (Design oben oder unter `design`/`data`/`result`, lenient wie `MakerWorldDesign(any:)`) |
| Printables | `POST https://api.printables.com/graphql/` mit `{"query", "variables"}` wie in `ModelSearch.swift`, Detail-Abfrage wie 14.1 |

Lenient parsen wie die App (Zahlen als Zahl oder Text, fehlende Felder → `null`). Detailantworten 10 min im Speicher
(höchstens 20, nur die verkleinerte Form `ModelDetail`).

### 14.4 Bildproxy `GET /api/img`

- `src`: `https`-URL eines Bild-Hosts aus 13.3, sonst `404 not_found`. `w` ∈ {200, 400, 800} (sonst 400).
- Umbau auf kleine Bilder: MakerWorld → Query ersetzen durch `x-oss-process=image/resize,w_<w>`; Printables →
  `…/thumbs/inside/<640x480 (w ≤ 400) | 1280x960 (w = 800)>/<endung>/<name>.webp`.
- Antwort nur, wenn die Bytes ein JPEG, PNG, WebP oder GIF sind (Magic-Bytes) und ≤ 1,5 MB; `Content-Type` danach,
  `Cache-Control: private, max-age=86400`, `ETag`. Fehler des Hosts → `404 not_found` (die Oberfläche zeigt dann den
  Platzhalter).
- Cache: `CacheDirectory/img/<sha256(url_nach_umbau)[:2]>/<sha256>`; 40 MB / 4000 Dateien, LRU nach mtime (Treffer setzen
  die mtime höchstens einmal je Stunde neu), Index beim Start durch Einlesen des Ordners. Höchstens 4 Abrufe gleichzeitig,
  gleiche laufende Abrufe werden zusammengelegt.
- Die CSP des Hubs bleibt unverändert (`img-src 'self' blob: data:`): alle fremden Bilder kommen über `/api/img`.

### 14.5 Portale

`features.discover.portals` – genau die Liste aus `Portals.swift`, gruppiert:

```json
[ { "id": "maker", "title": "Von den Druckerherstellern",
    "items": [ { "name": "Anycubic Maker Online", "url": "https://www.makeronline.com/en/", "icon": "a.circle", "forModel": "kobraS1",
                 "note": "Die Modellbibliothek von Anycubic (auch in Slicer Next eingebaut). Kostenlose Modelle, passend für den Kobra S1." }, … ] },
  { "id": "popular", "title": "Beliebt", "items": [ … ] },
  { "id": "more", "title": "Weitere Quellen", "items": [ … ] } ]
```

`icon` ist der SF-Symbol-Name der App (die Oberfläche bildet ihn auf eigene Symbole ab, Unbekanntes → `globe`). Portale
öffnen im Browser (neuer Tab, `rel="noopener noreferrer"`); was man dort herunterlädt, landet auf dem iPhone und kommt über
„Datei hochladen“ in die Bibliothek (DESIGN 3.13).

## 15. Bibliothek und Import

### 15.1 Speicher

- Ordner `StateDirectory/library/` (0700): Dateien `<id>.<endung>` (0600), Titelbilder `<id>.cover` (0600,
  ≤ 300 KB, Variante `w=200` aus dem Bildproxy), Index `library.json` (0600, atomar, Format `{"version": 1, "items": [...]}`).
- IDs `^l[0-9a-f]{16}$`. Beim Start: Dateien ohne Index-Eintrag und Einträge ohne Datei werden aufgeräumt (Journal).

### 15.2 Platzgrenze (2 GB, älteste zuerst)

Vor jedem Speichern (Import, Hochladen, Cloud-Ergebnis) wird Platz gemacht: Solange belegt + neu > `maxBytes`, wird der
älteste Eintrag (`added`) gelöscht, der nicht `busy` ist. Reicht das nicht → `413 library_full` (Datei wird verworfen).
Jede automatische Löschung kommt ins Protokoll: „Bibliothek voll – gelöscht: ‹Name›“ (warning, Quelle „Bibliothek“).
Bei bekannter Größe (Import mit `size`, Hochladen mit `Content-Length`) wird vorher geprüft, sonst beim Schreiben.

### 15.3 `LibraryItem`

```json
{ "id": "l0123456789abcdef", "name": "KLAMMA - Locking Cable Clip", "fileName": "klamma-cable-clip-medium-ribbed.stl",
  "format": "stl", "kind": "model", "size": 607884, "added": 1764500000.0,
  "source": "printables", "sourceName": "Printables", "sourceId": "359285", "pageUrl": "https://www.printables.com/model/359285-klamma-locking-cable-clip",
  "author": "FH", "license": "CC-BY-SA", "cover": "/api/library/l0123456789abcdef/cover",
  "printerModel": null, "estimate": null, "plates": null, "projectFilaments": null, "parentId": null, "busy": null }
```

| Feld | Werte |
|---|---|
| `format` | `stl`, `obj`, `3mf`, `gcode` (`.gco`/`.g` → `gcode`) |
| `kind` | `model` (STL/OBJ), `project` (3MF ohne G-Code), `slicedProject` (3MF mit `Metadata/plate_<n>.gcode`), `gcode` |
| `source` / `sourceName` | `upload` „Hochgeladen“, `printables` „Printables“, `makerWorld` „MakerWorld“, `cloud` „OrcaSlicer (Cloud)“ |
| `printerModel` | G-Code / geslictes 3MF: `; printer_model` bzw. Modell der Platte (Text, z. B. „Snapmaker U1“) |
| `estimate` | `{"seconds": 3712, "grams": 12.4, "layers": 120}` aus dem G-Code-Kopf/-Ende oder `result.json` |
| `plates` | 3MF: `[Plate]` wie 7.4 (Vorschaubild `/api/library/<id>/plates/<n>.png`); Projekte ohne G-Code: `hasGcode: false`, Anzahl aus `Metadata/model_settings.config` |
| `projectFilaments` | 3MF-Projekt: `[{"type": "PLA", "color": "#DDE5ED"}]` aus `Metadata/project_settings.config` (`filament_type`, `filament_colour`), sonst `null` |
| `parentId` | Cloud-Ergebnis: ID des Modells, aus dem es geslict wurde |
| `busy` | `null` oder „Import“, „Slicen“, „Senden“ – solange belegt, nicht löschbar (`409 item_busy`) |

Name: Printables „‹Modelltitel›“ (bei mehreren Dateien „‹Modelltitel› – ‹Dateiname ohne Endung›“), MakerWorld
„‹Designtitel› – ‹Profiltitel›“ (wie die App), Hochladen: Dateiname ohne Endung, Cloud: „‹Modellname›_‹0.20›mm“. Höchstens
120 Zeichen; Steuerzeichen entfernt.

### 15.4 Endpunkte

| Methode und Pfad | Körper | Antwort |
|---|---|---|
| `GET /api/library` | – | 200 `{"items": [LibraryItem], "usedBytes": 123456789, "maxBytes": 2147483648}` – neueste zuerst |
| `GET /api/library/{id}` | – | 200 `{"item": LibraryItem}` |
| `PATCH /api/library/{id}` | `{"name": "…"}` (1–120 Zeichen) | 200 `{"item": LibraryItem}` |
| `DELETE /api/library/{id}` | – | 204 (`409 item_busy`) |
| `GET /api/library/{id}/file` | – | die Datei, `Content-Disposition: attachment; filename*=UTF-8''<fileName>` |
| `GET /api/library/{id}/cover` | – | Bild (Typ nach Magic-Bytes), 404 ohne |
| `GET /api/library/{id}/plates/{n}.png` | – | `image/png` aus dem 3MF |
| `POST /api/library/upload?name=<Dateiname>&encoding=gzip\|identity[&size=<entpackte Bytes>]` | Bytes wie 7.3 | 201 `{"item": LibraryItem}` |
| `POST /api/library/import` | 15.5 | 202 `{"job": ImportJob}` |
| `GET /api/library/imports` | – | 200 `{"jobs": [ImportJob]}` (laufende + letzte 10, 1 h) |
| `GET /api/library/imports/{id}` / `DELETE …` | – | 200 `{"job": ImportJob}` / bricht ab |
| `POST /api/library/{id}/check` | `{"printerId", "mode", "plate"}` | wie 7.2 (Größe, Modell, Drucker frei) |
| `POST /api/library/{id}/send` | `{"printerId", "mode": "print"\|"upload", "plate": n\|null, "confirm": true}` | 201 `{"job": UploadJob}` über `submit_local` (13.7); nur `kind` `gcode`/`slicedProject` (sonst `415 not_gcode` „„‹Name›“ ist noch nicht geslict. Bitte erst slicen.“) |

Hochladen vom iPhone: Endung aus `features.library.extensions` (sonst `415 not_gcode` mit „„‹Name›“ ist kein Modell.
Erlaubt sind STL, 3MF, OBJ und G-Code.“). Packung, Blockgrößen, gzip-Grenzen und Fehlertexte wie 7.3; STL/OBJ/G-Code
packt der Browser mit gzip, 3MF geht `identity`. Der Server prüft: STL (binär: 84 + 50·n Bytes; ASCII: beginnt mit
`solid`), OBJ (Text mit `v `/`f `-Zeilen in den ersten 64 KB), 3MF (ZIP mit `3D/3dmodel.model`), G-Code (wie 7.1 Nr. 3).
Dateiname wie 7.6 bereinigt; IDs, nicht Namen, auf der Platte.

### 15.5 Import (`ImportJob`)

`POST /api/library/import`:

```json
{ "source": "printables", "modelId": "359285", "fileId": "1760367", "fileType": "stl" }
{ "source": "makerWorld", "designId": "1139210", "profileId": "1141263" }
```

Der Server liest das Modell erneut (14.3) und nimmt Titel, Autor, Lizenz, Bild und Dateiname **von dort**, nicht vom
Browser; die Datei muss zum Modell gehören, sonst `404 not_found`. Höchstens 2 Importe gleichzeitig (sonst `409
upload_running` „Es laufen schon zwei Importe. Bitte warten.“). MakerWorld ohne Konto → `409 login_required` (vor dem
Auftrag).

```json
{ "id": "i0123456789abcdef", "source": "printables", "title": "KLAMMA - Locking Cable Clip", "fileName": "klamma-cable-clip-medium-ribbed.stl",
  "state": "downloading", "bytesTotal": 607884, "bytesDone": 303942, "progress": 0.5,
  "text": "Lade von Printables … 50 % · 0,3 von 0,6 MB", "error": null, "itemId": null, "createdAt": 1764500000.0, "finishedAt": null }
```

`state`: `queued` „Wartet …“ → `linking` „Download-Link holen …“ → `downloading` „Lade von ‹Quelle› … ‹n› % · ‹a› von ‹b›“
→ `saving` „Wird geprüft und gespeichert …“ → `done` „In der Bibliothek: ‹Name›“ (`itemId` gesetzt) | `failed` (Meldung) |
`cancelled` „Import abgebrochen.“. Protokoll: „Importiert: ‹Name›“ (info, Quelle „Bibliothek“) bzw. „Import fehlgeschlagen:
‹Meldung›“ (warning).

Ablauf Printables: `getDownloadLink` → Link (nur Host `files.printables.com`) → Download. MakerWorld: 15.6.

### 15.6 MakerWorld-Download und Bambu-Konto

**Download** (wie `MakerWorldBrowser.download`, aber mit dem Token statt Browser-Cookies):

1. `GET https://makerworld.com/api/v1/design-service/instance/<profileId>/f3mf?type=download` mit
   `Authorization: Bearer <token>`, `Cookie: token=<token>` (die MakerWorld-Seite trägt denselben Bambu-Token als Cookie
   `token`), `Accept: application/json`, ohne Weiterleitungen.
2. Antwort JSON (`data` oder oben): `url` oder `downloadUrl` (signierter Link), `name` (Dateiname) – wie
   `MakerWorldDownload(json:)`. 401 → Konto als abgelaufen markieren und `409 login_required`; 403 mit „log in“ ebenso;
   sonst `502 portal_failed`.
3. Signierten Link laden **ohne** Token (13.3). Dateiname: `name`, sonst „‹Design› – ‹Profil›.3mf“; immer Endung `.3mf`.

Ungeprüft bis zur ersten echten Anmeldung (es gibt keine Testzugangsdaten): welche der beiden Kopfzeilen MakerWorld
annimmt und auf welchem Host der signierte Link liegt. Darum beide Kopfzeilen, und das Journal nennt bei Fehlern den
HTTP-Code und den Link-Host.

**Login** – Port von `android/…/printer/BambuCloud.kt` (nur Region „Weltweit“, `https://api.bambulab.com`):

| Schritt | Upstream |
|---|---|
| Passwort | `POST /v1/user-service/user/login` `{"account": email, "password": pw}` → `accessToken` (+ `expiresIn`, Vorgabe 7 776 000 s) oder `loginType: "verifyCode"` (Code per E-Mail nötig) oder `loginType: "tfa"` + `tfaKey` |
| Code anfordern | `POST /v1/user-service/user/sendemail/code` `{"email", "type": "codeLogin"}` (auch für Konten ohne Passwort: Google/Apple) |
| Code | `POST /v1/user-service/user/login` `{"account": email, "code": code}` |
| 2FA | `POST https://bambulab.com/api/sign-in/tfa` `{"tfaKey", "tfaCode"}` → Token aus `Set-Cookie: token=…` |
| Prüfen | `GET /v1/design-user-service/my/preference` mit `Authorization: Bearer` → `uid` |

Gespeichert: `vault` `bambu-account.json` `{"email", "token", "uid", "expiresAt", "region": "global"}` (0600). Der Token
geht **nie** an den Browser und nie ins Journal; `tfaKey` bleibt im Speicher des Servers (10 min) hinter einer
`loginId` (`^t[0-9a-f]{16}$`). Höchstens 5 Login-Versuche je 15 min (`429 rate_limited`).

| Methode und Pfad | Körper | Antwort |
|---|---|---|
| `GET /api/makerworld/account` | – | 200 `{"signedIn": true, "email": "f…@example.org", "expiresAt": 1772000000, "expired": false}` (`email` gekürzt: erster Buchstabe + „…@“ + Domain) |
| `POST /api/makerworld/login` | `{"email", "password"}` | 200 `{"step": "done", "account": …}` \| `{"step": "emailCode"}` \| `{"step": "tfa", "loginId": "t…"}` |
| `POST /api/makerworld/login/code` | `{"email"}` | 200 `{"ok": true}` (Code verschickt) |
| `POST /api/makerworld/login/verify` | `{"email", "code"}` oder `{"loginId", "code"}` | 200 `{"step": "done", "account": …}` |
| `DELETE /api/makerworld/account` | – | 204 (Token gelöscht) |

Fehler: `400 invalid` (Feld `email`/`password`/`code`), `502 bambu_rejected` (Texte 1.2). Tests nur gegen den
Bambu-Simulator mit `--cloud` (`test@makerslice.invalid` / `geheim`, `code@makerslice.invalid` → Code `123456`) über
`--test-endpoints`; **keine Anmeldung mit echten Zugangsdaten**.

## 16. Slicen in der Cloud (echter OrcaSlicer)

### 16.1 So macht es die App (Recherche)

| Stück | Datei |
|---|---|
| Hochladen, Starten, Warten, Ergebnis | `Packages/MakerSliceCore/Sources/PrinterKit/CloudSlicer.swift` (`CloudSliceClient.verify/slice/ensureJobsBranch/commit/dispatch/findRun/raw`) |
| Auftrag (job.json + model.3mf) | `Packages/MakerSliceCore/Sources/SliceKit/Cloud/OrcaJob.swift`, `SliceKit/IO/ThreeMFWriter.swift` |
| Aufruf in der App | `App/MakerSlice/Model/PrintProject.swift` `sliceInCloud(plate:)` (Fortschrittstext „‹Phase› ‹n› s“, Balken `min(0.95, 0.05 + s/300)`); Bambu-Drucker immer lokal |
| Einstellungen | `App/MakerSlice/Model/CloudStore.swift` (Repository, Branch in UserDefaults, Token im Schlüsselbund), `Views/Settings/CloudSetupView.swift` („Profi-Slicing“) |
| Auswahl in der App | `Views/Prepare/PrepareView.swift` (Picker „iPhone“ / „OrcaSlicer (Cloud)“, nur wenn eingerichtet und kein Bambu) |
| Läufer | `.github/workflows/cloud-slice.yml` (`run-name: "Cloud slice <job_id>"`), `tools/cloudslice/orca_slice.py` (Profile flach machen, Filament-Preset nach Typ suchen, `--arrange 1` bei `"arrange": true`), `validate_gcode.py` |

Ergebnis liegt danach auf dem Branch `slice-jobs` unter `jobs/<id>/` (`result.gcode`, `result.json`, `orca.log`;
`model.3mf` wird dort entfernt) und als Artefakt `result-<id>`. Aufträge älter als 3 Tage löscht der Workflow selbst.
Profile gibt es nur für `snapmakerU1` und `kobraS1`.

### 16.2 Konfiguration

Gespeichert: `cloud.json` (0600: `repository`, `branch`, zuletzt gelesenes Ablaufdatum, letzte Prüfung) und das Token in
`vault` `github-token` (0600). Vorgabe beim ersten Aufruf: `repository = MAKERSLICE_CLOUD_REPO`, `branch = ""` (= Standard-
Branch des Repositorys).

`CloudConfig`:

```json
{ "repository": "fxkoch/3D-PrinterApp", "branch": "", "tokenSet": true, "configured": true,
  "tokenExpiresAt": 1798675200, "tokenDaysLeft": 31, "tokenWarning": null,
  "repoPrivate": false, "workflowBranch": "main",
  "check": { "ok": true, "at": 1764500000.0, "message": "Bereit – Workflow gefunden (Branch „main“)." } }
```

| Methode und Pfad | Körper | Antwort |
|---|---|---|
| `GET /api/cloud` | – | 200 `CloudConfig` (nie das Token) |
| `PUT /api/cloud` | `{"repository": "owner/name", "branch": "", "token": "…"}` – `token` fehlt → behalten, `null` → löschen, Text → setzen (≤ 255 Zeichen, `^[A-Za-z0-9_]+$`) | 200 `CloudConfig` |
| `POST /api/cloud/check` | – | 200 `CloudConfig` mit `check` (auch bei Fehler: `ok: false`, `message` = Fehlertext 1.2) |

- `repository` `^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$`, `branch` leer oder `^[A-Za-z0-9._/-]{1,100}$` (kein `..`).
- **Ablaufdatum**: Kopf `github-authentication-token-expiration` jeder GitHub-Antwort (Format „2026-12-31 00:00:00 UTC“,
  auch mit `±hhmm`). Fehlt er bei gesetztem Token: `tokenExpiresAt: null` und `tokenWarning` „Dieser Token läuft nie ab.
  Empfohlen ist ein Token mit Ablaufdatum (z. B. 90 Tage).“ Noch ≤ 14 Tage: „Der GitHub-Token läuft am ‹31.12.26› ab
  (noch ‹n› Tage). Bitte rechtzeitig einen neuen eintragen.“; abgelaufen: „Der GitHub-Token ist am ‹31.12.26›
  abgelaufen. Bitte einen neuen eintragen.“ Bei ≤ 7 Tagen einmal am Tag ein Protokolleintrag (warning, Quelle „Cloud“).
- `repoPrivate` aus `GET /repos/{repo}` `private` (`null` bis zur ersten Prüfung).
- Token nie im Journal, nie in Fehlermeldungen, nie in Ausnahmen (Kopfzeilen nicht loggen).

### 16.3 Auftrag (`POST /api/slice`)

```json
{ "itemId": "l0123456789abcdef", "printerModel": "snapmakerU1", "printerId": "6C1F…", "plate": 1,
  "quality": "standard", "wallLoops": 2, "infillDensity": 15, "infillPattern": "grid",
  "support": "off", "brim": false, "plateType": "Textured PEI Plate", "arrange": null,
  "head": 0, "filaments": [ {"type": "PLA", "color": "#FF6A13"}, null, null, null ] }
```

- `itemId`: `kind` `model` oder `project` (sonst `409 unsupported` „Das ist schon G-Code – direkt senden.“). Größe ≤
  `maxModelBytes` (75 MB; GitHub nimmt Blobs bis 100 MB, base64 macht ein Drittel mehr) sonst `413 too_large`.
- `printerModel` ∈ `features.cloud.printers` (sonst `409 unsupported_printer`). `printerId` optional (für „Drucken“ danach
  und die eingelegten Filamente).
- `filaments[k]` = Kopf bzw. ACE-Fach k (0-basiert), `null` = nicht genutzt. Gebraucht werden: STL/OBJ die Einträge
  `0…head`; 3MF-Projekt die ersten `len(projectFilaments)` (mehr als 4 → `422 too_many_filaments`). Fehlende gebrauchte
  Einträge → `400 invalid` (`field: "filaments"`). `type` aus `features.cloud.materials`, `color` `#RRGGBB`.
- `placement` (optional, nur STL/OBJ): `{"objects": [{"itemId", "matrix": [9 Zahlen, zeilenweise – Drehung, Kippen,
  Größe], "x", "y"}]}` – bis 24 Objekte aus der Bibliothek (STL/OBJ), Mitte jedes Objekts auf dem Bett in mm. Der Pi baut
  daraus ein 3MF (`mesh3mf`, jedes Objekt mit eingerechneter Matrix, Unterseite auf z = 0) und slict ohne Anordnen
  (`keepPositions` → `--arrange 0`). Ungültig → `400 invalid` (`field: "placement"`), zusammen über 75 MB → `413 too_large`.
- `options` (optional): Experten-Werte `{Orca-Schlüssel: Text}` aus `static/data/slicer-options.json` (erzeugt aus dem
  Katalog der App, `tools/settings/build_web_catalog.py`). Schlüssel muss es für `printerModel` geben, Wert passend zur
  Art (`bool` 0/1, `choice`, Zahl im Bereich, Prozent); die Schlüssel der eigenen Bedienelemente (`nativeKeys` in
  `features.cloud`) sind ausgeschlossen. Sonst `400 invalid` mit `field: "options.‹Schlüssel›"`. Die Werte gelten zuletzt,
  also auch vor den automatischen Material-Tipps.
- `head` (nur STL/OBJ): welcher Kopf/Fach druckt das Modell. `plate` (nur 3MF): Platte, Vorgabe 1. `arrange`: STL/OBJ
  immer `true`; 3MF Vorgabe `false`.
- Nur ein Auftrag zur Zeit (`409 slice_running`); nicht eingerichtet → `409 not_configured`.

Abbildung auf `job.json` (Format von `OrcaJob.swift`, nur die gewählten Werte; alles andere kommt aus den offiziellen
Profilen „0.20 Standard @Snapmaker U1 (0.4 nozzle)“ bzw. „0.20mm Standard @Anycubic Kobra S1 0.4 nozzle“):

```json
{ "printer": "snapmakerU1", "name": "KLAMMA", "model": "model.stl", "plate": 1, "arrange": true,
  "process": { "layer_height": "0.2", "initial_layer_print_height": "0.25", "top_shell_layers": "5", "bottom_shell_layers": "3",
               "wall_loops": "2", "sparse_infill_density": "15%", "sparse_infill_pattern": "grid",
               "enable_support": "0", "support_on_build_plate_only": "0",
               "brim_type": "no_brim", "brim_width": "0", "curr_bed_type": "Textured PEI Plate" },
  "machine": {},
  "filaments": [ { "preset": "", "type": "PLA", "overrides": { "filament_type": "PLA", "filament_colour": "#FF6A13" } } ] }
```

| Eingabe | Orca-Schlüssel (Regeln aus `PrintSettings.apply(_:)`, `OrcaJob.processOverrides`) |
|---|---|
| `quality` | `layer_height` 0.28/0.2/0.12; `initial_layer_print_height` U1: 0.25 (Fein: 0.2), Kobra S1: 0.2; `top_shell_layers` = ⌈1/h⌉, `bottom_shell_layers` = ⌈0.6/h⌉ |
| `wallLoops` | `wall_loops` |
| `infillDensity` | `sparse_infill_density` „15%“ |
| `infillPattern` | `sparse_infill_pattern`: lines → `line`, sonst gleich |
| `support` | `enable_support` 0/1; an: `support_type` „normal(auto)“; `support_on_build_plate_only` 1 nur bei `buildPlateOnly` |
| `brim` | `brim_type` „outer_only“ + `brim_width` „5“ bzw. „no_brim“ + „0“ |
| `plateType` | `curr_bed_type` |
| `filaments[k]` | `{"preset": "", "type": T, "overrides": {"filament_type": T, "filament_colour": C}}` – das passende Preset des Druckers sucht `orca_slice.py` (`find_filament`) |

Zahlen wie `OrcaJob.num` (höchstens 3 Nachkommastellen, ohne Nullen am Ende). `name` = Name des Eintrags.

**Modelldatei** im Auftrag (die App schickt immer ein selbst geschriebenes 3MF mit platzierten Objekten; der Pi hat keinen
Slicer zum Anordnen und macht es so):

| Eingang | `model` | Inhalt |
|---|---|---|
| STL/OBJ, `head == 0` | `model.stl` / `model.obj` | Datei unverändert, `arrange: true` (Orca legt das Modell auf die Platte) |
| STL/OBJ, `head > 0` | `model.3mf` | `cloud/mesh3mf.py` (Kindprozess) schreibt ein 3MF wie `ThreeMFWriter.swift`: ein Objekt, Punkte zusammengelegt (gleiche Koordinaten = ein Punkt), Mitte des Bauraums, Unterseite auf z = 0, `Metadata/model_settings.config` mit `<metadata key="extruder" value="head+1"/>`, eine Platte; `arrange: true`. Eingabe ≤ 50 MB, sonst `413 too_large` „Für einen anderen Druckkopf als Kopf 1 darf das Modell höchstens 50 MB groß sein.“ |
| 3MF-Projekt | `model.3mf` | unverändert; `plate` und `arrange` wie gewählt |

(`orca_slice.py` nimmt `model.stl`/`.obj` direkt; der Workflow löscht nach dem Lauf nur `model.3mf` – eine STL bleibt bis
zur Drei-Tage-Bereinigung im Branch.)

Auftrags-ID wie `OrcaJob.init`: `‹yyyyMMdd-HHmmss UTC›-‹slug›-‹6 hex›`, `slug` = Name klein, alles außer ASCII-Buchstaben/
Ziffern → „-“, mehrfache „-“ zusammengefasst, ≤ 24 Zeichen, leer → „job“. Pfadmuster `^[0-9]{8}-[0-9]{6}-[a-z0-9-]{1,24}-[0-9a-f]{6}$`.

### 16.4 Ablauf auf GitHub (`cloud/github.py`, wie `CloudSliceClient`)

Kopfzeilen jeder Anfrage: `Authorization: Bearer <token>`, `Accept: application/vnd.github+json`,
`X-GitHub-Api-Version: 2022-11-28`, `User-Agent: MakerSlice-Web/0.2`. Basis `https://api.github.com/`.

| Schritt | Aufrufe |
|---|---|
| 1 Prüfen | `GET repos/{repo}` → `default_branch`, `private`, Ablauf-Kopf; Branch = `branch` oder `default_branch`; `GET repos/{repo}/contents/.github/workflows/cloud-slice.yml?ref={branch}` (404 → `workflow_missing`) |
| 2 Jobs-Branch | `GET repos/{repo}/git/ref/heads/slice-jobs`; 404 → `GET …/git/ref/heads/{branch}` und `POST repos/{repo}/git/refs {"ref": "refs/heads/slice-jobs", "sha": …}` |
| 3 Blobs | je Datei `POST repos/{repo}/git/blobs {"content": <base64>, "encoding": "base64"}` – Körper **gestreamt** (JSON-Anfang, base64 in Blöcken zu 48 KB Rohdaten, JSON-Ende; `Content-Length` vorab berechnet), nie die ganze Datei im RAM |
| 4 Commit | `GET …/git/ref/heads/slice-jobs` → `GET repos/{repo}/git/commits/{head}` (`tree.sha`) → `POST …/git/trees {"base_tree", "tree": [{"path": "jobs/<id>/job.json", "mode": "100644", "type": "blob", "sha"}, {"path": "jobs/<id>/<model>", …}]}` → `POST …/git/commits {"message": "Cloud slice job <id>", "tree", "parents": [head]}` → `PATCH …/git/refs/heads/slice-jobs {"sha", "force": false}`; bei 422 bis zu 4 Versuche ab „GET ref“ |
| 5 Start | `POST repos/{repo}/actions/workflows/cloud-slice.yml/dispatches {"ref": branch, "inputs": {"job_id": id}}` (204; 404 → `workflow_missing`) |
| 6 Warten | alle 8 s `GET repos/{repo}/actions/workflows/cloud-slice.yml/runs?event=workflow_dispatch&per_page=30`; Lauf = erster, dessen `display_title` (sonst `name`) die ID enthält; `status` `queued`/`in_progress`/`completed`; `html_url` = `runUrl`; Zeitlimit 1800 s → `504 timeout` |
| 7 Ergebnis | bei `completed`: `GET repos/{repo}/contents/jobs/{id}/result.json?ref=slice-jobs` mit `Accept: application/vnd.github.raw`; Erfolg nur bei `conclusion == "success"` **und** `ok == true`, sonst `cloud_failed` mit `error` + Lauf-URL; dann `…/result.gcode?ref=slice-jobs` (raw) gestreamt nach `CacheDirectory/cloud/<id>/` |
| 7b Ersatzweg | `result.gcode` nicht lesbar (404 oder > 100 MB): `GET repos/{repo}/actions/runs/{run_id}/artifacts` → Artefakt `result-<id>` → `archive_download_url` (302; der Weiterleitung **ohne** Authorization folgen) → ZIP auf die Platte → `result.gcode`/`result.json` daraus gestreamt |
| 8 Ablegen | G-Code prüfen (7.1 Nr. 3), als `LibraryItem` (`source: cloud`, `kind: gcode`, `parentId`, `estimate`) speichern (15.2) |

Fehler: 401/403 → `502 cloud_denied`; 404 Repository → `502 cloud_failed` „Nicht gefunden auf GitHub: ‹Pfad›“; sonst
„GitHub-Fehler ‹code›: ‹message›“. Abbrechen (`DELETE`) hört nur auf zu warten – der Lauf auf GitHub endet von selbst
(die App bricht auch keine Läufe ab).

`result.json` (von `orca_slice.py`): `ok`, `returncode`, `presets {machine, process, filaments[]}`, `warnings[]` (≤ 20),
`error`, `bytes`, `seconds`, `filament_g` (Text „12.34, 0.00“ → Summe = `grams`), `filament_mm`, `layers`,
`printer_model`, `filament_type`.

### 16.5 `SliceJob` und Endpunkte

```json
{ "id": "20261130-142501-klamma-a1b2c3", "itemId": "l0123456789abcdef", "name": "KLAMMA", "printerModel": "snapmakerU1",
  "printerId": "6C1F…", "state": "slicing", "text": "OrcaSlicer rechnet … 74 s", "elapsed": 74, "progress": 0.30,
  "settingsText": "0,20 mm · 2 Wände · 15 % Gitter · Stützen aus · ohne Brim",
  "runUrl": "https://github.com/fxkoch/3D-PrinterApp/actions/runs/123", "result": null, "error": null,
  "createdAt": 1764500000.0, "finishedAt": null }
```

- `state`/`text`: `preparing` „Cloud-Auftrag vorbereiten …“ → `uploading` „Modell wird hochgeladen …“ → `queued` „Warte auf
  GitHub-Rechner …“ → `slicing` „OrcaSlicer rechnet …“ → `downloading` „G-Code wird geladen …“ (jeweils + „ ‹n› s“) →
  `done` „Fertig geslict.“ | `failed` (Meldung) | `cancelled` „Slicen abgebrochen.“
- `progress` = `min(0.95, 0.05 + elapsed/300)` bis `done` (1.0), wie die App (GitHub meldet keinen Prozentwert).
- `result`: `{"itemId": "l…", "fileName": "KLAMMA_0.20mm.gcode", "seconds": 3712, "grams": 12.4, "layers": 120, "bytes": 1234567, "warnings": [], "cost": 0.25, "printCost": PrintCost}`
  (`cost` = nur Material, `printCost` mit Strom, je Teil und Kalkulation, 5.6; ohne Hub `null`).
- Protokoll: „In der Cloud geslict: ‹Name› (‹1 h 5 min›, ‹12 g›)“ (info, Quelle „Cloud“) bzw. „Cloud-Slicen fehlgeschlagen:
  ‹Meldung›“ (warning). Nach einem Neustart des Dienstes wird ein laufender Auftrag nicht fortgesetzt (`failed` „Der Dienst
  wurde neu gestartet. Bitte erneut slicen.“).

| Methode und Pfad | Antwort |
|---|---|
| `POST /api/slice` | 201 `{"job": SliceJob}` |
| `GET /api/slice/jobs` | 200 `{"jobs": [SliceJob]}` (laufender + letzte 10, 1 h) |
| `GET /api/slice/jobs/{id}` | 200 `{"job": SliceJob}` |
| `DELETE /api/slice/jobs/{id}` | 200 `{"job": SliceJob}` (`cancelled`) |

Danach senden: `POST /api/library/{result.itemId}/send` (15.4) – Modellprüfung wie 7.5, LAN-Strecke ohne gzip.

**Test auf GitHub**: höchstens **ein** echter Auftrag (20-mm-Würfel für den U1) auf `fxkoch/3D-PrinterApp` mit dem Token
aus `gh auth token` (nur für diesen Test, nie auf dem Pi oder in Dateien gespeichert); alles andere gegen einen
Fake-GitHub über `--test-endpoints`.

### 16.7 Mac als lokaler Slicer (`cloud/worker.py`, seit 2026-12-13)

Der Mac des Besitzers (immer an) hat OrcaSlicer 2.5.3 – derselbe Slicer wie auf GitHub, aber ohne Warteschlange,
Hochladen und Runner-Start (volle Platte ~3 min statt 10–15). `tools/cloudslice/mac_worker.py` läuft dort als
LaunchAgent, baut einen SSH-Tunnel zu `127.0.0.1:8095` auf netzpi und fragt als Besitzer (dieselben Kopfzeilen wie
`tailscale serve`) nach Arbeit – kein Port, kein Geheimnis, kein Tailscale auf dem Mac nötig.

- **Online** = Abfrage innerhalb der letzten 45 s. Dann geht ein Auftrag an den Mac (`SliceJob.where = "mac"`), sonst an
  GitHub. Holt der Mac ihn nicht binnen 30 s ab oder meldet er sich 120 s nicht, übernimmt GitHub (Protokolleintrag).
  Ein Slicer-Fehler des Macs (`ok: false`) ist ein echter Fehler – GitHub hätte dasselbe Orca.
- Dateien in beide Richtungen als Strom (Speichergrenze des Dienstes).

| Endpunkt (nur Besitzer) | Antwort |
|---|---|
| `GET /api/slice/worker` | `{"worker": {online, lastSeen, name, orca, busy, jobsDone}}` |
| `GET /api/slice/worker/next?wait=20&name=…&orca=…` | 200 `{"job": {id, files: ["job.json", "model.3mf"]}}` oder 204 nach `wait` s (≤ 25) |
| `GET /api/slice/worker/{id}/files/{name}` | die Datei (job.json = Manifest wie 16.4, Modell) |
| `POST /api/slice/worker/{id}/beat` | `{"ok": true}` – 404 = Auftrag aufgegeben (abgebrochen, Zeit um): Orca beenden |
| `PUT /api/slice/worker/{id}/result.gcode` | G-Code als Body (≤ 1 GB) |
| `POST /api/slice/worker/{id}/done` | Body = `result.json` von `orca_slice.py` (`ok`, `error`, `seconds`, `filament_g`, `layers`, `warnings`); `retry: true` = Orca auf dem Mac abgestürzt → GitHub |
| `POST /api/slice/worker/hello` | `{name, orca, templates: [{id, title, capacity, maxLen, hint}]}` – beim Start und alle 5 min |

### 16.8 Platte mit Namen (`POST /api/names-plate`, seit 2026-12-13)

Eine Namensliste → eine volle Platte, jedes Teil mit seinem Namen (graviert). Die Vorlagen (OpenSCAD + feste Teile +
Slice-Einstellungen) liegen **nur auf dem Mac** (`…/slice-worker/templates/<id>/template.json`, siehe
`tools/cloudslice/name_plate.py`) – das Repository ist öffentlich, die Giveaway-Motive nicht. Nur wenn der Mac online
ist und Vorlagen gemeldet hat (`/api/cloud` → `worker.templates`).

- Body `{template, names: ["Lena", "Dr. Anna|Schmidt"]}` („|“ = zweite Zeile). Prüfung: 1…`capacity` Namen, je
  ≤ `maxLen` Zeichen, nur Buchstaben, Ziffern, Leerzeichen und `. , ' & + ( ) - |`. 202 `{"job": {id, state: running, …}}`.
- Der Mac (Auftrag `kind: "names"`, Datei `names.json`) rendert je Name nur den Schriftzug als **negatives Teil**
  (Orca zieht ihn ab – 60 Namen in Sekunden statt ~12 min), legt das 3MF in die Bibliothek und startet `POST /api/slice`
  mit den Einstellungen der Vorlage; der Slice-Auftrag kommt wieder zum Mac. Objektnamen = Namen (Live: „druckt Lena“).
- `GET /api/names-plate/{id}` → `{"job": {state: running|done|failed, text, itemId (3MF), sliceJobId}}`.

## 17. Livestream teilen

### 17.1 Freigabe (`Share`)

- Gilt für **einen Druck**: angelegt nur, während der Drucker `printing`/`paused` meldet (sonst `409 share_unavailable`).
  Gebunden an Drucker-ID + `fileName` (+ `taskId`, wenn gemeldet). Je Druck höchstens eine aktive Freigabe (erneutes
  Anlegen gibt die bestehende zurück, 200).
- Token `secrets.token_urlsafe(24)` (192 bit, 32 Zeichen `[A-Za-z0-9_-]`), interne ID `^s[0-9a-f]{16}$`.
- Zustände: `active` → `ended` (Druck beendet: complete/cancelled/error oder `isIdle`; `endedAt` gesetzt, noch
  erreichbar bis `expiresAt = endedAt + 3600`) → `expired`; jederzeit `revoked`. Startet auf dem Drucker ein **anderer**
  Druck, endet die Freigabe sofort (`expired`). Spätestens 48 h nach dem Anlegen `expired`.
- Gespeichert in `shares.json` (0600, atomar) – überlebt Neustarts. `expired`/`revoked` werden nach 24 h ganz gelöscht.
  Token tauchen nie im Journal auf (Journal: interne ID).

```json
{ "id": "s0123456789abcdef", "printerId": "6C1F…", "printerName": "Snapmaker U1", "title": "Halter",
  "fileName": "Halter.gcode", "state": "active", "createdAt": 1764500000.0, "endedAt": null, "expiresAt": null,
  "revokedAt": null, "viewers": 1, "url": "https://netzpi.taild99820.ts.net:8443/live/Xq…32 Zeichen…/",
  "text": "Öffentlich erreichbar · 1 Zuschauer" }
```

`url` nur, solange die Freigabe gilt **und** der Funnel bestätigt an ist (17.4), sonst `null`. `text`: „Öffentliche
Adresse wird eingeschaltet …“, „Öffentlich erreichbar · ‹n› Zuschauer“ („… · niemand schaut zu“ bei 0), „Druck beendet –
der Link gilt noch bis ‹15:42›.“, „Beendet.“, „Abgelaufen.“, „Funnel-Fehler: ‹message›“.

### 17.2 Endpunkte im Hub (nur Tailnet)

| Methode und Pfad | Körper | Antwort |
|---|---|---|
| `GET /api/shares` | – | 200 `{"shares": [Share], "funnel": FunnelState}` |
| `POST /api/printers/{id}/share` | `{"title": "…"}` (optional, 1–80 Zeichen; Vorgabe: Dateiname des Drucks ohne Pfad und ohne `.gcode`/`.gcode.3mf`) | 201 `{"share": Share}` (200 bei bestehender) |
| `PATCH /api/shares/{sid}` | `{"title": "…"}` | 200 `{"share": Share}` |
| `DELETE /api/shares/{sid}` | – | 200 `{"share": Share}` (`revoked`) |

Protokoll: „Livestream geteilt: ‹Titel›“ (info, Quelle ‹Drucker›), „Livestream beendet: ‹Titel›“, „Livestream
abgelaufen: ‹Titel›“.

### 17.3 Zuschauer-Listener `127.0.0.1:8096`

Eigene `aiohttp.web.Application` im selben Prozess (eigener `AppRunner`/`TCPSite`, gestartet im `service()` von D) mit
**eigenen** Middlewares und Routen. Keine Route, kein Proxy, keine statische Datei und keine Fehlerseite des Hubs. Der
Listener bekommt nur ein schmales Leseobjekt (`LiveSource`: Freigabe zu Token, Momentaufnahme des Status, `watch_camera`,
Pfad der Vorschau) – keinen Zugriff auf Druckerliste, Adressen, Dateilisten, Protokoll oder API.

| Pfad (nur `GET`, `HEAD`) | Antwort |
|---|---|
| `/live/<token>/` | Seite aus `web/live/index.html` (Titel HTML-maskiert eingesetzt) |
| `/live/<token>/live.js`, `/live/<token>/live.css`, `/live/<token>/preview3d.js`, `/live/<token>/three.module.min.js` | feste Dateien aus `web/live/` (gzip, wenn der Browser es kann) |
| `/live/<token>/status.json` | `LiveStatus` (unten) |
| `/live/<token>/bild.jpg` | neuestes Kamerabild (`image/jpeg`); 204, solange noch keines da ist |
| `/live/<token>/preview.bin` | Vorschau des **geteilten** Drucks (19.3), sonst 204 |

- **Alles andere** – unbekanntes, abgelaufenes oder widerrufenes Token, andere Pfade (auch `/live/<token>` ohne
  Schrägstrich), andere Methoden, falscher `Host` (erlaubt: `netzpi.taild99820.ts.net:8443`, `netzpi.taild99820.ts.net`,
  `127.0.0.1:<port>`, `localhost:<port>`), interne Fehler – bekommt **404 mit leerem Körper** (`Content-Length: 0`).
  Token-Vergleich mit `hmac.compare_digest` über alle bekannten Token.
- **Köpfe auf jeder Antwort** (auch 404/429): `Referrer-Policy: no-referrer`, `Cache-Control: no-store`,
  `X-Robots-Tag: noindex, nofollow`, `Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self';
  img-src 'self' blob:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'`,
  `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Cross-Origin-Resource-Policy: same-origin`,
  `Permissions-Policy: camera=(), microphone=(), geolocation=()`, `Server: live` (statt aiohttp-Version).
- **Client-IP**: letzte Adresse in `X-Forwarded-For` (die setzt Tailscale; vorne angehängte sind vom Client), sonst die
  Gegenstelle. `Tailscale-Funnel-Request` vorhanden = Anfrage aus dem Internet (nur fürs Journal-Zählen).
- **Grenzen**: je IP 150 Anfragen/min (Eimer, Spitze 30) über alle Pfade, auch 404; alle zusammen 900/min; Überschreitung
  → `429` leer – gleich für gültige und ungültige Pfade, verrät also nichts über Links. Zuschauer = IPs mit `status.json`/`bild.jpg` in den letzten 20 s; höchstens **3 gleichzeitig** über alle
  Freigaben – eine vierte IP bekommt für `status.json`/`bild.jpg`/`preview.bin` `429` leer (die Seite zeigt dann den Hinweis,
  DESIGN 3.21). `bild.jpg` je IP höchstens einmal je 0,9 s (sonst 429); `preview.bin` je IP höchstens 6 je 10 min. Höchstens
  1000 IPs im Speicher (älteste fliegen raus).
- **Kamera**: jeder `bild.jpg`-Abruf ruft `watch_camera()` (weckt den U1 alle 5 s, nur solange jemand schaut; ohne Abruf
  15 s später aus, 8).
- Journal: je Freigabe Zahl der Zuschauer und Abrufe, nie Token oder vollständige IPs (gekürzt: `203.0.113.x`).

`LiveStatus`:

```json
{ "title": "Halter", "state": "printing", "stateText": "Druckt", "progress": 0.42, "elapsed": 3712, "remaining": 5126,
  "layer": 12, "layers": 200, "z": 2.4, "nozzle": [214.6, 215.0], "bed": [59.8, 60.0],
  "pictureAge": 1.2, "camera": true, "preview": { "ready": true, "key": "9f…", "color": "#FF6A13", "colors": ["#FF6A13", null, null, null] },
  "ended": false, "until": null, "viewers": 2 }
```

Keine Druckernamen, Adressen, Modelle, Dateinamen (außer dem gewählten Titel), keine anderen Aufträge. `nozzle` = aktive
Düse. Nach dem Ende: Werte vom Zeitpunkt des Endes, `ended: true`, `until` = `expiresAt`. `preview.colors[k]` = Farbe von
Kopf/Fach k (für mehrfarbige Läufe, 19.4).

### 17.4 Funnel nur bei aktiver Freigabe (Root-Helfer)

Der Dienst bleibt ohne Rechte (`DynamicUser`). Ablauf:

1. Der Dienst schreibt den **gewünschten** Zustand atomar (temp + rename) nach `StateDirectory/funnel/wanted`
   (= `/var/lib/private/makerslice-web/funnel/wanted`): genau `on\n`, sobald mindestens eine Freigabe `active`/`ended`
   gilt, sonst `off\n` – bei jeder Änderung **und beim Start** (auch wenn nichts aktiv ist: `off`).
2. `deploy/makerslice-funnel.path` (`PathChanged=/var/lib/private/makerslice-web/funnel/wanted`,
   `Unit=makerslice-funnel.service`, `WantedBy=multi-user.target`) startet
3. `deploy/makerslice-funnel.service` (`Type=oneshot`, root, `ExecStart=/opt/makerslice-web/deploy/makerslice-funnel.sh`,
   `RuntimeDirectory=makerslice-funnel`, `RuntimeDirectoryPreserve=yes`, `RuntimeDirectoryMode=0755`, gehärtet:
   `ProtectSystem=strict`, `ReadWritePaths=/run/makerslice-funnel /run/tailscale`, `ProtectHome=yes`, `PrivateTmp=yes`,
   `NoNewPrivileges=yes`, `RestrictAddressFamilies=AF_UNIX`). Das Skript:
   - liest höchstens 8 Bytes; nur `on`/`off` gelten, alles andere → nichts tun, Fehler in den Zustand;
   - `on` → `tailscale funnel --bg --https=8443 http://127.0.0.1:8096`; `off` → `tailscale funnel --https=8443 off`
     (**nur** Port 8443, nie 443/serve, nie `serve reset`);
   - prüft mit `tailscale funnel status --json`, ob `netzpi.taild99820.ts.net:8443` freigegeben ist (bzw. nicht mehr);
   - schreibt `/run/makerslice-funnel/state` (0644): `{"wanted": "on", "applied": "on", "ok": true, "at": 1764500000, "message": null}`;
   - liest `wanted` danach noch einmal und wiederholt (höchstens 3 Runden), falls es sich inzwischen geändert hat.
4. Der Dienst liest `/run/makerslice-funnel/state` alle 2 s, solange gewünscht ≠ bestätigt (bis 60 s, danach
   `ok: false`, „Der Funnel-Helfer antwortet nicht.“), sonst alle 60 s.

`FunnelState` (Hub-API, SSE `funnel`): `{"wanted": "on", "applied": "on" | "off" | null, "ok": true, "message": null,
"at": 1764500000, "helper": true}` – `helper: false`, wenn die Zustandsdatei fehlt („Der Funnel-Helfer ist nicht
eingerichtet (makerslice-funnel.path).“). Erst bei `applied == "on"` und `ok` zeigt der Hub den öffentlichen Link
(`Share.url`). Nach dem Ausschalten liefert 8443 nichts mehr; der Listener 8096 läuft weiter nur auf Loopback.

## 18. Auffälligkeiten und Meldungen über netzpi

### 18.1 Ereignisse

Erkannt je Drucker in `alerts/detector.py` (reine Logik, testbar ohne Netz), gefüttert über `PrinterHub.observers`.
Grundlage ist ein **beobachteter Übergang** nach dem Start des Dienstes (der erste Status nach dem Start ist nur
Ausgangslage; kein Alarm für Vergangenes, wie `PrintAlert.swift`). „Druck läuft“ = `printing`/`paused` und nicht `isIdle`.

| `art` | Gruppe | `stufe` | Regel |
|---|---|---|---|
| `error` | failures | alarm | Übergang aus laufendem Druck nach `error` (Filamentmeldung → `filament`, s. u.) |
| `cancelled` | failures | alarm | Übergang aus laufendem Druck nach `cancelled` (auch über den Hub abgebrochen) |
| `emergencyStop` | failures | alarm | `klippyState == "shutdown"` und Meldung enthält „M112“ oder „emergency“, während/innerhalb 5 min nach einem laufenden Druck |
| `shutdown` | failures | alarm | sonst `klippyState` `shutdown`/`error`, unter derselben Bedingung |
| `offline` | failures | alarm | `offline_since` > 120 s und beim letzten erfolgreichen Abruf lief ein Druck |
| `paused` | pauses | warnung | Übergang `printing → paused`, nicht über den Hub (kein `last_command` „pause“ in den letzten 120 s) und keine Filamentmeldung |
| `filament` | pauses | warnung | Pause oder Fehler mit Filamentmeldung (`FilamentCheck.isFilamentMessage`: „filament“, „retract“, „rückgang“, „rueckgang“, „abnormal“, „runout“, „clog“, „jam“, „feed“, „extru“ – plus „tangle“, „verheddert“) |
| `multiAce` | pauses | warnung | während des Drucks: eine ACE-Einheit `connected: false`, oder ein Konsolen-/Treiber-Eintrag der Stufe `error`, der „ace“ enthält |
| `stall` | watch | warnung | Zustand `printing` und 15 min lang keine Änderung von `progress`, `currentLayer` und `reportedRemainingSeconds` |
| `temperature` | watch | warnung | Zustand `printing`, Düse (aktive Düse und jede andere mit Ziel > 0) oder Bett mit Ziel > 0 weicht > 10 °C vom Ziel ab, ununterbrochen > 180 s. Erst gezählt, wenn der Heizer seit der letzten Zieländerung einmal im Band ±10 °C war (Aufheizen und Zielwechsel zählen nicht) |
| `finished` | finished | info | Übergang aus laufendem Druck nach `complete` |
| `camStill` | watch | warnung | Kamera-Wächter (18.4): Zustand `printing`, nach dem Anlauf, 10 min lang praktisch keine Bildänderung |
| `camFailure` | failures | alarm | Kamera-Wächter (18.4): Struktur im Bettbereich sprunghaft gestiegen und Bild stark verändert, 3 Proben in Folge; bei sicherem Verdacht zusätzlich automatisch pausiert |
| `report` | finished | info | Bericht nach einem fertigen Druck (25.4) |
| `reportFailed` | failures | info | Bericht nach einem abgebrochenen oder fehlgeschlagenen Druck (25.4) |

**Entprellen**: je (Drucker, `art`) höchstens eine Meldung in 10 min – außer beim Bericht (25.4: je Druckende genau
einer, ohne Kamerabild). Zusätzlich höchstens 20 Spool-Meldungen je Stunde
(netzpi nimmt 30); darüber nur Protokoll („Meldungsgrenze erreicht – nur im Protokoll“). Abgeschaltete Gruppe → weder
Protokoll-Meldung noch Spool (die normalen Statuseinträge aus 9 bleiben).

**Texte** (`titel` ≤ 120 Zeichen, `text` ≤ 1500, Klartext; ‹Datei› ohne Pfad; Zusatzzeile „‹Datei› · ‹42 %› · Schicht ‹l›
von ‹t›“, wenn bekannt):

| `art` | `titel` | `text` |
|---|---|---|
| `error` | „‹Drucker›: Druckfehler“ | „‹Meldung des Druckers›“ bzw. „Der Drucker meldet einen Fehler.“ |
| `cancelled` | „‹Drucker›: Druck abgebrochen“ | „Der Druck „‹Datei›“ wurde abgebrochen.“ |
| `emergencyStop` | „‹Drucker›: Not-Aus“ | „Klipper wurde per Not-Aus angehalten (‹Meldung›). Der Druck ist verloren. Vor dem nächsten Druck die Firmware neu starten.“ |
| `shutdown` | „‹Drucker›: Klipper abgeschaltet“ | „Klipper meldet: ‹Meldung›. Der Drucker steht still – bitte nachsehen.“ |
| `offline` | „‹Drucker›: nicht erreichbar“ | „Seit ‹2› Minuten keine Antwort während des Drucks „‹Datei›“. Strom, WLAN oder Absturz prüfen.“ |
| `paused` | „‹Drucker›: Druck pausiert“ | „‹Meldung›“ bzw. „Der Druck „‹Datei›“ wurde angehalten.“ |
| `filament` | „‹Drucker›: Filamentproblem“ | „‹Meldung› Der Druck wurde angehalten.“ |
| `multiAce` | „‹Drucker›: multiACE-Fehler“ | „‹Meldung›“ bzw. „‹ACE Pro 2› ist nicht mehr verbunden.“ |
| `stall` | „‹Drucker›: kein Fortschritt“ | „Seit 15 Minuten kein Fortschritt (‹42 %›, Schicht ‹l›). Düse verstopft oder Drucker hängt?“ |
| `temperature` | „‹Drucker›: Temperatur weicht ab“ | „‹Düse T2 / Düse / Bett›: ‹198› °C statt ‹215› °C seit über 3 Minuten.“ |
| `finished` | „‹Drucker›: Druck fertig“ | „Der Druck „‹Datei›“ ist fertig (‹1 h 5 min›). Teil entnehmen, sobald das Bett abgekühlt ist.“ |
| `camStill` | „‹Drucker›: Kamerabild steht still“ | „Seit 10 Minuten bewegt sich im Kamerabild nichts, obwohl der Drucker druckt. Hängt der Drucker? Bitte nachsehen.“ |
| `camFailure` | „‹Drucker›: Verdacht auf Fehldruck“ (pausiert: „… – pausiert“) | „Das Kamerabild hat sich über mehrere Minuten stark verändert – Fadensalat oder ein gelöstes Teil? Bitte das Foto prüfen.“ + „ Der Druck läuft weiter.“ bzw. „ Automatisch pausiert: in MakerSlice fortsetzen, wenn alles in Ordnung ist, sonst abbrechen.“ |
| `report`, `reportFailed` | „‹Drucker›: ✅ Fertig: ‹Datei›“ (⛔ Abgebrochen, ⚠️ Fehler) | die übrigen Zeilen des Berichts (25.4) |

Protokoll-Eintrag je Meldung (`alert` = `art`, Stufe alarm → `error`, warnung → `warning`, info → `info`, Quelle ‹Drucker›):
„Meldung an netzpi: ‹titel ohne „‹Drucker›: “›“ bzw. „Meldung (nur Protokoll): …“, wenn der Spool fehlt oder die Grenze
erreicht ist.

### 18.2 Einstellungen und Endpunkte

`alerts.json` (0600): `{"groups": {"failures": true, "pauses": true, "watch": true, "finished": true}, "camAutoPause": true}`
– alle an als Vorgabe. `camAutoPause`: der Kamera-Wächter pausiert bei sicherem Verdacht selbst (18.4).

| Methode und Pfad | Körper | Antwort |
|---|---|---|
| `GET /api/alerts` | – | 200 `{"groups": {…}, "camAutoPause": true, "spool": {"available": true, "text": "Meldungen gehen an netzpi (Telegram)."}, "sentLastHour": 2}` |
| `PUT /api/alerts` | `{"groups": {"watch": false, …}}` und/oder `{"camAutoPause": false}` (nur bekannte Schlüssel, Wahrheitswerte) | 200 wie GET |
| `GET /api/printers/{id}/plateCheck` | – | 200 `{"warnings": ["Auf der Platte liegt vermutlich noch der letzte Druck – bitte Platte prüfen."]}` bzw. `{"warnings": []}` (18.4) |
| `POST /api/alerts/test` | – | 200 `{"ok": true, "text": "Testmeldung an netzpi übergeben."}` – `stufe: info`, `art: "test"`, Titel „MakerSlice Web: Testmeldung“, Text „Wenn diese Nachricht in Telegram ankommt, funktionieren die Meldungen.“ (max. 3 je Stunde, sonst `429 rate_limited`) |

`spool.text`: „Meldungen gehen an netzpi (Telegram).“ / „Der Meldungsordner von netzpi fehlt – Meldungen nur im
Protokoll.“

### 18.3 Spool-Format (netzpi, Vorgabe des Pi-Besitzers)

- Ordner `/var/spool/netzpi-meldungen` (root, 1733: der Dienst kann schreiben, aber nicht auflisten). In der Unit
  `ReadWritePaths=-/var/spool/netzpi-meldungen` (das „-“: fehlt der Ordner, startet der Dienst trotzdem; dann nur Journal
  „netzpi-Meldungsordner fehlt – Meldung nur im Protokoll“).
- Name `makerslice-<unixzeit>-<8 hex aus secrets>`; erlaubt nur `[A-Za-z0-9_.-]`.
- **Bild** (optional, vor dem JSON): neuestes Kamerabild des Druckers (`capture_picture`, höchstens 12 s warten), nur
  JPEG (`FF D8`), ≤ 1 MB. Größer → in einem Kindprozess (`alerts/shrink.py`, Pillow aus `python3-pil` 11.1, auf netzpi
  installiert) auf höchstens 1280 px Kantenlänge, Qualität 80 neu kodieren; ohne Pillow oder weiterhin zu groß → ohne Bild.
  Schreiben als `<name>.jpg.tmp`, `fsync`, `rename` → `<name>.jpg`.
- **JSON** danach: `<name>.json.tmp`, `fsync`, `rename` → `<name>.json`. UTF-8, ≤ 16 KB:

```json
{ "v": 1, "quelle": "makerslice", "stufe": "alarm", "art": "error", "drucker": "Snapmaker U1",
  "titel": "Snapmaker U1: Druckfehler", "text": "Heater extruder not heating at expected rate\nHalter.gcode · 42 % · Schicht 84 von 200",
  "zeit": 1764500000, "bild": "makerslice-1764500000-1a2b3c4d.jpg" }
```

- Pflicht: `v` (1), `quelle` („makerslice“), `stufe` (`alarm`/`warnung`/`info`), `titel`. Vor dem Schreiben prüfen
  (netzpi löscht ungültige Dateien stillschweigend): Typen, Längen (`titel` ≤ 120, `text` ≤ 1500, `drucker` ≤ 60 Zeichen,
  Steuerzeichen außer `\n` entfernt), `bild` passt zum Namen und die Datei wurde geschrieben, Gesamtgröße ≤ 16 KB.
- netzpi fragt alle 30 s ab, versucht 24 h lang und nimmt höchstens 30 Meldungen je Stunde und Quelle. Der Dienst
  liest den Ordner nie und enthält keinen Telegram-Code.

### 18.4 Kamera-Wächter (`alerts/camwatch.py`, `alerts/camcheck.py`)

Einfache Bildauswertung auf dem Pi, kein ML-Modell; Bilder verlassen das Heimnetz nur als Meldung über netzpi (18.3).
Nur Drucker mit `camera: "snapshot"`; ohne Pillow (`importlib.util.find_spec("PIL")`, bzw. Kindprozess-Code 3) ganz aus.

- **Proben**: während `printing` einmal pro Minute ein frisches Bild (`capture_picture`, die Kamera läuft dafür nur kurz,
  15 s nach dem Abruf aus). Das JPEG geht über stdin an den Kindprozess `alerts/camcheck.py` (RSS-Grenze 64 MB, kein
  Schreiben auf die SD-Karte); zurück kommt ein 96×72-Graubild (base64) mit `mean` (Helligkeit), `edge` und `edgeBed`
  (mittlerer Gradient im ganzen Bild bzw. im unteren 2/3 = Bett). Vergleiche im Dienst selbst: Anteil der Pixel, die
  sich um mehr als 16 Graustufen unterscheiden (eine kleine Belichtungsverschiebung herausgerechnet). Jede Probe steht mit
  ihren Werten im Debug-Log (`makerslice.camwatch`) – die Schwellen sind erste Schätzungen.
- **Anlauf**: bis Schicht 2 (ohne Schichtangabe: 10 min Druckzeit) wird nichts bewertet; `paused` ebenso nicht.
- **Licht**: ändert sich die mittlere Helligkeit um mehr als 12 Graustufen, wird nicht verglichen; Vergleichsbild und
  Grundwert beginnen neu (kein Alarm beim Licht ein-/ausschalten). Ist ein Bild dunkler als 20 (Kobra S1: 8 ohne,
  57 mit Licht) und lässt sich das Licht schalten (`capabilities.light`), schaltet der Wächter es ein (`hub.command`
  „light“, Protokoll `info` „Kamerabild zu dunkel – Licht eingeschaltet“) und nimmt 2 s später ein neues Bild – je
  Druck höchstens einmal, ebenso für das Bild nach dem Druck und die Plattenprüfung. Nach dem Bild „nach dem Druck“
  (bzw. am Druckende, wenn keins kommt) schaltet er das Licht, das er eingeschaltet hat, wieder aus.
- **Kopfkabel** (Kobra S1, `hub.py`): `mcu nozzle_mcu` → `last_stats.bytes_invalid` (fehlerhafte Bytes auf der seriellen
  Leitung zur Druckkopf-Platine, nicht im JSON) wird je Druck aufsummiert (ein Firmware-Neustart setzt den Zähler auf 0,
  zählt weiter) und am Ende protokolliert: `info` „Kopfkabel: N fehlerhafte Bytes zum Druckkopf in diesem Druck“, ab 100
  `warning` mit „– Kabel zum Druckkopf prüfen“.
- `camStill`: < 0,2 % geänderte Pixel von Probe zu Probe, 10 min lang (Lücke > 5 min → neu zählen). Einmal je
  Stillstand.
- `camFailure`: Grundwert = gleitender Mittelwert von `edgeBed` der normalen Proben (Gewicht 0,1; erst nach 3 Proben),
  Vergleichsbild = normale Probe, alle 5 min erneuert. Verdacht: `edgeBed` ≥ 1,6 × Grundwert und ≥ 1,5 darüber und
  ≥ 12 % des Bettbereichs gegenüber dem Vergleichsbild geändert – **3 Proben in Folge** → Meldung mit genau diesem Bild.
  **Sicher**: in allen drei ≥ 2,5 × Grundwert und ≥ 25 % geändert → ist `camAutoPause` an, wird pausiert wie mit
  „Pausieren“ (`hub.command`, daher kein `paused`-Alarm), höchstens einmal je Druck; Protokoll (`warning`) „Automatisch
  pausiert: Kamera-Verdacht auf Fehldruck“ (scheitert es: `error` „Automatisches Pausieren fehlgeschlagen: …“). Die
  Pause hängt nicht am Schalter der Gruppe.
- **Platte vor dem Start** (`GET /api/printers/{id}/plateCheck`): nur für einen Drucker ohne laufenden Druck, wenn ein
  Bild „nach dem Druck“ vorliegt. Dieses entsteht 15 s nach dem Ende (`complete`/`cancelled`/`error`) eines Drucks, der
  über den Anlauf kam (beim U1 ist das Bett dann schon unten). Ist das frische Bild gleich hell (±12) und < 0,4 % anders →
  Warnung. Gibt es ein Bild der leeren Platte und unterschied sich der letzte Druck davon um < 1 %, wird nicht gewarnt
  (die Kamera kann es nicht unterscheiden). „Leere Platte“ = das Bild dieser Prüfung, wenn binnen 15 min ein Druck
  startet und `complete` endet. Beide Bilder (je ≤ 10 KB, nur Graubild) in `camref.json` (0600). Die Oberfläche zeigt
  die Warnung in „Platte noch belegt?“ mit „Nicht drucken“ / „Trotzdem drucken“ (Datei senden, Bibliothek, Druckerdatei
  starten); keine Antwort binnen 12 s → keine Warnung.

## 19. 3D-Vorschau „So wird es fertig“

### 19.1 Quelle und Abruf (`preview/fetch.py`)

Quelle ist immer der G-Code des laufenden Drucks auf dem Drucker – geht also auch für Drucke aus OrcaSlicer, Fluidd oder
Bambu Studio. Geholt wird **nur auf Abruf** (Panel im Hub sichtbar → `GET …/preview`, oder eine aktive Freigabe dieses
Druckers) und **höchstens einmal je Datei** (Cache 19.5), nur bei `printing`/`paused` mit `fileName`.

| Treiber | Abruf (nur lesend) |
|---|---|
| Moonraker | `GET /server/files/metadata?filename=<path>` → `size`, `modified`; dann `GET /server/files/gcodes/<path>` (Pfad wie `print_stats.filename`, URL-kodiert je Abschnitt, API-Schlüssel wie bei den anderen Aufrufen) gestreamt nach `CacheDirectory/preview/tmp/`; ≤ 512 MB |
| Bambu | FTPS (wie das Senden) `SIZE`/`MDTM` und `RETR` von `/<name>` bzw. `/cache/<name>` (`name` = Grundname von `gcode_file`, nur `*.3mf`); aus dem 3MF die eine `Metadata/plate_<n>.gcode` (bei mehreren nur, wenn `gcode_file` die Platte nennt) gestreamt lesen. Sonst keine Vorschau |
| Kobra (Anycubic LAN) | keine Vorschau |

Treiber-Methoden (B0 legt in `drivers/base.py` die Standardform an, die nichts kann; F füllt Moonraker/Bambu):
`async stat_gcode(path) -> (size, mtime) | None` und `async download_gcode(path, target: Path, limit: int, progress) ->
Path` (gibt die Datei mit dem reinen G-Code zurück; beim Bambu-3MF die ausgepackte Platte).

### 19.2 Parser (`preview/parser.py`, Kindprozess)

- Liest die Datei **zeilenweise in Blöcken** (≤ 1 MB), nie ganz im Speicher; ein Durchgang, ein zweiter nur für den
  Ausweichweg. Eigener RSS-Wächter (64 MB), Zeitlimit 10 min; höchstens eine Berechnung zur Zeit.
- Zustand: `G90/G91`, `M82/M83`, `G92` (auch `E`), `G0/G1` (X Y Z E F), **`G2/G3` mit I/J** (Orca nutzt Bögen: der echte
  23-MB-Druck hat 37 866 davon) → Sehnen mit höchstens 0,05 mm Abweichung, höchstens 64 Stücke je Bogen (`R`-Form → gerade
  Linie), `T<n>` (Werkzeug). Extrusion = E-Zuwachs > 0 (relativ oder absolut).
- **Schichten** (jede Marke ergibt einen Eintrag, auch ohne Außenwand – so passen die Nummern zu `current_layer`):
  OrcaSlicer/PrusaSlicer `;LAYER_CHANGE` + `;Z:<z>`; Bambu Studio `; CHANGE_LAYER` + `; Z_HEIGHT: <z>`; Cura `;LAYER:<n>`
  (Z aus der ersten Bewegung danach). Ohne Marken: neue Schicht, wenn eine Extrusion ≥ 0,01 mm höher liegt. Extrusionen vor
  der ersten Schicht (Reinigungslinie) zählen nicht.
- **Außenwände**: `;TYPE:Outer wall` und `;TYPE:Overhang wall` (OrcaSlicer), `; FEATURE: Outer wall` / `; FEATURE:
  Overhang wall` (Bambu Studio), `;TYPE:External perimeter` und `;TYPE:Overhang perimeter` (PrusaSlicer),
  `;TYPE:WALL-OUTER` (Cura). Gibt es in der ganzen Datei keine → **Ausweichweg**: alle Extrusionen, ausgedünnt (Flag).
- **Ausdünnen**: aufeinanderfolgende Punkte eines Laufs zusammenlegen, solange die Abweichung ≤ 0,05 mm bleibt (immer).
  Mehr als 300 000 Segmente → nur jede k-te Schicht behalten (`k = ⌈Segmente / 300 000⌉`, Schichten bleiben in der Tabelle
  mit 0 Läufen; Flag „ausgedünnt“). Ziel < 2 MB.
- **Bauplatte**: `; printable_area = …` oder `; bed_shape = …` (Punkte „xXy“, Kommas; die Box daraus – der echte U1-Druck
  hat `bed_shape = 0.5x1,270.5x1,270.5x271,0.5x271`), Höhe `; printable_height`/`; max_print_height`; sonst nach Modell (U1
  270, Kobra S1 250, P1S/A1 256 ab 0,0).
- Gemessen werden soll (Test): Zeit und Spitzen-RSS für den echten Druck
  `/private/tmp/claude-501/-Users-Felix/1013002d-a58a-45c3-a817-a7f7aa554e15/scratchpad/slice-k4/k4/plate_1.gcode`
  (23,9 MB, 895 993 Zeilen, 200 Schichten, 20 166 Außenwand-Bewegungen + Bögen) und für ein kleines synthetisches Fixture
  (Würfel mit Bögen, Cura- und Bambu-Marken). Grenze auf dem Mac: < 15 s, < 64 MB (auf dem Pi 3 etwa zehnmal langsamer
  – das ist in Ordnung, die Arbeit läuft im Hintergrund). Dazu ein Bildschirmfoto der Vorschau des echten Drucks bei
  etwa 45 % (Schicht 90 von 200).

### 19.3 Binärformat `MSPV` Version 1

Little-Endian, alle Abschnitte auf 4 Bytes ausgerichtet (der Browser legt `DataView`/`Uint16Array`/`Float32Array` direkt
darauf):

| Offset | Größe | Feld |
|---|---|---|
| 0 | 4 | `"MSPV"` |
| 4 | 2 | Version = 1 (u16) |
| 6 | 2 | Flags (u16): Bit 0 Ausweichweg (alle Extrusionen), Bit 1 ausgedünnt |
| 8 | 4 | `layerCount` (u32) |
| 12 | 4 | `runCount` (u32) |
| 16 | 4 | `pointCount` (u32) |
| 20 | 4 | `segmentCount` (u32) = `pointCount − runCount` |
| 24 | 16 | Bauplatte `minX, minY, maxX, maxY` (f32, mm) |
| 40 | 4 | Bauhöhe (f32, mm; 0 = unbekannt) |
| 44 | 8 | Ursprung `x0, y0` (f32, mm) |
| 52 | 4 | Schritt `step` (f32, mm je Einheit): `x = x0 + qx · step` |
| 56 | 8 | reserviert (0) |
| 64 | 12 · `layerCount` | Schichten: `z` (f32), `firstRun` (u32), `firstSegment` (u32) |
| … | 4 · `runCount` | Läufe (Polylinien) in Schichtfolge: `points` (u16, ≥ 2), `tool` (u8, 255 = unbekannt), reserviert (u8) |
| … | 4 · `pointCount` | Punkte: `qx`, `qy` (u16) |

`step` = größte Ausdehnung (Bauplatte ∪ Punkte) / 65 535. Läufe mit mehr als 65 535 Punkten werden geteilt. Lauf r gehört
zu Schicht L, wenn `firstRun[L] ≤ r < firstRun[L+1]`; `firstSegment[L]` = Zahl der Segmente vor Schicht L. Die Höhe eines
Punkts ist `z` seiner Schicht.

### 19.4 Darstellung (Kurzfassung; Aussehen DESIGN 3.20)

- `web/live/preview3d.js` (ES-Modul, nur `three.module.min.js` als Import, keine Hub-Abhängigkeiten): Punkte →
  `Float32Array` (x, y, z), Segmente → `Uint32Array`-Index (Lauf für Lauf), **eine** Geometrie, zwei `LineSegments` mit
  `drawRange`: gedruckt `[0, 2·firstSegment[cur+1])` in Filamentfarbe, Rest ab dort durchsichtig (Deckkraft 0.12,
  `depthWrite: false`); Bauplatte als Rechteck-Linie + feines Raster alle 10 mm.
- **Aktuelle Schicht** `cur` (0-basiert): `currentLayer − 1` (Klipper `print_stats.info.current_layer`, Bambu `layer_num`,
  beide 1-basiert; Orca schreibt `SET_PRINT_STATS_INFO CURRENT_LAYER=<n>`); sonst aus `z` (letzte Schicht mit
  `z ≤ Z + 0.001`); sonst `progress · layerCount`.
- **Farbe**: Filament des aktiven Kopfs (`status.filaments[activeTool].color`) bzw. Fachs (`filamentBox.activeSlot`),
  sonst `--accent`. Zusatz: Läufe mit bekanntem `tool` bekommen die Farbe ihres Kopfs/Fachs, wenn der Drucker sie meldet.
- Bedienung: ein Finger drehen, zwei Finger zoomen und schieben, Doppeltippen = Ausgangsansicht; gezeichnet wird nur bei
  Änderung (Bewegung, neue Schicht), nicht in einer Dauerschleife – so bleiben 60 fps beim Drehen und der Akku geschont.
  Kein `OrbitControls` (bräuchte eine Import-Map, die die CSP verbietet) – eigene kleine Steuerung.
- three.js: **0.160.1** (MIT), Datei `build/three.module.min.js` aus dem npm-Paket, unverändert mit Lizenzkopf, dazu
  `three-LICENSE.txt`; kein CDN.

### 19.5 Endpunkte und Cache

`PreviewState`:

```json
{ "printerId": "6C1F…", "state": "ready", "text": null, "file": "Halter.gcode", "key": "9f86d081884c7d65…",
  "layers": 200, "segments": 21034, "bytes": 92344, "flags": 0,
  "url": "/api/printers/6C1F…/preview.bin?key=9f86d081884c7d65…" }
```

`state`/`text`: `none` (kein Druck) „Kein Druck aktiv.“ · `loading` „G-Code wird geladen … ‹42 %›“ / „Vorschau wird
berechnet …“ · `ready` · `unavailable` „Für diesen Drucker gibt es keine Vorschau.“ / „Die Druckdatei ist auf dem Drucker
nicht lesbar.“ / „Mehrere Platten im Druckauftrag – Vorschau nicht eindeutig.“ / „Die Druckdatei ist zu groß für die
Vorschau.“ · `failed` „Vorschau fehlgeschlagen: ‹Grund›“.

| Methode und Pfad | Antwort |
|---|---|
| `GET /api/printers/{id}/preview` | 200 `{"preview": PreviewState}` – stößt Abruf und Berechnung an, wenn nötig |
| `GET /api/printers/{id}/preview.bin?key=<key>` | `application/octet-stream` (vorgepackt `Content-Encoding: gzip`, wenn der Browser es kann), `ETag: "<key>"`, `Cache-Control: private, no-cache`, 304 bei gleichem `If-None-Match`; 404, wenn `key` nicht der aktuelle fertige ist |

- Cache `CacheDirectory/preview/<key>.bin` + `<key>.bin.gz`; `key` = `sha256(printerId | path | size | mtime)[:32]`
  (Bambu ohne `MDTM`: `taskId` statt mtime). Budget 64 MB, LRU nach mtime. Der heruntergeladene G-Code wird nach dem
  Parsen gelöscht.
- SSE `preview` bei jedem Zustandswechsel. Der Zuschauer-Link liefert dieselbe Datei unter `/live/<token>/preview.bin`, nur
  wenn sie zur Datei der Freigabe gehört (17.3).

### 19.6 Gemeinsame Dateien von Hub und Zuschauerseite

`web/live/preview3d.js` und `web/live/vendor/three.module.min.js` gehören zur Zuschauerseite (deren eigener Ordner). Der
Hub liefert genau diese zwei Dateien zusätzlich unter `/static/live/preview3d.js` und
`/static/live/three.module.min.js` (feste Zuordnung in `assets.py`, kein Verzeichnis-Mapping). Umgekehrt liest der
Zuschauer-Listener nichts aus `web/static/`. `preview3d.js` importiert nur `./three.module.min.js` (der Hub-Pfad und der
Zuschauer-Pfad haben beide die Datei daneben) und enthält keine Texte oder Pfade des Hubs.

## 20. Sicherheits- und Testregeln (0.2)

- Echte Drucker: nur in der abschließenden Leseprobe `GET`-Status/-Kamera; dazu **einmal** der G-Code des laufenden
  U1-Drucks über `GET /server/files/gcodes/…` für die echte Vorschau. Nie drucken, heizen, pausieren, abbrechen,
  hochladen oder löschen. Funktionstests nur gegen `tools/virtualprinters` auf den Nicht-Standard-Ports aus
  `tests/support.py` (U1 27125; P1S MQTT 38883, FTPS 38990, HTTP 38884, Kamera 38600).
- MakerWorld/Printables: normale Leseanfragen und wenige Test-Downloads kleiner Modelle; keine echten Zugangsdaten.
- GitHub: ein Testauftrag (16.5), sonst Fake.
- Spool: Tests schreiben nur in einen temporären Ordner (`--spool-dir`), nie nach `/var/spool/netzpi-meldungen`; die
  Testmeldung im echten Betrieb löst nur der Nutzer aus.
- Funnel: Tests prüfen nur die `wanted`-Datei und lesen eine Attrappe der Zustandsdatei; `tailscale` wird in Tests nie
  aufgerufen. Auf netzpi schaltet allein der Root-Helfer, und nur 8443.
- Untrusted Daten (Downloads, G-Code, 3MF) in eigenen Ordnern, Python mit `-I`.

## 21. Vorab-Check (`preflight.py`)

Ziel: Fehler, die wir schon einmal gedruckt haben, vor dem nächsten Druck erkennen – ohne Einstellung, ohne Testdruck.

### 21.1 Wann er läuft

Für jeden G-Code, der in die Bibliothek kommt (Cloud-/Mac-Slicen, `tools/cloudslice/local_slice.py`, Hochladen), einmal
beim Ankommen; das Ergebnis liegt am Eintrag (`library.json`, Feld `check` mit `v`, `key`, `label`, `hints`, `fp`,
`toolChanges`, `bed`). Ältere Einträge prüft `Library.ensure_check` beim ersten Bedarf nach. G-Code ohne Einstellungsblock
(`; CONFIG_BLOCK_START`) bekommt nur `{"v"}` – keine Hinweise. Kalibrier-Tests werden nicht geprüft (sie ändern Werte
absichtlich), G-Code ohne Schichtmarken (`;LAYER_CHANGE`, Bambu `; CHANGE_LAYER`) auch nicht. Ein Fehler im Check
hält nie ein Hochladen auf.

### 21.2 Regeln (aus echten Drucken, gelesen aus dem G-Code statt aus dem Profil)

| Regel | Auslöser | gelernt an |
|---|---|---|
| Bett unter Oberseiten | Bett-Sollwert (M140/M190) beim Drucken von `Top surface`/`Ironing` ab Schicht 2 über 75 °C (PETG) bzw. 65 °C (PLA) | Nachtplatte 16.12.: 80 °C durchgehend, gebügelte Oberseiten narbig; 70–75 °C gut |
| Rückzug bei vielen Inseln | ≥ 25 Rückzüge eines Kopfes in Schicht 1 und wirksamer Rückzug unter 0,8 mm (Glow-PLA) bzw. 0,5 mm (PETG) | Glow-Faden am „I“ von TELIX, 16.12. |
| Düse hebt nicht an | wirksames z-hop 0 bei einem druckenden Kopf, ab 10 Schichten | Ausstecher-Wände umgestoßen, 6.12. |

Wirksam = Filamentwert, sonst Druckerwert (`filament_retraction_length`/`retraction_length`, `filament_z_hop`/`z_hop`).

### 21.3 Vergleich mit „Gut geworden“

`POST /api/printers/{id}/history/good` merkt den Fingerabdruck (`fp`: Bett erste Schicht/ab Schicht 2 aus dem G-Code,
Temperaturen, Tempi, Deckschichten, Füllung, Bügeln, Rückzug, Anheben, Lüfter, Fluss, Profile – je benutztem Filament;
Filamentwerte je Filament, Prozess- und Druckerwerte je Kopf über `filament_map`) als Vorbild für `key` = Druckermodell +
Platte + Materialien (`good-prints.json` im Zustandsordner, eines je `key`, mit Drucker, Auftragsende und
Bibliotheks-ID). Gemerkt wird die gedruckte Fassung: gleicher Name und gleiche Slicer-Schätzung wie der Auftrag
(`printmarks.same_version`). Jeder andere G-Code mit gleichem `key` – auch ein neues Slicen unter gleichem Namen – zeigt
die Unterschiede („Bett ab Schicht 2: 80 °C statt 70 °C“, höchstens 8). Namen werden ohne Ordner, Endung und
Groß-/Kleinschreibung verglichen (Bibliothek und Drucker bereinigen gleich, 7.6); Namen ohne Buchstaben/Ziffern nie.

### 21.4 Wo es erscheint

- `SliceJob.result.check` und `LibraryItem.check` = `{label, hints[], good: null | {file, time, label, same, lines[]}, isGood}`
  (Slice-Ergebnis und Bibliothekseintrag: Block „Vorab-Check“).
- `preflightWarnings` (= `hints`) in `POST /api/library/{id}/check` und `GET /api/printers/{id}/files/check` – der
  Druckdialog „Vor dem Druck prüfen“ zeigt sie orange (Drucken bleibt möglich).

## 22. Getestete Geschwindigkeiten und Leise-Modus nachts

### 22.1 Feste Abschnitte (`speedlock.py`)

Die erste Schicht und alles Sichtbare laufen in jedem Tempo mit den Werten des Slicers, also mit den getesteten.
Sichtbar sind die Typen `Outer wall`, `Overhang wall`, `Bridge`, `Bottom surface`, `Top surface`, `Ironing` und
`Gap infill`. Der Leise-Modus (50 %), „Schnell“ oder ein Tempo von Hand ändern nur das Unsichtbare: Füllung,
Innenwände, innere Brücken und den Spülturm. Dort liegen auch die lauten, schnellen Bewegungen. Das Slice-Ergebnis zeigt
die Regel „Gleiche Qualität leise wie normal …“.

Wünsche vom 16.12.2026:
- „die Einstellungen für Bügeln sollten egal ob leise oder normal identisch sein“
- „Auch die erste Schicht sollte immer gleich sein … damit gerade solche heiklen Teile identisch gedruckt werden“

- Jeder U1-G-Code wird nach dem Slicen umschlossen (Website: `cloud/jobs.py`, nicht bei Kalibriertests; lokal:
  `tools/cloudslice/local_slice.py`). Vorn steht einmal `; MakerSlice speedlock 2`, ein zweiter Lauf ändert nichts.
  - **Anfang:** `SAVE_GCODE_STATE NAME=MS_FIX` und `M220 S101`.
  - **Ende:** `RESTORE_GCODE_STATE NAME=MS_FIX` und `G1 F<letzter Vorschub>`.
- Abschnitte reichen nie über einen Schicht- oder Kopfwechsel. Die Wechsel-Makros laufen also im Tempo des Druckers.
  Auch Fahrwege über 2 mm (`G0`/`G1` ohne `E`) innerhalb eines Abschnitts laufen so: Sie werden genauso
  ausgeschnitten.
- **101 % markiert den Abschnitt für den Hub:** In dieser Zeit stellt er nie das Tempo um. Der Abschnitt stellt am Ende
  selbst das Tempo von vorher wieder her. Die Live-Ansicht zeigt dann „100 % (getestete Werte)“.
- **Bekannte Grenze:** Setzt ein Druck nach Stromausfall mitten in einem Abschnitt fort, fehlt der gespeicherte Zustand.
  `RESTORE_GCODE_STATE` meldet dann einen Fehler.

### 22.0 Stand 16.12.2026 abends: Leise = Tempolimit

Freigabe: „Tempolimit finde ich gut. Haubenlüfter nur laut wenn unbedingt nötig bzw sinnvoll“.

- **Leise („full“) auf Klipper-Druckern mit lesbarem `toolhead.max_velocity` (U1):** `SET_VELOCITY_LIMIT VELOCITY=120`
  (`hub.QUIET_LIMIT`) statt `M220 S50`. Erste Schicht, Außenwände, Oberseiten und Bügeln liegen darunter und bleiben
  wie gesliced. Gedeckelt werden nur Füllung und Fahrwege. Der Tempo-Faktor bleibt 100 %.
- **Ende des Leise-Modus:** Der Hub setzt den Wert von vorher zurück (`quiet_limit.json`, übersteht einen Neustart),
  auch wenn der Druck dann schon vorbei ist. Ein Neustart von Klipper setzt das Limit selbst zurück.
- **Drucker ohne lesbares Limit (Bambu):** weiter die Tempo-Stufe „Leise“ bzw. `M220 S50`.
- **22.1 ist damit abgeschaltet** (`speedlock.ENABLED = False`): Neue Dateien werden nicht mehr umschlossen. Früher
  umschlossene Dateien laufen weiter; der Hub fasst das Tempo nicht an, solange 101 % anliegt.
- **Übergang:** Läuft beim Einspielen ein Druck noch mit 50 %, stellt der Hub ihn in den ersten 30 min einmal auf 100 %.
- **Haube:** Im Kühlmodus (PLA/PETG, Modus 1) läuft der Haubenlüfter bei jedem Druck auf der leisen Grundstufe von 30 %
  und dreht über der Zieltemperatur selbst hoch (`HOOD_ALWAYS_QUIET`). Die Filtermodi (ASA/ABS) behalten den Wert des
  Druckers, außer ein Leise-Modus ist an. Die Stufe „Haube leise“ gibt es auf der Seite nicht mehr.
- **Zeit:** Restzeit und Startplaner (24.1) rechnen im Leise-Modus mit ×1,05 (`QUIET_LIMIT_FACTOR`,
  `startplan.QUIET_FACTOR`). Gemessen in der Nacht 16./17.12.2026: 8 h 21 min für 7 h 48 min Slicer-Schätzung
  einschließlich etwa 9 min Anlauf. Bis 18.12.2026 standen dort die Schätzwerte 1,15 und 1,35; der Startplaner ließ
  geplante Drucke damit Stunden zu früh enden.
- **Noch nicht geprüft:** Werkzeugwechsel unter dem Limit (die Wechselbewegungen laufen dann höchstens 120 mm/s).

### 22.2 Nachts automatisch leise

- **Befehl** `quietNight` (`POST /api/printers/{id}/command`): `{"from": "23:00", "to": "06:30"}`, mit `from: null` aus.
  Ungültige Uhrzeiten → `400`.
- **Zustand:** `PrinterState.quietNight` = `{from, to}` oder `null`, gespeichert in `quiet_night.json` im
  Zustandsordner.
- **Ab `from`:** Der Leise-Modus geht auf „Ganz leise“, also Haube 30 % und halbes Tempo, außer er ist es schon.
- **Ab `to`:** Zurück auf den Modus von vorher, mit 100 % Tempo und Haube 60 %. Das passiert nur, wenn die Nacht den
  Leise-Modus selbst eingeschaltet hat. Ein nachts von Hand gewählter Modus bleibt.
- Läuft beim Umschalten gerade ein fester Abschnitt (22.1), stellt der Hub das Tempo direkt nach dem Abschnitt um.
- Die Seite zeigt beim Leise-Modus den Schalter „Nachts automatisch ganz leise“ mit „von“ und „bis“.

### 22.3 Bett am Ende nur wenig absenken (`endview.py`, seit 2026-12-17)

Wunsch: „dass die Platte nicht komplett runter fährt, sodass man den Druck noch sieht am Ende“.

- **Ausgangslage (U1, Firmware 2.1.2, vom Drucker gelesen):** Das Makro `PRINT_END` fährt das Bett auf Z 200, wenn der
  Druck unter Z 195 endet. Dort sieht die Kamera den Druck nicht mehr. Steht der Kopf schon bei Z 195…265, fährt es nur
  5 mm weiter. Eine Höhe lässt sich dem Makro nicht mitgeben.
- **Regel:** Nach dem Slicen für `snapmakerU1` schreibt MakerSlice vor die eine Zeile `PRINT_END`:
  `G91` · `G1 Z25 F600` · `G90` · `G92 Z200`. Das Bett fährt 25 mm herunter, `G92` bewegt nichts, das Makro liest
  Z 200 und fährt 5 mm weiter. Das Bett steht am Ende **30 mm** unter der letzten Schicht.
- **Danach:** Das Makro schaltet die Motoren ab (`M84`). Das nächste Referenzieren von Z (bei jedem Druckstart) setzt
  die wahre Höhe wieder.
- **Grenzen:** nur für Drucke bis 160 mm Höhe (`MAX_Z`), nur wenn die Datei genau eine Zeile `PRINT_END` und
  OrcaSlicers `; max_z_height:` im Kopf hat. Sonst bleibt die Datei unverändert. Ein abgebrochener Druck erreicht die
  Stelle nicht und fährt wie bisher auf Z 200. Dateien, die fertig gesliced hochgeladen werden, bleiben unberührt.
- **Wo:** `cloud/jobs.py` (jeder Slice-Auftrag, auch Kalibrier-Tests) und `tools/cloudslice/local_slice.py`. Hinweis im
  Ergebnis: „Am Ende fährt das Bett nur 30 mm herunter – der fertige Druck bleibt im Kamerabild“.
- **Tests:** `tests/test_endview.py`. Am echten Drucker noch nicht gelaufen (Stand 17.12.2026 abends); das erste
  Druckende mit der Regel per Kamera prüfen.

## 23. Strompreis und geplante Aktionen

Ziel: Heizen, das MakerSlice selbst plant, in die billigsten Stunden des dynamischen Tarifs (Tibber, folgt dem
Börsenpreis) legen – ohne Einstellung.

Wünsche vom 16.12.2026:
- „Aktiviere auch gerne den Trockner fürs Filament wenn der Strom günstig ist und neues Filament eingesetzt wurde.
  Orientiere dich an der Strombörse …“
- „… auf meine Stromtarif optimiert drucken.“
- „Slot 1 ist beladen. Kannst du im Anschluss des Druckes dann laden.“

### 23.1 Börsenstrompreis (`power.py`)

- **Quelle:** `GET https://api.energy-charts.info/price?bzn=DE-LU&start=<Tag>&end=<Tag>` (Fraunhofer ISE, ohne
  Schlüssel) über `outbound.py` (13.3). Gesendet werden nur die Gebotszone und die Tage, nie Nutzerdaten.
- **Antwort:** `unix_seconds[]` und `price[]` in EUR/MWh im 15-Minuten-Raster. Stundenwerte gelten für ihre vier
  Viertelstunden, `null` wird übersprungen. ct/kWh = EUR/MWh ÷ 10, ohne Netzentgelte, Steuern und Tibber-Aufschlag.
- **Abruf:** etwa alle 3 h, nach einem Fehler alle 30 min. Ab 13:20 alle 15 min, bis der Folgetag da ist (EPEX
  veröffentlicht gegen 13 Uhr). Ein Fehler steht einmal im Journal, die alten Preise bleiben.
- **Gehalten** von jetzt − 50 h bis jetzt + 36 h (seit 16.12.2026; vorher − 1 h): im Speicher und in
  `power_prices.json` im Zustandsordner. So lässt sich ein Druck von bis zu zwei Tagen nach seinem Ende Viertelstunde
  für Viertelstunde abrechnen (25.2). Gefragt wird wie bisher ab dem Tag von jetzt − 1 h.
- Mit jedem Abruf auch die **CO₂-Intensität** des deutschen Stromnetzes (25.3).
- **Schalter** `MAKERSLICE_POWER_PRICES` / `--power-prices` (Vorgabe `1`). `Config` ohne `load()` (Tests): aus. Mit
  `--dev-user` oder Test-Endpunkten (`ui_e2e`, lokale Dev-Server) immer aus, auch wenn der Schalter `1` sagt.
- `cheapest_window(minutes, earliest, latest)`: Start im 15-Minuten-Raster ab `earliest`, Ende bis `latest`, nur über
  lückenlose Preise. Ergebnis: (Start, Ø ct/kWh) oder nichts.
- `PrinterState.power` = `{"now": 15.1, "nowTotal": 33.27, "cheapest": {"from": "00:00", "to": "04:00", "start":
  1765926000, "avg": 11.0, "avgTotal": 28.39}}`: Preis der laufenden Viertelstunde und der günstigste 4-h-Block der
  nächsten 24 h, jeweils Börsenpreis und was du zahlst (`…Total`, 25.1). `now` und `cheapest` einzeln `null`, ohne
  Preise das ganze Feld. Seit 17.12.2026 dazu `nowSource` und `cheapest.source`: `"tibber"` (genauer Tibber-Preis)
  oder `"spot"` (aus der Börse geschätzt), siehe 26.

### 23.2 Geplante Aktionen (`plans.py`, `hub.run_plans`)

- Je Drucker in `plans.json` im Zustandsordner, übersteht Neustarts. Die Abfrage startet sie nach jedem erfolgreichen
  Status (nach `enforce_quiet`/`enforce_replenish`): höchstens eine je Abfrage und nie neben einem laufenden Befehl.
- Beide Arten warten, solange `klippyState` weder `ready` noch leer ist.
- Gestartet wird über denselben Weg wie `POST …/command` (`_plan` → `machine_ops`, `_guard_busy`), abgelöst unter der
  Befehlssperre wie ein langer Befehl. Weigert er sich mit `not_allowed_now`, `printer_working`, `upload_running`,
  `command_running` oder `unreachable`, wartet der Plan. Jede andere Weigerung streicht ihn.
- **Bis der Befehl fertig ist**, bleibt der Plan in der Liste (`text` endet auf „läuft“, `planCancel` → `409
  command_running`, abbrechen geht mit „Stopp“). Klappt der Befehl, fällt der Plan weg.
- **Schlägt der Befehl fehl** (Fehler oder Zeitüberschreitung des Druckers), bleibt der Plan und wird frühestens 5 min
  später neu versucht. Nach dem dritten Fehlschlag wird er gestrichen. Das gilt für `dry` und `loadHead`.
- Lief der Befehl noch, als MakerSlice neu startete, ist das Ergebnis unbekannt: Der Plan wird gestrichen und nicht
  wiederholt.
- **„Stopp“** (`{"command": "stop", "confirm": true}`: Not-Aus und Neustart der Drucker-Software) streicht vorher alle
  `loadHead`-Pläne des Druckers, auch einen laufenden, und jeden `dry`-Plan, dessen `at` erreicht ist. `dry`-Pläne für
  später bleiben.
- Jede gestartete, fehlgeschlagene oder gestrichene Aktion steht mit Grund im Protokoll.

**`dry`** (ab `at`): `aceDry` der Box.
- Entfällt sofort, wenn die Box schon trocknet – auch vor `at`.
- Entfällt, wenn ab `at` keine Spule mehr in der Box ist.
- Meldet sich die Box nicht (nicht verbunden, kein ACE, Klipper nicht bereit), wartet der Plan. Ist das 24 h nach
  `at` noch so, wird er gestrichen.
- Läuft auch während eines Drucks. Die ACE trocknet, während sie fördert (Freigabe 16.12.2026: „ACE darf auch während
  drucken trocknen“), mit der Temperatur der empfindlichsten Rolle in der Box. Der Plan wartet nur, solange eine Datei
  zum Drucken an diesen Drucker unterwegs ist. Auch der Knopf „Trocknen“ geht während eines Drucks. Alles, was Filament
  bewegt (Laden, Entladen, Vorschieben) oder kalibriert, wartet weiter auf das Druckende.
- Mehr als 30 min zu spät: neuer günstigster Start der nächsten 20 h, wenn er mehr als 15 min später liegt.
- Beim Start nie heißer, als jede Spule in der Box verträgt (23.3).

**`loadHead`** (nach dem Druck): `loadHead` (`ACE_LOAD_HEAD`), nie im Nachtfenster (22.2).
- Runtime merkt sich das Ende jedes Drucks (`printing`/`paused` → etwas anderes) an den `loadHead`-Plänen „nach dem
  Druck“: `ended = {"state", "at"}` in `plans.json`. Beginnt vorher ein neuer Druck, gilt dessen Ende.
- Geladen wird nur nach einem gesehenen Ende `complete`. Gestrichen wird der Plan bei `cancelled`, `error`, einem
  Sprung auf `standby` oder `unknown` und wenn kein Ende gesehen wurde („Druckende nicht gesehen“: nach einem
  Neustart von MakerSlice steht der Drucker schon still).
- Gestrichen 24 h nach dem gesehenen Ende, falls bis dahin nicht geladen, und 48 h nach dem Planen, wenn kein Ende
  gesehen wurde (auch ein Plan ohne Druck, der so lange nicht starten konnte).
- Ein Plan, der ohne Druck entstand (sofort oder nach dem Nachtfenster), wird zum Plan „nach dem Druck“, sobald einer
  läuft.

Befehle (`POST /api/printers/{id}/command`, ohne Befehlssperre – nur Buchhaltung):
- `{"command": "plan", "kind": "loadHead", "head": 0..3}`: Kopf nach dem laufenden Druck laden. Ohne Druck sofort,
  nachts nach dem Nachtfenster. Derselbe Kopf zweimal ergibt einen Plan. Ohne multiACE `409 unsupported`.
- `{"command": "planCancel", "id": "…"}`: streicht den Plan; unbekannte `id` → `404`, ein laufender → `409
  command_running`. Geht auch offline, ohne den Drucker abzufragen. Die Seite zeigt die Pläne deshalb auch im Block
  „Nicht erreichbar“.

`PrinterState.plans`:

```json
[ { "id": "3f9c0a1b", "kind": "dry", "at": 1765922400, "afterPrint": false, "unit": 0,
    "text": "Trocknen 45 °C · 9 h ab 23:00 (günstigster Strom, Ø 11,5 ct/kWh)" },
  { "id": "8d02e4c7", "kind": "loadHead", "at": null, "afterPrint": true, "head": 0,
    "text": "Kopf 1 aus dem ACE laden – nach dem Druck" } ]
```

### 23.3 Neue Spule → Trocknen

- **Auslöser:** Ein Fach einer ACE-Box war bei mindestens zwei beobachtbaren Abfragen hintereinander leer, die
  mindestens 20 s auseinander liegen, und ist jetzt belegt (`status.ace.units[].slots[].present`). Dann gibt es einen
  `dry`-Plan für diese Box. Das ist die stehende Erlaubnis des Nutzers und das einzige Heizen, das MakerSlice von selbst
  plant – darum darf es nicht auf einen kurzen Aussetzer reagieren.
- **Beobachtbar** ist eine Box bei einer Abfrage, wenn die Abfrage klappt, `klippyState` `ready` ist, der Drucker einen
  ACE meldet, kein Wechsel läuft (`swapInProgress`) und die Box verbunden ist und Fächer meldet. Fehlt eins davon,
  vergisst der Hub die Box: Der nächste Blick auf sie merkt nur, die Zählung beginnt neu.
- **Übersprungen** (nichts gemerkt, nichts vergessen) wird eine Abfrage, solange ein Befehl des Hubs läuft
  (Befehlssperre oder langer Befehl) oder Klipper etwas abarbeitet (`klipperBusy`: Makro vom Display, ein Druck). Eine
  echte neue Spule fällt dann erst danach auf.
- **Gemerkt** wird je Fach `present`, `empty` (seit wann) oder `settled` (leer wie oben verlangt) in `plans.json` →
  `presence`, geschrieben nur bei einer Änderung. Nach einem Neustart von MakerSlice zählt das Gemerkte nicht: Der
  erste Blick auf jede Box merkt nur.
- **Kein Auslöser** sind außerdem schon belegte Fächer. Gibt es schon einen `dry`-Plan für die Box, kommt kein zweiter.
- **Box trocknet schon:** kein Plan. Trocknet sie heißer (`dryingTarget`), als die Spulen jetzt darin vertragen (Regeln
  unten), senkt der Hub sofort: `ACE_DRY` mit der sicheren Temperatur für die Restzeit (`dryingRemainingMinutes`,
  mindestens 30, höchstens 720 min), auf demselben Weg wie ein Plan. Das steht als Warnung im Protokoll. Senken braucht
  keine Erlaubnis. Nach drei Fehlschlägen bittet das Protokoll, am Drucker zu senken.
- **Material je belegtem Fach:** das Material des Fachs, dazu der Filamenttyp des Kopfes, den es speist
  (`headSlots[k].index`, die Box aus multiACE `head_source.ace_index`). Ein Fach ohne Kopfzuordnung speist im
  Multi-Modus mit einer Box den Kopf gleicher Nummer, wenn dieser keine andere Quelle hat. Jeder gefundene Name zählt –
  ein Widerspruch senkt nur die Temperatur. Ohne Namen gilt „unbekannt“.
- **Temperatur:** die niedrigste über alle Spulen der Box, höchstens 65 °C (ACE 2 Pro, `kind` v2/ace2k), sonst 55 °C.
- **Dauer:** die längste. Liegt die Temperatur unter der des Materials, 50 % länger; höchstens 720 min.

| | PLA | PETG/PCTG | ASA | ABS | TPU | PA | PC | unbekannt |
|---|---|---|---|---|---|---|---|---|
| °C | 45 | 65 | 65 | 65 | 50 | 70 | 70 | 45 |
| min | 240 | 360 | 240 | 240 | 240 | 480 | 480 | 240 |

- **Start:** `cheapest_window(Dauer, jetzt + 10 min, jetzt + 20 h)`, ohne Preise in 10 min. Beim Start rechnet der Hub
  mit den Spulen, die dann in der Box liegen, nochmals: nie heißer, als jede von ihnen verträgt.
- **Seite:** im Material-Block „Strom jetzt 33,3 ct/kWh (Börse 15,1 ct) · am günstigsten 0:00–4:00 (28,4 ct)“ (seit
  16.12.2026 dein Preis zuerst, 25.1) und jede geplante Aktion mit „Abbrechen“. Unter „Filament & Kalibrierung“ während eines Drucks „Kopf n nach dem Druck laden“.

### 23.4 Zusätzliche Sicherungen (16.12., nach der zweiten Prüfung)

- **Laden nach dem Druck:** Das gemerkte Druckende enthält die Datei. Geladen wird nur, wenn der Drucker beim Start noch
  „Fertig“ mit derselben Datei meldet. Lief inzwischen ein anderer Druck oder startete der Drucker neu, entfällt der
  Plan mit Grund.
- **Neue Spule:** Die 20 s Entprellung zählen zusätzlich mit einer monotonen Uhr. Ein Sprung der Systemuhr nach dem
  Start von netzpi (NTP) verkürzt sie nicht.
- **Automatisches Trocknen:** Ein Plan, der älter als 36 h ist (Drucker war aus), entfällt, statt Tage später zu heizen.

## 24. Stromgünstig drucken, Trocknen bei Bedarf, EcoFlow

Ziel: Drucke und Trocknen in die billigsten Viertelstunden legen und dabei den eigenen Sonnenstrom mitrechnen – mit
höchstens einem Tipp mehr, ohne neue Einstellung.

Wünsche vom 16.12.2026:
- „Baue eine Option ein mit stromkostenoptimiert drucken bei dem ich dann den groben Endzeit anpassen kann und wenn
  Spielraum ist stromoptimiert drucke.“
- „Er kann dann auch selbstständig das trocknen anschalten wenn Bedarf besteht und der Strom günstig ist.“
- „Ich habe auch ein Ecoflow System bei mir mit solarplatten, die kannst du auch gerne in der Berechnung mit
  bilanzieren.“ (EcoFlow STREAM Ultra mit Solareingängen und drei STREAM-AC-Akkus, nur über die EcoFlow-Cloud erreichbar)

### 24.1 Stromgünstig starten (`startplan.py`, `hub.plan_start`, `hub._step_start`)

- **Dialog** „„Datei“ drucken?“ (Datei auf dem Drucker: Druckdateien, Verlauf „Nochmal drucken“): Schalter
  „Stromgünstig – fertig bis ca. [Uhrzeit]“, aus bis zum Antippen. Er erscheint nur, wenn der Hub Börsenpreise und die
  Druckzeit der Datei kennt (`available`). Ist er an, zeigt der Dialog die Vorschau, z. B. „Start 23:00 · fertig ca.
  morgen 3:10 · spart ≈ 8 ct“. Der Knopf heißt dann „Einplanen“, der Text fragt, ob die Platte bis dahin leer bleibt.
  Dieses Bestätigen ist die ausdrückliche Erlaubnis, zur genannten Zeit ohne Zuschauer zu starten. Während die Vorschau
  rechnet, ist der Knopf gesperrt; geht der Schalter dabei aus, ist er sofort wieder frei und die späte Antwort zählt
  nicht. Die Logik liegt in `static/js/cheapstart.js` (ohne DOM, im Test unter node geprüft).
- **„Hochladen und drucken“** (Senden aus dem Browser und aus der Bibliothek) bietet denselben Schalter, wenn der Hub
  Börsenpreise hat (`PrinterState.power`), der Drucker gespeicherte Dateien startet (`capabilities.files`) und „Nur
  hochladen“ kann. Vor dem Hochladen kennt der Hub die Druckzeit noch nicht. Darum heißt der Knopf dann „Hochladen und
  einplanen“, und die Datei geht nur mit `mode` `upload` hoch. Ist der Auftrag fertig (`printerFileName`), fragt die
  Seite die Vorschau mit der Druckzeit der Datei (erneut, solange `reason` `estimate` ist) und schickt den Plan mit
  `expectAt` = deren Start. Ergibt die Vorschau „sofort“, wird nichts eingeplant und nichts gestartet: „Nicht
  eingeplant: … Die Datei liegt auf dem Drucker“. Jeder Fehler danach wird angezeigt, die Datei bleibt auf dem Drucker.
  Schließt jemand die Seite vor dem Ende des Hochladens, bleibt es beim Hochladen.
- **Vorgabe für „fertig bis“:** das nächste 7:30, wenn der Druck mit 20 min Puffer davor fertig wird, sonst
  jetzt + Druckdauer + 1 h (auf 5 min aufgerundet). Die Uhrzeit ist frei änderbar und meint ihr nächstes Vorkommen.
- **Dauer** = Anlaufzeit (gelernt, sonst 10 min; Heizen und Bett vermessen, volles Tempo) + Slicer-Schätzung × gelerntes
  Tempo (`pace_factor`). Zeit im Nachtfenster (22.2) läuft `QUIET_FACTOR` = **1,05** langsamer (gemessen, siehe 22.0;
  mit `speedlock` waren es geschätzte 1,35, mit halbem Tempo 1,62–1,77). Die Konstante steht oben in `startplan.py`. Ist „Ganz leise“ von Hand an (nicht durch die Nacht), gilt der Faktor für den ganzen
  Druck.
- **Startzeiten:** 15-Minuten-Raster ab jetzt, nie in der Vergangenheit und **nie mit dem Anlauf im Nachtfenster**:
  Startsequenz und Bettvermessung sind laut. Ein Start `s` ist nur erlaubt, wenn `[s, s + Anlaufzeit)` das Nachtfenster
  nicht berührt. Ende + **20 min** Puffer müssen vor „fertig bis“ liegen. Jede Viertelstunde des Drucks braucht einen
  Preis. Gibt es Startzeiten vor dem spätesten Start, aber keine erlaubte, ist der Grund `night`: „Kein erlaubter Start
  vor 7:30 (Nachtruhe) – startet sofort, fertig ca. …“.
- **Kosten** = Σ über die berührten Viertelstunden: Watt des Druckers (Druckkosten-Einstellung, Richtwert U1 150 W) ×
  Anteil der Viertelstunde × wirksamer Preis (24.3). Gleich teure Starts: der früheste.
- **In echtem Geld (seit 16.12.2026, 25.1):** Gerechnet und verglichen wird weiter mit dem (wirksamen) Börsenpreis.
  Gezeigt werden `savingCt`, `costCt` und `costNowCt` mit Mehrwertsteuer (× 1,19): Die Abgaben je kWh sind zu jeder
  Stunde gleich und gehören nicht zur Ersparnis. Grenze: Läuft der spätere Start länger (Nachtfenster), kosten die
  zusätzlichen kWh auch Abgaben – das steckt nicht in der gezeigten Ersparnis.
- **Jetzt statt Plan:** Spart kein Start mindestens **5 ct** (Börsenpreis) gegenüber „jetzt starten“, startet der Druck sofort wie
  bisher, über den normalen `startFile`. Das gilt auch ohne Preise für die ganze Druckzeit, ohne Druckzeit der Datei oder
  wenn „fertig bis“ nicht zu schaffen ist. Das Protokoll sagt warum: „Stromgünstig: Jetzt ist es am günstigsten –
  startet sofort, fertig ca. …“.
- **Vorschau:** `POST /api/printers/{id}/startPlan/preview` `{"path": "…", "finishBy": "07:30"}` (`finishBy` weglassen →
  Vorgabe; auch Epoch-Sekunden, höchstens 48 h voraus, sonst `400`) →

```json
{ "available": true, "mode": "plan", "at": 1797458400, "end": 1797473400, "endNow": 1797441000,
  "latest": 1797472800, "finishBy": 1797489000, "finishByText": "07:30", "savingCt": 8.44, "costCt": 7.19,
  "costNowCt": 15.62, "startUp": 600.0, "reason": null, "text": "Start 23:00 · fertig ca. morgen 3:10 · spart ≈ 8 ct" }
```

  Seit 16.12.2026 mit Mehrwertsteuer (siehe oben): dasselbe Beispiel ergibt `savingCt` 10.04, `costCt` 8.56,
  `costNowCt` 18.59 und „spart ≈ 10 ct“.

  `mode` `"now"` mit `reason` `late` | `prices` | `noPrices` | `small` | `cheapest` | `night` | `estimate`. `startUp` ist
  die Anlaufzeit in s, mit der gerechnet wurde (`null` ohne Druckzeit). Mitglieder dürfen sie abfragen (sie dürfen
  drucken).
- **Befehl** `{"command": "plan", "kind": "start", "path", "finishBy", "expectAt", "headMap"?, "confirm": true}` (`POST
  …/command`): rechnet neu und legt einen Plan an – oder startet sofort (siehe oben). Prüft wie `startFile`: `confirm`,
  Pfad, `headMap`, erreichbar, `files`-Fähigkeit, kein laufender Druck. Ein zweiter Startplan je Drucker → `409
  not_allowed_now`. Je Drucker läuft nur ein solcher Befehl zugleich (Sperre um Prüfung, Neuberechnung und Anlegen), so
  entstehen auch bei zwei gleichzeitigen Bestätigungen nie zwei Startpläne. Startet ein Mitglied so, meldet netzpi das
  wie einen Druckstart.
- **`expectAt`** (die Seite schickt es immer mit) ist die Zustimmung zu genau einem Start: der Start aus der Vorschau,
  die der Nutzer bestätigt hat (Epoch-Sekunden), oder `null` für „startet sofort“. Ein Plan entsteht nur, wenn die neue
  Rechnung einen Plan ergibt, dessen Start weniger als **60 s** von `expectAt` abweicht. Fehlt `expectAt` oder ist es
  `null`, gilt jeder Plan als Abweichung – ein API-Aufruf kann also keinen Plan für eine ungesehene Zeit anlegen. Bei
  jeder Abweichung (andere Zeit, Plan statt „sofort“, „sofort“ statt Plan) startet und plant der Hub nichts und
  antwortet `409 plan_changed` mit dem neuen Text („Die Strompreise haben sich geändert: Start morgen 0:00 · … Bitte noch
  einmal bestätigen.“, ohne `expectAt`: „Ohne bestätigte Startzeit wird nichts eingeplant: …“). Keine Zahl → `400`.
  So startet nie ein Druck sofort, wenn der Dialog „Einplanen“ zeigte, und nie zu einer anderen Zeit als gezeigt.
- **Plan** in `plans.json`: `{"kind": "start", "path", "headMap", "at", "end", "latest", "finishBy", "startUp",
  "saving", "seen": {"state", "file"}}`. `latest` ist der späteste Start, der „fertig bis“ noch schafft. `startUp` ist
  die Anlaufzeit der Rechnung. `seen` hält den Druckerzustand beim Bestätigen fest.
- **Ab `at`:** derselbe Weg wie jeder geplante Befehl (23.2) mit `startFile` – alle Prüfungen von `_plan` und
  `_guard_busy`, die Kopfzuordnung aus dem Dialog. Der Plan wartet, solange der Drucker nicht frei ist (Makro, Befehl,
  Upload, offline, Klipper nicht bereit), solange es Nacht ist und solange jetzt + `startUp` ins Nachtfenster reichen
  würde (ein Plan von 21:30 mit 20 min Anlauf startet um 21:45 nicht mehr). Er wartet aber **nie über `latest`**
  hinaus: danach entfällt er mit Grund („der Drucker war bis 3:00 nicht frei – fertig bis 7:30 ist nicht mehr zu
  schaffen“).
- **Entfällt** (mit Grund im Protokoll, ohne zu starten):
  - durch „Stopp“, auch vor `at`;
  - wenn inzwischen ein Druck läuft oder einer endete (`complete`, `cancelled` oder `error` mit anderem Stand als
    `seen`). Dann ist die Platte vielleicht nicht frei.
  - nach einem Neustart von MakerSlice, wenn `at` schon mehr als 15 min vorbei ist („ohne dich startet ein Druck nur
    pünktlich“);
  - wenn der Start fehlschlägt (Fehler oder Zeitüberschreitung). Ein Druckstart wird nie von selbst wiederholt.
- **Liste:** `PrinterState.plans` `{"id", "kind": "start", "at", "afterPrint": false, "path", "end", "finishBy",
  "text": "Druck „box.gcode“: Start 23:00 · fertig ca. morgen 3:10 · spart ≈ 8 ct"}`. Die Seite zeigt ihn im Block
  „Auftrag“ mit „Abbrechen“ (`planCancel`), offline im Block „Nicht erreichbar“.

### 24.2 Trocknen bei Bedarf (`hub._watch_humidity`, `hub._humid_dry`)

- **Auslöser:** Die Feuchte einer ACE-Box (`units[].humidity`) liegt über der Grenze ihres empfindlichsten Materials
  (`hub.DRY_LIMIT`: PA 30 %, TPU 35 %, PC 35 %, PETG 40 %, ASA/ABS 45 %, PLA 55 %; ohne bekanntes Material 55 %). Sie
  muss **60 min beobachtete Zeit** darüber bleiben. Material je Box wie 23.3 (`box_materials`); eine Box ohne Spule zählt
  nicht.
- **Beobachtete Zeit:** Gezählt wird nur der Abstand zwischen zwei aufeinanderfolgenden beobachtbaren Abfragen (wie bei
  neuen Spulen, 23.3), die beide über der Grenze lagen – nach Systemuhr und monotoner Uhr, die kleinere zählt. Die
  Stunde beginnt neu
  - bei einer Lücke (offline, Klipper nicht bereit, kein ACE, Wechsel, Box getrennt) und bei mehr als **10 min**
    zwischen zwei beobachtbaren Abfragen;
  - bei einem Wert auf oder unter der Grenze;
  - bei einer übersprungenen Abfrage: während eines Befehls des Hubs, eines Makros (`klipperBusy`) oder eines Drucks.
    40 min feucht, 2 h Druck und 20 min danach sind also keine Stunde;
  - nach einem Neustart.
- **Nicht**, wenn die Box in den letzten **24 h** trocknete oder ein `dry`-Plan für sie ohne Trocknen wegfiel. Das gilt
  für jeden `dry`-Plan der Box – neue Spule wie Feuchte –, ob von Hand abgebrochen (`planCancel`), durch „Stopp“
  gestrichen oder aus einem anderen Grund entfallen. Dabei beginnt auch die laufende Feuchte-Stunde neu. Ebenso nicht,
  wenn es schon einen `dry`-Plan für die Box gibt. „Trocknet“ heißt: bei einer Abfrage gesehen (`drying`), oder ein Plan
  hat es gestartet. Gemerkt in `plans.json` → `dried` (`{Drucker: {Box: Epoch}}`), das Trocknen höchstens alle 10 min
  geschrieben.
- **Plan:** `dry` mit `"reason": "humid"`, `auto`. Temperatur, Dauer, Sicherungen und Ablauf wie 23.2/23.3. Das
  Protokoll sagt: „ACE 1: Feuchte 48 % seit über 1 h über 40 % (PETG, PLA) – geplant: Trocknen 45 °C · 9 h ab 23:00
  (günstigster Strom, Ø 11,5 ct/kWh)“.
- **Platz** (gilt auch für neue Spulen, 23.3):
  - Deckt der Sonnenstrom-Überschuss jetzt den Trockner (**120 W**), beginnt das Trocknen in 10 min statt im billigsten
    Fenster. Überschuss = Solar − Hausverbrauch, falls die STREAM einen meldet, sonst Solar. Text „(Sonnenstrom)“,
    `"solar": true` am Plan.
  - Sonst `cheapest_window` der nächsten 20 h auf den wirksamen Preisen für 120 W (24.3), ohne Preise in 10 min.
  - Ein aufgehaltener Plan (> 30 min zu spät) sucht nur dann neu, wenn die Sonne den Trockner gerade nicht deckt.

### 24.3 EcoFlow-Bilanz (`ecoflow.py`)

- **Quelle:** EcoFlow IoT Open API, EU-Host `https://api-e.ecoflow.com` (in `outbound.API_HOSTS`):
  `GET /iot-open/sign/device/quota/all?sn=<Seriennummer>`.
- **Signatur:** HMAC-SHA256 mit dem Secret Key über die Parameter, flach und nach Schlüssel sortiert (`a.b=1`,
  `a[0]=2`, `sn=…`), dann `accessKey=…&nonce=…&timestamp=…`. `nonce` hat 6 Ziffern und ist je Anfrage neu,
  `timestamp` in ms. Kopfzeilen: `accessKey`, `nonce`, `timestamp`, `sign` (Hex, klein). Geprüft am Rechenbeispiel der
  öffentlichen Entwickler-Dokumentation (Test). Der Secret Key verlässt den Pi nie.
- **Antwort** `{"code": "0", "message": "Success", "data": {…}}`, ein anderer `code` ist ein Fehler. Die Schlüssel
  heißen je Gerät und Firmware verschieden. Für jeden Wert gibt es Kandidaten, der erste vorhandene gilt. Verschachtelte
  und vorangestellte Schlüssel (`bms.soc`, `20_1.soc`) zählen auch mit ihrem letzten Teil:
  - Solar (W): `powGetPvSum`, `pvPowerSum`, `totalPvPower`, `pvPower`, `solarPower`, `solarWatts`, `pvWatts`, sonst die
    Summe von `powGetPv`, `powGetPv1`…`powGetPv4`
  - Akku (%): `cmsBattSoc`, `bmsBattSoc`, `f32ShowSoc`, `cmsBmsSoc`, `batSoc`, `bmsSoc`, `soc`
  - Netz (W): `powGetSysGrid`, `gridConnectionPower`, `sysGridPwr`, `powGetGrid`, `gridPower`, `gridWatts`
  - Hausverbrauch (W): `powGetSysLoad`, `sysLoadPwr`, `homeLoadPower`, `loadPower`, `sysLoad`

  Die Namen der erhaltenen Schlüssel stehen einmal je Zugangsdaten im Journal (Stufe INFO), sobald eine Antwort mit
  `code` `"0"` kommt – vor der Prüfung auf bekannte Werte, also auch bei „keine bekannten Werte in der Antwort“. Nie
  Werte, nie Zugangsdaten; trägt ein Name die Seriennummer, steht sie gekürzt da („TEST…01“). Auf der echten Anlage
  (16.12.2026, nachts): Solar `powGetPvSum` 0, Akku `cmsBattSoc` 31 %, Netz `powGetSysGrid` 356 W, Hausverbrauch
  `powGetSysLoad` 356 W – Netz positiv = Bezug. `powGetBpCms` (Akkuleistung, Vorzeichen unbekannt) wird nicht gelesen;
  25.2 leitet den Akku aus der Bilanz ab. Bei einer Antwort ohne
  einen bekannten Wert hängt `GET /api/energy` für den Besitzer die Namen an `error` an („keine bekannten Werte in der
  Antwort – erhaltene Schlüssel: …“); Mitglieder sehen nur den Fehler.
- **Abruf – sparsam:** alle **5 min eine Anfrage** an **ein Gerät** (die Haupteinheit der Anlage, die Akkustand, Netz
  und Hausverbrauch meldet), nur mit hinterlegten Zugangsdaten und ohne Pause. Sofort nach dem Sichern neuer Daten.
  Bis 17.12.2026 fragte der Hub jede Minute alle Geräte (rund 240 Anfragen je Stunde); an dem Tag verlor EcoFlow den
  Zugriff auf den Stromzähler (Tibber Pulse). Seitdem gilt:
  - **Haupteinheit finden** (ein „Rundruf“): Geräteliste (`GET /iot-open/sign/device/list`) und je Online-Gerät eine
    Anfrage – nur solange keine Haupteinheit bekannt ist (nach neuen Zugangsdaten, oder wenn sie dreimal in Folge
    keinen Systemwert meldete), höchstens alle 30 min. Dazwischen wird nur ein Gerät gefragt: die eingetragene
    Seriennummer, ohne sie das erste Gerät der Liste. Die
    Haupteinheit ist das Gerät mit Akkustand, Netz oder Hausverbrauch ≠ 0 (bei mehreren das mit dem höchsten
    Akkustand); ihre Seriennummer steht als `main` im Tresor neben den Zugangsdaten und übersteht Neustarts.
  - **Pause:** `PUT /api/energy/pause` `{"paused": true | false}` (nur Besitzer) → wie `GET /api/energy`. Pausiert
    geht keine einzige Anfrage an EcoFlow (`ecoflow_pause.json` im Zustandsordner, übersteht Neustarts); die letzten
    Werte altern aus. Fortsetzen fragt sofort. Neue oder gelöschte Zugangsdaten beenden die Pause. Protokoll:
    „EcoFlow: Abfrage pausiert“ / „EcoFlow: Abfrage läuft wieder“. Auf der Seite: Schalter „Abfrage pausieren“.
  - Solange der Abruf scheitert, verdoppelt sich die Pause: 5, 10, 20, höchstens 30 min. Nach dem nächsten Erfolg oder
    neuen Zugangsdaten wieder 5 min.
  - Ein Live-Wert gilt 12 min als „jetzt“ (Planung, Aufteilung im Bericht), die Druckerseite zeigt ihn 20 min.

  Ein Ausfall steht als eine Zeile im Journal (Warnung bis zum nächsten Erfolg, dann „EcoFlow wieder abrufbar“). Jeder
  neue Wert geht an `EcoFlow.listeners` (der Hub: Akku-Mischung, 25.2).
  `outbound.py` schreibt diese Aufrufe nur auf Stufe Debug (`request(…, quiet=True)`). Die letzten Werte bleiben. Nichts
  davon wirft in die Abfragen der Drucker. Schalter wie 23.1 (`MAKERSLICE_POWER_PRICES`): mit `--dev-user`,
  Test-Endpunkten und in `Config` ohne `load()` aus.
- **Zugangsdaten:** im Tresor `secrets/ecoflow.json` (0600, 13.2), nie in einer Antwort, im Protokoll oder Journal.
  - `GET /api/energy` → `{"ecoflow": {"configured", "accessKey": "hinterlegt" | null, "secretKey": "hinterlegt" | null,
    "serial": "BK61…21" | null, "live": {"solarW", "socPercent", "gridW", "loadW", "at"} | null, "error", "profileDays",
    "paused": bool, "pollSeconds": 300}}`.
    Lesen dürfen alle; die Schlüsselnamen in `error` bekommt nur der Besitzer (siehe oben).
  - `PUT /api/energy` `{"accessKey"?, "secretKey"?, "serial"?}`: nur Besitzer. Leere oder fehlende Felder bleiben, wie
    sie sind. Keys 8–128 Zeichen `[A-Za-z0-9_-]`, Seriennummer 6–40 Buchstaben/Ziffern (groß gespeichert), sonst `400`.
    Seit 18.12.2026 reichen die beiden Keys (`configured: true`): Die Geräte kommen aus der Geräteliste des Kontos.
    Die Seriennummer ist freiwillig und wird, wenn eingetragen, zuerst gefragt. Ohne Seriennummer und ohne Gerät
    in der Liste steht in `error`: „EcoFlow nennt kein Gerät für diese Schlüssel – bitte die Seriennummer eines
    STREAM-Geräts eintragen“.
  - `DELETE /api/energy`: nur Besitzer, löscht die Datei.
  - Die Seite: Einstellungen → „Energie“ → „EcoFlow-Speicher“ (`#/einstellungen/energie`), nur für den Besitzer.
- **Solarprofil:** Mittel der Watt je Viertelstunde des Tages über die letzten **14 Tage**, in `solar_profile.json` im
  Zustandsordner. Geschrieben höchstens einmal je Viertelstunde und beim Beenden. Erwartet für eine Viertelstunde: das
  Mittel der Tagesmittel. Für die laufende Viertelstunde gilt der Live-Wert (höchstens 12 min alt). Ohne Daten gilt 0.
  Tage vor heute − 13 zählen nie, auch wenn tagelang kein Wert kam und sie deshalb noch nicht gelöscht sind
  (`expected`, `profileDays`).
- **Wirksamer Preis** für jede Planung (Startplan 24.1, Trocknen 23.3/24.2): Börsenpreis × max(0, 1 − erwarteter
  Solarstrom / Last). Last = Watt des Druckers bzw. 120 W fürs Trocknen. **Strom aus dem Akku zählt in der Planung
  zum Börsenpreis** (nicht kostenlos): Er fehlt später im Haus. Die Abrechnung nach dem Druck (25.2) zählt ihn dagegen
  nach seiner Herkunft: aus der Sonne 0, aus dem Netz zum Netzpreis.
- **Seite:** Die Preiszeile im Material-Block (25.1) bekommt „· Solar jetzt 420 W · Akku 85 %“ (`PrinterState.power.solar` =
  `{"watts", "soc"}`, aus einem Wert, der höchstens 15 min alt ist). Ohne Zugangsdaten oder Werte fehlt das Feld, und
  alles verhält sich wie vorher.
- **Nicht geprüft** (keine echte Anlage im Test): die Schlüsselnamen der STREAM Ultra. Offen ist auch das Vorzeichen von
  „Netz“ (Bezug oder Einspeisung). Die Herkunft des Stroms (25.2) rechnet mit „positiv = Bezug“; dafür spricht der echte
  Nachtwert (Netz 356 W = Hausverbrauch 356 W bei Sonne 0). Ob die EU-Cloud für dieses Gerät
  `quota/all` liefert, ist ebenfalls nicht geprüft. Die Journalzeile „EcoFlow-Schlüssel in der Antwort: …“ (INFO) zeigt
  nach dem ersten Abruf, welche Kandidaten passen – bei „keine bekannten Werte“ auch die Seite „Energie“ des Besitzers.

**Akku-Tagebuch** (`akkutagebuch.py`, seit 18.12.2026): nach jeder erfolgreichen EcoFlow-Abfrage (alle 5 min, kein
zusätzlicher Aufruf) eine Zeile in `<state>/akku-tagebuch/JJJJ-MM-TT.csv` (`;`-getrennt, Kopfzeile, 120 Tage):
`zeit;soc;akku_w;pv_w;netz_w;last_w;netzanschluss_w;reserve_soc;min_soc;max_soc;ki;eigen;einspeisung;preis_ct` –
Werte der Haupteinheit roh (`powGetBpCms`, `powGetPvSum` ungeschönt, Schalter des KI-Modus 0/1), dazu der Tibber-Preis
des Augenblicks. Für die spätere Auswertung zusammen mit der Minutenaufzeichnung des Zählers auf pi2
(`tools/meterbridge`). Keine Schnittstelle; schreibt nie in den Browser oder das Journal (außer einer Zeile, wenn der
Ordner nicht schreibbar ist).

## 25. Strompreis mit Abgaben, Herkunft des Stroms, CO₂ und Bericht nach dem Druck

Ziel: nach jedem Druck in ein paar Zeilen sehen, was er gekostet hat, woher sein Strom kam (Netz, Akku, Sonne) und wie
viel CO₂ dahintersteckt – ohne neue Einstellung außer den zwei Zahlen des eigenen Tarifs.

Wünsche vom 16.12.2026:
- „Der Strom kostet mich jetzt grad 30 Cent und später 28,4 Cent inklusive netzendgelte. Packe das mal mit drauf und gib
  mir am Ende jeden Drucks eine Übersicht mit Kostenaufschlüsselung etc. aus“
- „Ich möchte auch den Anteil an solarstrom oder aus in Batterien zwischengespeicherten solarstrom separiert aufgelistet
  haben. Inklusive co2 Abdruck. Gerne als kurzer Bericht nach Auftragsende“

### 25.1 Dein Strompreis (`costs.end_price`)

- **Formel:** Dein Preis = Börsenpreis × (1 + Mehrwertsteuer) + Aufschlag. Vorgaben: **19 %** und **15,3 ct/kWh**. Der
  Aufschlag fasst Netzentgelte, Steuern, Umlagen und die Gebühr des Anbieters zusammen. Er ist an zwei Werten des
  Besitzers angepasst (dynamischer Tarif, Tibber): Börse 12,3 ct → bezahlt 30,0 ct (Formel 29,9 ct), Börse 11,0 ct →
  bezahlt 28,4 ct (Formel 28,4 ct).
- **Einstellungen** bei den anderen Kosten-Einstellungen (`costs.json`, `HUB_FIELDS`): `vatPercent` (0…100 %) und
  `surchargeCt` (0…100 ct/kWh), je mit `…Default` und `…Typical` wie in 5.6. Ändern mit `PUT /api/costs` (nur
  Besitzer, `null` = Richtwert; falscher Wert → `400 invalid`: „Bitte 0 bis 100 %.“, „Bitte 0 bis 100 ct pro kWh.“).
  Protokoll: „Mehrwertsteuer auf den Börsenpreis: 19 %“, „Abgaben und Netzentgelte: 15,3 ct/kWh“.
- **Seite:** Einstellungen → Energie → Block „Strompreis“ (Zeile „Strompreis & EcoFlow“, nur Besitzer): „Dein Strompreis =
  Börsenpreis × 1,19 + 15,3 ct“, darunter beide Zahlen zum Antippen (Eingabedialog, „-“ = Richtwert) und, wenn ein
  Drucker Preise kennt, „Jetzt: Börse 12,3 ct → 30,0 ct/kWh für dich.“
- **Preiszeile am Drucker** (Material-Block, 23.3): „Strom jetzt 30,0 ct/kWh (Börse 12,3 ct) · am günstigsten
  0:30–4:30 (28,4 ct)“ – dein Preis zuerst, der Börsenpreis in Klammern. `PrinterState.power.nowTotal` und
  `cheapest.avgTotal` (ct/kWh, 2 Stellen). Der günstigste Block wird weiter nach dem Börsenpreis gesucht.
- **Stromgünstig starten** (24.1) sucht weiter nach dem Börsenpreis und zeigt die Ersparnis in echtem Geld (× 1,19).
- **Ohne Börsenpreis** für eine Viertelstunde gilt der feste Strompreis `kwhPrice` (5.6, Richtwert 0,35 €/kWh).
- **Mit Tibber-Schlüssel** (26) gilt für jede Viertelstunde, für die Tibber einen Preis liefert, dieser statt der
  Formel. Die Formel ist dann nur noch die Schätzung für Viertelstunden ohne Tibber-Preis.

### 25.2 Herkunft des Stroms (`printreport.py`)

**Messen, solange ein Druck läuft** (`printing` oder `paused`): bei jeder Abfrage des Druckers (2 s mit Zuschauern, sonst
30 s). Die Energie seit der letzten Abfrage = Watt des Druckers (Kosten-Einstellung, Richtwert U1 150 W) × Zeit. Eine
Lücke über 5 min (MakerSlice aus, Drucker nicht erreichbar) wird nicht aufgefüllt. Diese Energie wird aufgeteilt wie
der Hausverbrauch in diesem Moment, mit den EcoFlow-Werten, wenn sie höchstens 12 min alt sind:

- P = Watt des Druckers, L = Hausverbrauch (`loadW`), S = Sonne (`solarW`), G = Netz (`gridW`, positiv = Bezug).
- Akku-Abgabe B = max(0, L − G − S), aus der Bilanz. So spielt das unbekannte Vorzeichen von `powGetBpCms` keine Rolle.
- Anteile am Hausverbrauch: Sonne direkt min(S, L) / L, Akku B / L, Netz den Rest. Die Sonne deckt zuerst, dann der
  Akku, das Netz den Rest; die Summe ist immer 1. Bei stimmigen Werten ist das die anteilige Aufteilung P × min(S, L)/L,
  P × B/L, P × G/L. Lädt das Netz den Akku, während die Sonne das Haus deckt, bekommt der Drucker nur Sonne.
- Ohne EcoFlow-Werte oder bei L ≤ 0: alles Netz. Ohne Netzwert: der Rest nach der Sonne ist Netz.

**Herkunft des Akkustroms** (Akku-Mischung): Bei jedem EcoFlow-Wert (alle 5 min, auch ohne Druck; zwischen zwei Werten
dürfen höchstens 15 min liegen, sonst wird die Lücke nicht gefüllt) zählt der Hub, was in
den Akku geht, und hält es in `print_energy.json` fest:

- Ladung C = max(0, S + G − L). Davon aus der Sonne min(max(0, S − L), C), aus dem Netz der Rest. Das Netz lädt den Akku
  z. B. bei EcoFlows „intelligentem Zeitplan“ in billigen Stunden. In den einfachen Fällen sind das die Formeln
  max(0, S − L) bzw. max(0, G − L); was eingespeist wird, lädt nicht.
- Entladung B nimmt Sonne und Netz anteilig heraus.
- Liegt zwischen zwei Werten mehr als 5 min, zählt die Lücke nicht.
- Der Sonnenanteil des Gezählten ist der Anteil des Akkustroms eines Drucks: „Akku 0,2 (~80 % Sonne)“. Solange nichts
  gezählt ist (frisch eingerichtet) oder alles Gezählte verbraucht ist, ist die Herkunft unbekannt: „Akku 0,2“ ohne
  Anteil.

**Abrechnen am Druckende:** Jede Viertelstunde des Drucks hat die kWh aus Sonne, Akku (davon aus Sonne, aus Netz) und
Netz. Am Ende wird alles auf die kWh des Kostenbuchs skaliert (Druckzeit × Watt, 5.6). Eine Lücke oder ein Druck, der
vor diesem MakerSlice begann, zählt also wie der Schnitt der gemessenen Zeit. Gibt es keine einzige Messung, gilt die
kWh des Kostenbuchs über die Viertelstunden des Drucks als Netz.

- **Netz:** kWh je Viertelstunde × dein Preis dieser Viertelstunde (25.1).
- **Sonne direkt:** 0 €.
- **Akku:** Der Sonnenanteil kostet 0 €. Der Netzanteil kostet den Durchschnittspreis des Drucks, ebenso Akkustrom
  unbekannter Herkunft (lieber zu teuer als eine Ersparnis, die nicht gesehen wurde).
- **Ø ct/kWh** = Kosten des Netzstroms / Netz-kWh; ohne Netzstrom der zeitliche Schnitt deiner Preise über den Druck.
- Diese Stromkosten stehen auch im Kostenbuch (`electricity`, 5.6) und damit im Verlauf und in den Monatssummen.

**Speichern:** `print_energy.json` im Zustandsordner (0600, atomar): `battery` = `{"sun", "grid", "at"}` (kWh),
`prints` = je Druck unter „Drucker|Start“ seine Viertelstunden, `reports` = die letzten 200 Berichte. Geschrieben wird
höchstens jede Minute, solange ein Druck läuft (sonst alle 15 min), sofort beim Druckende und beim Bericht, und beim
Beenden. Startet MakerSlice während eines Drucks neu, geht der Hub mit demselben Eintrag weiter: gleicher Drucker,
gleiche Datei, Start höchstens 15 min daneben. Ein Drucker, der keine Druckzeit meldet (Bambu), beginnt dann einen neuen
Eintrag. Ein laufender Eintrag ohne Messung seit 48 h fällt weg.

### 25.3 CO₂

- **Netz:** CO₂-Intensität des deutschen Stromnetzes von Energy-Charts (Fraunhofer ISE):
  `GET https://api.energy-charts.info/co2eq?country=de&start=<Tag>&end=<Tag>` über `outbound.py` (13.3), ohne
  Schlüssel. Gesendet werden nur Land und Tage. Antwort: `unix_seconds[]`, `co2eq[]` (gemessen) und `co2eq_forecast[]`
  in g CO₂e/kWh, 15-Minuten-Raster (Stundenwerte gelten für ihre vier Viertelstunden).
- **Je Viertelstunde** der gemessene Wert, sonst die Vorhersage, sonst der Richtwert **380 g/kWh** (deutscher Strommix,
  UBA 2023: 380 g, 2024: 363 g – eine Schätzung).
- **Abruf** zusammen mit den Börsenpreisen (23.1): gleicher Zeitplan, gleiche Datei `power_prices.json` (`co2`), gleich
  lange gehalten (− 50 h bis + 36 h). Ein Ausfall steht einmal im Journal („CO₂-Werte des Stromnetzes nicht abrufbar“).
  Die Preise kommen trotzdem.
- **Strom eines Drucks:** Netz-kWh je Viertelstunde × Intensität dieser Viertelstunde. Sonne 0. Akkustrom aus dem Netz
  (und unbekannter Herkunft) × die mittlere Netz-Intensität des Drucks. Hatte mehr als die Hälfte der kWh keinen Wert,
  steht „Richtwert“ dabei.
- **Material** (von der Herstellung bis zum Werkstor, grobe Schätzwerte aus veröffentlichten Ökobilanzen der Kunststoffe,
  für keine Marke gemessen): Gramm je Kopf × Faktor des Materials in diesem Kopf.

| Material | kg CO₂e je kg |
|---|---|
| PETG | 3,4 |
| PLA | 2,0 |
| PLA-Glow (PLA mit Untertyp oder Name „Glow“) | 2,5 |
| alles andere | 3,0 |

- **Anzeige:** „≈ 850 g“ unter 1 kg (ganze Gramm), sonst „≈ 1,4 kg“ (eine Nachkommastelle).

### 25.4 Bericht nach dem Druck

**Wann:** an jedem Druckende `complete`, `cancelled` oder `error` – dort, wo auch das Kostenbuch bucht (5.6), nach dem
Kosteneintrag. Abgebrochene und fehlgeschlagene Drucke zählen Material bis zum Fortschritt wie das Kostenbuch.

**Genau einmal je Druckende, auch über Neustarts:**
- Der Bericht wird in `print_energy.json` festgehalten und der Eintrag des Drucks gelöscht, bevor er rausgeht. Gleicher
  Drucker, gleiche Datei und Ende höchstens 10 min daneben → kein zweiter Bericht. Das gilt auch, wenn der Status
  flattert oder MakerSlice danach neu startet.
- Beim Druckende wird der Eintrag als beendet markiert (Zustand, Fortschritt, Druckzeit, Ende). Startet MakerSlice neu,
  bevor der Bericht fertig ist, läuft beim ersten Status nach dem Start derselbe Weg noch einmal. Rollen-Füllstand,
  Kostenbuch und Bericht zählen jedes Ende nur einmal.
- Endet ein Druck, während MakerSlice aus ist: Der Eintrag läuft dann noch. Meldet der Drucker beim ersten Status dieselbe
  Datei als `complete`/`cancelled`/`error` und eine Druckzeit (Klipper `total_duration`), gilt Ende = Start + Druckzeit.
  Der Druck wird dann gebucht und berichtet, als hätte der Hub das Ende gesehen. Sonst (Bambu, Zeiten passen nicht)
  fällt der Eintrag ohne Bericht weg.
- Wechselt ein laufender Druck nach `standby` oder `unknown`, gibt es nichts zu buchen und keinen Bericht.

**Zugestellt:**
- (a) **An dich über netzpi** auf dem Weg der Druckmeldungen (18): `art` `report` (fertig, Gruppe „Druck fertig“) bzw.
  `reportFailed` (abgebrochen/Fehler, Gruppe „Fehler und Abbruch“), Stufe `info`. Es gelten dieselben Schalter und die
  Stundengrenze, aber kein Entprellen und kein Kamerabild („Druck fertig“ bringt das Bild der letzten Schicht).
  Titel = erste Zeile („‹Drucker›: ✅ Fertig: ‹Datei›“), Text = die übrigen Zeilen. Berichte, die entstehen, bevor die
  Meldungen nach einem Start bereit sind, warten (höchstens 20).
- (b) **Protokoll:** ein Eintrag der Stufe `info` mit allen Zeilen. Die Protokollseite zeigt die Zeilenumbrüche.
- (c) **Verlauf:** `GET /api/printers/{id}/history` gibt jedem Auftrag `report` = `{"title", "lines"}` oder `null`
  (Zuordnung wie `cost`: gleiche Datei, Ende höchstens 15 min daneben). Die Zeile bekommt „Bericht“ zum Aufklappen.

**Format** – kurz, keine Leerzeile, eine Zeile ohne Daten fehlt. Beispiel:

```
✅ Fertig: Nacht_17-12_8Paare_2Linse
19:14–5:48 · 10 h 34 min (Slicer 7 h 49 min)
Strom 1,6 kWh: Netz 1,4 · Akku 0,2 (~80 % Sonne) · Sonne direkt 0,0 kWh
Kosten 4,02 €: Material 0,65 € · Strom 0,41 € (Ø 29,1 ct/kWh) · Maschine 2,96 € · je Teil 0,24 € (17 Teile)
CO₂ ≈ 900 g: Strom 700 g (Netz Ø 480 g/kWh) · Material 200 g
Hinweise: keine
```

- **Titel:** „✅ Fertig“, „⛔ Abgebrochen“ oder „⚠️ Fehler“ und der Dateiname ohne Ordner und ohne `.gcode`.
- **Zeit:** Start–Ende (Ortszeit) · Druckzeit des Kostenbuchs (Aufheizen und Pausen mit), dazu die Schätzung des
  Slicers. Ohne Druckzeit „Ende 5:48“.
- **Strom:** kWh mit einer Nachkommastelle ab 1 kWh, darunter zwei. Der Sonnenanteil des Akkus ist auf 5 % gerundet und
  fehlt, wenn die Herkunft unbekannt ist. Ohne EcoFlow-Werte während des Drucks: „Strom 0,42 kWh: Netz 0,42 kWh (ohne
  EcoFlow-Werte)“.
- **Kosten:** aus dem Kostenbuch (Material + Strom + Maschine, 5.6). Hatte mehr als die Hälfte der kWh keinen
  Börsenpreis, steht „fester Preis“ beim Ø. „je Teil“ nur bei mehr als einem Teil; ab zwei Teilearten steht stattdessen die Zeile „Je Stück“ (25.6). „durch Sonne gespart“ am Ende der Stromzeile: was die kWh aus der Sonne (direkt und über den Akku) in ihren Viertelstunden aus dem Netz gekostet hätten (`sunSavedCt`); nur ab 1 ct. Die Teile
  kommen aus Klippers `exclude_object`-Liste des Drucks, also aus den `EXCLUDE_OBJECT_DEFINE` des G-Codes, gezählt wie
  `parts` (5.6). Nicht mitgezählt werden Prime-, Wipe- und Purge-Türme (`gcodecheck.is_helper`, gilt jetzt auch für „je
  Teil“ vor dem Druck) und während des Drucks gestoppte Objekte. Ohne Kosteneintrag (unter 1 Cent) fehlt die Zeile.
- **CO₂:** siehe 25.3.
- **Hinweise:** die Hinweise des Vorab-Checks (21) zum gedruckten G-Code in der Bibliothek (höchstens 3), „keine“, wenn
  er ohne Hinweis geprüft ist. Liegt der G-Code nicht in der Bibliothek oder wird er nicht geprüft, fehlt die Zeile.

### 25.5 Annahmen und Grenzen

- Der Drucker zieht über den ganzen Druck seine eingestellte mittlere Leistung (Watt der Kosten-Einstellung) – wie im
  Kostenbuch. Ein Messgerät an der Steckdose macht die Zahl genauer.
- Der Drucker hängt am Hausverbrauch, den die STREAM misst, und bekommt dieselbe Mischung wie das ganze Haus (anteilige
  Aufteilung, keine Zuordnung einzelner Geräte).
- `loadW` ist der Hausverbrauch ohne das Laden des Akkus, `gridW` positiv = Bezug. Das passt zum echten Nachtwert, ist
  aber nicht mit einer Ladung aus dem Netz geprüft.
- Die Akku-Mischung zählt nur, was MakerSlice gesehen hat: keine Akkugröße, keine Ladeverluste, keine Zeit, in der
  MakerSlice oder EcoFlow aus war. Was vorher schon im Akku war, hat keine bekannte Herkunft.
- Der Aufschlag von 15,3 ct ist aus zwei Werten angepasst. Ändert der Anbieter Netzentgelte oder Gebühren, gehört die
  Zahl auf der Seite „Energie“ angepasst.
- CO₂ des Materials sind grobe Schätzwerte. Der Richtwert 380 g/kWh gilt nur, wenn Energy-Charts keinen Wert hat.
- Die Ersparnis im Startdialog (24.1) enthält die Abgaben auf zusätzliche kWh eines länger laufenden Nachtdrucks nicht.

### 25.6 Kosten je Teileart (`partcosts.py`, `tools/cloudslice/gcode_parts.py`)

Wunsch: Auf einer Platte mit fünf Spinnern und sechs kleinen Anhängern sagt „je Teil = Summe / 11“ über keins von
beiden etwas. Der Bericht nennt deshalb, was **ein Stück jeder Art** gekostet hat.

- **Woher die Zahlen kommen:** Der Slice-Schritt (`orca_slice.py`, also Mac-Dienst, lokales Slicen und GitHub) geht
  einmal durch die fertige Druckdatei und schreibt je Objekt Kommentarzeilen **vor den Einstellungsblock** des Slicers
  (`; CONFIG_BLOCK_START`; ohne Block ans Dateiende). Schätzung und Einstellungen bleiben so ganz am Ende stehen, wo
  Drucker und Hub sie lesen. Der Durchlauf kostet am Mac 2 s für 40 MB, auf dem Pi 72 s – deshalb nicht dort.

  ```
  ; MakerSlice parts 1: objects=12 other_s=188.1 other_g=0,0,0.57,0.33
  ; MakerSlice part: {"n":"Kugel-Gyro_Linse_3_id_9_copy_0","s":3913.0,"g":[0.0,0.0,16.24,0.8],"b":[68.2,204.2,129.8,265.8]}
  ```

  `n` Objektname wie bei Klipper (`EXCLUDE_OBJECT_START`), `s` Sekunden Arbeit an diesem Objekt (Weg / Vorschub, ohne
  Beschleunigung – ein Anteil, keine Uhrzeit), `g` Gramm je Kopf der Datei (Netto-Förderung: Rückzug und Rückkehr heben
  sich auf; Dichte und Durchmesser aus den Slicer-Einstellungen der Datei), `b` Rechteck des Gedruckten. `other_*`:
  alles außerhalb eines Objekts (Start, Ende, Spülturm, Wege). Die Summe der Gramm trifft die Angabe des Slicers
  (geprüft: 98,37 g gegen 98,37 g, 6,73 g gegen 6,76 g).
- **Arten** (`kinds`): Kopien und nummerierte Objekte sind eine Art („Kugel-Gyro Linse 3“ → „Kugel-Gyro Linse“, 5×).
  Eine Einlage oder Schrift, die auf einem größeren Körper mit anderem Namen liegt, gehört zu diesem Körper (Regel wie
  `gcodecheck.parts`, 60 % Überdeckung). Spülturm und Windschutz sind kein Stück; ihr Anteil wird verteilt.
- **Aufteilung** (`split`) der echten Kosten aus dem Kostenbuch: Material nach den Gramm der Art je Kopf zum Preis
  dieses Kopfes (der Abfall eines Kopfes geht mit seinem Filament; die Zuordnung Datei-Kopf → druckender Kopf wird
  beachtet), Strom und Maschine nach dem Zeitanteil. Die Arten ergeben zusammen die Summe des Kostenbuchs.
- **Im Bericht** (25.4): ab zwei Arten eine eigene Zeile nach der Kostenzeile statt „je Teil“, die teuersten vier Arten,
  danach „und N weitere Arten“; dazu im Bericht `"kinds": [{"name", "count", "material", "electricity", "machine",
  "total", "each"}]` (Euro). Eine Art: wie bisher „je Teil“.

  ```
  Kosten 3,54 €: Material 0,79 € · Strom 0,41 € (Ø 31,5 ct/kWh) · Maschine 2,34 €
  Je Stück: Kugel-Gyro Linse 0,58 € (5×) · ITM 0,14 € (3×) · TELIX 0,09 € (3×)
  ```
- **Grenzen:** nur für fertig gedruckte Aufträge (ein Abbruch wird nicht aufgeteilt) und nur für Dateien, die seit
  dieser Fassung über MakerSlice geslict wurden und in der Bibliothek liegen. Alles andere: „je Teil“ wie bisher. Der
  Zeitanteil kennt keine Beschleunigung; Teile mit vielen kurzen Bahnen kommen dadurch etwas zu gut weg.

### 25.7 Tests

`web/tests/test_print_report.py`, ohne Netz, mit falscher Uhr, falschen Preisen, CO₂- und EcoFlow-Werten, einem
falschen U1 und einem Spool-Ordner im Temp-Verzeichnis:
- Formel des Endpreises und Einstellungen;
- Abrechnung über einen Preiswechsel;
- Aufteilung: Sonnentag, Akku nachts, nur Netz, ohne EcoFlow;
- Akku-Mischung: Laden aus Sonne und Netz, anteiliges Entladen, aufgebraucht;
- CO₂ samt Richtwert;
- Berichtstext für fertig, abgebrochen und Fehler, ohne Leerzeilen;
- genau ein Bericht je Ende, auch nach Neustarts, und genau eine Meldung über netzpi;
- Fortsetzen der Messung nach einem Neustart mitten im Druck.

## 26. Tibber: genauer Strompreis je Viertelstunde (`tibber.py`)

Ziel: statt der Schätzung aus dem Börsenpreis (25.1) den Preis, den Tibber wirklich berechnet – ohne neue Einstellung
außer dem eigenen Schlüssel.

Wunsch vom 17.12.2026: „Wo kann ich Tibber jetzt hinterlegen?“ → Einstellungen → Energie → Block „Tibber“.

- **Schlüssel:** Der Besitzer legt unter developer.tibber.com einen „Access Token“ an und trägt ihn auf der Seite
  Energie selbst ein. Er liegt im Tresor `secrets/tibber.json` (0600, 13.2) und steht nie in einer Antwort, im
  Protokoll oder im Journal; die Seite erfährt nur „hinterlegt“. Taucht er in einer Fehlermeldung auf, wird er durch
  „…“ ersetzt.
- **Routen:**
  - `GET /api/energy` → zusätzlich `"tibber": {"configured", "token": "hinterlegt" | null, "now": 30.2 | null,
    "until": 1797547500 | null, "fetchedAt", "error"}`. `now` = ct/kWh der laufenden Viertelstunde, `until` = Beginn
    der letzten Viertelstunde mit Preis („Preise bis morgen 23:45 vorhanden“). Lesen dürfen alle.
  - `PUT /api/energy/tibber` `{"token": "…"}`: nur Besitzer. 16–512 Zeichen aus `[A-Za-z0-9._~+/=-]`, sonst
    `400 invalid` (Feld `token`). Antwort: das ganze Dokument von `GET /api/energy`. Die Abfrage startet sofort.
  - `DELETE /api/energy/tibber`: nur Besitzer, `204`. Löscht den Schlüssel, die Preise im Speicher und
    `tibber_prices.json`.
  - `PUT /api/energy` antwortet jetzt ebenfalls mit dem ganzen Dokument (`ecoflow` und `tibber`).
- **Quelle:** `POST https://api.tibber.com/v1-beta/gql` (in `outbound.API_HOSTS`, 13.3), Kopfzeile
  `Authorization: Bearer <Schlüssel>`, eine kleine Abfrage:
  `{ viewer { homes { currentSubscription { priceInfo(resolution: QUARTER_HOURLY) { today { total energy tax startsAt }
  tomorrow { total energy tax startsAt } } } } } }`.
  - `total` (Energie + Steuern und Abgaben, je kWh in der Währung des Zuhauses) × 100 = ct/kWh; `startsAt` (ISO mit
    Zeitzone) → Beginn der Viertelstunde.
  - Lehnt die API das Argument `resolution` ab (Validierungsfehler), wird einmal ohne es gefragt (Stundenwerte). Eine
    Stunde gilt dann für ihre vier Viertelstunden; ob Stunden oder Viertelstunden kamen, zeigt der Abstand der Zeilen.
  - Bei mehreren Zuhause zählt das erste, dessen Vertrag Preise hat.
  - Anmeldefehler kommen als HTTP 200 mit `errors[].extensions.code` `UNAUTHENTICATED`: Geprüft wird `errors`, nicht
    der Status („Tibber lehnt den Schlüssel ab – bitte den Access Token prüfen“).
- **Abruf – sparsam** (seit 17.12.2026; an dem Morgen, als der Schlüssel kam, verlor EcoFlow den Tibber Pulse): Die
  Preise ändern sich einmal am Tag. Sind die Preise für morgen da, fragt der Hub erst wieder um 13:00 des Folgetags.
  Mit den Preisen von heute: nichts vor 13:00, dann alle 30 min, bis die Preise für morgen da sind. Fehlt der Preis der
  laufenden Viertelstunde: alle 30 min. Üblich sind so ein bis drei Anfragen am Tag (vorher rund 50). Ein Neustart
  fragt nur, wenn ein Preis fällig ist (`Tibber.due`). Dazu jedes Mal bis zu 30 s Zufall, damit nie zur vollen Minute
  gefragt wird. Nur mit hinterlegtem Schlüssel und ohne Pause; nach dem Sichern eines Schlüssels sofort.
- **Pause:** `PUT /api/energy/tibber/pause` `{"paused": true | false}` (nur Besitzer) → wie `GET /api/energy`, dort
  `tibber.paused`. Pausiert geht keine einzige Anfrage an Tibber (`tibber_pause.json` im Zustandsordner, übersteht
  Neustarts). Die schon geholten Preise gelten weiter, danach schätzt der Hub aus dem Börsenpreis (5.6). Ein neuer oder
  entfernter Schlüssel beendet die Pause. Protokoll: „Tibber: Abfrage pausiert“ / „Tibber: Abfrage läuft wieder“. Auf
  der Seite: Schalter „Abfrage pausieren“ im Block „Tibber“. Schalter wie 23.1 (`MAKERSLICE_POWER_PRICES`): mit `--dev-user`,
  Test-Endpunkten und in `Config` ohne `load()` aus.
- **Fehler:** Die Pause verdoppelt sich: 1, 2, 4, 8, höchstens 15 min. Ein Ausfall steht als eine Zeile im Journal
  („Tibber nicht abrufbar: …“, nach dem nächsten Erfolg „Tibber wieder abrufbar“); `outbound.py` schreibt die Aufrufe
  nur auf Stufe Debug. Die letzten Preise bleiben. Nichts davon wirft in die Abfragen der Drucker.
- **Gehalten** von jetzt − 50 h bis zum Ende von morgen: im Speicher und in `tibber_prices.json` im Zustandsordner
  (`{"fetchedAt", "prices": [[Viertelstunde, ct], …]}`) – nur Preise, nie der Schlüssel. Ohne Schlüssel wird die Datei
  beim Start nicht gelesen.
- **Preis einer Viertelstunde** (`hub.slot_total` → (ct/kWh, Quelle)): 1. `"tibber"` – der Tibber-Preis, wenn es für
  die Viertelstunde einen gibt; 2. `"spot"` – geschätzt mit der Formel aus 25.1; 3. `"fixed"` – der feste Strompreis
  `kwhPrice`. Das gilt für:
  - die **Preiszeile am Drucker**: `PrinterState.power.nowTotal` mit `nowSource`; `cheapest.avgTotal` ist das Mittel
    der Tibber-Preise, wenn alle 16 Viertelstunden des Blocks einen haben (`cheapest.source`), sonst die Formel. Der
    Block selbst wird weiter nach dem Börsenpreis gesucht. Text: „Strom jetzt 30,2 ct/kWh (Tibber)“ bzw. „Strom jetzt
    30,0 ct/kWh (geschätzt aus Börse 12,3 ct)“; ein nur geschätzter Block neben einem Tibber-Preis bekommt „≈“. Hat nur
    Tibber Preise (Energy-Charts fehlt), ist `now` `null` und `nowTotal` gesetzt.
  - den **Bericht nach dem Druck und das Kostenbuch** (25.2): jede Viertelstunde mit ihrem Preis. Kam der Preis für
    mindestens die Hälfte der kWh von Tibber, steht „(Ø 30,2 ct/kWh, Tibber)“ im Bericht (`split.tibber`).
  - **Stromgünstig starten** (24.1): Hat Tibber für jede Viertelstunde von jetzt bis `finishBy` einen Preis, wird nach
    den Tibber-Preisen (abzüglich erwartetem Sonnenstrom, 24.3) gesucht. `savingCt`, `costCt` und `costNowCt` sind dann
    echtes Geld ohne den Faktor 1,19 – samt der Abgaben auf zusätzliche kWh eines länger laufenden Nachtdrucks (25.5).
    Die Schwelle von 5 ct gilt in echtem Geld, der Text endet auf „(Tibber)“ und `priceSource` ist `"tibber"`. Fehlt
    auch nur eine Viertelstunde, bleibt alles wie bisher: Suche nach dem Börsenpreis, Beträge × 1,19 (`priceSource`
    `"spot"`, ohne Preise `null`) – dort wird nicht je Viertelstunde gemischt.
  - Das Trocknen (23.3, 24.2) plant weiter nach dem Börsenpreis.
- **Seite:** Einstellungen → Energie → Block „Tibber“ zwischen „Strompreis“ und „EcoFlow-Speicher“: ein Passwortfeld
  für den Schlüssel („Access Token: hinterlegt“), „Sichern“, darunter der letzte Fehler, „Preis jetzt“, „Preise bis
  morgen 23:45 vorhanden“ und „Entfernen“. „Gesichert“ und Eingabefehler stehen direkt unter dem Block.
- **Annahmen und Grenzen:** `total` wird als Euro je kWh gelesen (keine Währungsprüfung). Nicht gegen die echte API
  geprüft: ob `total` beim Vertrag des Besitzers alle Netzentgelte enthält und wie die API ein abgelehntes
  `resolution` genau meldet. Tibber-Preise gibt es erst ab dem ersten Abruf; ältere Viertelstunden bleiben geschätzt.
- **Tests:** `web/tests/test_tibber.py`, ohne Netz, mit falscher Abfrage, falscher Uhr und einem erfundenen Schlüssel:
  Viertelstunden- und Stundenantworten; die Kette Tibber → Formel → fester Preis in Preiszeile, Startvorschau, Bericht
  und Kostenbuch; der Schlüssel in keiner Antwort, keiner Datei außer dem Tresor und keinem Journal; Abrufplan und
  Pausen nach Fehlern; die Preisdatei ohne Schlüssel.

## 27. Testshop (`shop/`)

Ziel: eigene Designs (Fidget-Gyros, Anhänger) verkaufen – Kunden wählen Produkte, legen sie in den Warenkorb und zahlen
mit PayPal. **Stufe 1 ist ein Testshop**: nur PayPal-**Sandbox**, kein echtes Geld, keine Mehrwertsteuer, keine
Rechtstexte. Preise und Versand rechnet der Server selbst aus.

Module: `shop/store.py` (Produkte, Bestellungen, Analyse der Platte), `shop/pricing.py` (Preis und Versand, reine
Funktionen), `shop/paypal.py` (Token, Bestellung, Zahlung), `shop/routes.py` (Verwaltung, nur Besitzer),
`shop/public.py` (Kundenseite und ihre API). `public.py` kennt weder Rollen noch den Besitzer – die Kundenseite kann
später auf einen eigenen öffentlichen Listener umziehen (wie `guest/server.py`). **Bis dahin liefert der Hub sie aus,
also nur im Tailnet**; jede Anfrage braucht wie überall einen freigeschalteten Login (1.1, `users.py`).

### 27.1 Produkte (`shop.json`)

Im Zustandsordner (0600, atomar). Ein Produkt ist eine Platte aus der Bibliothek: ein G-Code (`kind` `gcode`) oder
eine geslicte Platte eines 3MF-Projekts (`slicedProject`, Feld `plate`, ohne Angabe die erste geslicte).

```json
{"id": "p…16 hex", "itemId": "l…", "name": "Kugel-Gyro", "description": "…", "pieces": null, "price": null,
 "visible": true, "createdAt": 1797600000,
 "analysis": {"v": 1, "plate": null, "seconds": 4805, "model": "Snapmaker U1", "grams": [12.34],
              "materials": ["PLA", "PETG"], "pieces": 4, "kinds": [{"name": "Gyro", "count": 4}]}}
```

- `analysis` wird **einmal beim Anlegen** gelesen (im Thread; bei 3MF wird die Platte kurz nach `cache/shop/`
  kopiert und gleich wieder gelöscht): Druckzeit (Slicer-Schätzung), Gramm und Material je Kopf
  (`spools.needs_from_header`, `materials_from_header`) und die Stücke auf der Platte (`gcodecheck.pieces` aus
  `EXCLUDE_OBJECT_DEFINE`: Schriften/Einlagen auf einem Körper gehören zu ihm, Prime-Tower und Windschutz zählen nicht;
  Arten nach `partcosts.kind_name`, nummerierte Kopien sind eine Art). Ohne Objektdefinitionen ist `pieces` `null`
  (dann 1, der Besitzer trägt es ein).
- `pieces` (1–500, `null` = erkannt) und `price` (Cent, `null` = automatisch) setzt der Besitzer.
- Liegen mehrere Arten auf der Platte, gilt der Preis je Stück im Schnitt (die Seite sagt das dazu).

**Endpunkte (nur Besitzer, `users.OWNER_ONLY`):**

| Methode | Pfad | |
|---|---|---|
| `GET` | `/api/shop/products` | `{"products": [Produkt], "constants": {"factor", "paypalPercent", "minPrice", "shipping"}}` |
| `POST` | `/api/shop/products` | `{"itemId", "plate"?, "name"?, "description"?, "pieces"?, "price"?, "visible"?}` → `201` Produkt. Nur `gcode`/`slicedProject` (sonst `400`), unbekannter Eintrag `404`, nicht geslicte Platte `400` (Feld `plate`) |
| `PATCH` | `/api/shop/products/{id}` | `{"name"?, "description"?, "pieces"?, "price"?, "visible"?}`; `null` bei `pieces`/`price` = wieder erkannt/automatisch. Preis 0,50–1000 € |
| `DELETE` | `/api/shop/products/{id}` | `204`; die Datei bleibt in der Bibliothek |

Produkt in der Antwort: `{"id", "itemId", "plate", "itemName", "name", "description", "pieces", "piecesGuess",
"piecesSet", "kinds", "price" (eigener Preis oder `null`), "visible", "costPerPiece", "suggestedPrice",
"effectivePrice", "gramsPerPiece", "seconds", "problem", "orderable", "thumbnail"}` (Euro). `problem` (deutsch) macht
ein Produkt unbestellbar: Datei nicht mehr in der Bibliothek, Gewicht unbekannt, kein Preis (Zeit oder Material
unbekannt und kein eigener Preis). `thumbnail` = `/api/shop/public/products/{id}/image`.

### 27.2 Preise und Versand (`shop/pricing.py`)

Alles intern in ganzen Cent, damit die Summe der Zeilen genau der Betrag ist, den PayPal prüft.

- **Kosten je Stück** = `costs.estimate(...)["selbstkostenPerPart"]` (bei 1 Stück `"selbstkosten"`): Material +
  Strom + Maschine + 10 % Ausschuss + Arbeit (5.6). Material € = Σ Gramm je Kopf × `spools.default_price(Material)`
  / 1000; Zeit = Slicer-Schätzung; Teile = `pieces`; Modell = `printerModel` der Datei (auf den Schlüssel des
  Kostenbuchs abgebildet, `filecheck.matches`); gibt es einen Drucker dieses Modells, gelten seine Einstellungen.
  Gerechnet wird bei **jeder** Liste neu – geänderte Kosteneinstellungen wirken sofort.
- **Preisvorschlag** = Kosten × `SHOP_FACTOR` 2,5 / (1 − 0,0299), **aufgerundet auf x,90 €**, mindestens **4,90 €**.
  2,5: Ratgeber nennen 2× für Standarddrucke und 2,5× für eigene Designs. 2,99 %: PayPal-Checkout-Gebühr in
  Deutschland (dazu 0,39 € fest, siehe Versand).
- **Preis im Shop** = eigener Preis des Besitzers, sonst der Vorschlag.
- **Versand** nach Gewicht = Σ Gramm je Stück × Menge + **60 g** Verpackung (Richtwerte 2027, Online-Frankierung; die
  Portopreise ändern sich zum 1.1.2027 – vor dem echten Shop auf dhl.de prüfen):

  | Gewicht inkl. Verpackung | Produkt | Porto | berechnet |
  |---|---|---|---|
  | bis 1000 g | DHL Päckchen S (max. 35 × 25 × 10 cm) | 4,49 € | **5,49 €** |
  | bis 2000 g | DHL Paket 2 kg | 6,19 € | **7,49 €** |
  | bis 5000 g | DHL Paket 5 kg | 7,69 € | **8,99 €** |
  | darüber | – | – | nicht bestellbar: „Bitte anfragen“ |

  Berechnet = Porto + 0,50 € Verpackung + 0,39 € PayPal-Festgebühr, **aufgerundet auf x,49 oder x,99 €**.
- Keine Mehrwertsteuer, kein Steuerhinweis (Testshop).
- **Warenkorb** (`parse_cart`): 1–20 Zeilen `{"productId", "quantity"}`, Menge eine ganze Zahl 1–50 (dasselbe Produkt
  zweimal wird zusammengezählt, zusammen höchstens 50). Unbekannte und ausgeblendete Produkte sehen gleich aus:
  `400` „Dieses Produkt gibt es nicht (mehr). …“. Der Browser schickt **nie Preise** – Felder wie `price`, `unit`
  oder `total` werden ignoriert, alles wird hier neu gerechnet.

### 27.3 PayPal (`shop/paypal.py`) – nur Sandbox

- **Zugang:** Der Besitzer legt unter developer.paypal.com → Apps & Credentials → Sandbox eine App an und trägt
  Client-ID und Secret auf der Seite „Testshop“ ein. Beides liegt im Tresor `secrets/paypal.json` (0600, 13.2).
  Das Secret ist **nur schreibbar**: keine Antwort, keine Datei außer dem Tresor, kein Journal enthält es. Die
  Client-ID ist kein Geheimnis (die Kundenseite braucht sie für das JS-SDK).
  - `GET /api/shop/paypal` → `{"mode": "sandbox", "clientId", "secretSet", "configured"}`
  - `PUT /api/shop/paypal` `{"clientId"?, "secret"?}` (je 16–128 Zeichen aus `[A-Za-z0-9_-]`; fehlend = bleibt)
  - `DELETE /api/shop/paypal` → `204`. Alle drei nur Besitzer.
- **Aufrufe** über `outbound.py` (Dienst `paypal` = `https://api-m.sandbox.paypal.com`, in den Tests ein Fake über
  `--test-endpoints`). `api-m.paypal.com` steht schon in `API_HOSTS`, wird aber nirgends benutzt.
  1. `POST /v1/oauth2/token` (Basic Client-ID:Secret, `grant_type=client_credentials`); der Token wird bis 2 min vor
     Ablauf behalten.
  2. `POST /v2/checkout/orders`: `intent` `CAPTURE`, EUR, eine `purchase_unit` mit `reference_id`/`custom_id` = eigene
     Bestellnummer, `items` (Name, `sku` = Produkt-ID, Menge, Stückpreis, `PHYSICAL_GOODS`) und `amount` mit
     `breakdown` `item_total` + `shipping`; `application_context` mit `brand_name` „MakerSlice Testshop“,
     `shipping_preference` `GET_FROM_FILE` (Adresse aus dem PayPal-Konto), `user_action` `PAY_NOW`, `locale` `de-DE`.
     (`application_context` statt `payment_source.paypal.experience_context`, weil es für alle Knöpfe des JS-SDK gilt,
     auch „Debit- oder Kreditkarte“.)
  3. `POST /v2/checkout/orders/{id}/capture`.
  Bestellung und Zahlung tragen `PayPal-Request-Id` (`create-<Nr>`, `capture-<Nr>`): ein wiederholter Aufruf liefert
  die erste Antwort statt einer zweiten Bestellung oder Zahlung.
- **Fehler** auf Deutsch: nicht eingerichtet → `503 not_configured` „Bezahlung noch nicht eingerichtet.“; PayPal nicht
  erreichbar → `503 paypal_unreachable`; `INSTRUMENT_DECLINED` → `422 instrument_declined` (die Seite lässt dann eine
  andere Zahlungsart wählen); nicht bestätigt → `422 payer_action_required`; falsche Zugangsdaten → `502 paypal_auth`;
  sonst `502 paypal` „PayPal meldet einen Fehler (…)“.

### 27.4 Bestellungen (`shop-orders.json`)

Im Zustandsordner, **0600**, enthält personenbezogene Daten. Protokoll und Journal nennen nur Bestellnummern, nie
Namen, Adressen oder E-Mails.

- Angelegt beim Erzeugen der PayPal-Bestellung (`status` `created`): Zeilen, Warenwert, Versand, Summe (Cent),
  PayPal-Bestellnummer. Nach der Zahlung `paid` mit `paidAt`, Käufer (Name, E-Mail), Lieferadresse (aus `shipping` der
  Antwort), Capture-ID und Warnungen: PayPal hält die Zahlung zurück (`PENDING`), Betrag oder Währung passt nicht,
  Lieferung ins Ausland (die Versandtabelle gilt nur für Deutschland). `shipped` mit `shippedAt` setzt der Besitzer.
- Unbezahlte Bestellungen verschwinden nach einem Tag. Höchstens 500 werden behalten; darüber gehen zuerst versendete,
  dann unbezahlte, bezahlte zuletzt.
- **Endpunkte (nur Besitzer):** `GET /api/shop/orders` → `{"orders": [...]}` mit `id`, `status`, `statusText`,
  Zeitpunkten, Zeilen, Summen, Versand, `buyer` (Name), `country`, `warnings` – **ohne** E-Mail und Adresse.
  `GET /api/shop/orders/{id}` → dasselbe plus `email`, `address` (`name`, `line1`, `line2`, `postalCode`, `city`,
  `region`, `country`) und `paypal` (`orderId`, `captureId`). `POST /api/shop/orders/{id}/shipped` → `paid` wird
  `shipped` (unbezahlt: `409 not_paid`).

### 27.5 Kundenseite `/shop/` und ihre API (`shop/public.py`)

- **Seite** `GET /shop/` (`/shop` leitet weiter): `web/static/shop/index.html` mit eigenem `shop.js`/`shop.css`
  (kein Framework, kein Import aus der App). Großer Hinweis „TESTSHOP – keine echten Bestellungen, nur
  PayPal-Sandbox“, Produktraster (Bild, Name, Beschreibung, Preis), Warenkorb mit Mengen (im Browser gemerkt), Versand
  und Summe **vom Server**, PayPal-Smart-Buttons, Meldungen nach Zahlung oder Abbruch. Ohne Client-ID: „Bezahlung noch
  nicht eingerichtet“.
- **Eigene CSP nur für diese Seite** (`app.py` setzt seine strenge CSP nur per `setdefault`): `script-src 'self'
  'nonce-…' https://www.paypal.com https://www.sandbox.paypal.com https://*.paypalobjects.com`, `style-src 'self'
  'unsafe-inline'` (die Knöpfe setzen Inline-Styles), `img-src`/`connect-src` zusätzlich `*.paypal.com` und
  `*.paypalobjects.com`, `frame-src https://*.paypal.com`. Das SDK
  (`https://www.paypal.com/sdk/js?client-id=…&currency=EUR&intent=capture&components=buttons&locale=de_DE`) bindet der
  Server mit Nonce (`data-csp-nonce`) ein. `Referrer-Policy: strict-origin` (PayPal prüft, auf welcher Seite die Knöpfe
  laufen – nur der Ursprung, nie der Pfad), `Cache-Control: no-store`.
- **API** (keine Rollenprüfung über den Zugang zum Hub hinaus; Schreibanfragen wie überall mit `Origin` und
  `X-MakerSlice: 1`):

  | Methode | Pfad | |
  |---|---|---|
  | `GET` | `/api/shop/public/catalog` | `{"testMode": true, "currency": "EUR", "paypal": {"mode", "clientId", "ready"}, "products": [{"id", "name", "description", "price", "image"}], "shipping": [{"upTo", "name", "price"}], "maxQuantity": 50, "maxLines": 20}` – nur sichtbare, bestellbare Produkte |
  | `GET` | `/api/shop/public/products/{id}/image` | Bild des Bibliothekseintrags, sonst das der 3MF-Platte; `404` ohne |
  | `POST` | `/api/shop/public/quote` | `{"lines": [{"productId", "quantity"}]}` → `{"lines": [{"productId", "name", "quantity", "unit", "total"}], "itemTotal", "shipping": {"name", "price", "grams"} \| null, "total", "orderable", "message"}` |
  | `POST` | `/api/shop/public/orders` | gleicher Körper → `201 {"id": PayPal-Bestellnummer, "orderId", "quote"}`; über 5 kg `422 too_heavy` |
  | `POST` | `/api/shop/public/capture` | `{"paypalOrderId"}` → `{"orderId", "status": "paid", "total"}` – ohne persönliche Daten. Ist die Bestellung schon bezahlt, dieselbe Antwort ohne neuen PayPal-Aufruf |

- **Ablauf:** SDK-Knopf → `createOrder` ruft `/orders` (der Server rechnet und legt die PayPal-Bestellung an) → Käufer
  bestätigt bei PayPal → `onApprove` ruft `/capture` → bezahlt. Zahlungen laufen nacheinander (eine Sperre), ein
  doppelter Klick zahlt nie zweimal.
- **Grenzen:** `/orders` 10 je Client und 60 insgesamt in 10 min, `/capture` 20 bzw. 120 (`429 rate_limited`). Client =
  der Login, den der Tailscale-Proxy nennt, sonst die Adresse.

### 27.6 Seite in MakerSlice

Einstellungen → „Testshop“ → `#/einstellungen/shop` (die Tab-Leiste ist voll; nur für den Besitzer): Link „Shop
öffnen“, je Produkt Bild, Datei, Kosten je Stück, Preisvorschlag, Preis im Shop, Gewicht je Stück, Felder für Name,
Beschreibung, Stück pro Druck und eigenen Preis, Schalter „Im Shop sichtbar“, „Aus dem Shop nehmen“; „Produkt aus der
Bibliothek“ (G-Codes und jede geslicte 3MF-Platte); PayPal (Sandbox) mit Client-ID, Secret (Passwortfeld, „hinterlegt“)
und „Entfernen“; Bestellungen mit Status, Antippen zeigt Adresse und E-Mail, „Versendet“.

### 27.7 Noch offen: Apple Pay (TODO)

Nicht Teil dieser Stufe. Voraussetzungen:
- eine **öffentliche HTTPS-Domain** für die Kundenseite (nicht `*.ts.net` im Tailnet) – erst mit einem öffentlichen
  Listener für `public.py`;
- **Apple-Pay-Freischaltung bei PayPal** (Advanced Checkout, Live-Konto; in der Sandbox eigenes Testkonto);
- die **Domain-Zuordnungsdatei** von PayPal unter `/.well-known/apple-developer-merchantid-domain-association`
  ausliefern;
- die Domain bei PayPal registrieren (`POST /v1/customer/wallet-domains`, bzw. im PayPal-Dashboard);
- im SDK `components=buttons,applepay` und die Apple-Pay-Session (`ApplePaySession`) auf der Seite.

### 27.8 Vor einem echten Shop

Live-Schlüssel und Basis-URL `api-m.paypal.com` (eigene Prüfung), Mehrwertsteuer bzw. Kleinunternehmer-Hinweis,
Impressum, AGB, Widerruf und Datenschutz, Versandpreise ab 1.1.2027 prüfen, öffentlicher Listener mit eigenen Grenzen.

### 27.9 Tests

`web/tests/test_shop.py`, ohne Netz, mit einem Fake-PayPal (Token, Bestellung, Zahlung): Rundung auf x,90 €, Minimum,
eigener Preis, Versandstufen und Rundung auf x,49/x,99, zu schwer; Warenkorb (unbekannt, ausgeblendet, falsche
Mengen, zu viele Zeilen); Preise aus dem Browser werden ignoriert und PayPal bekommt die Serversumme;
Bestellung → Zahlung → `paid` mit Käufer und Adresse, zweite Zahlung ohne PayPal-Aufruf, abgelehnte Zahlung auf
Deutsch; Produkt aus einer 3MF-Platte; Stücke und Arten einer Platte; das Secret in keiner Antwort und keiner Datei;
eigene CSP nur auf `/shop/`; alle Verwaltungsrouten `403 owner_only` für Mitglieder.
