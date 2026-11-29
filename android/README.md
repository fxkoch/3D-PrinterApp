# MakerSlice für Android

Eigene Android-App (Kotlin, Jetpack Compose). Sie spricht mit denselben Druckern wie die iPhone-App. Die Protokolle sind 1:1
aus `Packages/MakerSliceCore/Sources/PrinterKit` übertragen.

## Stufe 1 (Version 0.1)

- **Drucker:** Snapmaker U1 (Moonraker), Anycubic Kobra S1 (LAN-Modus oder Rinkhals), Bambu Lab P1S und A1 (LAN-Modus).
- **Einrichten:**
  - Suche im WLAN ohne IP-Eingabe.
  - Eine Bambu-Seriennummer stellt das Modell richtig ein.
  - Verbindungstest.
  - „Adresse unterwegs“ für Tailscale.
- **Status:** Fortschritt, Restzeit, Schichten, Temperaturen, Filament mit ACE/AMS-Slots und Feuchte.
- **Steuern:**
  - Pausieren, Fortsetzen und Abbrechen, jeweils mit Rückfrage.
  - Temperaturen, Tempo, Licht (der A1 hat kein schaltbares Licht).
- **Kamera:**
  - U1: Einzelbilder.
  - Kobra S1: Live-Video (FLV).
  - Bambu P1S/A1: Kammerkamera im Heimnetz und über Tailscale.
- **Druckdateien:**
  - Eine fertige G-Code-Datei oder eine Bambu-`.gcode.3mf` vom Handy senden und drucken.
  - U1: gespeicherte Dateien starten.
  - Eine Bambu-Datei für das andere Modell wird abgelehnt.

## Version 1.0

- **Benachrichtigungen:** bei „Druck fertig“, „gestoppt“ und „pausiert“, auch bei geschlossener App. Die App prüft alle 15 Minuten, auch über die Bambu Cloud.
- **Bambu-Kamera (P1S/A1):** JPEG-Bilder über Port 6000, im Heimnetz und über Tailscale. Über die Cloud gibt Bambu anderen Apps kein Kamerabild.
- **Bambu-Freigabe:** Die App erkennt aus dem Bericht des Druckers, ob er nur von Bambu freigegebene Software annimmt (Bit 0x20000000 in `fun`). Dann erklärt sie den Entwicklermodus und öffnet bei Bedarf Bambu Handy.
- **Licht:** lässt sich auch über die Cloud schalten, wenn der Drucker ein Licht meldet.
- **Schutz vor falschen Dateien:** G-Code für ein anderes Druckermodell (Kopfzeile „printer_model“) und 3MF-Projekte für Klipper oder den Kobra werden abgelehnt. Ein laufender Druck wird nie überschrieben. Mehrfarbige Bambu-Dateien bekommen die passenden AMS-Slots.
- **Robustheit:**
  - Ein ausgeschalteter Drucker wird nach spätestens 60 s als „nicht erreichbar“ gemeldet.
  - Eine falsche Seriennummer ergibt eine klare Fehlermeldung.
  - Große Dateien werden geprüft, bevor sie geladen werden, statt die App abstürzen zu lassen.
  - Drehen des Handys und der Dateiauswahl-Dialog trennen keine Verbindung mehr.
  - Jeder Drucker hat seine eigene Abfrage.
  - Netzwerkfehler erscheinen auf Deutsch.
- **Sicherheit:**
  - Zugangscodes werden nicht mehr ins Android-Backup übernommen.
  - Eine Release-Version lässt sich nur mit dem Release-Schlüssel bauen.

## Bambu-Konto (Version 0.2)

- **Anmeldung:** mit E-Mail und Passwort, mit einem Code per E-Mail (Konten über Google oder Apple) oder mit einem Zwei-Faktor-Code. Gespeichert wird nur das Token, verschlüsselt mit einem Schlüssel aus dem Android-Keystore.
- **Drucker übernehmen:** Die Drucker des Kontos lassen sich mit einem Tipp übernehmen, mit Seriennummer und Zugangscode.
- **Reihenfolge der Verbindung:** zuerst das Heimnetz, dann die Adresse unterwegs, dann die Bambu Cloud.
- **Was über die Cloud geht:** nur der Status. Eine aktuelle Firmware („Authorization Control“, A1 ab 01.05, P1S ab 01.08.02) ignoriert Steuerbefehle anderer Apps über die Cloud.
- **Steuern und Drucken:** nur im Heimnetz mit LAN-Modus und Entwicklermodus.
- **Testgegenstelle:** `bambu_p1s_sim.py --cloud` spielt die Cloud und ignoriert Befehle aus der Cloud wie die Firmware.

Danach folgen die Bibliothek, das Slicen mit dem Swift-Kern (Swift SDK für Android) und die 3D-Ansicht.

## Bauen

```
tools/android/build-apk.sh          # → android/build/MakerSlice-Android-<version>.apk
```

Dafür braucht es:

- JDK 17: `brew install openjdk@17`.
- Das Android-SDK in `~/Library/Android/sdk` mit `platforms;android-37.2` und `build-tools;36.0.0`.

Signiert wird mit `~/.android/makerslice-release.jks`. Die Zugangsdaten stehen in `~/.android/makerslice-release.properties`. Beides liegt außerhalb des Repos und muss aufgehoben werden: Updates lassen sich nur mit derselben Signatur installieren.

## Tests

```
cd android
U1_SIM=1 KOBRA_HOST=127.0.0.1 BAMBU_SIM=1 BAMBU_A1_SIM=1 BAMBU_CLOUD_SIM=1 ./gradlew :app:testDebugUnitTest   # A1-Simulator mit --cloud
./gradlew :app:connectedDebugAndroidTest     # Emulator; Kobra-Simulator mit --host 10.0.2.2
```

Die Tests laufen nur gegen die virtuellen Drucker aus `tools/virtualprinters`, nie gegen echte Drucker.

## Auf einem Android-Handy installieren

1. Die APK aufs Handy bringen, zum Beispiel per Mail, Messenger oder Cloud.
2. Die Datei antippen. Android fragt einmal, ob die App, aus der installiert wird, „unbekannte Apps installieren“ darf. Das erlauben.
3. „Installieren“ tippen. Play Protect warnt eventuell, weil die App nicht aus dem Play Store kommt. „Trotzdem installieren“ wählen.

Voraussetzung ist Android 8 oder neuer.
