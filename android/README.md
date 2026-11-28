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
  - Bambu: noch nicht.
- **Druckdateien:**
  - Eine fertige G-Code-Datei oder eine Bambu-`.gcode.3mf` vom Handy senden und drucken.
  - U1: gespeicherte Dateien starten.
  - Eine Bambu-Datei für das andere Modell wird abgelehnt.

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
U1_SIM=1 KOBRA_HOST=127.0.0.1 BAMBU_SIM=1 BAMBU_A1_SIM=1 ./gradlew :app:testDebugUnitTest
./gradlew :app:connectedDebugAndroidTest     # Emulator; Kobra-Simulator mit --host 10.0.2.2
```

Die Tests laufen nur gegen die virtuellen Drucker aus `tools/virtualprinters`, nie gegen echte Drucker.

## Auf einem Android-Handy installieren

1. Die APK aufs Handy bringen, zum Beispiel per Mail, Messenger oder Cloud.
2. Die Datei antippen. Android fragt einmal, ob die App, aus der installiert wird, „unbekannte Apps installieren“ darf. Das erlauben.
3. „Installieren“ tippen. Play Protect warnt eventuell, weil die App nicht aus dem Play Store kommt. „Trotzdem installieren“ wählen.

Voraussetzung ist Android 8 oder neuer.
