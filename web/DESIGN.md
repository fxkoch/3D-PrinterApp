# MakerSlice Web – Design-Vertrag

Verbindliche Vorgabe für Aussehen, Texte und Abläufe der Website „MakerSlice“ auf dem Pi (netzpi). Die Website ersetzt den
**Drucker-Teil** der iPhone-App und soll auf dem iPhone (Safari, auch als Home-Bildschirm-App) genauso aussehen.
Version 0.2 ergänzt die Tabs **Entdecken** und **Bibliothek**, Slicen in der Cloud, Livestream teilen, Meldungen und die
3D-Vorschau (Abschnitte 2, 3.2, 3.10–3.21; Schnittstelle API.md 13–20).

## 0. Referenz

| Was | Quelle |
|---|---|
| Aussehen, Texte, Reihenfolge | `App/MakerSlice/Views/Printer/` (PrintersView, PrinterDetailView, LivePrintView, PrinterEditView, LogView), `Views/Components/Theme.swift`, `Views/Components/ActivePrintBanner.swift`, `Views/Settings/SettingsView.swift` |
| Abgeleitete Werte (Schritt, Ratschlag, Restzeit) | `Packages/MakerSliceCore/Sources/PrinterKit/PrintPhase.swift`, `PrintRecovery.swift`, `PrinterStatus.swift` |
| Was die iPhone-App nicht hat (Temperatur einstellen, Dateien auf dem Drucker, Datei senden) | Android-Port `android/app/src/main/kotlin/de/makerslice/app/ui/PrinterDetailScreen.kt` (Texte und Grenzen), dargestellt im iOS-Look |
| 0.2: Entdecken, Bibliothek | `Views/Discover/DiscoverView.swift` (Suche, Quelle, Sortierung, Ergebnis-Karten, Portal-Menü), `Views/Discover/ModelDetailView.swift` (Detail, Druckprofile, Dateien), `Model/Portals.swift`, `Views/Library/LibraryView.swift` |
| 0.2: Slicen | `Views/Prepare/PrepareView.swift` (Panels „Drucker“, „Material (Druckköpfe)“, „Druck“, untere Leiste), `Views/Settings/CloudSetupView.swift` („Profi-Slicing“) |
| 0.2: Zuschauerseite | `tools/remote-access/u1-live.py` (Aufbau, Texte, dunkles Aussehen) |
| Systemoptik | Die App wird mit Xcode 26.3 (iOS-26-SDK) gebaut und läuft auf dem iPhone 16 Pro des Nutzers (iOS 27) im **Liquid-Glass-Look**. Gemessen im iOS-26.3-Simulator (iPhone 16 Pro, 402 × 874 pt, 3x): Systemfarben, Seitenrand 16 pt, Abschnittsradius 26 pt, Listenzeile 52 pt, Trennlinie 1 pt. |

Regel: Ein CSS-Pixel entspricht einem iOS-Punkt (Safari, `width=device-width`). Alle Maße unten sind in px = pt.

## 1. Design-Tokens

### 1.1 Farben

Als CSS-Variablen auf `:root`; Dunkelmodus über `@media (prefers-color-scheme: dark)` (wie die App: folgt dem System, kein
eigener Schalter). `body` bekommt immer `background: var(--bg)`.

| Token | Hell | Dunkel | iOS | Verwendung |
|---|---|---|---|---|
| `--bg` | `#F2F2F7` | `#000000` | systemGroupedBackground | Seitenhintergrund aller Bildschirme |
| `--surface` | `#FFFFFF` | `#1C1C1E` | secondarySystemGroupedBackground | Panel, Listen-/Formularabschnitt, Link-Block |
| `--surface-2` | `#F2F2F7` | `#2C2C2E` | tertiarySystemGroupedBackground | Flächen in einer Fläche (z. B. Eingabe-Chips) |
| `--label` | `#000000` | `#FFFFFF` | label | Haupttext |
| `--label-2` | `rgba(60,60,67,.6)` | `rgba(235,235,245,.6)` | secondaryLabel | Nebentext, Panel-Titel, Metrik-Beschriftung |
| `--label-3` | `rgba(60,60,67,.3)` | `rgba(235,235,245,.3)` | tertiaryLabel | Chevron, Firmware-Zeile |
| `--separator` | `rgba(60,60,67,.12)` (gemessen `#E8E8E8` auf Weiß) | `rgba(84,84,88,.5)` (gemessen `#38383B` auf `#1C1C1E`) | separator (iOS 26) | Trennlinien, 1 px |
| `--fill-1` | `rgba(120,120,128,.2)` | `rgba(120,120,128,.36)` | systemFill | Toggle aus, Fortschritts-Spur |
| `--fill-2` | `rgba(120,120,128,.16)` | `rgba(120,120,128,.32)` | secondarySystemFill | grauer Knopf-Hintergrund |
| `--fill-3` | `rgba(118,118,128,.12)` | `rgba(118,118,128,.24)` | tertiarySystemFill | Ring-Spur, Schritt-Chips, Kamera-Platzhalter, Segment-Spur |
| `--accent` | `#007AFF` | `#0A84FF` | AccentColor (Asset) = systemBlue | Knöpfe, Links, Auswahlring, Symbol der LinkRow |
| `--green` | `#34C759` | `#30D158` | systemGreen | Fertig, Online, Toggle an, Erfolg |
| `--orange` | `#FF9500` | `#FF9F0A` | systemOrange | Pausiert, Warnung, Meldung des Druckers |
| `--red` | `#FF3B30` | `#FF453A` | systemRed | Fehler, Abgebrochen, destruktive Knöpfe |
| `--gray` | `#8E8E93` | `#8E8E93` | systemGray | Badge „Offline“/„Bereit“ (secondary) |
| `--slot-empty` | `#E5E5EA` | `#E5E5EA` | fest in der App (`"#E5E5EA"`) | leerer Filament-Slot – in beiden Modi gleich |
| `--slot-unknown` | `#888888` | `#888888` | fest in der App | Slot belegt, Farbe unbekannt |
| `--material` | `rgba(246,246,246,.72)` + `backdrop-filter: blur(20px) saturate(180%)` | `rgba(37,37,37,.72)` + gleicher Filter | regularMaterial | Druck-Banner |
| `--glass` | `rgba(255,255,255,.62)` + `blur(16px) saturate(180%)`, Rand innen `rgba(255,255,255,.7)` 0.5 px, Schatten `0 6px 20px rgba(0,0,0,.08)` | `rgba(44,44,46,.55)`, Rand `rgba(255,255,255,.12)`, Schatten `0 6px 20px rgba(0,0,0,.4)` | Liquid Glass | Tab-Leiste, Werkzeugleisten-Knöpfe, Aktionsblatt |
| `--dim` | `rgba(0,0,0,.2)` | `rgba(0,0,0,.48)` | – | Abdunkelung hinter Blatt/Dialog |

Getönte Flächen werden aus der Grundfarbe abgeleitet (`color-mix(in srgb, var(--x) 15%, transparent)`):
StatusBadge 15 %, Ratschlag-/Hinweiskarte 12 %, Knopf `.bordered` 15 %.

**Statusfarben** (`JobState.color`, PrintersView.swift):

| Zustand | Text (`displayName`) | Farbe |
|---|---|---|
| `printing` | Druckt | `--accent` (systemBlue) |
| `paused` | Pausiert | `--orange` |
| `complete` | Fertig | `--green` |
| `error` | Fehler | `--red` |
| `cancelled` | Abgebrochen | `--red` |
| `standby` | Bereit | `--label-2` (secondary) |
| `unknown` | Unbekannt | `--label-2` |
| (offline) | Offline | `--label-2` |
| (online, Kopf der Detailseite) | Online | `--green` |

### 1.2 Radien

| Element | Radius |
|---|---|
| Panel, Kamerabild, Link-Block (`Theme.corner`) | 12 |
| Listen-/Formularabschnitt (iOS 26 insetGrouped, gemessen) | 26 |
| Ratschlag-/Hinweiskarte im Auftrag-Panel | 8 |
| Druck-Banner | 14 |
| Knöpfe `.bordered` / `.borderedProminent`, StatusBadge, Schritt-Chip, Segment, Stepper, Tab-Leiste | Kapsel (`9999px`) |
| Aktionsblatt / Dialog (iOS 26) | ≈ 34 |
| Blatt (Sheet) oben | ≈ 38 |
| Swatch, Fortschrittsring | Kreis |

`corner-shape: squircle` darf als progressive Verbesserung dazu (iOS nutzt „continuous“ Ecken), Fallback ist der normale Radius.

### 1.3 Abstände

| Wo | Wert |
|---|---|
| Seitenrand (`.padding()`), Rand der Listenabschnitte | 16 |
| Abstand zwischen Panels (`Theme.spacing`) | 12 |
| Panel innen | 14; Abstand Titel ↔ Inhalt und zwischen Inhaltselementen 10 |
| Metric | Symbol ↔ Beschriftung 4, Beschriftung ↔ Wert 2 |
| Temperatur-Raster | 3 gleich breite Spalten, Zeilenabstand 10 (Live-Details: 12) |
| Auftrag-Panel | Ring 86 × 86, Linie 9; Abstand Ring ↔ Text 16; Textzeilen 5 |
| Filament-Slots | Abstand 10, Swatch ↔ Text 4, jede Spalte gleich breit |
| LinkRow | Innenabstand 14, Symbolspalte 24, Trennlinie mit 44 Einzug |
| StatusBadge | 3 oben/unten, 8 links/rechts |
| Listenzeile (iOS 26) | Mindesthöhe 52, Innenabstand 16 waagrecht |
| Abstand zwischen Listenabschnitten ohne Überschrift | 35 (gemessen) |
| Ratschlagkarte | Innenabstand 10, Zeilen 6 |
| Druck-Banner | innen 9 / 14, außen 12 seitlich, 4 unten |

Sichere Bereiche: `viewport-fit=cover`, Abstände oben/unten mit `env(safe-area-inset-top/bottom)` (iPhone 16 Pro: 62 / 34).

### 1.4 Typografie

Schrift: `-apple-system, "SF Pro Text", system-ui, "Helvetica Neue", Arial, sans-serif`. Gerundet (`design: .rounded`):
`ui-rounded, "SF Pro Rounded", -apple-system, system-ui, sans-serif`. `.monospacedDigit()` = `font-variant-numeric: tabular-nums`.
Größen = iOS-Textstile bei Standardgröße:

| Stil | Größe / Zeile | Gewicht | Beispiele |
|---|---|---|---|
| largeTitle (Navigationstitel groß) | 34 / 41 | 700 | „Drucker“, „Protokoll“, „Einstellungen“ |
| Navigationstitel klein (inline) | 17 / 22 | 600 | Druckername, „Live“, „Drucker bearbeiten“ |
| title2 | 22 / 28 | 400 | Druckersymbol in der Liste; ContentUnavailable-Titel 700 |
| title3 | 20 / 25 | 600 | Prozent im Ring (gerundet), Schritt-Titel in der Live-Ansicht |
| headline | 17 / 22 | 600 | Druckername in der Liste, Modell im Kopf, Ratschlag-Titel |
| body | 17 / 22 | 400 | Listenzeilen, Knöpfe, Metric-Wert (gerundet, 600, tabular) |
| callout | 16 / 21 | 400 | Protokolleintrag, Fehlertext im Offline-Panel |
| subheadline | 15 / 20 | 400 | Dateiname im Auftrag, Banner, Knöpfe in Panels, Haube-Titel (600) |
| footnote | 13 / 18 | 400 | Panel-Titel (600, GROSS), Formular-Fußtext, Ratschlag-Schritte |
| caption | 12 / 16 | 400 | Metric-Beschriftung, Schicht/Restzeit, Badge (600), Modell in der Liste |
| caption2 | 11 / 13 | 400 | Slot-Material (500), Kopf ← Fach, Protokoll-Quelle/Zeit, Firmware |
| Tab-Beschriftung | 10 / 12 | 500 | „Drucker“, „Einstellungen“ |

Swatch-Ziffer: gerundet, 700, `Größe × 0.38` (36 → 13.7 px, 30 → 11.4 px).

### 1.5 Komponenten (iOS → Web)

