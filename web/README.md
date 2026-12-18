# MakerSlice Web

Der **Drucker-Teil** der MakerSlice-App als Website auf dem Raspberry Pi **netzpi**. Sie läuft ohne Ablaufdatum: Die
iPhone-App aus dem kostenlosen Entwicklerkonto muss alle 7 Tage neu installiert werden, die Website nicht.

- Adresse: **https://netzpi.taild99820.ts.net/** – nur im Tailnet (Tailscale an). Öffentlich ist allein der
  Zuschauer-Link einer aktiven Livestream-Freigabe (eigener Listener, Funnel nur auf HTTPS 8443, nur solange geteilt wird).
- Umfang „Drucker-Zentrale“: Druckerliste und -details (Status, Fortschritt, Restzeit, Schicht, Temperaturen,
  Filament/multiACE, Kamera, Protokoll), Steuern (Pause, Fortsetzen, Abbrechen, Temperaturen, Licht, Tempo), Dateien auf dem
  Drucker starten, G-Code oder geslictes 3MF senden, Drucker anlegen und bearbeiten.
- Neu in 0.2 (API.md 13–20):
  - **Entdecken**: MakerWorld und Printables durchsuchen, Modelldetails, Bilder über den Pi (Bild-Proxy nur für die
    Portal-Bildserver).
  - **Bibliothek**: Hochladen und Import (Printables ohne Konto; MakerWorld nur mit Bambu-Konto), höchstens 2 GB,
    älteste Einträge machen Platz.
  - **Profi-Slicing in der Cloud**: echter OrcaSlicer auf GitHub Actions (`cloud-slice.yml`, Repository
    `fxkoch/3D-PrinterApp`); Token unter Einstellungen → Profi-Slicing. Das Ergebnis landet als G-Code in der Bibliothek.
  - **Livestream teilen**: öffentlicher Zuschauer-Link (Kamera, Status, 3D-Vorschau), höchstens 3 Zuschauer, endet
    automatisch; der Root-Helfer `makerslice-funnel` schaltet den Funnel auf 8443 nur bei aktiver Freigabe ein.
  - **Auffälligkeiten**: Fehler, Abbruch, Pause/Filament, Stillstand, Temperatur, fertig → netzpi meldet per Telegram
    (Spool-Ordner `/var/spool/netzpi-meldungen`, kein eigener Telegram-Code).
  - **3D-Vorschau „So wird es fertig“**: aus dem G-Code des laufenden Drucks (Außenwände, auch G2/G3-Bögen), three.js
    liegt selbst gehostet in `live/vendor/`.
- Nicht enthalten: lokales Slicen auf dem Pi, Assistent, Bambu Cloud, Push-Mitteilungen.
> Stand 30.11.2026: 0.2 läuft auf netzpi, gegen die virtuellen Drucker und echte Portale getestet (siehe „Gemessen“);
> am echten U1 nur gelesen (Status, Kamerabild, ein G-Code-Download für die Vorschau).

## Benutzen

1. Auf dem iPhone (oder Mac) **Tailscale einschalten** – ohne Tailnet ist die Seite nicht erreichbar.
2. In Safari **https://netzpi.taild99820.ts.net/** öffnen. Angemeldet ist man über Tailscale, ein Passwort gibt es nicht.
3. **Zum Home-Bildschirm:** Teilen-Knopf (Quadrat mit Pfeil) → „Zum Home-Bildschirm“ → „Hinzufügen“. Die Seite startet
   dann wie eine App mit dem MakerSlice-Symbol, ohne Safari-Leisten, hell oder dunkel wie das iPhone.
4. Der Snapmaker U1 (192.168.68.57, Moonraker, multiACE) ist schon eingetragen. Weitere Drucker über „+“ (Kobra S1 im
   LAN-Modus, Bambu P1S/A1 mit Seriennummer und Zugangscode).

Datei senden: im Drucker „Datei senden“ → fertigen G-Code oder ein in OrcaSlicer/Bambu Studio geslictes 3MF wählen.
Die Seite prüft das Druckermodell vor dem Hochladen, packt die Datei im Browser mit gzip (über die langsamen
Tailscale-Relays geht so nur rund ein Viertel der Größe) und zeigt zwei Fortschritte: iPhone → Pi und Pi → Drucker.

