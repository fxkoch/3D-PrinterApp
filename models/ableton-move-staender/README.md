# Ständer für den Ableton Move

Zwei Halter tragen die Enden des Ableton Move (313,5 × 146,3 × 34 mm) und neigen ihn um 20° zum Spieler hin.

- **Halt:** Vorne liegt der Move an einem Anschlag an, der rechtwinklig zur Auflage steht (10 mm hoch). Außen hält ihn eine Führung (8 mm hoch).
- **Verbindung:** Zwei Querstege unter dem Gerät verbinden die Halter fest über Schwalbenschwänze. Die Halter können nicht auseinanderrutschen oder sich verdrehen, und der Move sitzt seitlich mit 0,5 mm Luft zwischen den Führungen.
- **Frei bleiben:** Pads, Regler und die Buchsen hinten. Die Stege liegen am Tisch, unter dem Gerät sind mindestens 8 mm Luft.

| Datei | Inhalt |
|---|---|
| `druckplatte_halter.stl` | Beide Halter, druckfertig angeordnet (147 × 145 × 40 mm) |
| `druckplatte_stege.stl` | Beide Querstege, diagonal angeordnet (passen auf U1, P1S, A1 und Kobra S1) |
| `halter_links.stl`, `halter_rechts.stl`, `steg.stl` | Einzeln (den Steg zweimal drucken) |
| `ableton_move_staender.scad` | OpenSCAD-Quelle: Neigung, Höhen und Passung lassen sich ändern |
| `ansicht.png`, `unten.png` | Vorschau von oben und von unten |

## Drucken

- **Lage:** Alle Teile drucken ohne Stützen und liegen schon richtig. Die Halter liegen auf der Seite mit der Führung unten, die Stege flach.
- **Einstellungen:** PLA oder PETG, 0,2 mm Schichthöhe, 3 Wände, 20 % Füllung.
- **Aufwand:** Auf dem U1 mit OrcaSlicer brauchen die Halter 3 h 26 min und 135 g, die Stege 1 h 3 min und 42 g. Zusammen sind das etwa 4,5 Stunden und 177 g PLA.
- **Größe:** Ein Steg ist 262,5 mm lang. Auf Druckern unter 265 mm (P1S, A1, Kobra S1) muss er diagonal liegen, so wie in `druckplatte_stege.stl`.

## Zusammenbauen

1. Beide Stege parallel auf den Tisch legen, mit etwa 11 cm Abstand.
2. Die Halter mit den Führungen nach außen von oben auf die Stegenden setzen. Die Schwalbenschwänze rutschen in die Aufnahmen. Schrauben und Kleber braucht es nicht.
3. Den Move einlegen, mit der Vorderkante an die Anschläge.
4. Gegen Rutschen auf dem Tisch kleine Gummifüße unter die Halter kleben.

**Passung:** Ist sie zu stramm, `luft = 0.3` in der `.scad`-Datei auf 0.4 erhöhen. Ist sie zu locker, auf 0.2 senken.

**Andere Neigung:** `neigung = 20` ändern, zum Beispiel auf 12 für flacher. Dann neu exportieren mit `teil = "halter_beide"` bzw. `"stege_beide"`, F6 und STL-Export.