- **Panel** (`Theme.swift`): `--surface`, Radius 12, Innenabstand 14, volle Breite. Optionaler Titel als Zeile aus Symbol +
  Text: footnote 600, `--label-2`, `text-transform: uppercase`, Symbol 1 em, Abstand 6.
- **Metric**: Zeile Symbol (`--label-2`, caption) + Beschriftung (caption, `--label-2`); darunter Wert (body, gerundet, 600,
  tabular). Linksbündig, füllt die Spalte.
- **Swatch**: Kreis in Slotfarbe; Rand innen 1 px `color-mix(--label 18%)`; ausgewählt: zusätzlicher Ring 2.5 px `--accent`
  mit 3 px Abstand außen; Ziffer zentriert, Textfarbe schwarz wenn Luminanz `0.299 r + 0.587 g + 0.114 b > 0.6`, sonst weiß.
  Größen: 36 (Hauptslots), 30 (ACE-Slots).
- **StatusBadge**: Kapsel, caption 600, Text in Zustandsfarbe, Hintergrund dieselbe Farbe 15 %.
- **Fortschrittsring**: SVG 86 × 86, Spur `--fill-3` 9 px, Bogen in Zustandsfarbe 9 px, runde Enden, Start oben (−90°),
  Mitte „42 %“ (title3 gerundet 600 tabular). Änderung animiert `0.35s ease-in-out`.
- **Lineare Fortschrittsanzeige** (`ProgressView(value:)`): 4 px hoch, Kapsel, Spur `--fill-1`, Füllung in Zustandsfarbe.
- **Kreisel** (`ProgressView()`): iOS-Speichenkreisel 20 px, `--label-2`; mit Text daneben („Verbinde …“).
- **Knopf `.bordered`**: Kapsel, Höhe 34, Innenabstand 0 / 14, Hintergrund Tönung 15 %, Text Tönung, body 400. Tönung:
  `--accent`; `role: .destructive` → `--red`; `.tint(.secondary)` → `--fill-2` mit `--label` Text. Mit `.frame(maxWidth: .infinity)` volle Breite.
- **Knopf `.borderedProminent`**: Kapsel, Höhe 34 (`controlSize(.large)`: 50), Hintergrund Tönung, Text weiß, body 600.
- **Schlichter Knopf** (ohne Stil, z. B. „Später“): nur Text in `--accent`, Größe aus dem Code.
- **Deaktiviert**: Deckkraft 0.4 (Text), keine Interaktion.
- **Druckzustand**: `:active` → Deckkraft 0.6 (iOS hebt auf), keine blauen Fokusringe außer `:focus-visible`.
- **Toggle** (iOS 26): Spur 64 × 28 Kapsel, an `--green`, aus `--fill-1`; Griff weiße Kapsel 38 × 24, Schatten
  `0 1px 3px rgba(0,0,0,.2)`. Als `<input type="checkbox" role="switch">` umsetzen.
- **Segmentierte Auswahl**: Spur `--fill-3` Kapsel, Höhe 32; gewähltes Segment weiße Kapsel (dunkel `#636366`) mit Schatten,
  Text 13 / 600; andere 13 / 400.
- **Stepper**: zwei aneinanderliegende Knöpfe „−“ „+“ auf `--fill-3`, je 47 × 32, äußere Form Kapsel; Beschriftung links.
- **Liste / Formular (insetGrouped)**: Abschnitte `--surface`, Radius 26, Rand 16; Zeilen ≥ 52 hoch, Trennlinie 1 px
  `--separator`, eingerückt bis zum Text. Abschnittsüberschrift footnote, `--label-2`, Großbuchstaben, 16 px Einzug.
  Abschnittsfuß footnote `--label-2`, 16 px Einzug, 6 oben.
- **Menü-Auswahl (Picker in Form)**: Zeile „Modell“ links, Wert rechts in `--label-2` mit Symbol `chevron.up.chevron.down`;
  Tippen öffnet ein Glas-Menü mit Häkchen vor dem gewählten Eintrag. Umsetzung: natives `<select>` unsichtbar über der Zeile
  ist erlaubt (iOS zeigt dann sein eigenes Auswahlrad / Menü).
- **Textfeld in Form**: ohne Rahmen, body, Platzhalter `--label-3`, ganze Zeile tippbar. Geheimfelder `type="password"`.
- **Navigationsleiste**: transparent; Inline-Titel mittig 17/600, Höhe 44 unter dem sicheren Bereich. Großer Titel
  (34/700) linksbündig 16 Rand unter der Leiste, Höhe 52; beim Scrollen wandert er in die kleine Leiste. Werkzeugknöpfe als
  Glas: Symbolknopf Kreis 44 × 44 (Symbol 19 px, `--label`), Textknopf Glas-Kapsel 44 hoch (17 px, `--accent`;
  Bestätigen „Sichern“ 600). Zurück: Glas-Kreis mit `chevron.left`, ohne Text (Bedienhilfe-Name = Titel davor).
  Unter der Leiste weicher Übergang (Unschärfe + Ausblenden), wenn Inhalt darunter scrollt.
- **Tab-Leiste** (iOS 26): schwebende Glas-Kapsel, 16 Rand seitlich, Höhe 62, Unterkante `max(env(safe-area-inset-bottom) − 12px, 8px)`
  über dem Rand. Zwei Einträge (ab 0.2 vier, Abschnitt 2) gleich breit: Symbol 24 + Beschriftung 10/500. Gewählt: `--accent` mit heller Kapsel
  (`--fill-3`) dahinter; sonst `--label`. Badge: roter Kreis 18 px mit weißem „!“ (11/700) oben rechts am Symbol.
- **Blatt (Sheet)**: kommt von unten, oben ≈ 38 Radius, 10 px Abstand zum oberen sicheren Bereich, Hintergrund `--bg`,
  eigene Navigationsleiste; dahinter `--dim`. **Vollbild** (fullScreenCover, Live-Ansicht): deckt alles ab, eigene Leiste.
- **Aktionsblatt** (`confirmationDialog`): Glas-Karte unten, 8 Rand, Radius ≈ 34; Titel footnote 600 `--label-2` mittig,
  Nachricht footnote `--label-2`; Aktionen als Zeilen 52 hoch (17 px, `--accent`, destruktiv `--red`), zuletzt
  „Abbrechen“ 600. Tippen auf die Abdunkelung = Abbrechen.
- **Dialog** (`alert`): mittig, Breite `min(320px, 100% − 64px)`, Glas, Radius ≈ 34, Titel 17/600, Nachricht 15/400, Knöpfe als
  Kapseln 48 hoch nebeneinander (bei drei oder mehr untereinander); Standardknopf gefüllt `--accent`, sonst `--fill-2`.
- **ContentUnavailableView**: mittig, Symbol 56 `--label-2`, Titel title2 700, Beschreibung subheadline `--label-2`, Knopf
  `.borderedProminent` 14 darunter.
- **Druck-Banner** (ActivePrintBanner): siehe 3.6.

### 1.6 Symbole (SF Symbols → Inline-SVG)

SF Symbols dürfen außerhalb von Apple-Plattformen nicht verwendet oder nachgezeichnet werden. Deshalb: **eigene, ähnliche
Zeichnungen** als SVG-Sprite in `index.html` (`<symbol id="i-…" viewBox="0 0 24 24">`), eingebunden mit
`<svg class="icon"><use href="#i-…"/></svg>`. Linien: `stroke="currentColor"`, Stärke 1.8, runde Enden und Ecken,
`fill="none"`; „.fill“-Varianten gefüllt mit `currentColor`. Größe `1.15em`, `vertical-align: -0.18em` – so wirkt das Symbol
wie ein SF Symbol neben Text gleicher Größe. Farbe immer über `color`.

| SF Symbol | id | Wo | Zeichnung |
|---|---|---|---|
| printer / printer.fill | `printer`, `printer-fill` | Liste, Leerzustand, Auftrag-Panel, Banner, Tab | Gehäuse-Rechteck r=2, Papierschacht oben, Papier unten; fill-Variante gefüllt |
| plus | `plus` | Drucker hinzufügen | Kreuz |
| list.bullet.rectangle | `list-rect` | Protokoll, LinkRow | abgerundetes Rechteck mit 3 Punkt-Linien |
| exclamationmark.bubble | `alert-bubble` | Protokoll mit ungesehenen Fehlern | Sprechblase mit „!“ |
| gearshape | `gear` | Gerät-Panel, Tab Einstellungen | Zahnrad 8 Zähne, Loch |
| video / video.slash | `video`, `video-slash` | Live-Knopf, Kamerafehler | Kamera-Körper + Dreieck; Schrägstrich |
| square.3.layers.3d | `layers` | Schicht | drei gestapelte Rauten |
| clock | `clock` | Restzeit | Kreis mit Zeigern |
| info.circle | `info` | Hinweise, Protokoll-Info | Kreis mit „i“ |
| pause.fill / play.fill / stop.fill | `pause`, `play`, `stop` | Steuerknöpfe | gefüllt |
| play.circle / exclamationmark.circle / xmark.octagon | `play-circle`, `excl-circle`, `xmark-octagon` | Ratschlag (fortsetzen / prüfen / verwerfen), Protokoll-Fehler | |
| exclamationmark.triangle(.fill) | `warn`, `warn-fill` | Protokoll-Warnung, Banner Fehler, Tempo-Warnung | Dreieck mit „!“ |
| pause.circle.fill | `pause-circle-fill` | Banner pausiert | gefüllter Kreis, zwei Balken ausgespart |
| thermometer.medium / thermometer | `thermo` | Temperaturen, Box | Thermometer |
| flame | `flame` | Düse, Vorheizen, Temperatur ändern | Flamme |
| square.fill | `square-fill` | Bett | gefülltes Quadrat r=2 |
| cube.transparent | `cube` | Kammer | Würfel-Drahtgitter |
| wind | `wind` | Haube, Zusatzlüfter | drei geschwungene Linien |
| fanblades / fan | `fan` | Filterlüfter, Bauteillüfter, Lüfter | drei Flügel um Nabe |
| arrow.up.right.square | `arrow-up-right-sq` | Abluft | Quadrat mit Pfeil |
| circle.hexagongrid | `hexgrid` | Material-Panel, Filament-Metrik | Kreis mit Sechseck-Punkten |
| humidity | `humidity` | Feuchte | Tropfen mit Wellen |
| sun.max | `sun` | Trocknen | Sonne |
| speedometer | `speedometer` | Tempo | Halbkreis-Skala mit Zeiger |
| lightbulb | `bulb` | Beleuchtung | Glühbirne |
| wifi.exclamationmark | `wifi-excl` | Nicht erreichbar | WLAN-Bögen mit „!“ |
| chevron.right / chevron.left / chevron.up.chevron.down | `chev-r`, `chev-l`, `chev-ud` | Zeilen, Zurück, Menü-Picker | |
| list.bullet.below.rectangle | `steps` | Aktueller Schritt | Rechteck + Liste darunter |
| gauge | `gauge` | Details | Tachokreis |
| doc | `doc` | Datei, Druckdateien | Blatt mit Eselsohr |
| arrow.up.doc | `doc-up` | Datei senden, Nur hochladen | Blatt mit Pfeil nach oben |
| flag.checkered | `flag` | Fertig um | Zielflagge |
| hourglass | `hourglass` | Gedruckt seit | Sanduhr |
| square.and.arrow.up | `share` | Protokoll teilen | Kasten mit Pfeil |
| trash | `trash` | Protokoll leeren | Mülleimer |
| checkmark / checkmark.circle.fill / xmark.circle.fill | `check`, `check-circle-fill`, `xmark-circle-fill` | Auswahl, Erfolg, Fehler (Verbindungstest, Senden) | |
| arrow.clockwise | `reload` | Erneut versuchen (optional als Symbol) | Pfeilkreis |
| lock | `lock` | Hinweise (z. B. gesperrt) | Schloss |
| magnifyingglass | `search` | Tab „Entdecken“, Suchfeld, „Keine Treffer“ | Lupe |
| square.stack.3d.up | `stack` | Tab „Bibliothek“ | drei gestapelte Platten |
| arrow.up.arrow.down | `sort` | Sortieren | zwei Pfeile gegenläufig |
| safari | `compass` | Portale | Kompass |
| globe | `globe` | Portal ohne eigenes Symbol | Globus |
| heart | `heart` | Likes auf Karten | Herz |
| arrow.down.circle | `download-circle` | Profil/Datei laden | Kreis mit Pfeil nach unten |
| doc.badge.plus | `doc-plus` | Datei hochladen | Blatt mit Plus |
| scalemass | `scale` | Gewicht (g) | Gewichtsstein |
| square.grid.2x2 | `grid` | Platten | 2×2 Quadrate |
| slider.horizontal.3 | `sliders` | Panel „Druck“ | drei Regler |
| square.stack.3d.down.forward | `slice` | Slicen | gestapelte Schichten mit Pfeil |
| cloud | `cloud` | Profi-Slicing | Wolke |
| checkmark.shield | `shield-check` | Verbindung prüfen | Schild mit Haken |
| antenna.radiowaves.left.and.right | `broadcast` | Livestream teilen | Antenne mit Wellen |
| link | `link` | öffentlicher Link | Kettenglied |
| doc.on.doc | `copy` | Link kopieren | zwei Blätter |
| bell / bell.badge | `bell`, `bell-badge` | Meldungen, Protokolleintrag einer Meldung | Glocke; mit Punkt |
| person.crop.circle | `person` | MakerWorld-Konto | Kopf im Kreis |
| pencil | `pencil` | Umbenennen | Stift |
| rotate.3d | `rotate3d` | 3D-Ansicht zurücksetzen | Würfel mit Drehpfeil |
| arrow.down.doc | `doc-down` | Auf das iPhone laden | Blatt mit Pfeil nach unten |

