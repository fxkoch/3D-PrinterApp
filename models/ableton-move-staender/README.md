# Ständer für den Ableton Move

Der Ständer ist für kräftiges Spielen gebaut. Er neigt den Ableton Move (313,5 × 146,3 × 34 mm) um 20° zum Spieler hin.

- **Halter:** Zwei Halter tragen die Enden des Geräts.
- **Mittelstütze:** Sie trägt die Mitte. Schläge auf die Pads gehen direkt in den Tisch, der Move federt nicht.
- **Querstege:** Zwei Stege unter dem Gerät verbinden alles fest über Schwalbenschwänze. Nichts kann auseinanderrutschen oder sich verdrehen.
- **Halt für das Gerät:** Vorne liegt der Move an einem Anschlag an, der rechtwinklig zur Auflage steht (10 mm). Hinten sitzt ein niedriger Anschlag (5 mm), außen sitzen Führungen (8 mm), mit 0,5 mm Luft je Seite. Der Move kann weder rutschen noch hüpfen.
- **Halt auf dem Tisch:** Unten sind Mulden für selbstklebende Gummifüße (Ø 12 mm, 8 Stück).
- **Frei bleiben:** Pads, Regler und die Buchsen hinten. Der hintere Anschlag sitzt nur an den äußeren 4 cm.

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
  | Halter | 6 h 13 min | 184 g |
  | Stege | 2 h 06 min | 69 g |
  | Mittelstütze | 1 h 57 min | 58 g |
  | **Zusammen** | **rund 10 h** | **310 g** |

- **Größe:** Ein Steg ist 266,5 mm lang. Auf dem U1 passt er gerade, auf P1S, A1 und Kobra S1 muss er diagonal liegen, wie in `druckplatte_stege.stl`.

## Zusammenbauen

1. Je 2 Gummifüße in die Mulden der Halter und der Mittelstütze kleben.
2. Beide Stege parallel auf den Tisch legen, mit etwa 11 cm Abstand.
3. Die Halter mit den Führungen nach außen von oben auf die Stegenden setzen. Die Schwalbenschwänze rutschen in die Aufnahmen.
4. Die Mittelstütze mittig über die Stege stellen. Die Stege laufen durch ihre Kerben.
5. Ein Gummi- oder Filzpad (1–2 mm) oben auf die Mittelstütze kleben. Sie ist dafür 1 mm tiefer als die Auflage.
6. Den Move von oben zwischen die Anschläge legen.

**Anpassen in der `.scad`-Datei:**
- **Passung zu stramm oder zu locker:** `luft = 0.3` ändern (0.4 lockerer, 0.2 strammer).
- **Ein Stecker hinten außen stößt an:** `hinten_a = 0` setzen.
- **Flachere Neigung:** `neigung = 20` ändern, zum Beispiel auf 12.
