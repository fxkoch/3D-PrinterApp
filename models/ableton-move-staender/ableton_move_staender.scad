// Ständer für den Ableton Move (313,5 × 146,3 × 34 mm, 0,97 kg)
//
// Für kräftiges Spielen gebaut: Zwei Halter tragen die Enden des Geräts, schräg zum Spieler hin, eine Mittelstütze
// trägt die Mitte (die Schläge auf die Pads gehen direkt in den Tisch). Zwei Querstege unter dem Gerät verbinden alles
// fest (Schwalbenschwanz). Vorne ein Anschlag rechtwinklig zur Auflage, außen Führungen: Der Move kann nicht rutschen.
// Unten Mulden für Gummifüße (Ø 12 mm), damit nichts über den Tisch wandert. Pads, Regler und die Rückseite bleiben frei:
// Dort sitzen nahe den Enden der Einschalter (ca. 11 mm vom Rand, Unterkante nur ca. 6 mm über dem Boden), Kopfhörer-
// und Audio-Eingang (ca. 26 und 39 mm) sowie am anderen Ende die USB-Buchsen (ca. 38 und 65 mm vom Rand).
// Deshalb hinten kein Anschlag – bei 20° drückt das Gerät ohnehin nach vorne an den vorderen Anschlag.
//
// Zusammenbau: beide Stege auf den Tisch legen, die Halter von oben auf die Stegenden setzen, die Mittelstütze mittig
// über die Stege stellen. Ohne Schrauben und Kleber. Alles druckt ohne Stützen (Halter/Mittelstütze auf der Seite, Stege flach).
//
//   teil = "links" | "rechts" | "steg" | "mitte" | "halter_beide" | "stege_beide" | "ansicht"

teil = "ansicht";

neigung   = 20;     // Grad zum Spieler hin (8 = flach, 12 = leicht, 20 = deutlich)
tiefe     = 146.3;  // Gerätetiefe
geraet_b  = 313.5;  // Gerätebreite
geraet_h  = 34;     // Gerätehöhe (nur für die Vorschau)
breite    = 40;     // Breite eines Halters (Auflage unter dem Gerät)
vorn_h    = 8;      // Höhe der Auflage vorne über dem Tisch
lippe     = 10;     // Anschlag vorne, rechtwinklig zur Auflage
lippe_d   = 5;      // Dicke des Anschlags
wand      = 4;      // Dicke der seitlichen Führung
wand_h    = 8;      // Höhe der Führung über der Auflage
hinten_a  = 0;      // Anschlag hinten (mm). 0 = ohne: sonst säße er unter Einschalter und Klinkenbuchsen
rahmen    = 8;      // Wandstärke um die Aussparung
mitte_b   = 30;     // Breite der Mittelstütze
mitte_tief = 1;     // so viel tiefer als die Auflage: Platz für ein Gummi-/Filzpad (1–2 mm) oben drauf
fuss_d    = 12.6;   // Mulden für selbstklebende Gummifüße (Ø 12 mm)
fuss_t    = 1;      // Tiefe der Mulden
spiel     = 1;      // Luft für das Gerät (vorne und seitlich zusammen)

steg_b    = 16;     // Breite eines Querstegs
steg_h    = 12;     // Höhe eines Querstegs
zapfen    = 12;     // Länge des Schwalbenschwanzes im Halter
zapfen_v  = 10;     // Breite des Zapfens an der Innenseite des Halters
zapfen_h  = 15;     // Breite des Zapfens am Ende (breiter = hält)
luft      = 0.3;    // Spiel der Steckverbindung je Seite

a = neigung;
t = [cos(a), sin(a)];                 // Richtung der Auflage (nach hinten steigend)
n = [-sin(a), cos(a)];                // senkrecht dazu
laenge = tiefe + spiel;               // Auflage entlang der Schräge
boden = steg_h + 3;                   // massiver Boden, trägt die Stegaufnahmen

// Vorderkante der Auflage so, dass der Anschlag vorne bei y = 0 endet
lippe_vorne = lippe * sin(a) + lippe_d * cos(a);
F  = [lippe_vorne, vorn_h];           // vorderer Auflagepunkt
B  = F + laenge * t;                  // hinterer Auflagepunkt
P1 = F + lippe * n;                   // Anschlag oben hinten
P2 = P1 - lippe_d * t;                // Anschlag oben vorne
hinten = B[0];

// Lage der Querstege (Mitte in y): vorne hinter dem Anschlag, hinten vor dem Ende
steg_vorn  = F[0] + 28;
steg_hinten = hinten - 22;
abstand = geraet_b + spiel + 2 * wand;   // Abstand der Außenkanten der Führungen
innen   = abstand - 2 * breite;          // freie Strecke zwischen den Haltern
steg_l  = innen + 2 * zapfen;

// Anschlag hinten: eine 4 mm dicke Wand hinter der Auflage, rechtwinklig zu ihr
H1 = B + hinten_a * n;
H2 = H1 + 4 * t;
module profil() {
    if (hinten_a > 0) polygon([[P2[0], 0], [H2[0], 0], H2, H1, B, F, P1, P2]);
    else polygon([[P2[0], 0], [hinten, 0], B, F, P1, P2]);
}