App-Symbol (`printer.fill` auf Blau) siehe 5.

### 1.7 Zahlen- und Textformate (aus der App)

| Was | Regel (JS) | Beispiel |
|---|---|---|
| Prozent | `Math.trunc(p * 100) + " %"` | „42 %“ |
| Dauer (`Format.duration`) | `t = round(s)`; `h = t div 3600`; `m = (t mod 3600) div 60`; `h > 0 ? "h h m min" : "max(m,0) min"` | „1 h 5 min“, „12 min“, „0 min“ |
| Temperatur-Paar (Metric) | `trunc(ist) + "° / " + trunc(ziel) + "°"` | „214° / 215°“ |
| Einzeltemperatur (`Format.temp`) | `round(v) + " °C"` | „31 °C“ |
| Restzeit im Auftrag | „noch “ + Dauer | „noch 1 h 5 min“ |
| Schicht im Auftrag / Live | „Schicht 12 / 200“ / „12 / 200“ | |
| Fertig um | `Intl.DateTimeFormat("de-DE", {hour: "2-digit", minute: "2-digit"})` von jetzt + Restzeit | „14:35“ |
| Protokoll-Zeit | `de-DE`, `{day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit"}` | „29. Nov., 14:05:09“ |
| Dateigröße (Android `Format.size`) | `≥ 1 000 000` → eine Nachkommastelle mit Komma + „ MB“; `≥ 1000` → ganzzahlig `div 1000` + „ KB“; sonst „ B“ | „12,3 MB“, „840 KB“ |
| Datei-Zeit (Android) | `de-DE`, `{dateStyle: "short", timeStyle: "short"}` | „29.11.26, 14:05“ |
| Prozentwerte Lüfter | `trunc(v) + " %"`; Haube `round(v·100) + " %"` | |

Zahlen und Einheiten werden nicht umbrochen (`white-space: nowrap` an Werten).

### 1.8 Bewegung

Ring und Fortschritt 0.35 s ease-in-out; Blätter und Aktionsblatt 0.35 s `cubic-bezier(.32,.72,0,1)` von unten; Dialog
Einblenden mit Skalierung 1.1 → 1 in 0.25 s; Navigation vor/zurück 0.35 s seitlich. `prefers-reduced-motion: reduce` →
nur Überblenden.

## 2. Navigation und Rahmen

- Eine Seite, Routen im Hash (Zurück-Taste und Wischen funktionieren):
  `#/` Drucker-Tab · `#/drucker/<id>` Detail · `#/drucker/<id>/live` Live (Vollbild) · `#/drucker/<id>/bearbeiten` Blatt ·
  `#/neu` Blatt „Drucker hinzufügen“ · `#/protokoll` · `#/drucker/<id>/protokoll` · `#/einstellungen`.
- Tab-Leiste mit zwei Einträgen: **Drucker** (`printer`, Badge „!“ bei ungesehenen Fehlern der letzten 24 h) und
  **Einstellungen** (`gearshape`). Die übrigen App-Tabs (Entdecken, Bibliothek, Claude) gibt es hier nicht.
  **Ab 0.2** (wie die Tab-Leiste der App, ohne „Claude“): vier gleich breite Einträge in der Reihenfolge der App –
  **Entdecken** (`search`), **Bibliothek** (`stack`, ohne Badge), **Drucker** (`printer`, Badge wie bisher),
  **Einstellungen** (`gear`, Badge „!“ in `--orange` statt rot, wenn der
  GitHub-Token in ≤ 14 Tagen abläuft oder abgelaufen ist). Start bleibt `#/` = Drucker (Lesezeichen und Home-Bildschirm
  bleiben gültig).
- Neue Routen (0.2): `#/entdecken` Tab · `#/entdecken/makerworld/<id>` bzw. `#/entdecken/printables/<id>` Blatt
  Modelldetail · `#/bibliothek` Tab · `#/bibliothek/<id>` Blatt Eintrag · `#/bibliothek/<id>/slicen` Blatt Slicen ·
  `#/drucker/<id>/teilen` Blatt Livestream teilen · `#/einstellungen/profi-slicing` · `#/einstellungen/makerworld` ·
  `#/einstellungen/meldungen` · `#/einstellungen/freigaben`.

### 2.1 Einsatzstellen für die neuen Views (F0, siehe API.md 13.2)

| Wer ruft | Funktion | Datei |
|---|---|---|
| `app.js` (Tab Entdecken) | `discoverView()` → `{nav, body}`; Blatt: `openModel(source, id, {onClose})` | `views/discover.js`, `views/model.js` |
| `app.js` (Tab Bibliothek) | `libraryView()`; Blätter `openItem(id, {onClose})`, `openSlice(id, {onClose})` | `views/library.js`, `views/item.js`, `views/slice.js` |
| `app.js` (Blatt Teilen) | `openShare(printerId, {onClose})` | `views/share.js` |
| `app.js` (Unterseiten Einstellungen) | `cloudSetupView()`, `accountView()`, `alertsView()`, `sharesView()` → `{nav, body}` | `cloudsetup.js`, `account.js`, `alerts.js`, `share.js` |
| `views/settings.js` | `settingsRows()` je Datei → Array von Abschnitten (`ui.group`) | `cloudsetup.js`, `account.js`, `alerts.js`, `share.js`, `library.js` |
| `views/detail.js` | `previewPanel(printer, state)`, `sharePanel(printer, state)` → Panel oder `null` | `preview.js`, `share.js` |
| alle | `onEvent('library' \| 'import' \| 'sliceJob' \| 'share' \| 'funnel' \| 'preview', fn)`, `store.features` | `store.js` |
- **Genau ein Drucker**: der Drucker-Tab zeigt sofort die Detailseite (wie `PrintersView`), ohne Zurück-Knopf. Werkzeugleiste
  dann: links „Protokoll“, rechts „Bearbeiten“ und „+“.
- Daten kommen live per Server-Sent Events (siehe API.md); „Ziehen zum Aktualisieren“ entfällt (die App braucht es nur, weil sie
  selbst abfragt). Beim Zurückkehren in den Vordergrund (`visibilitychange`) wird der Stand neu geladen.
- Home-Bildschirm: `manifest.webmanifest` (`display: standalone`, `lang: de`, Name „MakerSlice“), `apple-touch-icon`,
  `<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">`, `theme-color` hell `#F2F2F7` / dunkel `#000000`.

## 3. Bildschirme

Texte in „…“ sind wörtlich zu übernehmen (Platzhalter in `‹›`).

### 3.1 Druckerliste (Tab „Drucker“, zwei oder mehr Drucker)

- Navigationsleiste: großer Titel „Drucker“. Links Symbolknopf „Protokoll“ (`list-rect`, bei ungesehenen Fehlern
  `alert-bubble`) → Protokoll. Rechts Symbolknopf `plus` (Bedienhilfe „Drucker hinzufügen“) → Blatt 3.4.
- Liste insetGrouped, eine Zeile je Drucker (ganze Zeile tippbar → Detail, rechts `chev-r` in `--label-3`):
  - links `printer-fill`, title2, `--label-2`; Abstand 12
  - „‹Name›“ headline; darunter „‹Modellname›“ caption `--label-2`
  - rechts (online): StatusBadge „‹Zustand›“; darunter bei `printing` „‹42 %›“ caption tabular. Offline oder noch kein Status:
    StatusBadge „Offline“ (grau).
- **Kein Drucker**: ContentUnavailableView mit `printer`, Titel „Kein Drucker“, Beschreibung „Füge deinen Snapmaker U1,
  Anycubic Kobra S1, Bambu Lab P1S oder A1 hinzu. Der Drucker muss im selben Netz wie netzpi sein.“, Knopf
  „Drucker hinzufügen“.

### 3.2 Druckerdetail

Navigationsleiste: Inline-Titel „‹Name›“, rechts Textknopf „Bearbeiten“ → Blatt 3.4. Inhalt scrollt auf `--bg`, Rand 16,
Abstand 12, in dieser Reihenfolge:

1. **Kopf** (ohne Panel): links „‹Modellname›“ headline; im Expertenmodus darunter „‹Host› · ‹Verbindungsart›“ caption
   `--label-2` und „Firmware ‹fw›“ caption2 `--label-3`. Rechts StatusBadge „Online“ (grün) bzw. „Offline“ (grau).
   Verbindungsarten: „Moonraker (Klipper)“, „Anycubic LAN-Modus“, „Bambu LAN-Modus“.
2. Solange weder Status noch Fehler: Kreisel „Verbinde …“ (40 Abstand oben). Bei Fehler statt 3–8 das **Offline-Panel**:
   Titel „Nicht erreichbar“ (`wifi-excl`); Fehlertext callout `--label-2`; Hinweis caption `--label-2`:
   - Kobra LAN: „Am Kobra S1: Einstellungen → Netzwerk → LAN-Modus einschalten. Der Drucker muss im selben Netz wie netzpi sein.“
   - Bambu: „Am ‹P1S|A1›: Einstellungen → WLAN → LAN-Modus einschalten und prüfen, dass Seriennummer und Zugangscode (steht dort auch) stimmen. Der Drucker muss im selben Netz wie netzpi sein.“
   - sonst: „Prüfe, ob der Drucker eingeschaltet und im selben Netz wie netzpi ist.“
   - Knopf `.bordered` „Erneut versuchen“.
3. **Panel „Auftrag“** (`printer`):
   - Zeile: Ring (3.2-Ring) | rechts untereinander: StatusBadge „‹Zustand›“; „‹Dateiname›“ subheadline (max. 2 Zeilen);
     `layers` „Schicht ‹l› / ‹t›“ caption (nur wenn total > 0); `clock` „noch ‹Dauer›“ caption (nur mit Restzeit);
     „‹Meldung›“ caption `--orange` (stateMessage).
   - **Ratschlag-Karte** (wenn `recovery` gesetzt): Hintergrund Verdikt-Farbe 12 %, Radius 8. Titel headline in Farbe mit Symbol
     (`resume` grün `play-circle`, `checkFirst` orange `excl-circle`, `discard` rot `xmark-octagon`); Gründe footnote
     `--label-2`; Schritte „1. …“ footnote; Knöpfe footnote: bei Verdikt ≠ discard und Zustand pausiert `.bordered`
     „Fortsetzen“ (`play`); bei discard `.borderedProminent` destruktiv „Jetzt abbrechen“ (`stop`), sonst `.bordered`
     destruktiv „Abbrechen“ (`stop`). Abbrechen fragt immer nach (Abschnitt 4).
   - **Leerlauf nach Fehler/Abbruch** (`isIdle` und Zustand error/cancelled): Karte orange 12 %, `info` footnote „Der letzte
     Auftrag ist fehlgeschlagen.“ bzw. „Der letzte Auftrag wurde abgebrochen.“ (Knopf „Filament prüfen“ entfällt.)
   - **Steuerung** (Zustand printing/paused/error und nicht `isIdle`): Zeile aus zwei `.bordered`-Knöpfen volle Breite:
     printing → „Pause“ (`pause`), paused → „Fortsetzen“ (`play`); immer destruktiv „Abbrechen“ (`stop`).
   - Während ein Befehl läuft (`busy`): Knöpfe deaktiviert, darunter Kreisel + „‹Befehl› …“ caption (aus Android).