## Unterlagen

| Datei | Inhalt |
|---|---|
| `DESIGN.md` | Aussehen, Texte und Abläufe wie in der iPhone-App (Tokens, Symbole, alle Bildschirme, Bestätigungen, Grenzen) |
| `API.md` | Schnittstelle Pi ↔ Oberfläche (REST, Server-Sent Events, Upload, Kamera, Fehlerformat) |
| `deploy/makerslice-web.service` | systemd-Unit (gehärtet nach dem Vorbild von `netzpi-web.service`) |
| `deploy/makerslice-funnel.{path,service,sh}` | Root-Helfer: Funnel 8443 an/aus nach dem Wunsch des Dienstes |
| `live/` | Öffentliche Zuschauer-Seite (eigener Listener 127.0.0.1:8096) und 3D-Renderer mit three.js r160 |
| `deploy-netzpi.sh` | Einspielen vom Mac aus |

## Aufbau

```
web/
  server/run.py                 Startdatei (python3 -I -B -u)
  server/makerslice_web/
    __main__.py  config.py      Start, Einstellungen
    app.py                      Zugangsschutz, Fehlerformat, Sicherheitsköpfe, statische Dateien, /api/session
    constants.py  errors.py     Modelle, Grenzen, Vorgaben; Fehler mit deutschen Meldungen
    assets.py                   statische Dateien: gzip aus dem Speicher, versionierte Adressen (/static/v/…)
    partcosts.py                Kosten je Teileart im Druckbericht (liest die Teile-Zeilen am Ende der Druckdatei)
    memguard.py                 eigene Speichergrenze (150 MB)
    models.py  store.py         Druckerliste (printers.json) und Sicherungen
    status.py  phase.py         Druckerstatus, Druckschritt, Ratschlag
    filecheck.py  threemf.py    Modellprüfung, 3MF-Platten, Bambu-Paket
    uploads.py  camera.py       Datei senden, Kamera
    hub.py  sse.py  eventlog.py Drucker-Verwaltung und Befehle, Live-Ereignisse, Protokoll
    spools.py  costs.py         Rollen-Füllstand und Preise je Kopf; Druckkosten und Kalkulation (Material, Strom,
                                Maschine, Fehldrucke, Arbeit, Aufschlag → Preisvorschlag; Abschreibung; costs.json)
    drivers/                    moonraker, anycubic (+ aes), bambu, mqtt (Ports der Android-Treiber)
  static/                       index.html, css/app.css, js/ (Module, ohne Build-Schritt), manifest, icons/
  tests/                        unittest, nur gegen die virtuellen Drucker (+ fake_moonraker.py)
```

Abhängigkeiten: Python 3.13 (Standardbibliothek) und `python3-aiohttp` 3.11. MQTT (Bambu, Kobra) ist ein kleiner
eigener asyncio-Client (Port von `Mqtt.kt`), AES für den Kobra-Handshake reines Python – `python3-paho-mqtt` wird nicht
gebraucht. Kein Build-Schritt, keine weiteren Pakete. Die Oberfläche lädt nichts von fremden Servern.

### Datenfluss beim Senden

Browser → Pi: gzip-gepackt (`CompressionStream`), Upload mit Fortschritt. Der Pi liest den Körper in 64-KB-Blöcken,
entpackt Block für Block (höchstens 1 MB Ausgabe je Schritt, gzip-Bomben bleiben begrenzt) nach
`/var/cache/makerslice-web/uploads/<id>/`, prüft Kopf und Ende des G-Codes (`; printer_model = …`), zieht bei einem
3MF die gewählte Platte heraus, baut für Bambu die `.gcode.3mf` und sendet dann selbstständig über das Heimnetz
(Moonraker: Multipart-Upload, Kobra: HTTP-Upload + MQTT-Start, Bambu: FTPS + MQTT-Start). Nichts davon liegt ganz im
Speicher; gemessen: eine 210-MB-Datei erhöht den Spitzenwert des Prozesses um rund 12 MB.

## Einstellungen

