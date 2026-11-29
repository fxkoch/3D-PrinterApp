// Ständer für den Ableton Move (313,5 × 146,3 × 34 mm, 0,97 kg)
// Zwei Halter (links/rechts) tragen die Enden des Geräts, leicht schräg zum Spieler hin.
// Vorne hält ein Anschlag das Gerät, außen eine niedrige Führung. Pads, Regler und die Buchsen hinten bleiben frei.
// Gedruckt wird jeder Halter auf der Seite liegend (Führung unten): keine Stützen nötig.
//
//   teil = "links" | "rechts" | "beide" (Druckplatte) | "ansicht" (Vorschau mit Gerät)

teil = "beide";

neigung   = 12;     // Grad; "leicht schräg". 8 = flacher, 15 = steiler
tiefe     = 146.3;  // Gerätetiefe
geraet_b  = 313.5;  // Gerätebreite (nur für die Vorschau)
geraet_h  = 34;     // Gerätehöhe (nur für die Vorschau)
breite    = 40;     // Breite eines Halters (Auflage unter dem Gerät)
vorn_h    = 8;      // Höhe der Auflage vorne über dem Tisch
lippe     = 7;      // Anschlag vorne, ragt über die Auflage
lippe_d   = 5;      // Dicke des Anschlags
wand      = 4;      // Dicke der seitlichen Führung
wand_h    = 7;      // Höhe der Führung über der Auflage
rahmen    = 6;      // Wandstärke um die Aussparung
spiel     = 1;      // Luft an der Vorderkante

a = neigung;
L = (tiefe + spiel) * cos(a);       // waagrechte Länge der Auflage
anstieg = (tiefe + spiel) * sin(a); // Höhenunterschied vorne → hinten
hinten_h = vorn_h + anstieg;

// Seitenprofil (y = Tiefe von vorne, z = Höhe), ohne Führung
module profil(extra = 0) {
    polygon([
        [0, 0],
        [lippe_d + L, 0],
        [lippe_d + L, hinten_h + extra],
        [lippe_d, vorn_h + extra],
        [lippe_d, vorn_h + lippe],
        [0, vorn_h + lippe],
    ]);
}

// Aussparung: spart Material und Druckzeit, das Profil bleibt ein stabiler Rahmen
module aussparung() {
    x0 = lippe_d + rahmen;
    x1 = lippe_d + L - rahmen;
    z0 = rahmen;
    // Oberkante parallel zur Auflage, rahmen darunter
    function oben(y) = vorn_h + (y - lippe_d) * tan(a) - rahmen / cos(a);
    if (oben(x0) > z0 + 2)
        polygon([[x0, z0], [x1, z0], [x1, oben(x1)], [x0, oben(x0)]]);
    else
        polygon([[x0 + (z0 + 2 - oben(x0)) / tan(a), z0], [x1, z0], [x1, oben(x1)]]);
}

// Halter in Gebrauchslage: x = Breite (Führung bei x = 0, außen), y = Tiefe, z = Höhe
module halter() {
    rotate([90, 0, 90]) {
        // Auflage über die ganze Breite
        linear_extrude(breite) difference() { profil(); aussparung(); }
        // Führung außen: dasselbe Profil, wand_h höher
        linear_extrude(wand) difference() { profil(wand_h); aussparung(); }
    }
}

// Druckausrichtung: auf der Seite, Führung auf der Platte
module druck_links()  { translate([0, 0, breite]) rotate([0, -90, 0]) translate([-breite, 0, 0]) halter(); }
module druck_rechts() { mirror([1, 0, 0]) druck_links(); }

if (teil == "links") druck_links();
if (teil == "rechts") druck_rechts();
if (teil == "beide") {
    translate([-6, 0, 0]) druck_links();
    translate([6, 0, 0]) druck_rechts();
}
if (teil == "ansicht") {
    abstand = geraet_b + 2 * wand + spiel;   // Führungen außen
    color("SlateGray") halter();
    color("SlateGray") translate([abstand, 0, 0]) mirror([1, 0, 0]) halter();
    // Gerät auf der schrägen Auflage
    color([0.12, 0.12, 0.13, 0.9])
        translate([wand + spiel / 2, lippe_d, vorn_h])
            rotate([a, 0, 0]) cube([geraet_b, tiefe, geraet_h]);
}