4. Knopf `.borderedProminent` volle Breite „Live-Ansicht mit Kamera“ (`video`) → 3.3.
   - **Neu 0.2, danach:** Panel „So wird es fertig“ (3D-Vorschau, 3.20) und Panel „Livestream teilen“ (3.18) – beide
     nur bei laufendem/pausiertem Druck (nicht `isIdle`).
5. **Panel „Temperaturen“** (`thermo`): Raster 3 Spalten: je Düse Metric „‹ist›° / ‹ziel›°“, Beschriftung „Düse T‹n›“ bei mehreren
   Düsen, sonst „Düse“ (`flame`); „Bett“ (`square-fill`); „Kammer“ mit Einzeltemperatur (`cube`), falls gemeldet.
   - Haube (U1 `purifier`): Trennlinie; „Haube: ‹Modus›“ subheadline 600 mit `wind`; Zeile Metric „‹n› %“ „Filterlüfter“
     (`fan`) und „Abluft“ (`arrow-up-right-sq`); „Filter: ‹h› von 720 Betriebsstunden.“ caption `--label-2`.
     Modi: „Leerlauf“, „Abluft (kühlt die Kammer)“, „Vorheizen (Umluft)“, „Umluft (Filter)“.
   - **Neu (aus Android)**: schlichter Knopf subheadline `--accent` „Temperatur ändern“ (`flame`) → Aktionsblatt
     „Welche Heizung?“ mit Zeilen „Düse T1 · 24° / 0°“ … „Bett · 23° / 0°“ und – nur ohne laufenden Druck – destruktiv
     „Alle Heizungen aus“ → Dialog 3.8. Ausgeblendet bei `capabilities.temperatures == false`.
   - Expertenmodus, kein Druck: zusätzlich Menü „Vorheizen“ (`flame`) mit „PLA: 215° / 60°“, „PETG: 240° / 80°“,
     „ABS: 260° / 100°“ und destruktiv „Abkühlen“ (Werte aus den Android-Vorgaben; die App nimmt Bibliothekswerte).
6. **Panel Material**, Titel: mit multiACE „ACE Pro 2 (multiACE)“, Kobra S1 „ACE Pro“, P1S „AMS“, A1 „AMS lite“, sonst
   „Filament“ (`hexgrid`):
   - keine Slots: „Der Drucker meldet kein Filament.“ caption `--label-2`
   - sonst bis 4 Slots nebeneinander: Swatch 36 (Farbe, leer `--slot-empty`, unbekannt `--slot-unknown`), Ziffer „‹n›“,
     ausgewählt bei `activeTool == i` oder `filamentBox.activeSlot == i`; darunter „‹Typ›“ / „?“ / „leer“ caption2 500.
   - multiACE: Trennlinie; Modus caption `--label-2`: „Modus: Mehrfarbig – jeder Druckkopf bekommt sein Filament aus dem ACE.“
     bzw. „Modus: Normal – der ACE wird nicht für den Druck genutzt.“; je belegter Kopf „Kopf ‹k› ← Fach ‹f› (‹Material›)“
     caption2 `--label-2`; je ACE „‹Modell› – Slots“ bzw. „‹Modell› – nicht verbunden“ caption 600 und eine Swatch-Reihe 30
     mit „‹Material›“ / „Spule“ / „leer“.
   - Box (`filamentBox`): Trennlinie; Metrics „‹n› %“ „Feuchte“ (`humidity`), „‹t› °C“ „Box“ (`thermo`),
     „‹n› min“ bzw. „aus“ „Trocknen“ (`sun`). Nur Anzeige.
   - Entfällt hier: „Filament prüfen“, „Filament bedienen …“, „Trocknen starten/beenden“.
7. **Panel „Gerät“** (`gear`): im Expertenmodus Metrics „Bauteillüfter“ (`fan`), „Zusatzlüfter“ (`wind`), „Tempo“
   (`speedometer`, Stufenname oder „‹n› %“). Darin das **Tempo-Panel** (3.7) bei laufendem/pausiertem Druck. Toggle-Zeile
   „Beleuchtung“ (`bulb`) wenn `capabilities.light`. Ist das Panel leer, wird es ausgeblendet (Abweichung, siehe 6).
8. **Neu: Panel „Druckdateien“** (`doc`) – siehe 3.5.
9. **Bambu-Hinweis** (nur Bambu mit `needsAuthorization == true`), Panel „Bambu-Freigabe aktiv“: „Dieser Drucker nimmt
   Befehle von MakerSlice erst an, wenn am Drucker der Entwicklermodus eingeschaltet ist (Einstellungen → WLAN →
   LAN-Modus, dann „Entwicklermodus“). Bis dahin zeigt die Seite den Status und schaltet das Licht.“
10. **Link-Block** (`--surface`, Radius 12): eine LinkRow „Protokoll & Fehler“ (`list-rect` in `--accent`, `chev-r` caption
    `--label-3`). Entfallen: „Kalibrieren“, „Druckproblem lösen“, „Kalibrierdaten“.

Fehler eines Befehls: Dialog „‹Titel›“ (z. B. „Pausieren fehlgeschlagen“) mit der Meldung des Servers und Knopf „OK“.

### 3.3 Live-Ansicht (Vollbild)

Leiste: links Textknopf „Fertig“, Inline-Titel „Live“. Inhalt wie `LivePrintView`:

1. **Kamera** 16:9, Radius 12:
   - Moonraker (U1) und Bambu: Einzelbilder, etwa eines je Sekunde (API.md 5.6). Vor dem ersten Bild `--fill-3` mit Kreisel.
     Ohne Bild nach 10 s: Fläche schwarz, `video-slash` und „Kein Kamerabild“ weiß.
   - Kobra S1 (FLV-Video): schwarz; „Kamera startet …“ mit Kreisel (weiß); Fehler: `video-slash`, „Die Kamera liefert kein
     Bild. Läuft der Drucker und ist er erreichbar?“, Knopf `.bordered` weiß „Erneut versuchen“. Kann der Browser das
     Video nicht abspielen: „Die Kobra-Kamera lässt sich in diesem Browser nicht abspielen.“
   - Bambu ohne Zugangscode: „Für die Kamera den Zugangscode eintragen.“
2. **Panel „Aktueller Schritt“** (`steps`): Reihe Schritt-Chips „Vorbereiten“ „Aufheizen“ „Drucken“ „Abschluss“ „Fertig“
   (caption2, Kapsel; aktiv: `--accent` mit weißem Text 700; erreicht: `--fill-3` + `--label`; offen: `--fill-3` +
   `--label-2`, Deckkraft 0.6); Titel title3 600 (z. B. „Druckt Schicht 12 von 200“, „Heizt auf“, „Bereitet vor“,
   „Schließt den Druck ab“, „Pausiert“, „Druck fertig“, „Bereit“, „Status unbekannt“, „Abgebrochen“, „Fehler“); Detail
   subheadline `--label-2` tabular; bei printing/paused lineare Fortschrittsanzeige.
3. **Steuerung** wie im Auftrag-Panel (nur printing/paused, nicht `isIdle`).
4. **Tempo-Panel** (3.7).
5. **Panel „Details“** (`gauge`), Raster 3 Spalten, Zeilenabstand 12: „Datei“ (`doc`), „Schicht“ (`layers`, „12 / 200“),
   „Restzeit“ (`clock`), „Fertig um“ (`flag`), „Gedruckt seit“ (`hourglass`, wenn > 0), „Düse“ (`flame`, erste Düse),
   „Bett“ (`square-fill`), „Lüfter“ (`fan`), „Tempo“ (`speedometer`), „Filament“ (`hexgrid`, „‹Slot›: ‹Typ›“).

Ohne Status: Kreisel „Verbinde …“. Die Kamera läuft nur, solange die Ansicht sichtbar ist.

### 3.4 Drucker hinzufügen / bearbeiten (Blatt)

Leiste: links „Abbrechen“, Titel „Drucker hinzufügen“ bzw. „Drucker bearbeiten“, rechts „Sichern“ (600; deaktiviert,
solange die Adresse leer ist). Formular:

- Abschnitt **„Drucker“**: Menü-Picker „Modell“ (Snapmaker U1 · Anycubic Kobra S1 · Bambu Lab P1S · Bambu Lab A1). Wechsel
  setzt die Verbindungsart (Kobra S1 → Anycubic LAN, Bambu → Bambu LAN, sonst Moonraker) und – wenn der Name leer ist oder
  ein Modellname – den Namen. Nur beim Kobra S1 Picker „Verbindung“: „LAN-Modus (Original-Firmware)“ / „Rinkhals / Moonraker“.
  Textfeld „Name“.
- Abschnitt **„Adresse“**: Textfeld „IP-Adresse, z. B. 192.168.1.50“ (`inputmode="url"`, ohne Autokorrektur und
  Großschreibung). Moonraker: Geheimfeld „API-Schlüssel (optional)“. Bambu: Textfeld „Seriennummer (Typenschild)“
  (Großbuchstaben); erkennt die Seriennummer ein anderes Bambu-Modell (01P… P1S, 039… A1), wird das Modell umgestellt und
  darunter caption `--label-2` „Laut Seriennummer ein ‹Modell› – Modell umgestellt.“; Geheimfeld „Zugangscode (Drucker-Display)“.
  Fußtext je Modell/Verbindung:
  - Kobra S1 + LAN: „Am Kobra S1 unter Einstellungen → Netzwerk den LAN-Modus einschalten. Die IP steht im selben Menü. Hinweis: Im LAN-Modus ist die Anycubic-Cloud-App getrennt.“
  - Kobra S1 + Moonraker: „Für Kobra S1 mit der Community-Firmware Rinkhals (Moonraker auf Port 7125).“
  - P1S: „Am P1S unter Einstellungen → WLAN den LAN-Modus einschalten. Dort stehen IP-Adresse und Zugangscode; die Seriennummer steht auf dem Typenschild. Für den Druck muss eine microSD-Karte im Drucker stecken.“
  - A1: „Am A1 unter Einstellungen → WLAN den LAN-Modus („LAN Only“) einschalten. Dort stehen IP-Adresse und Zugangscode; die Seriennummer (beginnt mit 039) steht auf dem Aufkleber am Drucker. Für den Druck muss eine microSD-Karte im Drucker stecken.“
  - sonst: „Die IP findest du am U1 unter Einstellungen → WLAN. Port 7125 wird automatisch verwendet.“
  Beim Bearbeiten sind gespeicherte Geheimnisse nicht sichtbar: Platzhalter „Gespeichert – leer lassen zum Behalten“
  und darunter schlichter Knopf „Entfernen“ (setzt das Feld auf „löschen“).
- Abschnitt ohne Titel: Knopf-Zeile „Verbindung testen“ (rechts Kreisel während des Tests; deaktiviert ohne Adresse).
  Ergebnis callout: `check-circle-fill` grün „Verbunden – Status: ‹Zustand›, Firmware ‹fw›“ bzw. `xmark-circle-fill` rot
  „‹Fehlermeldung›“.
- Nur beim Bearbeiten: Abschnitt mit destruktiver Knopf-Zeile „Drucker entfernen“ → Dialog (Abschnitt 4).
- Entfallen: „Im WLAN gefunden“ (Netzsuche) und „Adresse unterwegs (optional)“ (Begründung in 6).
- Speicherfehler: Dialog „Sichern fehlgeschlagen“ mit Servermeldung.

### 3.5 Druckdateien und Datei senden (neu, nach Android)

Panel „Druckdateien“ (`doc`) auf der Detailseite (nicht bei Offline):