Umgebungsvariablen (in der Unit) oder Schalter:

| Variable | Schalter | Vorgabe |
|---|---|---|
| `MAKERSLICE_LISTEN` | `--listen` | `127.0.0.1:8095` (nur Loopback erlaubt) |
| `STATE_DIRECTORY` / `MAKERSLICE_STATE_DIR` | `--state-dir` | von systemd: `/var/lib/makerslice-web` |
| `CACHE_DIRECTORY` / `MAKERSLICE_CACHE_DIR` | `--cache-dir` | von systemd: `/var/cache/makerslice-web` |
| `MAKERSLICE_PUBLIC_ORIGIN` | `--public-origin` | `https://netzpi.taild99820.ts.net` |
| `MAKERSLICE_ALLOWED_LOGINS` | `--allowed-logins` | leer = alle Tailnet-Nutzer |
| `MAKERSLICE_MAX_UPLOAD_MB` | `--max-upload-mb` | 512 |
| `MAKERSLICE_RSS_LIMIT_MB` | `--rss-limit-mb` | 150 |
| `MAKERSLICE_SEED` | `--seed` | auf netzpi `snapmakerU1:moonraker:192.168.68.57` (nur beim allerersten Start) |
| `MAKERSLICE_LIBRARY_MB` | `--library-mb` | 2048 |
| `MAKERSLICE_VIEWER_LISTEN` | `--viewer-listen` | `127.0.0.1:8096` (Zuschauer-Seite) |
| `MAKERSLICE_VIEWER_ORIGIN` | `--viewer-origin` | `https://netzpi.taild99820.ts.net:8443` |
| `MAKERSLICE_SPOOL_DIR` | `--spool-dir` | `/var/spool/netzpi-meldungen` |
| `MAKERSLICE_FUNNEL_STATE` | `--funnel-state` | `/run/makerslice-funnel/state` (schreibt der Root-Helfer) |
| `MAKERSLICE_CLOUD_REPO` | `--cloud-repo` | `fxkoch/3D-PrinterApp` |
| `MAKERSLICE_POWER_PRICES` | `--power-prices` | `1` = Börsenstrompreise von `api.energy-charts.info` holen (API.md 23) und – sobald der Besitzer Schlüssel hinterlegt hat – den EcoFlow-Speicher über `api-e.ecoflow.com` (API.md 24.3) und Tibber über `api.tibber.com` (API.md 26) fragen, `0` = nichts davon; mit `--dev-user` oder Test-Endpunkten immer aus |
| – | `--dev-user <login>` | **nur lokale Tests**: ersetzt den Tailscale-Kopf |
| – | `--allow-loopback-printers` | **nur lokale Tests**: Simulatoren auf 127.0.0.1 |

## Betrieb auf netzpi

- Dienst `makerslice-web.service`, Code in `/opt/makerslice-web` (nur lesbar), Daten in `/var/lib/makerslice-web`
  (systemd `StateDirectory`, eigener Benutzer per `DynamicUser`), Zwischendateien beim Senden in
  `/var/cache/makerslice-web` (SD-Karte; `/tmp` liegt auf dem Pi im RAM).
- Veröffentlicht mit `sudo tailscale serve --bg --https=443 http://127.0.0.1:8095`.
- Meldungen nur im Journal: `journalctl -u makerslice-web -f`. Keine eigenen Logdateien. Auffälligkeiten gehen als
  JSON (+ Kamerabild) in `/var/spool/netzpi-meldungen`; netzpi holt sie alle 30 s ab und schickt sie per Telegram.
- Funnel: `makerslice-funnel.path` beobachtet `/var/lib/private/makerslice-web/funnel/wanted`; der Helfer führt nur
  `tailscale funnel --bg --https=8443 http://127.0.0.1:8096` bzw. `tailscale funnel --https=8443 off` aus und schreibt
  das Ergebnis nach `/run/makerslice-funnel/state`. Port 443 (`tailscale serve`) bleibt immer „tailnet only“.
  Prüfen: `./deploy-netzpi.sh --check`.
- Speicher: `MemoryMax=` wirkt auf diesem Kernel nicht. Der Dienst misst seinen Speicher selbst und beendet sich über
  150 MB; systemd startet ihn neu. Ziel im Betrieb: unter 120 MB.
