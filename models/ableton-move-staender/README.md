# Ständer für den Ableton Move

Der Ständer besteht aus zwei Haltern, einem für jedes Ende des Geräts. Sie neigen den Move um 12° zum Spieler hin.

- **Halt:** Ein Anschlag vorne verhindert das Rutschen, eine niedrige Führung außen hält das Gerät seitlich.
- **Frei bleiben:** Pads, Regler, die Unterseite und die Buchsen hinten.
- **Warum zwei Teile:** Der Move ist 313,5 mm breit. Die größte Druckfläche (U1) hat 270 mm, ein Stück passt also nicht.

| Datei | Inhalt |
|---|---|
| `druckplatte_beide.stl` | Beide Halter, schon druckfertig angeordnet |
| `halter_links.stl`, `halter_rechts.stl` | Einzeln |
| `ableton_move_staender.scad` | OpenSCAD-Quelle: Neigung, Breite und Höhe lassen sich ändern |
| `ansicht.png` | Vorschau mit Gerät |

## Drucken

- **Lage:** Die Teile liegen schon richtig, auf der Seite, mit der Führung auf der Platte. Stützen braucht es nicht.
- **Einstellungen:** PLA oder PETG, 0,2 mm Schichthöhe, 3 Wände, 15–20 % Füllung.
- **Aufwand:** Beide Teile zusammen brauchen auf dem U1 rund 2 h 55 min und 117 g PLA (OrcaSlicer, 20 % Füllung, 3 Wände).
- **Größe:** Jedes Teil ist 149 × 46 × 40 mm groß. Es passt auf U1, Kobra S1, P1S und A1.

## Aufstellen

1. Beide Halter mit den Führungen nach außen hinstellen, etwa 32 cm auseinander.
2. Den Move so einlegen, dass seine Vorderkante am Anschlag liegt.
3. Gegen Rutschen auf dem Tisch kleine Gummifüße unter die Halter kleben, oder sie aus TPU drucken.

**Andere Neigung:** In der `.scad`-Datei `neigung = 12;` ändern, zum Beispiel 8 für flacher oder 15 für steiler. Dann in OpenSCAD neu exportieren mit `teil = "beide"` und F6, danach STL exportieren.