- Knopf `.borderedProminent` volle Breite „Datei senden“ (`doc-up`) → Dateiauswahl (`accept=".gcode,.gco,.g,.3mf"`).
- Hinweis caption `--label-2`: Bambu: „G-Code oder ein geslictes 3MF aus Bambu Studio/OrcaSlicer. Filament n aus dem Slicer
  kommt aus AMS-Slot n (ohne AMS: externe Spule).“ – sonst: „Fertig geslicte G-Code-Datei oder ein geslictes 3MF-Projekt,
  z. B. aus OrcaSlicer oder Anycubic Slicer Next.“
- Wenn `capabilities.files`: Zwischentitel „Auf dem Drucker“ (subheadline 600), bis 15 Zeilen (Trennlinie dazwischen):
  „‹Dateiname›“ (2 Zeilen), darunter „‹12,3 MB› · ‹29.11.26, 14:05›“ caption `--label-2`, rechts `.bordered` „Drucken“
  (deaktiviert bei laufendem Druck oder `busy`). Leer: „Keine Dateien.“; mehr als 15: schlichter Knopf „Alle anzeigen (‹n›)“.
  Laden fehlgeschlagen: „Dateiliste nicht lesbar: ‹Meldung›“ caption `--orange`.

**Ablauf „Datei senden“** (Details API.md 6):

1. Prüfung im Browser: Endung nicht `.gcode/.gco/.g/.3mf` → Dialog „Datei nicht geeignet“: „„‹Name›“ ist kein G-Code. Bitte
   im Slicer slicen und als G-Code oder geslictes 3MF exportieren.“ G-Code für ein anderes Modell → Dialog
   „Falscher Drucker“ mit Servertext (`wrong_printer_model`). Diese Prüfung läuft **vor** dem Hochladen (Kopf/Ende der Datei
   im Browser lesen, Vorabprüfung `POST /api/uploads/check`, API.md 7.2), damit über langsame Relays nichts umsonst
   hochgeladen wird. Andere Fehler der Vorabprüfung (Drucker druckt, offline, zu groß) → Dialog mit dem Servertext.
2. 3MF mit mehreren geslicten Platten → Blatt „Platte wählen“: Text „Das Projekt hat ‹n› Platten. Welche soll gedruckt
   werden?“; Zeilen mit Vorschaubild 56 × 56 (Radius 8, falls im 3MF), „Platte ‹n›“ body, darunter „‹1 h 20 min› · ‹PLA, PETG›“
   caption `--label-2`; Platten ohne G-Code ausgegraut mit „nicht gesliced“; Platten für ein anderes Modell rot mit der
   Prüfmeldung. Eine Platte → keine Abfrage.
3. Dialog „„‹Name›“ senden?“ – Nachricht: „‹12,3 MB› an ‹Druckername›. Beim Drucken heizt der Drucker auf und beginnt sofort –
   ist die Druckplatte leer?“ bzw., wenn der Drucker druckt oder offline ist: „Der Drucker ist gerade beschäftigt oder nicht
   erreichbar; die Datei kann nur hochgeladen werden.“ Knöpfe: „Hochladen und drucken“ (Standard, nur wenn möglich),
   „Nur hochladen“ (wenn `capabilities.uploadOnly`), „Abbrechen“.
4. Fortschrittskarte oben im Panel („Senden“), Schritte mit linearer Anzeige und Text footnote:
   „Komprimieren … ‹n› %“ → „Zum Pi hochladen … ‹n› % · ‹2,1› von ‹6,3 MB›“ → „An den Drucker senden … ‹n› %“ →
   „Druck wird gestartet …“. Während des Hochladens zum Pi: Hinweis „Seite bitte offen lassen, bis der Pi die Datei hat.“ und
   schlichter Knopf „Abbrechen“ („Senden abgebrochen.“). Danach: „Der Pi sendet die Datei selbst weiter – du kannst die
   Seite schließen.“
   Ende: `check-circle-fill` grün „Druck gestartet: ‹Datei›“ bzw. „Hochgeladen: ‹Datei›“; Fehler: `xmark-octagon` rot mit
   Meldung. Knopf „Fertig“ schließt die Karte.
5. **Datei vom Drucker drucken**: Dialog „„‹Datei›“ drucken?“ – „Der Drucker heizt auf und beginnt sofort. Ist die
   Druckplatte leer und sauber?“ – „Drucken“ / „Abbrechen“.

### 3.6 Druck-Banner (ActivePrintBanner)

Auf dem Tab „Einstellungen“ unten über der Tab-Leiste, wenn ein Drucker druckt, pausiert oder mit Fehler (nicht `isIdle`)
steht. Glas `--material`, Radius 14. Zeile: Symbol in Zustandsfarbe (`printer-fill` druckt, `pause-circle-fill` pausiert,
sonst `warn-fill`), „‹Name›“ subheadline 600, Detail subheadline `--label-2` („42 % · noch 1 h 5 min“ / „pausiert · 42 %“ /
„gestoppt – bitte ansehen“), bei mehreren „+‹n›“ caption 600, `chev-r`. Darunter lineare Fortschrittsanzeige in
Zustandsfarbe. Tippen → Detailseite.

### 3.7 Tempo-Panel (SpeedPanel)

Nur bei Zustand printing/paused und `capabilities.speed != "none"`. Panel „Tempo“ (`speedometer`):

- `modes` (Kobra, Bambu): Segmente „Leise“ „Standard“ „Sport“ (Stufe 1–3; ohne Wert gilt 2); Text footnote `--label-2`
  „Leise druckt langsamer und mit weniger Lärm, der Druck dauert länger.“
- `percent` (Klipper): Reihe `.bordered` „Leise“ (50), „Normal“ (100), „Schnell“ (125); aktueller Wert `--accent`, sonst
  grau getönt. Stepper „‹n› % der geplanten Geschwindigkeit“ (Schritt 10, 30–150). Über 150 %: `warn-fill` footnote orange
  „‹n› % ist zu schnell: Der Extruder kommt nicht nach, zermahlt das Filament und der Druck wird lückenhaft. Das stammt
  meist aus Befehlen einer Kalibrierung im Druck.“ und `.borderedProminent` orange „Auf 100 % stellen“. Text footnote
  `--label-2` „Leise ist halbes Tempo: ruhigere Bewegungen, der Druck dauert etwa doppelt so lang. Lüfter bleiben unverändert.“
- Während ein Tempo-Befehl läuft: Panel deaktiviert.

### 3.8 Temperatur einstellen (Dialog, nach Android `TemperatureDialog`)

- Titel „‹Düse T1|Düse|Bett› heizen“.
- Nachricht: läuft ein Druck: „Es läuft ein Druck: Eine falsche Temperatur kann ihn verderben. Ausschalten ist hier nicht
  möglich – dafür den Druck abbrechen.“ (`--red`); sonst „Der Drucker heizt sofort auf das Ziel. Nichts Brennbares in der
  Nähe lassen.“
- Zahlenfeld (`inputmode="numeric"`, höchstens 3 Ziffern), Platzhalter „Ziel in °C“; darunter caption `--label-2`
  „Erlaubt: ‹min›–‹max› °C“.
- Vorgaben als `.bordered`-Chips: Bett „PLA 60“ „PETG 80“ „ABS 100“; Düse „PLA 215“ „PETG 240“ „ABS 260“.
- Knöpfe: „Heizen“ (bei 0: „Ausschalten“; nur aktiv innerhalb der Grenzen), „Aus“ (nur ohne laufenden Druck),
  „Abbrechen“.
- „Alle Heizungen aus“ / „Abkühlen“: Aktionsblatt „Alle Heizungen ausschalten?“ – destruktiv „Ausschalten“.

### 3.9 Protokoll

Großer Titel „Protokoll“ (vom Detail aus nur die Einträge dieses Druckers). Rechts Symbolknöpfe `share` (Web Share mit dem
Text, sonst Download „makerslice-protokoll.txt“) und `trash` (destruktiv → Aktionsblatt „Protokoll leeren?“ – „Alle
Einträge werden für alle Geräte gelöscht.“ – „Leeren“). Liste:

- Abschnitt: Toggle „Nur Warnungen & Fehler“.
- leer: „Keine Einträge.“ `--label-2`.
- Eintrag: Symbol 20 breit (`info` `--label-2` / `warn` `--orange` / `xmark-octagon` `--red`), daneben „‹Meldung›“ callout und
  Zeile caption2 `--label-2` mit „‹Quelle›“ links und Zeit rechts.
- Beim Öffnen gelten alle Fehler als gesehen (Badge weg; Merker `logSeenUntil` in `localStorage` je Browser).

### 3.10 Einstellungen (Teilmenge)

Großer Titel „Einstellungen“, Formular:

- Toggle „Expertenmodus“; Fuß: „Zeigt zusätzlich Gerätedetails (Adresse, Verbindung, Firmware, Lüfter) und das Vorheizen.
  Gilt nur für diesen Browser.“ (Speicherort `localStorage`.)
- Abschnitt „Zugang“: Zeilen „Angemeldet als“ → „‹Tailscale-Login›“, „Adresse“ → „‹Host der Seite›“. Fuß: „Nur über Tailscale
  erreichbar. netzpi spricht im Heimnetz mit den Druckern – unterwegs muss nur Tailscale an sein.“
- Abschnitt „Home-Bildschirm“: Text „In Safari: Teilen → „Zum Home-Bildschirm“. Dann startet MakerSlice wie eine App – ohne
  Ablaufdatum.“
- Abschnitt „Über“ (footnote, `--label-2`): „Version“ → „‹Version›“; „Kobra-S1-LAN-Protokoll nach den Community-Projekten
  anycubic-lan, anycubic_ha_local und Rinkhals.“; „Bambu-LAN-Protokoll nach OpenBambuAPI, bambulabs_api und ha-bambulab.“
- Entfallen (gehören nicht zum Drucker-Teil oder brauchen die iPhone-App): Einstellungen ans Modell anpassen,
  Fernzugriff, Benachrichtigungen, KI-Assistent, Profi-Slicing, Standard-Einstellungen, Bibliothek.
- **Ab 0.2** zwischen „Expertenmodus“ und „Zugang“ (Zeilen als **NavRow**: Beschriftung body, Wert rechts `--label-2`,
  `chev-r` `--label-3`; ganze Zeile tippbar):
  - Abschnitt „Slicen“: NavRow `cloud` „Profi-Slicing (OrcaSlicer)“ → „Eingerichtet“ / „Nicht eingerichtet“; bei
    Token-Warnung zusätzlich `warn-fill` orange vor dem Wert → 3.16.
  - Abschnitt „Modelle“: NavRow `person` „MakerWorld-Konto“ → „Angemeldet“ / „Nicht angemeldet“ → 3.17; Zeile `stack`
    „Bibliothek“ → „‹1,2 GB› von 2 GB“ (ohne Chevron). Fuß: „Ist der Platz voll, löscht netzpi die ältesten Einträge.“
  - Abschnitt „Meldungen“: NavRow `bell` „Meldungen über netzpi“ → „An“ / „Teilweise“ / „Aus“ → 3.19.
  - Abschnitt „Livestream“ (nur wenn es Freigaben gibt): NavRow `broadcast` „Freigaben“ → „‹n› aktiv“ → Liste der
    Freigaben (Zeilen wie 3.18 Kopf, rechts destruktiv „Beenden“).
  - „Über“ zusätzlich: „Modelle von MakerWorld (Bambu Lab) und Printables (Prusa Research). Bilder und Dateien laufen über
    netzpi.“ und „3D-Vorschau mit three.js (MIT-Lizenz).“
  - Aus „Entfallen“ fallen damit Profi-Slicing, Bibliothek und Benachrichtigungen (als Meldungen über netzpi) weg.

### 3.11 Entdecken (Tab)

Wie `DiscoverView`:

- Navigationsleiste: großer Titel „Entdecken“. Links Symbolknopf `sort` (Bedienhilfe „Sortieren“) → Aktionsblatt
  „Sortierung“ mit „Relevanz“, „Beliebt“, „Neu“, „Bewertung“ (Häkchen vor der aktuellen; Vorgabe „Beliebt“). Rechts
  Symbolknopf `compass` („Portale“) → 3.13.
- Darunter Suchfeld (iOS-Suchleiste: Kapsel `--fill-3`, Höhe 36, `search` links, Platzhalter „Kostenlose Modelle suchen“,
  `type="search"`, `enterkeyhint="search"`); Suchen beim Absenden, Leeren-Knopf rechts.