- Geheimnisse (Moonraker-API-Schlüssel, Bambu-Zugangscodes) nur in `printers.json` (0600) und in den Sicherungen (0600);
  sie gehen nie an den Browser und nie ins Journal.

### Sicherungen und Wiederherstellen

Bei jeder Änderung der Druckerliste legt der Dienst die vorige Fassung unter `backups/` ab (die letzten 10) und einmal
am Tag eine Kopie unter `backups/daily/` (die letzten 7). Wiederherstellen:

```sh
sudo systemctl stop makerslice-web
sudo ls /var/lib/private/makerslice-web/backups/ /var/lib/private/makerslice-web/backups/daily/
sudo cp /var/lib/private/makerslice-web/backups/<Datei>.json /var/lib/private/makerslice-web/printers.json
sudo systemctl start makerslice-web
```

## Einspielen

Vom Mac aus (SSH-Schlüssel für `felix@192.168.68.76`, `sudo -n` auf dem Pi):

```sh
web/deploy-netzpi.sh          # kopieren, Pakete (ohne Upgrade), Unit, Neustart, tailscale serve
web/deploy-netzpi.sh --check  # nur nachsehen
```

Das Skript fasst keine anderen Dienste an (AdGuardHome, netzpi-*, opencanary, tailscaled), liest nichts aus
`/etc/netzpi` und richtet `tailscale serve` nur ein, wenn es noch keine andere Serve-Konfiguration gibt.

**Neu einspielen** nach einer Änderung: einfach `web/deploy-netzpi.sh` noch einmal ausführen. Es ist wiederholbar
(Paket nur, wenn es fehlt; Code wird ausgetauscht; Dienst neu gestartet; Serve bleibt). Druckerliste, Protokoll und
Sicherungen in `/var/lib/makerslice-web` bleiben erhalten.

### Anhalten und entfernen

```sh
ssh felix@192.168.68.76
sudo systemctl stop makerslice-web                 # anhalten (startet beim nächsten Booten wieder)
sudo systemctl disable --now makerslice-web        # anhalten und nicht mehr automatisch starten
sudo systemctl enable --now makerslice-web         # wieder einschalten
sudo tailscale serve --https=443 off               # Adresse im Tailnet abschalten
sudo tailscale funnel --https=8443 off             # Zuschauer-Link sofort abschalten (Notbremse)
sudo systemctl disable --now makerslice-funnel.path  # Funnel-Helfer abschalten
```

Ganz entfernen (zusätzlich): `sudo rm /etc/systemd/system/makerslice-web.service && sudo systemctl daemon-reload`,
`sudo rm -rf /opt/makerslice-web /var/cache/private/makerslice-web`; die Druckerliste in
`/var/lib/private/makerslice-web` nur löschen, wenn sie nicht mehr gebraucht wird.

### Gemessen auf netzpi (29.11.2026)

- Speicher (RSS): 38 MB im Leerlauf; 40 MB Spitze, während eine 25-MB-gzip-Datei (93 MB G-Code) empfangen, entpackt und
  über das LAN an einen Test-Drucker gesendet wurde (rund 11 s insgesamt, Datei unverändert angekommen).
- `systemd-analyze security makerslice-web`: 1.3 OK (netzpi-web: 1.4).
- `tailscale serve status`: `https://netzpi.taild99820.ts.net (tailnet only)` → `http://127.0.0.1:8095`. Ein mitgeschickter
  falscher `Tailscale-User-Login`-Kopf wird von Tailscale überschrieben; direkt auf 127.0.0.1:8095 ohne Kopf → 401.

### Gemessen auf netzpi (30.11.2026, Version 0.2)

- RSS im Leerlauf 40 MB. 3D-Vorschau aus einem 24-MB-G-Code (U1, 200 Schichten, 37 866 G2/G3-Bögen): Download über
  das LAN + Berechnung 27 s (Parser 23 s), Spitze Dienst 40 MB + Parser-Kindprozess 38 MB (zusammen < 80 MB).
