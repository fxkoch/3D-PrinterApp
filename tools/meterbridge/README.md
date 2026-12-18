# Zähler-Brücke für EcoFlow STREAM

Ein kleiner Dienst, der sich im Heimnetz als everHome **EcoTracker** ausgibt und die Werte des **Tibber Pulse**
weiterreicht. EcoFlow STREAM liest den Zähler damit lokal, ohne die Kopplung zwischen EcoFlow- und Tibber-Konto.

Anlass: Am 17.12.2026 zeigte die EcoFlow-App den Pulse als „nicht online“ und ließ sich nicht neu verbinden, obwohl
der Pulse bei Tibber einwandfrei lief.

## Was belegt ist

- **Annahme durch EcoFlow:** Getestet am 17./18.12.2026 mit einer STREAM Ultra und drei STREAM AC. Nach dem Hinzufügen
  von „EcoTracker IR“ in der EcoFlow-App fragte ein EcoFlow-Gerät den Dienst etwa 50-mal pro Minute ab, eine ganze
  Nacht lang ohne Aussetzer. EcoFlow meldete danach wieder Netzbezug und Hausverbrauch.
- **Quelle `tibber-live`:** Tibbers Live-Werte über das Internet, ein Wert alle 10 bis 20 Sekunden. Diese Leselogik
  lief in derselben Nacht als Testaufbau.
- **Quelle `tibber-bridge`:** die Tibber-Bridge im Heimnetz, ohne Internet, ein Wert alle paar Sekunden. Nach den
  öffentlichen Beschreibungen geschrieben und mit nachgebauten Zählertelegrammen getestet, aber **noch nicht an einer
  echten Bridge gelaufen**.
- **Nicht belegt:** ob die Akkus mit Werten im 10-Sekunden-Takt ruhig regeln. In der Testnacht stand EcoFlow im
  KI-Modus und entlud nicht.

## Sicherheitsregel

Kommt 60 Sekunden lang kein neuer Wert, antwortet der Dienst mit einem Fehler statt mit einer alten Zahl. Die Akkus
regeln so nie auf einen eingefrorenen Stand. Der Dienst schreibt nichts an EcoFlow oder an den Zähler.

## Einrichten auf einem eigenen Raspberry Pi

Der Dienst braucht Port 80. Auf netzpi ist der vergeben, darum ein eigener kleiner Rechner (ein Pi 2 genügt).
Dienstdatei und Installationsskript sind geschrieben, aber noch auf keinem Pi gelaufen; das Programm selbst ist auf
dem Mac gestartet und abgefragt worden.

1. Raspberry Pi OS Lite aufspielen, SSH mit dem Schlüssel des Macs einschalten, per LAN-Kabel ins selbe Netz wie die
   Akkus hängen und im Router eine feste Adresse vergeben.
2. Vom Mac aus installieren: `./install.sh benutzer@<adresse>`
3. Das Geheimnis selbst auf dem Pi hinterlegen (es wird nirgends angezeigt oder protokolliert):
   - `tibber-live`: `ssh benutzer@<adresse> 'sudo tee /etc/meterbridge/tibber >/dev/null'`, den Tibber-Token
     einfügen, Enter, Strg-D.
   - `tibber-bridge`: dasselbe mit `/etc/meterbridge/bridge` und dem Passwort vom Aufkleber der Bridge. Vorher muss
     der Webserver der Bridge dauerhaft eingeschaltet sein (Anleitung: marq24/ha-tibber-pulse-local, PREPARATION.md).
4. Neu starten: `ssh benutzer@<adresse> sudo systemctl restart meterbridge`
5. In der EcoFlow-App den Zähler „EcoTracker IR“ hinzufügen. Handy, Akkus und Pi müssen im selben Netz sein.

Prüfen: `curl http://<adresse>/v1/json` zeigt die aktuelle Leistung in Watt (positiv = Netzbezug). Das Protokoll
steht in `journalctl -u meterbridge`.

## Gut zu wissen

- **Name und Seriennummer** erzeugt der Dienst einmal selbst und behält sie (`/var/lib/meterbridge/identity.json`).
  EcoFlow bindet den Zähler an die Seriennummer. Für einen Umzug lassen sie sich mit `MB_MAC` und `MB_SERIAL` in der
  Dienstdatei vorgeben.
- **Ein Neustart** des Dienstes zeigt sich in der EcoFlow-App kurz als „getrennt“, bis wieder Werte kommen.
- **Tibber lässt nur wenige Live-Verbindungen zu.** Läuft die Quelle `tibber-live`, sollte kein zweites Programm
  dieselben Live-Werte lesen.
- **Einstellungen** stehen als `Environment=`-Zeilen in der Dienstdatei: `MB_SOURCE`, `MB_BRIDGE_URL`,
  `MB_BRIDGE_NODE` (Standard 1), `MB_PORT` (80), `MB_STALE` (60 Sekunden), `MB_ANNOUNCE_IP`.

## Tests

`python -m unittest test_meterbridge` in diesem Ordner (braucht `aiohttp`, wie die Web-Tests).

## Eigener Pi (Pi 2) und Zählerverlauf

- `pi2/abbild-bauen.sh` baut ein SD-Karten-Abbild für einen Raspberry Pi 2: Raspberry Pi OS Lite (32 Bit), beim
  ersten Start richtet cloud-init den Benutzer (nur SSH-Schlüssel, kein Passwort), die Brücke und automatische
  Sicherheitsupdates ein. Name im Netz: `pi2.local`, nur über Netzwerkkabel.
- Ohne Tibber-Schlüssel wartet die Brücke still und kündigt sich nicht im Netz an. Den Schlüssel setzt
  `… | sudo meterbridge-schluessel` (liest von der Standardeingabe, nie als Argument).
- `MB_RECORD` (Standard 1): eine Zeile je Minute nach `/var/lib/meterbridge/verlauf/JJJJ-MM-TT.csv` (Anzahl Werte,
  kleinster, mittlerer und größter Wert in Watt, Zählerstände Bezug und Einspeisung), 90 Tage lang.
