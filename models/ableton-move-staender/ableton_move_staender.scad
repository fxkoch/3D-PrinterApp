// Ständer für den Ableton Move (313,5 × 146,3 × 34 mm, 0,97 kg)
//
// Zwei Halter tragen die Enden des Geräts, schräg zum Spieler hin. Zwei Querstege unter dem Gerät verbinden sie fest
// (Schwalbenschwanz): Die Halter können nicht auseinanderrutschen oder sich verdrehen, die seitlichen Führungen halten
// den Move sicher. Vorne liegt er an einem Anschlag an, der rechtwinklig zur Auflage steht.
// Pads, Regler, Unterseite und die Buchsen hinten bleiben frei.
//
// Zusammenbau: beide Stege auf den Tisch legen, die Halter von oben auf die Stegenden setzen. Ohne Schrauben und Kleber.
// Gedruckt wird alles ohne Stützen: Halter auf der Seite liegend (Führung unten), Stege flach.
//
//   teil = "links" | "rechts" | "steg" | "halter_beide" | "stege_beide" | "ansicht"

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
rahmen    = 6;      // Wandstärke um die Aussparung
spiel     = 1;      // Luft für das Gerät (vorne und seitlich zusammen)

steg_b    = 14;     // Breite eines Querstegs
steg_h    = 10;     // Höhe eines Querstegs
zapfen    = 10;     // Länge des Schwalbenschwanzes im Halter
zapfen_v  = 9;      // Breite des Zapfens an der Innenseite des Halters
zapfen_h  = 13;     // Breite des Zapfens am Ende (breiter = hält)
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

module profil() {
    polygon([[P2[0], 0], [hinten, 0], B, F, P1, P2]);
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

if (teil == "links") druck_links();
if (teil == "rechts") druck_rechts();
if (teil == "steg") druck_steg();
if (teil == "halter_beide") { translate([-6, 0, 0]) druck_links(); translate([6, 0, 0]) druck_rechts(); }
// Beide Stege diagonal: passt auch auf 256 × 256 mm (P1S, A1) und 250 × 250 mm (Kobra S1)
if (teil == "stege_beide")
    for (i = [0, 1]) translate([i * 22, -i * 22, 0]) rotate([0, 0, 45]) translate([-steg_l / 2, 0, 0]) druck_steg();
if (teil == "ansicht") {
    color("SlateGray") halter();
    color("SlateGray") translate([abstand, 0, 0]) mirror([1, 0, 0]) halter();
    color("DarkSlateGray") for (y = [steg_vorn, steg_hinten]) translate([breite - zapfen, y, 0]) steg();
    color([0.12, 0.12, 0.13, 0.85])
        translate([wand + spiel / 2, F[0], F[1]]) rotate([a, 0, 0]) cube([geraet_b, tiefe, geraet_h]);
}