- Listener nur `127.0.0.1:8095` und `127.0.0.1:8096`; AdGuardHome, tailscaled, opencanary und die netzpi-Dienste liefen
  weiter.
- Funnel-Test mit einem temporären Test-Drucker: Freigabe → Funnel 8443 nach ~1 s an; aus dem Internet (über
  1.1.1.1 aufgelöst) Seite, `status.json` und three.js 200, fremde Tokens und alle anderen Pfade leeres 404 mit
  `Referrer-Policy: no-referrer`, `Cache-Control: no-store`, `X-Robots-Tag: noindex`, CSP; 443 aus dem Internet nicht
  erreichbar. Widerruf → Funnel nach 0,7 s aus, 8443 nicht mehr erreichbar.
- Eine Testmeldung (`stufe` info) über `POST /api/alerts/test` in den Spool geschrieben; netzpi hat sie abgeholt.
- Cloud-Slicing: 20-mm-Würfel für den U1 in 66 s (GitHub-Rechner) fertig, 255 KB G-Code mit 11 min / 3,7 g in der
  Bibliothek.

## Tests

Auf dem Mac in einer venv mit denselben Versionen wie auf dem Pi:

```sh
python3.13 -m venv <venv> && <venv>/bin/pip install -r web/requirements-dev.txt
<venv>/bin/python -I -m unittest discover -s web/tests -t web/tests
```

| Datei | Prüft |
|---|---|
| `test_app.py` | Zugangsschutz (Host, Tailscale-Login, Origin + `X-MakerSlice`), Fehlerformat, Sicherheitsköpfe, statische Dateien |
| `test_units.py` | Status-Parser (Moonraker mit multiACE und Haube, Kobra, Bambu), Druckschritt und Ratschlag, Modellprüfung, Dateinamen, 3MF-Platten, Bambu-Paket, Eingaben, Adressregeln, Sicherungen |
| `test_protocols.py` | Treiber gegen die Simulatoren: U1 (multiACE, G-Code der Befehle), Bambu P1S/A1 (MQTT, FTPS mit Sitzungsübernahme, Start, Steuerung, Kamera, falscher Zugangscode), Kobra S1 (Handshake, Upload, Start, Steuerung, FLV); `fake_moonraker.py` für Upload, Dateiliste und das Kamera-Wecken über den WebSocket |
| `test_v02.py` | 0.2: Melde-Erkennung (Übergänge, eigene Pause, Stillstand, Temperatur, Entprellen) und Spool-Format; Zuschauer-Listener (leeres 404 überall sonst, Köpfe, falscher Host/Methode, höchstens 3 Zuschauer, Grenze je IP über `X-Forwarded-For`); G-Code-Vorschau (Bögen, großer G-Code: Zeit und Speicher); Bibliothek (Dateinamen, Größengrenze); Bild-Proxy (nur Portal-Hosts, keine IP-Adressen) |
| `test_api.py` | Der ganze Dienst: Drucker anlegen/ändern/löschen (Geheimnis bleibt im Server), Befehle mit Grenzen und Bestätigung, gzip-Upload mit Druckstart, Ablehnungen (falsches Modell, ZIP statt G-Code, abgeschnittenes gzip, gzip-Bombe, zu groß – ohne Reste im Cache), 3MF-Plattenwahl mit Vorschaubild, Kamera (204/200/304), SSE, Protokoll, Bambu-Strecke bis zum Druckstart |

Funktionstests laufen **nur gegen die virtuellen Drucker** in `tools/virtualprinters`, auf eigenen Ports
(`tests/support.py`): U1 27125; P1S MQTT 38883, FTPS 38990, HTTP 38884, Kamera 38600; A1 MQTT 39883, FTPS 39990,
HTTP 39884; Kobra fest 18910/9883/18088 (sind sie belegt, wird der Kobra-Test übersprungen). Die Bambu-Nebenports
der Simulatoren kennt der Treiber nur über `drivers/bambu.TEST_PORTS`, das im Betrieb leer ist. Echte Drucker werden
in Tests nie gesteuert; gegen den echten U1 gibt es höchstens eine abschließende Leseprobe (Status und ein, zwei
Kamerabilder).

## Oberfläche