- Segmentierte Auswahl „Alle“ · „MakerWorld“ · „Printables“ (Wechsel sucht neu).
- Hinweise je Quelle (wenn eine ausfällt): Zeile `info` footnote `--label-2` „‹MakerWorld: Meldung›“.
- **Ergebnis-Raster**: Spalten `repeat(auto-fill, minmax(160px, 1fr))`, Abstand 12, Rand 16. **Karte** (`ResultCard`):
  `--surface`, Radius 12, Innenabstand 8; Bild 4:3 Radius 8 auf `--fill-3` (bis geladen; Fehler: `cube` `--label-3`
  mittig), `loading="lazy"`; Titel subheadline 500, 2 Zeilen (Platz immer für 2); Zeile caption2 `--label-2`: Quelle links,
  rechts `heart` + „4k“ (≥ 1000 → „‹n,n›k“ mit einer Nachkommastelle, sonst Zahl). Tippen → 3.12.
- Mehr laden: beim Erreichen des Endes (IntersectionObserver), solange `more`; Kreisel unten.
- Erster Aufruf: leere Suche (Trending/Beliebt). Keine Treffer: ContentUnavailableView `search` „Keine Treffer“ –
  „Suche nach einem Begriff, z. B. „Kabelhalter“ oder „Vase“.“
- Laufende Importe (von hier gestartet) zeigt die Bibliothek; nach dem Start eines Imports erscheint unten über der
  Tab-Leiste kurz ein Glas-Hinweis „Wird in die Bibliothek geladen …“ (2,5 s).

### 3.12 Modelldetail (Blatt)

Wie `ModelDetailView`. Leiste: links „Schließen“, Titel „‹MakerWorld|Printables›“ (inline), rechts Symbolknopf `share`
(Web Share mit `pageUrl`, sonst kopieren).

- **Bilder**: waagrechtes Karussell (Scroll-Snap, je Bild volle Breite, 4:3, Radius 12, `--fill-3` bis geladen), kleine
  Seitenpunkte darunter bei mehreren Bildern.
- Titel title3 600; Zeile subheadline `--label-2`: „von ‹Autor›“ links, rechts StatusBadge „Kostenlos“ grün (bei `paid`
  „Kostenpflichtig“ orange). Darunter caption `--label-2`: `heart` „‹4027›“ · `download-circle` „‹20 446›“ (Tausenderpunkt).
- Abschnitt „Lizenz“ (footnote): Name; bei MakerWorld der Lizenztext (zuerst 3 Zeilen, schlichter Knopf „Mehr“).
- Abschnitt „Beschreibung“: Text callout, zuerst 6 Zeilen, „Mehr“ klappt auf (Text nur als `textContent`).
- **MakerWorld** – Abschnitt „Druckprofile“ (insetGrouped), je Profil (`ProfileRow`): Bild 56 × 56 Radius 8; Titel
  subheadline 500 (2 Zeilen) + Badge „Standard“ blau bei `isDefault`; Zeile caption `--label-2` mit `clock` „‹1 h 47 min›“,
  `grid` „‹3› Platten“ (nur > 1), `scale` „‹26› g“, Größe „‹1,1 MB›“; caption2 `--label-3` „Erstellt für ‹A1› – beim Slicen
  wird es an deinen Drucker angepasst“; rechts `download-circle` `--accent` bzw. Kreisel/Fortschritt „‹42 %›“ während des
  Imports. Ohne Konto: Abschnittsfuß „Zum Herunterladen von MakerWorld ist ein Bambu-Konto nötig.“ + schlichter Knopf
  „Anmelden …“ → 3.17; Tippen auf ein Profil zeigt dann Dialog „Anmeldung nötig“ – Text `login_required` – „Anmelden“ /
  „Abbrechen“.
- **Printables** – Abschnitt „Dateien“: je Datei `doc` `--label-2`, Name (2 Zeilen), caption „‹0,6 MB›“ + bei G-Code Badge
  „G-Code“; rechts subheadline 600 `--accent` „Laden“ bzw. Fortschritt. Nicht druckbare Dateien ausgegraut ohne „Laden“.
  Keine druckbaren: `warn` orange „Keine druckbaren Dateien (STL/3MF/OBJ) gefunden.“
- Laden: Ladezeile „Lade Details …“ mit Kreisel; Fehler: `warn` orange Meldung + schlichter Knopf „Im Browser öffnen“.
- **Import fertig** (SSE `import` `done`): Dialog „In der Bibliothek“ – „„‹Name›“ liegt jetzt auf netzpi.“ – Knöpfe
  „Slicen“ (Modell/Projekt, Standard) bzw. „Senden“ (G-Code), „Zur Bibliothek“, „OK“. Fehler: Dialog „Import
  fehlgeschlagen“ mit der Meldung.

### 3.13 Portale (Aktionsblatt)

Glas-Aktionsblatt „Portale“, gruppiert mit Zwischentiteln footnote 600 `--label-2`: „Von den Druckerherstellern“,
„Beliebt“, „Weitere Quellen“ (Reihenfolge und Texte aus `features.discover.portals`; in der ersten Gruppe kommt das Portal
eines eingerichteten Druckermodells zuerst). Zeile: Symbol + Name (17 px `--accent`), darunter Notiz caption `--label-2`
(2 Zeilen). Tippen öffnet die Seite in Safari (neuer Tab). Fuß footnote `--label-2`: „Was du dort herunterlädst, landet
auf dem iPhone. In der Bibliothek über „+“ → „Datei hochladen“ auf netzpi legen.“ Letzte Zeile „Abbrechen“.

### 3.14 Bibliothek (Tab)

Wie `LibraryView`:

- Großer Titel „Bibliothek“, rechts Symbolknopf `plus` („Datei hochladen“) → Dateiauswahl
  (`accept=".stl,.3mf,.obj,.gcode,.gco,.g"`, mehrere erlaubt). Suchfeld „Bibliothek durchsuchen“ (filtert im Browser).
- **Laufende Importe/Hochladen** oben als eigener Abschnitt „Wird geladen“: Zeile mit Kreisel, Name, lineare Anzeige und
  Text footnote (`ImportJob.text` bzw. „Zum Pi hochladen … ‹n› % · ‹a› von ‹b›“), rechts schlichter Knopf „Abbrechen“.
  Fehler bleiben mit `xmark-octagon` rot und „OK“ stehen.
- Liste insetGrouped, neueste zuerst, Zeile (`LibraryRow`): Bild 52 × 52 Radius 8 (ohne Bild: `cube` title3 `--label-3` auf
  `--fill-3`); Name body 500 (2 Zeilen); caption `--label-2` „‹Printables› · ‹29.11.26› · ‹STL› · ‹0,6 MB›“; bei G-Code
  zusätzlich caption2 `--label-2` „für ‹Snapmaker U1› · ‹1 h 5 min› · ‹12 g›“; rechts `chev-r`. Tippen → 3.15.
- Fuß: „‹1,2 GB› von 2 GB belegt. Ist der Platz voll, werden die ältesten Einträge automatisch gelöscht.“
- Leer: ContentUnavailableView `cube` „Noch keine Modelle“ – „Suche unter „Entdecken“ kostenlose Modelle oder lade 3MF-,
  STL-, OBJ- oder G-Code-Dateien hoch.“ – Knopf „Datei hochladen“.
- Hochladen: STL/OBJ/G-Code mit gzip gepackt (wie 3.5), 3MF ungepackt; je Datei ein Eintrag in „Wird geladen“. Ungeeignete
  Endung: Dialog „Datei nicht geeignet“ – „„‹Name›“ ist kein Modell. Erlaubt sind STL, 3MF, OBJ und G-Code.“ Während des
  Hochladens „Seite bitte offen lassen, bis der Pi die Datei hat.“

### 3.15 Bibliothekseintrag (Blatt)

Leiste: links „Fertig“, Titel „‹Name›“ (inline, gekürzt), rechts Symbolknopf `pencil` („Umbenennen“) → Dialog
„Umbenennen“ mit Textfeld, „Sichern“ / „Abbrechen“.

- Großes Bild (4:3, Radius 12; ohne Bild `cube` auf `--fill-3`; bei 3MF mit Plattenbild das Bild der Platte 1).
- Liste „Angaben“: „Quelle“ → „‹Printables›“ (mit `pageUrl`: schlichter Knopf „Seite öffnen“), „Autor“, „Lizenz“,
  „Format“ → „‹STL› · ‹0,6 MB›“, „Hinzugefügt“ → „‹29.11.26, 14:05›“; G-Code: „Für“ → „‹Snapmaker U1›“, „Schätzung“ →
  „‹1 h 5 min› · ‹12 g› · ‹120› Schichten“; Cloud-Ergebnis: „Geslict aus“ → „‹Modellname›“.
- **Aktionen**:
  - `kind` `model`/`project`: `.borderedProminent` groß volle Breite „Slicen“ (`slice`) → 3.16. Darunter caption
    `--label-2` „Mit dem echten OrcaSlicer in der Cloud (GitHub). Für Bambu-Drucker in Bambu Studio slicen.“ Ist
    Cloud-Slicing nicht eingerichtet: Knopf deaktiviert und schlichter Knopf „Profi-Slicing einrichten …“.
  - `kind` `gcode`/`slicedProject`: `.borderedProminent` groß „An Drucker senden“ (`printer-fill`) → Aktionsblatt „An welchen
    Drucker?“ (Zeilen „‹Name› · ‹Zustand›“, Offline ausgegraut) → bei mehreren Platten Blatt „Platte wählen“ (3.5 Nr. 2) →
    Dialog „„‹Name›“ senden?“ (3.5 Nr. 3, ohne den Hinweis zum Hochladen vom iPhone) → Fortschrittskarte im Blatt
    (3.5 Nr. 4 ab „An den Drucker senden …“). Modellprüfung vorher über `POST /api/library/{id}/check`.
  - schlichte Knöpfe untereinander: `doc-down` „Auf das iPhone laden“ (Download), destruktiv `trash` „Löschen“ → Aktionsblatt
    „„‹Name›“ löschen?“ – „Die Datei wird auf netzpi gelöscht.“ – destruktiv „Löschen“. Während `busy`: Aktionen
    deaktiviert, Kreisel + „‹Import|Slicen|Senden› läuft …“ caption.

### 3.16 Slicen (Blatt) und Profi-Slicing (Einstellungen)

**Blatt „Slicen“** (Aufbau wie `PrepareView`, Teilmenge). Leiste: links „Abbrechen“, Titel „Slicen“. Inhalt auf `--bg`,
Panels mit Abstand 12:

1. **Kopf** (ohne Panel): Bild 56 × 56 Radius 8, „‹Name›“ headline, caption `--label-2` „‹STL› · ‹0,6 MB›“.
2. **Panel „Drucker“** (`printer`): Segmente „U1“ · „Kobra S1“ (`features.cloud.printers`, Kurznamen aus `models`); darunter
   der passende eingerichtete Drucker: Punkt grün/grau + „‹Name›“ subheadline + rechts „‹Zustand›“ caption `--label-2`;
   gibt es mehrere dieses Modells, Menü-Picker. Ohne: caption `--label-2` „Kein ‹Snapmaker U1› eingerichtet – du kannst
   trotzdem slicen und den G-Code später senden.“
3. **Panel „Material (Druckköpfe)“** (U1) bzw. „Material (ACE Pro)“ (Kobra S1) (`hexgrid`): vier Swatches 34 nebeneinander
   (Farbe, Ziffer „1“–„4“, ausgewählt = genutzt), darunter Typ caption2 500. Tippen → Aktionsblatt „Kopf ‹n›“ bzw. „Fach
   ‹n›“ mit den Typen aus `features.cloud.materials` (Häkchen) und „Nicht genutzt“ (nur wenn nicht gebraucht). Weicht die
   Wahl vom eingelegten Material ab: schlichter Knopf caption mit `download-circle` „Eingelegtes Material übernehmen: ‹PLA ·
   PETG · leer · PLA›“. Vorgabe = eingelegte Filamente aus dem Status (Typ und Farbe), sonst PLA `#FCE94F`. Text caption
   `--label-2` „Tippe auf einen Kopf, um das Material zu wählen.“
   - STL/OBJ: Zeile „Druckt mit“ + Segmente „1“ „2“ „3“ „4“ (Vorgabe: erster belegter Kopf).
   - 3MF-Projekt: je Projektfilament caption „Filament ‹i› (‹PLA›, Swatch 16 in Projektfarbe) → Kopf ‹i›“; mehr als vier:
     Text `too_many_filaments` rot, Knopf „Slicen“ aus.
