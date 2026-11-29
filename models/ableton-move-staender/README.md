# Ständer für den Ableton Move

Der Ständer ist für kräftiges Spielen gebaut. Er neigt den Ableton Move (313,5 × 146,3 × 34 mm) um 20° zum Spieler hin.

- **Halter:** Zwei Halter tragen die Enden des Geräts.
- **Mittelstütze:** Sie trägt die Mitte. Schläge auf die Pads gehen direkt in den Tisch, der Move federt nicht.
- **Querstege:** Zwei Stege unter dem Gerät verbinden alles fest über Schwalbenschwänze. Nichts kann auseinanderrutschen oder sich verdrehen.
- **Halt für das Gerät:** Vorne liegt der Move an einem Anschlag an, der rechtwinklig zur Auflage steht (10 mm). Außen sitzen Führungen (8 mm), mit 0,5 mm Luft je Seite. Bei 20° drückt das Gerät von selbst nach vorne an den Anschlag. Schläge auf die Pads drücken es in die Auflage, nicht nach hinten.
- **Halt auf dem Tisch:** Unten sind Mulden für selbstklebende Gummifüße (Ø 12 mm, 8 Stück).
- **Frei bleiben:** Pads, Regler und die ganze Rückseite. Nahe den Enden sitzen der Einschalter (ca. 11 mm vom Rand, Unterkante nur ca. 6 mm über dem Boden), Kopfhörer- und Audio-Eingang (ca. 26 und 39 mm) und am anderen Ende die USB-Buchsen (ca. 38 und 65 mm). Deshalb hat der Ständer hinten keinen Anschlag. Die Stecker zeigen nach hinten oben und stoßen nirgends an.

| Datei | Inhalt | Drucken |
|---|---|---|
| `druckplatte_halter.stl` | Beide Halter | 1× |
| `druckplatte_stege.stl` | Beide Querstege, diagonal (passen auch auf 250/256-mm-Drucker) | 1× |
| `mittelstuetze.stl` | Mittelstütze | 1× |
| `halter_links.stl`, `halter_rechts.stl`, `steg.stl` | Einzeln | nach Bedarf |
| `ableton_move_staender.scad` | OpenSCAD-Quelle: Neigung, Anschläge, Passung | – |
| `ansicht.png`, `unten.png`, `seite.png` | Vorschau | – |

## Drucken

- **Lage:** Alles druckt ohne Stützen, und die Teile liegen schon richtig: Halter und Mittelstütze auf der Seite, die Stege flach.
- **Material:** Für hartes Spielen PETG nehmen, mit 4 Wänden, 30 % Füllung und 0,2 mm Schichthöhe. PETG ist zäher als PLA und bricht nicht so leicht.
- **Aufwand:** Auf dem U1 mit OrcaSlicer und Snapmaker PETG:

  | Teil | Zeit | Material |
  |---|---|---|
  | Halter | 5 h 51 min | 178 g |
  | Stege | 2 h 06 min | 69 g |
  | Mittelstütze | 1 h 57 min | 58 g |
  | **Zusammen** | **rund 10 h** | **305 g** |

- **Größe:** Ein Steg ist 266,5 mm lang. Auf dem U1 passt er gerade, auf P1S, A1 und Kobra S1 muss er diagonal liegen, wie in `druckplatte_stege.stl`.

## Zusammenbauen

1. Je 2 Gummifüße in die Mulden der Halter und der Mittelstütze kleben.
2. Beide Stege parallel auf den Tisch legen, mit etwa 11 cm Abstand.
3. Die Halter mit den Führungen nach außen von oben auf die Stegenden setzen. Die Schwalbenschwänze rutschen in die Aufnahmen.
4. Die Mittelstütze über die Stege stellen. Die Stege laufen durch ihre Kerben. Sie lässt sich entlang der Stege verschieben: Am besten dort hinstellen, wo die Unterseite des Move glatt ist, also nicht auf einen Gummifuß oder ein Lautsprechergitter.
5. Ein Gummi- oder Filzpad (1–2 mm) oben auf die Mittelstütze kleben. Sie ist dafür 1 mm tiefer als die Auflage.
6. Den Move einlegen, mit der Vorderkante an die Anschläge.

**Anpassen in der `.scad`-Datei:**
- **Passung zu stramm oder zu locker:** `luft = 0.3` ändern (0.4 lockerer, 0.2 strammer).
- **Hinterer Anschlag (nicht empfohlen):** `hinten_a` in mm setzen. Er läge unter Einschalter und Klinkenbuchsen.
- **Flachere Neigung:** `neigung = 20` ändern, zum Beispiel auf 12.