Reine ES-Module ohne Build-Schritt und ohne fremde Bibliotheken (`static/js/`):

| Datei | Aufgabe |
|---|---|
| `app.js` | Start, Hash-Router (`#/`, `#/drucker/<id>[/live|/bearbeiten|/protokoll]`, `#/neu`, `#/protokoll`, `#/einstellungen`), Rahmen mit Tab-Leiste |
| `store.js` | gemeinsamer Stand: Sitzung, Drucker, Zustände, Aufträge, Protokoll; Live-Ereignisse (SSE) mit Neuverbindung |
| `dom.js` `ui.js` | Bausteine nach `DESIGN.md` 1.5 (Panel, Ring, Knöpfe, Liste, Blatt, Dialog, Aktionsblatt …) |
| `actions.js` | Befehle mit Bestätigungen, Temperatur-Dialog |
| `cheapstart.js` | „Stromgünstig – fertig bis ca. …“ ohne DOM: Vorschau, Planbefehl mit `expectAt`, Einplanen nach dem Hochladen (API.md 24.1; im Test unter node) |
| `send.js` `zip3mf.js` | Datei senden: Prüfung vor dem Hochladen, 3MF im Browser lesen, gzip, Upload mit Fortschritt |
| `views/` | Liste, Detail, Live (Kamera), Hinzufügen/Bearbeiten, Protokoll, Einstellungen |

- Die Content-Security-Policy verbietet Inline-Skripte und `style="…"`-Attribute. Dynamische Werte (Slotfarben,
  Fortschritt) setzt das JavaScript nur als CSS-Variablen (`element.style.setProperty('--x', wert)`).
- Grenzen, Vorgaben und Modellnamen kommen nur aus `GET /api/session`.
- Ein Tab im Hintergrund schließt seinen Ereignis-Strom nach 3 s (sonst wären die 6 Verbindungen je Host schnell
  belegt und der Pi fragt die Drucker unnötig im 2-s-Takt ab); beim Zurückkommen verbindet er neu. Kommt der Strom gar
  nicht durch, fragt die Seite den Stand alle 5 s ab.
- Kamera: ein Bild nach dem anderen, frühestens 1 s nach dem vorigen, nur solange die Live-Ansicht sichtbar ist.
  Den FLV-Strom des Kobra S1 spielt die Seite nur ab, wenn der Browser FLV selbst kann (`canPlayType`); Safari und
  Chrome können es nicht, dann zeigt die Live-Ansicht den Hinweis aus `DESIGN.md` 3.3.
- Blätter (Hinzufügen/Bearbeiten, Platte wählen) bekommen im Dunkelmodus die angehobenen iOS-Farben (`#1C1C1E` /
  `#2C2C2E`), sonst wäre ein Blatt schwarz auf schwarzer Seite.
- App-Symbol: `App/MakerSlice/Assets.xcassets/AppIcon.appiconset` enthält kein Bild; `tools/make_icons.py` zeichnet die
  Symbole nach `DESIGN.md` 5 aus dem Android-Startsymbol (`static/icons/`). Mit `--from <png>` skaliert es stattdessen
  ein vorhandenes Bild mit `sips`.

### Oberfläche ohne Pi entwickeln

`tests/mock_api.py` (nur Standardbibliothek) liefert `static/` aus und spielt die API nach `API.md` mit drei
erfundenen Druckern nach (U1 druckt mit multiACE, P1S bereit, Kobra offline). Er spricht nie mit echten Druckern.

```sh
python3 -I web/tests/mock_api.py --port 28095 --upload-kbps 300   # gedrosselt wie über die Relays
# http://127.0.0.1:28095/  –  Testfälle umschalten: /__mock/scenario?name=many|one|none|paused|error
<venv>/bin/python web/tests/ui_shots.py --out <ordner> --fixtures <ordner mit Halter-U1.gcode, Falsch-A1.gcode, Zwei-Platten.3mf>
```

`ui_shots.py` fotografiert in Chrome (ohne Fenster, iPhone-16-Pro-Maße) jeden Bildschirm hell und dunkel, klickt
Dialoge und den Sende-Ablauf durch und meldet Skriptfehler und CSP-Verstöße.