4. **Panel „Druck“** (`sliders`):
   - „Oberfläche“ subheadline + Segmente „Schnell“ „Standard“ „Fein“; darunter Hinweis caption `--label-2` (Texte aus
     `features.cloud.qualities[].hint`).
   - Stepper-Zeile „‹2› Wände“ (1–10).
   - Zeile „Füllung“: rechts Menü „‹Gitter›“ (Muster) und „‹15› %“; darunter Schieberegler 0–100 in 5er-Schritten
     (`<input type="range">` im iOS-Look: Spur 4 px `--fill-1`, gefüllt `--accent`, Griff weiß 28 px mit Schatten).
   - Menü-Picker „Stützen“ („Aus“, „Nur vom Druckbett“, „Überall“).
   - Toggle „Brim (Haftrand)“.
   - Menü-Picker „Druckplatte“ (`features.cloud.plateTypes`).
   - Nur 3MF: Menü-Picker „Platte“ („Platte 1“ … mit Bild 24 × 24), Toggle „Auf der Platte neu anordnen“ mit Fuß „Nur
     nötig, wenn das Projekt für einen anderen Drucker angelegt wurde und Teile über den Rand ragen.“
   - Zeile caption2 tabular `--label-3`: „0,20 mm Schichten · 2 Wände · 15 % Gitter“.
5. **Hinweis** caption `--label-2` mit `cloud`: „Wird mit dem echten OrcaSlicer auf GitHub geslict – meist 1–3 Minuten.
   Die Seite darf dabei zu sein.“ Bei öffentlichem Repository zusätzlich `warn` orange: „Das Repository ist öffentlich:
   Modell, Einstellungen und G-Code sind dort drei Tage lang für alle sichtbar.“

**Untere Leiste** (Glas `--material`, wie `bottomBar`): Zustand
- bereit: `.borderedProminent` groß volle Breite „In der Cloud slicen“ (`slice`);
- läuft: lineare Anzeige (`progress`) mit Text footnote („OrcaSlicer rechnet … 74 s“), rechts schlichter Knopf „Abbrechen“;
  schlichter Knopf caption „Lauf auf GitHub ansehen“ (öffnet `runUrl`), sobald bekannt;
- Fehler: `xmark-octagon` rot callout mit der Meldung, `.bordered` „Erneut versuchen“;
- fertig: Zeile Metrics `clock` „‹1 h 5 min›“ · `scale` „‹12,4 g›“ · `layers` „‹120› Schichten“; caption2 `--label-2`
  „Gesliced mit OrcaSlicer (Cloud) · in der Bibliothek als „‹KLAMMA_0.20mm.gcode›““; Warnungen (falls `warnings`) als
  schlichter Knopf „‹n› Hinweise von OrcaSlicer“ → Dialog mit der Liste; Knöpfe `.borderedProminent` groß „Drucken“
  (`printer-fill`) und `.bordered` „Nur hochladen“ (`doc-up`) → wie 3.15 „An Drucker senden“ mit dem gewählten Drucker.
  Ohne eingerichteten Drucker nur „Zur Bibliothek“.

**Einstellungen → „Profi-Slicing“** (`#/einstellungen/profi-slicing`, Navigationstitel „Profi-Slicing“, Formular wie
`CloudSetupView`):

- Abschnitt ohne Titel, callout: „Für knifflige Modelle nutzt MakerSlice den echten OrcaSlicer – er läuft kostenlos auf
  einem GitHub-Rechner. netzpi lädt das Modell mit deinen Einstellungen hoch, OrcaSlicer rechnet mit den offiziellen
  Profilen von Snapmaker bzw. Anycubic und der fertige G-Code kommt zurück in die Bibliothek (ca. 1–3 Minuten).“
- Abschnitt „GitHub“: Textfeld „Repository (Besitzer/Name)“ (Vorgabe „fxkoch/3D-PrinterApp“), Geheimfeld „Zugangs-Token“
  (gespeichert: Platzhalter „Gespeichert – leer lassen zum Behalten“ + schlichter Knopf „Entfernen“, wie 3.4), Textfeld
  „Branch mit dem Workflow (leer = Standard)“. Fuß: „Der Token liegt nur auf netzpi (nur für den Dienst lesbar) und wird nie
  angezeigt oder an den Browser geschickt.“ Rechts oben in der Leiste „Sichern“ (600).
- Abschnitt „Token“ (nach dem ersten Prüfen): Zeile „Gültig bis“ → „‹31.12.26› (noch ‹31› Tage)“ bzw. „ohne
  Ablaufdatum“; `tokenWarning` als Zeile `warn-fill` orange footnote. Zeile „Sichtbarkeit“ → „Privat“ / „Öffentlich“; bei
  öffentlich Fuß orange: „Aufträge in einem öffentlichen Repository sind für alle sichtbar (Modell, Einstellungen und
  G-Code, drei Tage lang). Besser ein privates Repository nehmen – dort sind 2000 Minuten im Monat kostenlos.“
- Abschnitt: Knopf-Zeile `shield-check` „Verbindung prüfen“ (Kreisel während der Prüfung; deaktiviert ohne Repository oder
  Token); Ergebnis callout `check-circle-fill` grün „‹Bereit – Workflow gefunden (Branch „main“).›“ bzw. `warn-fill` orange
  mit der Meldung.
- Abschnitt „So richtest du es ein (einmalig)“, Schritte mit Nummernkreis 20 (caption 700 auf `--accent` 15 %):
  1. „Ein Repository mit dem Workflow „Cloud slice“ (.github/workflows/cloud-slice.yml und tools/cloudslice/) in deinem
     GitHub-Konto, z. B. „fxkoch/3D-PrinterApp“ – am besten privat. Liegt der Workflow noch nicht im Haupt-Branch, oben
     den Branch eintragen.“
  2. „Auf github.com: Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token.“
  3. „Nur dieses Repository auswählen. Berechtigungen: „Contents“ und „Actions“ jeweils Read and write. Ein Ablaufdatum
     setzen (z. B. 90 Tage) – netzpi erinnert rechtzeitig.“
  4. „Token kopieren, oben einfügen, „Verbindung prüfen“ tippen.“
  5. „In der Bibliothek ein Modell öffnen und „Slicen“ tippen.“
- Abschnitt „Gut zu wissen“ footnote `--label-2`: „• Für private Repositories sind 2000 Minuten pro Monat kostenlos,
  öffentliche unbegrenzt. Ein Auftrag dauert meist 1–3 Minuten.“ „• Aufträge liegen im Branch „slice-jobs“ und werden nach
  drei Tagen automatisch gelöscht.“ „• Für Bambu-Drucker hat der Cloud-Slicer noch keine Profile.“

### 3.17 MakerWorld-Konto (Einstellungen)

`#/einstellungen/makerworld`, Navigationstitel „MakerWorld-Konto“. Formular:

- Nicht angemeldet: Abschnitt „Bambu-Lab-Konto“: Textfeld „E-Mail“ (`type="email"`, `autocomplete="username"`),
  Geheimfeld „Passwort“ (`autocomplete="current-password"`); Knopf-Zeilen „Anmelden“ (600) und „Stattdessen Code per
  E-Mail“ (für Konten mit Google/Apple-Anmeldung). Fuß: „MakerWorld gibt Modelle nur angemeldet heraus. Die Anmeldung läuft
  über dein Bambu-Lab-Konto; netzpi speichert nur den Zugangs-Token (nur für den Dienst lesbar), nie das Passwort.“
- Schritt Code: Abschnitt mit Text „Bambu Lab hat einen Code an ‹E-Mail› geschickt.“ bzw. „Code aus deiner
  Authenticator-App (Zwei-Faktor-Anmeldung).“, Zahlenfeld „Code“ (`inputmode="numeric"`, `autocomplete="one-time-code"`),
  Knopf „Bestätigen“, schlichter Knopf „Neuen Code schicken“ (nur E-Mail-Code).
- Angemeldet: Zeilen „Angemeldet als“ → „‹f…@example.org›“, „Gültig bis“ → „‹28.02.27›“ (≤ 7 Tage orange); destruktive
  Knopf-Zeile „Abmelden“ → Aktionsblatt „Von MakerWorld abmelden?“ – „netzpi löscht den Zugangs-Token.“ – „Abmelden“.
- Fehler als callout rot unter dem Abschnitt (Texte `bambu_rejected`, `rate_limited`).

### 3.18 Livestream teilen (Panel, Blatt, Freigaben)

**Panel „Livestream teilen“** (`broadcast`) im Druckerdetail, nur bei laufendem/pausiertem Druck:

- Toggle-Zeile „Livestream teilen“. Aus → an: Blatt (unten). An → aus: Aktionsblatt „Livestream beenden?“ – „Der Link
  funktioniert danach nicht mehr.“ – destruktiv „Beenden“.
- An: Zeile „‹Titel›“ subheadline 600 (schlichter Knopf `pencil` daneben → Dialog „Titel ändern“); darunter `Share.text`
  caption `--label-2` (mit Kreisel, solange „wird eingeschaltet“). Sobald `url` da ist: **Kopierfeld** (Kapsel `--fill-3`,
  Link in `ui-monospace` 13 px, eine Zeile mit Auslassung in der Mitte) und Reihe `.bordered` `copy` „Link kopieren“
  (danach 2 s „Kopiert“) und `share` „Teilen …“ (Web Share API mit Titel und Link; fehlt sie, nur Kopieren).
- Fuß caption `--label-2`: „Jeder mit dem Link sieht Kamera, Fortschritt und die 3D-Vorschau dieses Drucks – ohne
  Anmeldung, ohne Druckername und ohne Adresse. Höchstens drei Personen gleichzeitig. Der Link endet 1 Stunde nach dem
  Druck.“
- Funnel-Fehler: `warn-fill` orange footnote mit `FunnelState.message`.

**Blatt „Livestream teilen“** (`#/drucker/<id>/teilen`): Leiste links „Abbrechen“, Titel „Livestream teilen“, rechts
„Teilen“ (600). Formular: Abschnitt „Titel auf der Seite“ mit Textfeld (Vorgabe: Dateiname ohne Pfad und Endung,
höchstens 80 Zeichen); Fuß: „Den Titel sehen alle mit dem Link. Druckername, Adresse und andere Dateien bleiben verborgen.“
Abschnitt ohne Titel, footnote `--label-2`: „netzpi schaltet dafür eine öffentliche Adresse ein (Tailscale Funnel, nur für
diese Seite) und schaltet sie wieder aus, sobald kein Link mehr gilt.“

**Freigaben** (`#/einstellungen/freigaben`, Titel „Freigaben“): je Freigabe Zeile „‹Titel›“ body, caption `--label-2`
„‹Druckername› · ‹Share.text›“, rechts destruktiver `.bordered` „Beenden“ (Aktionsblatt wie oben). Abgelaufene/beendete
der letzten 24 h ausgegraut darunter. Fuß: „Öffentliche Adresse: ‹an|aus›“.

### 3.19 Meldungen (Einstellungen)

`#/einstellungen/meldungen`, Titel „Meldungen über netzpi“:

- Abschnitt ohne Titel, callout: „netzpi schickt Auffälligkeiten während eines Drucks per Telegram (mit Kamerabild).
  Jede Art kommt höchstens alle 10 Minuten.“
- Abschnitt „Melden bei“: vier Toggle-Zeilen aus `features.alerts.groups` – Beschriftung `name` body, darunter `detail`
  caption `--label-2` (Zeile dann ≥ 60 hoch). Änderung speichert sofort (`PUT /api/alerts`).
- Abschnitt „Zustand“: Zeile `spool.text` (grün `check-circle-fill` bei vorhanden, sonst `warn-fill` orange), Zeile
  „Letzte Stunde“ → „‹2› Meldungen“; Knopf-Zeile `bell` „Testmeldung senden“ → Ergebnis callout. Fuß: „Alle Meldungen
  stehen auch im Protokoll (mit Glocke).“
