# Ständer für den Ableton Move

Der Ständer ist für kräftiges Spielen gebaut und wird in einem Druck aus PETG hergestellt. Er neigt den Move um 20° zum Spieler hin.

- **Schienen mit Klemmlippe:** Zwei Schienen umgreifen die Enden des Move von unten und von der Seite. Eine 4 mm schmale Lippe greift über die Oberkante; an den äußersten 4 mm liegen keine Bedienelemente.
- **Fester Rahmen:** Zwei Querstege mit Schwalbenschwanz verbinden die Schienen. Eine Mittelstütze trägt die Mitte, damit Schläge auf die Pads direkt in den Tisch gehen.
- **Einschieben:** Der Move wird von hinten eingeschoben, bis er vorne an den Anschlägen liegt. Danach kann er weder nach oben noch zur Seite, und die Neigung drückt ihn nach vorne.
- **Frei bleiben:**
  - Pads, Regler, Jog-Rad und Display.
  - Die hintere Kante mit den Anschlüssen, also die Seite mit den Drehreglern: USB links, Einschalter und Klinken rechts.
- **Halt auf dem Tisch:** Unten sind Mulden für selbstklebende Gummifüße (Ø 12 mm, 6 Stück).

![Ansicht](ansicht.png)

## 1. Passprobe drucken (ca. 30 min, 5 g)

Die Höhe des Gehäuses (ohne Regler, Unterseite bis Oberkante am Rand) habe ich aus Ableton's Maßzeichnung auf etwa 19 mm (±1 mm) gelesen. Davon hängt ab, ob die Lippe stramm sitzt.

1. `passprobe.stl` drucken. Sie ist ein 15 mm langes Stück der Schiene.
2. Die Probe seitlich auf das Ende des Move schieben, mit der Lippe über dem Rand.
3. Den Sitz prüfen:

| Sitz | Was tun |
|---|---|
| Stramm, aber ohne Gewalt | Passt. |
| Wackelt nach oben und unten | In der `.scad`-Datei `koerper_h` um 0,5 mm verkleinern. |
| Geht nicht drauf | `koerper_h` um 0,5 mm vergrößern. |

Nach einer Änderung neu exportieren: `teil = "alles"`, F6, STL-Export. Am besten vorher mit dem Messschieber nachmessen.

## 2. Alles in einem Druck

| Datei | Inhalt |
|---|---|
| `druckplatte_alles.stl` | Zwei Schienen, zwei Querstege und die Mittelstütze, auf einer Platte (266 × 200 mm) für den U1 |
| `schiene_links.stl`, `schiene_rechts.stl`, `steg.stl`, `mittelstuetze.stl` | Einzeln, für kleinere Drucker auf mehrere Platten |
| `ableton_move_staender.scad` | OpenSCAD-Quelle |

- **Einstellungen:** PETG, 0,2 mm Schichthöhe, 4 Wände, 30 % Füllung, ohne Stützen. Alle Teile liegen schon richtig: Schienen und Mittelstütze auf der Seite, die Stege flach.
- **Aufwand:** Auf dem U1 mit OrcaSlicer und Snapmaker PETG rund 10 h 25 min und 319 g.
- **Andere Drucker:** Die Platte braucht 270 × 270 mm. Auf P1S, A1 oder Kobra S1 die Einzelteile auf zwei Platten verteilen, die Stege dabei diagonal legen.

## 3. Zusammenbauen

1. Je 2 Gummifüße in die Mulden der Schienen und der Mittelstütze kleben.
2. Beide Stege parallel auf den Tisch legen, mit etwa 11 cm Abstand.
3. Die Schienen mit den Wänden nach außen von oben auf die Stegenden setzen. Die Schwalbenschwänze rutschen in die Aufnahmen.
4. Die Mittelstütze über die Stege stellen und ein 1–2 mm Gummi- oder Filzpad oben aufkleben. Die Stütze lässt sich entlang der Stege dorthin schieben, wo die Unterseite des Move glatt ist.
5. Den Move von hinten in die Schienen schieben, bis er vorne anschlägt.

**Anpassen in der `.scad`-Datei:**
- **Neigung:** `neigung = 20` ändern.
- **Klemmung:** `luft_oben` bzw. `luft_seite` ändern (Standard 0,4 mm).
- **Dovetails:** `luft = 0.3` ändern.