module fuehrung_profil() {
    union() {
        profil();
        polygon([F, B, B + [0, wand_h], F + [0, wand_h]]);
    }
}

// Aussparung über dem massiven Boden, parallel zur Auflage – spart Material, bleibt ein stabiler Rahmen
module aussparung() {
    function oben(y) = F[1] + (y - F[0]) * tan(a) - rahmen / cos(a);
    y1 = hinten - rahmen;
    y0 = F[0] + (boden + 3 - F[1] + rahmen / cos(a)) / tan(a);   // dort, wo die Oberkante boden + 3 erreicht
    if (y0 < y1 - 5)
        polygon([[y0, boden], [y1, boden], [y1, oben(y1)], [y0, boden + 3]]);
}

// Schwalbenschwanz im Grundriss (x = in den Halter hinein, y = quer), an der Innenseite schmal, innen breit
module zapfen_form(extra = 0) {
    polygon([[0, -zapfen_v / 2 - extra], [zapfen + extra, -zapfen_h / 2 - extra],
             [zapfen + extra, zapfen_h / 2 + extra], [0, zapfen_v / 2 + extra]]);
}

// Mulden für Gummifüße in der Unterseite (vorne und hinten)
module fuss_mulden(b) {
    for (y = [P2[0] + 12, hinten - 12])
        translate([b / 2 - (b > mitte_b ? 4 : 0), y, -0.01]) cylinder(d = fuss_d, h = fuss_t + 0.01, $fn = 48);
}

// Halter in Gebrauchslage: x = Breite (Führung bei x = 0, außen; Innenseite bei x = breite), y = Tiefe, z = Höhe
module halter() {
    difference() {
        rotate([90, 0, 90]) {
            linear_extrude(breite) difference() { profil(); aussparung(); }
            linear_extrude(wand) difference() { fuehrung_profil(); aussparung(); }
        }
        // Aufnahmen für die Stege: offen nach unten und zur Innenseite, oben geschlossen
        for (y = [steg_vorn, steg_hinten])
            translate([breite + 0.01, y, -0.01]) mirror([1, 0, 0]) linear_extrude(steg_h + luft + 0.01) zapfen_form(luft);
        fuss_mulden(breite);
    }
}

// Mittelstütze: dasselbe Profil ohne Anschläge, oben um mitte_tief tiefer (für ein Pad), mit Kerben über den Stegen
module mitte() {
    difference() {
        rotate([90, 0, 90]) linear_extrude(mitte_b) difference() {
            polygon([[F[0] + 6, 0], [hinten, 0], B - [0, mitte_tief], F + 6 * t - [0, mitte_tief]]);
            aussparung();
        }
        for (y = [steg_vorn, steg_hinten])
            translate([-1, y - steg_b / 2 - luft, -0.01]) cube([mitte_b + 2, steg_b + 2 * luft, steg_h + luft + 0.01]);
        fuss_mulden(mitte_b);
    }
}

// Quersteg in Gebrauchslage: x von der Innenseite des linken bis zu der des rechten Halters (plus Zapfen)
module steg() {
    translate([zapfen, -steg_b / 2, 0]) cube([innen, steg_b, steg_h]);
    linear_extrude(steg_h) {
        translate([zapfen, 0]) mirror([1, 0]) zapfen_form();
        translate([zapfen + innen, 0]) zapfen_form();
    }
}

// Druckausrichtung: Halter auf der Seite (Führung unten), Steg flach
module druck_links()  { translate([0, 0, breite]) rotate([0, -90, 0]) translate([-breite, 0, 0]) halter(); }
module druck_rechts() { mirror([1, 0, 0]) druck_links(); }
module druck_steg()   { translate([0, steg_b / 2, 0]) steg(); }
module druck_mitte()  { translate([0, 0, mitte_b]) rotate([0, -90, 0]) translate([-mitte_b, 0, 0]) mitte(); }

if (teil == "links") druck_links();
if (teil == "rechts") druck_rechts();
if (teil == "steg") druck_steg();
if (teil == "mitte") druck_mitte();
if (teil == "halter_beide") { translate([-6, 0, 0]) druck_links(); translate([6, 0, 0]) druck_rechts(); }
// Beide Stege diagonal: passt auch auf 256 × 256 mm (P1S, A1) und 250 × 250 mm (Kobra S1)
if (teil == "stege_beide")
    for (i = [0, 1]) translate([i * 22, -i * 22, 0]) rotate([0, 0, 45]) translate([-steg_l / 2, 0, 0]) druck_steg();
if (teil == "ansicht") {
    color("SlateGray") halter();
    color("SlateGray") translate([abstand, 0, 0]) mirror([1, 0, 0]) halter();
    color("DarkSlateGray") for (y = [steg_vorn, steg_hinten]) translate([breite - zapfen, y, 0]) steg();
    color("SlateGray") translate([abstand / 2 - mitte_b / 2, 0, 0]) mitte();
    color([0.12, 0.12, 0.13, 0.85])
        translate([wand + spiel / 2, F[0], F[1]]) rotate([a, 0, 0]) cube([geraet_b, tiefe, geraet_h]);
}