- Im Protokoll (3.9) haben Meldungs-Einträge (`alert != null`) das Symbol `bell` in der Stufenfarbe statt `info`/`warn`/
  `xmark-octagon`.

### 3.20 3D-Vorschau „So wird es fertig“

**Panel** (`cube`, Titel „So wird es fertig“) im Druckerdetail (und als Karte auf der Zuschauerseite, 3.21):

- Zeichenfläche volle Breite, Höhe `min(75vw, 360px)`, Radius 8, Hintergrund `--fill-3`; `touch-action: none` nur auf der
  Fläche (die Seite scrollt außerhalb weiter). Startansicht: schräg von vorn oben (Azimut −35°, Höhe 30°), alles im Bild.
- Darstellung: gedruckter Teil in der Filamentfarbe (Linien 1 px, voll deckend), der Rest durchsichtig (`--label` bei
  Deckkraft 0.12), Bauplatte als Rahmen `--label-3` und Raster 10 mm `--separator`. Mehrfarbige Läufe mit bekanntem
  Kopf in dessen Farbe.
- Oben rechts auf der Fläche Glas-Kreis 32 `rotate3d` („Ansicht zurücksetzen“). Unten links caption2 tabular auf Glas-Kapsel
  „Schicht ‹120› / ‹200›“.
- Darunter caption `--label-2`: „Farbig: schon gedruckt · durchsichtig: kommt noch. Ziehen zum Drehen, mit zwei Fingern
  zoomen.“ Bei Ausweichweg (Flag) zusätzlich „Vereinfacht: alle Bahnen, ausgedünnt.“
- Zustände: `loading` Kreisel + `text` mittig auf der Fläche; `unavailable` nur der Text caption `--label-2` (ohne Fläche);
  `failed` footnote orange; `none` → Panel ausgeblendet.
- Gezeichnet wird nur, solange das Panel sichtbar ist (IntersectionObserver) und nur bei Änderung. Das Panel lädt die
  Daten einmal je `key` (ETag), die Schicht kommt aus dem Live-Status.

### 3.21 Öffentliche Zuschauerseite (`web/live/`)

Aufbau, Texte und dunkles Aussehen wie `u1-live.py` (eigene `live.css`, nicht `app.css`; `color-scheme: dark`, Farben
`--bg #111315`, `--card #1b1e21`, `--text #e8eaec`, `--muted #9aa1a8`, `--accent #4fb37a`; Schrift system-ui):

- `<title>` und Überschrift: der gewählte Titel; `<meta name="robots" content="noindex">`, `<meta name="referrer"
  content="no-referrer">`.
- Kamera 16:9, Radius 12, schwarz, Bild `object-fit: contain`; Ecke unten rechts Hinweis „Kamera startet …“ / „live“ (Bild
  < 10 s alt) / „Bild von vor ‹n› s|min“. Nächstes Bild erst, wenn das vorige geladen ist, frühestens nach 1,2 s, nur
  solange die Seite sichtbar ist.
- Karte: Zustand groß („Druckt“, „Pausiert“, „Fertig“, „Abgebrochen“, „Fehler“, „Wartet auf den Start“) und rechts „‹42,3› %“;
  Balken; Raster „Restzeit“, „Fertig um“, „Läuft seit“, „Schicht“ („‹12› / ‹200›“), „Düse“, „Bett“ („‹214› °C / ‹215› °C“).
  Status alle 5 s.
- Karte „So wird es fertig“ mit derselben 3D-Ansicht (3.20, `preview3d.js` aus dem eigenen Ordner), sobald
  `preview.ready`.
- Fuß: „Nur zum Zuschauen. Das Bild kommt etwa einmal pro Sekunde.“
- Hinweise statt der Karte: beendet „Der Druck ist ‹fertig|abgebrochen›. Diese Seite ist noch bis ‹15:42› erreichbar.“;
  voll (429) „Gerade schauen schon drei Personen zu. Bitte später noch einmal versuchen.“ (neuer Versuch nach 30 s);
  keine Verbindung „Keine Verbindung“; Link ungültig/abgelaufen (404 auf `status.json`) „Dieser Link gilt nicht mehr.“
- Nichts lädt von fremden Servern; keine Cookies, kein `localStorage`; nur Lesen.

## 4. Bestätigungen und Grenzen

| Aktion | Bestätigung | Grenzen / Bedingungen |
|---|---|---|
| Pause, Fortsetzen | keine (wie iOS) | nur bei printing bzw. paused |
| Druck abbrechen | Aktionsblatt „Druck wirklich abbrechen?“ – destruktiv „Druck abbrechen“ – „Abbrechen“ | Server verlangt `confirm: true` |
| Temperatur | Dialog 3.8 | Bett 0–110 °C, Düse 0–300 °C; **während eines Drucks** (printing/paused) Bett 30–110, Düse 150–300, kein „Aus“. Kobra S1 im LAN-Modus nimmt Temperaturen nur während eines Drucks an (Meldung vom Server). |
| Alle Heizungen aus / Abkühlen | Aktionsblatt „Alle Heizungen ausschalten?“ | nicht während eines Drucks |
| Vorheizen (Experte) | keine (wie iOS) | nicht während eines Drucks |
| Licht | keine | nur wenn der Drucker ein Licht meldet (A1 nicht) |
| Tempo | keine | Prozent 30–150 (Schritt 10, Vorgaben 50/100/125); Stufen 1–3; nur während eines Drucks |
| Datei vom Drucker drucken | Dialog „„‹Datei›“ drucken?“ | nicht während eines Drucks; Server verlangt `confirm: true` |
| Datei senden | Dialog „„‹Name›“ senden?“ | Dateitypen `.gcode .gco .g .3mf`; höchstens **512 MB** (ungepackt, Server-Einstellung); Druckermodell muss passen; „Hochladen und drucken“ nur ohne laufenden Druck |
| Drucker entfernen | Dialog „„‹Name›“ entfernen?“ – „Der Drucker verschwindet nur aus MakerSlice Web; am Drucker selbst ändert sich nichts.“ – destruktiv „Entfernen“ – „Abbrechen“ | – |
| Protokoll leeren | Aktionsblatt „Protokoll leeren?“ | – |
| Modell importieren (0.2) | keine (es kommt nur in die Bibliothek) | MakerWorld nur angemeldet; höchstens 2 Importe gleichzeitig; Platz 2 GB, älteste zuerst gelöscht |
| Bibliothekseintrag löschen | Aktionsblatt „„‹Name›“ löschen?“ | nicht während Import/Slicen/Senden |
| In der Cloud slicen | keine (Knopf „In der Cloud slicen“) | nur U1/Kobra S1; ein Auftrag zur Zeit; Modell ≤ 75 MB (anderer Kopf als 1: ≤ 50 MB) |
| Drucken aus Bibliothek/Slicen | Dialog „„‹Name›“ senden?“ wie 3.5 | Modellprüfung wie 7.5; „Hochladen und drucken“ nur ohne laufenden Druck |
| Livestream teilen | Blatt „Livestream teilen“ (Titel) | nur während eines Drucks; endet 1 h nach dem Druck, spätestens nach 48 h |
| Livestream beenden | Aktionsblatt „Livestream beenden?“ | – |
| Von MakerWorld abmelden | Aktionsblatt „Von MakerWorld abmelden?“ | – |
| Testmeldung | keine | höchstens 3 je Stunde |

Zum Vergleich App-Grenzen: Android liest gewählte Dateien in den Speicher (höchstens `min(Speicher/4, 200 MB)`); die iPhone-App
sendet nur selbst geslicten G-Code. Die Website schreibt auf die SD-Karte des Pi und braucht diese Grenze nicht.

## 5. App-Symbol

`App/MakerSlice/Assets.xcassets/AppIcon.appiconset` enthält **kein Bild** (nur `Contents.json`, die iPhone-App zeigt das
Standardsymbol). Einzige vorhandene Symbol-Grafik ist das Android-Startsymbol (`android/app/src/main/res/drawable/ic_launcher_foreground.xml`,
Hintergrund `#1F6FEB`): Druckplatte und drei Schichten in Weiß (100 / 100 / 80 / 60 % Deckkraft), Düse als gelbes Dreieck
`#FFC857`. Daraus erzeugt `web/tools/make_icons.py` (nur Standardbibliothek) `apple-touch-icon.png` (180), `icon-192.png`,
`icon-512.png` (randlos, Motiv 58 % der Kantenlänge, maskierbar) und `icon.svg`. Kommt später ein Bild ins AppIcon-Set:
`python3 web/tools/make_icons.py --from <png>` skaliert stattdessen dieses (mit `sips`).

## 6. Bewusste Abweichungen von der App

| Abweichung | Grund |
|---|---|
| Keine Netzsuche („Im WLAN gefunden“) | netzpi betreibt Köder-Dienste und einen Passiv-Sensor (opencanary, netzpi-alarm, netzpi-sensor); ein Scan über 1024 Adressen würde Alarm auslösen. Adresse wird von Hand eingetragen. |
| Kein Feld „Adresse unterwegs“, keine Badge „Unterwegs“ | Der Pi steht im Heimnetz und erreicht die Drucker immer direkt; unterwegs ist Tailscale der Weg zum Pi. Ein vorhandenes `remoteHost` aus der App wird gespeichert, aber nicht genutzt. |
| Geheimnisse (API-Schlüssel, Zugangscode) nur schreibbar | Der Server gibt sie nie an den Browser zurück. |
| Temperatur einstellen, Druckdateien, Datei senden | Gibt es nur in der Android-App; Texte und Grenzen von dort, Darstellung iOS. Senden zusätzlich mit geslicten 3MF (Plattenwahl). |
| Gerät-Panel ohne Inhalt wird ausgeblendet | Die App zeigt dann einen leeren Kasten. |
| Kein „Ziehen zum Aktualisieren“ | Live-Daten per Server-Sent Events. |
| Protokoll leeren fragt nach | Das Protokoll liegt auf dem Pi und gilt für alle Geräte. |
| Fehlerdialog-Titel „‹Verb› fehlgeschlagen“ (z. B. „Pausieren fehlgeschlagen“) | Die App setzt den Protokolltext davor („Druck pausiert fehlgeschlagen“). |
| Offline-/Leerzustand-Texte nennen „netzpi“ statt „iPhone“/„WLAN“ | Die Seite läuft auf dem Pi. |
| Entfallen: Kalibrieren, Druckproblem lösen, Kalibrierdaten, Filament prüfen/bedienen, Trocknen, Mitteilungen | Nicht im gewählten Umfang „Drucker-Zentrale“. |
| 0.2: Kein eingebauter Browser für Portale; MakerWorld über eigene Suche + Bambu-Konto statt WKWebView-Cookies | Eine Website kann keine fremde Seite mit Login einbetten. Suche/Details gehen ohne Login direkt (API.md 14.1), der Download mit dem Bambu-Token (15.6). Andere Portale öffnen in Safari; deren Downloads kommen über „Datei hochladen“. |
| 0.2: Slicen nur in der Cloud (OrcaSlicer), nur U1/Kobra S1; keine Anordnung, kein Drehen/Skalieren, kein „Ziel“-Menü, keine Empfehlungen | Der Pi hat keinen eigenen Slicer; OrcaSlicer legt STL/OBJ selbst auf die Platte (`arrange`). Teilmenge der Einstellungen wie verlangt. |
| 0.2: Bibliothek ohne Werkstatt, Scan, Foto → Form, Vorlagen, Testwürfel | Gehören zur iPhone-App. |
| 0.2: Zuschauerseite dunkel im Stil von `u1-live.py`, nicht im iOS-Look | Vorgabe; sie ist eine eigenständige öffentliche Seite ohne Hub-Dateien. |
| 0.2: Kein „Claude“-Tab | Nicht im Umfang. |

## 7. Offene Prüfpunkte

Werte, die aus dem iOS-26-Systemlook geschätzt und nicht gemessen sind, im Browser-Abgleich (eigenes Simulator-Gerät,
Safari, Bildschirmfotos) bestätigen: Knopfhöhe/-gewicht `.bordered`/`.borderedProminent`, Toggle-Maße, Segment-Optik,
Großschreibung der Abschnittsüberschriften in Formularen, Maße der Tab-Leiste, Radius von Blatt/Dialog/Aktionsblatt.
