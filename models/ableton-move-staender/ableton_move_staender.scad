// Ständer für den Ableton Move (313,5 × 146,3 mm, Gehäuse ca. 19 mm, mit Reglern 34 mm, 0,97 kg)
//
// Für kräftiges Spielen: Zwei Schienen umgreifen die Enden des Move – von unten, von der Seite und mit einer schmalen
// Lippe über der Oberkante (die äußeren 4 mm, dort sind keine Bedienelemente). Zwei Querstege verbinden die Schienen fest
// (Schwalbenschwanz), eine Mittelstütze trägt die Mitte. Der Move wird von hinten eingeschoben, bis er vorne anschlägt
// und hinten zwei Schnapphaken einrasten; danach kann er in keine Richtung mehr heraus.
// Frei bleiben Pads, Regler, Display und die hintere Kante mit den Anschlüssen (USB links, Einschalter und Klinke rechts);
// die Haken greifen nur hinter die äußersten 4 mm.
// Unten Mulden für Gummifüße (Ø 12 mm).
//
// Alles passt auf EINE Druckplatte des Snapmaker U1 (270 × 270 mm), ohne Stützen.
// Vorher die Passprobe drucken (ca. 30 min): auf das Ende des Move schieben – sitzt sie stramm, aber ohne Gewalt?
//
//   teil = "alles" | "passprobe" | "links" | "rechts" | "steg" | "mitte" | "ansicht"

teil = "ansicht";

// ── Gerät (Ableton-Maßzeichnung; die Gehäusehöhe am besten nachmessen) ─────────────────────────────────────────────
geraet_b  = 313.5;  // Breite
tiefe     = 146.3;  // Tiefe
koerper_h = 19;     // Gehäusehöhe ohne Regler, vom Tisch bis zur Oberkante am Rand (Zeichnung: ca. 19 ± 1 mm)
regler_h  = 15;     // Regler über dem Gehäuse (nur für die Vorschau)

// ── Ständer ─────────────────────────────────────────────────────────────────────────────────────────────────────────
neigung   = 20;     // Grad zum Spieler hin
breite    = 40;     // Breite einer Schiene (Auflage unter dem Ende des Geräts)
vorn_h    = 8;      // Höhe der Auflage vorne über dem Tisch
lippe     = 10;     // Anschlag vorne, rechtwinklig zur Auflage
lippe_d   = 5;      // Dicke des Anschlags
wand      = 4;      // seitliche Wand
oben_in   = 4;      // so weit greift die Lippe über die Oberkante des Geräts
oben_d    = 3;      // Dicke der Lippe oben
luft_oben = 0.4;    // Luft zwischen Gerät und Lippe oben
luft_seite = 0.4;   // Luft je Seite zwischen Gerät und Wand
rahmen    = 8;      // Wandstärke um die Aussparung
mitte_b   = 30;     // Breite der Mittelstütze
mitte_tief = 1;     // Mittelstütze so viel tiefer: Platz für ein Gummi-/Filzpad (1–2 mm)
fuss_d    = 12.6;   // Mulden für selbstklebende Gummifüße (Ø 12 mm)
fuss_t    = 1;

// Schnapphaken hinten: eine federnde Zunge in jeder Seitenwand, ihr Haken greift hinter die äußeren 4 mm der
// Rückseite (die Buchsen beginnen erst ca. 6–7 mm vom Rand). Beim Einschieben drückt der Move die Zungen über die
// Schräge nach außen, ganz drin rasten sie hinter ihm ein. Raus: Haken mit dem Daumen nach außen drücken.
haken_tiefe  = 4;   // so weit greift der Haken hinter die Rückseite
haken_luft   = 0.6; // Luft zwischen Rückseite und Haken (Toleranz der Gerätetiefe)
haken_spitze = 1.5; // flache Spitze des Hakens
rampe        = 40;  // Einlaufschräge in Grad zur Schiene
zunge_l      = 50;  // federnde Länge
zunge_d      = 3;   // Dicke der Zunge (liegt beim Druck flach auf dem Bett)
zunge_u      = 1.4; // Unterkante der Zunge über der Auflage
zunge_h      = 9;   // Höhe der Zunge
schlitz      = 1.2; // Schlitz um die Zunge (breit genug, dass die erste Schicht ihn nicht zuschmiert)

steg_b    = 16;     // Querstege
steg_h    = 12;
zapfen    = 12;     // Schwalbenschwanz
zapfen_v  = 10;
zapfen_h  = 15;
luft      = 0.3;    // Spiel der Steckverbindung je Seite

// ── Abgeleitet ──────────────────────────────────────────────────────────────────────────────────────────────────────
a = neigung;
t = [cos(a), sin(a)];                 // entlang der Auflage nach hinten
n = [-sin(a), cos(a)];                // senkrecht zur Auflage
laenge = tiefe + 1;                   // Auflage entlang der Schräge (1 mm Luft)
boden = steg_h + 3;
kanal_h = koerper_h + luft_oben;      // Innenhöhe des Kanals über der Auflage
wand_h = kanal_h + oben_d;            // Höhe der Seitenwand über der Auflage

lippe_vorne = lippe * sin(a) + lippe_d * cos(a);
F  = [lippe_vorne, vorn_h];
B  = F + laenge * t;
P1 = F + lippe * n;
P2 = P1 - lippe_d * t;
hinten = B[0];

steg_vorn  = F[0] + 28;
steg_hinten = hinten - 22;
abstand = geraet_b + 2 * luft_seite + 2 * wand;   // Außenmaß über beide Seitenwände
innen   = abstand - 2 * breite;
steg_l  = innen + 2 * zapfen;

module profil() { polygon([[P2[0], 0], [hinten, 0], B, F, P1, P2]); }

// Seitenwand: vom Boden bis über die Oberkante des Geräts, rechtwinklig zur Auflage gemessen
module wand_profil() {
    union() {
        profil();
        polygon([F, B, B + wand_h * n, F + wand_h * n]);
        polygon([P2, P1, P1 + (wand_h - lippe) * n, P2 + (wand_h - lippe) * n]);   // vorne bis oben geschlossen
    }
}

// Lippe über der Oberkante (parallel zur Auflage)
module lippe_profil() { polygon([F + kanal_h * n, B + kanal_h * n, B + wand_h * n, F + wand_h * n]); }

module aussparung() {
    function oben(y) = F[1] + (y - F[0]) * tan(a) - rahmen / cos(a);
    y1 = hinten - rahmen;
    y0 = F[0] + (boden + 3 - F[1] + rahmen / cos(a)) / tan(a);
    if (y0 < y1 - 5) polygon([[y0, boden], [y1, boden], [y1, oben(y1)], [y0, boden + 3]]);
}

module zapfen_form(extra = 0) {
    polygon([[0, -zapfen_v / 2 - extra], [zapfen + extra, -zapfen_h / 2 - extra],
             [zapfen + extra, zapfen_h / 2 + extra], [0, zapfen_v / 2 + extra]]);
}

module fuss_mulden(b) {
    for (y = [P2[0] + 12, hinten - 12])
        translate([b / 2 - (b > mitte_b ? 4 : 0), y, -0.01]) cylinder(d = fuss_d, h = fuss_t + 0.01, $fn = 48);
}

// Schnapphaken (Koordinaten entlang der Auflage: x = quer, y = u entlang der Schräge ab F, z = v über der Auflage)
haken_u  = tiefe + haken_luft;                              // Fangfläche, knapp hinter der Rückseite des Geräts
haken_x  = wand + luft_seite + haken_tiefe;                 // Spitze des Hakens
zunge_u1 = haken_u + haken_spitze + (haken_x - zunge_d) / tan(rampe);   // freies Ende der Zunge
zunge_u0 = zunge_u1 - zunge_l;                              // Wurzel der Zunge

module auf_auflage() { translate([0, F[0], F[1]]) rotate([a, 0, 0]) children(); }

module zunge_schlitz() {
    auf_auflage() translate([-1, zunge_u0, zunge_u - schlitz]) cube([wand + 1.01, laenge, zunge_h + 2 * schlitz]);
}

module zunge() {
    auf_auflage() {
        translate([0, zunge_u0 - 1, zunge_u]) cube([zunge_d, zunge_u1 - zunge_u0 + 1, zunge_h]);
        translate([0, 0, zunge_u]) linear_extrude(zunge_h)
            polygon([[zunge_d - 0.01, haken_u], [haken_x, haken_u], [haken_x, haken_u + haken_spitze],
                     [zunge_d - 0.01, zunge_u1]]);
    }
}

// Schiene in Gebrauchslage: x = Breite (Wand bei x = 0 außen, Innenseite bei x = breite), y = Tiefe, z = Höhe
module halter() {
    difference() {
        union() {
            difference() {
                rotate([90, 0, 90]) {
                    linear_extrude(breite) difference() { profil(); aussparung(); }
                    linear_extrude(wand) difference() { wand_profil(); aussparung(); }
                    translate([0, 0, wand - 0.01]) linear_extrude(luft_seite + oben_in + 0.01) lippe_profil();
                }
                zunge_schlitz();
            }
            zunge();
        }
        for (y = [steg_vorn, steg_hinten])
            translate([breite + 0.01, y, -0.01]) mirror([1, 0, 0]) linear_extrude(steg_h + luft + 0.01) zapfen_form(luft);
        fuss_mulden(breite);
    }
}

module mitte() {
    difference() {
        rotate([90, 0, 90]) linear_extrude(mitte_b) difference() {
            polygon([[F[0] + 6, 0], [hinten, 0], B - mitte_tief * n, F + 6 * t - mitte_tief * n]);
            aussparung();
        }
        for (y = [steg_vorn, steg_hinten])
            translate([-1, y - steg_b / 2 - luft, -0.01]) cube([mitte_b + 2, steg_b + 2 * luft, steg_h + luft + 0.01]);
        fuss_mulden(mitte_b);
    }
}

module steg() {
    translate([zapfen, -steg_b / 2, 0]) cube([innen, steg_b, steg_h]);
    linear_extrude(steg_h) {
        translate([zapfen, 0]) mirror([1, 0]) zapfen_form();
        translate([zapfen + innen, 0]) zapfen_form();
    }
}

// Passprobe: 15 mm aus der Mitte der linken Schiene – Kanal mit Wand, Lippe und Auflage
module passprobe() {
    intersection() {
        halter();
        translate([0, F[0], F[1]]) rotate([a, 0, 0]) translate([-1, 60, -6]) cube([breite + 2, 15, wand_h + 7]);
    }
}

// Druckausrichtung: Schienen und Mittelstütze auf der Seite (Wand unten), Stege flach
module druck_links()  { translate([0, 0, breite]) rotate([0, -90, 0]) translate([-breite, 0, 0]) halter(); }
module druck_rechts() { mirror([1, 0, 0]) druck_links(); }
module druck_mitte()  { translate([0, 0, mitte_b]) rotate([0, -90, 0]) translate([-mitte_b, 0, 0]) mitte(); }
module druck_steg()   { translate([0, steg_b / 2, 0]) steg(); }
module druck_probe()  { translate([0, 0, breite]) rotate([0, -90, 0]) translate([-breite, 0, 0]) passprobe(); }

// Höhe eines liegenden Teils auf der Platte (Profilhöhe) – für die Anordnung
profil_h = (B + wand_h * n)[1];

if (teil == "links") druck_links();
if (teil == "rechts") druck_rechts();
if (teil == "mitte") druck_mitte();
if (teil == "steg") druck_steg();
if (teil == "passprobe") druck_probe();
// Eine Druckplatte für den U1 (270 × 270 mm): oben die beiden Schienen und die Mittelstütze, unten die zwei Stege
if (teil == "alles") {
    translate([-130, -82, 0]) {
        translate([profil_h + 1, 0, 0]) druck_links();
        translate([profil_h + 9, 0, 0]) druck_rechts();
        translate([2 * profil_h + 18 + 62, 0, 0]) druck_mitte();
    }
    for (i = [0, 1]) translate([-steg_l / 2, 80 + i * (steg_b + 6), 0]) druck_steg();
}
if (teil == "ansicht") {
    color("SlateGray") halter();
    color("SlateGray") translate([abstand, 0, 0]) mirror([1, 0, 0]) halter();
    color("DarkSlateGray") for (y = [steg_vorn, steg_hinten]) translate([breite - zapfen, y, 0]) steg();
    color("SlateGray") translate([abstand / 2 - mitte_b / 2, 0, 0]) mitte();
    // Gerät: Gehäuse und Regler (vereinfacht)
    color([0.12, 0.12, 0.13, 0.85]) translate([wand + luft_seite, F[0], F[1]]) rotate([a, 0, 0]) {
        cube([geraet_b, tiefe, koerper_h]);
        for (i = [0 : 7]) translate([75 + i * 25, tiefe - 14, koerper_h]) cylinder(d = 11, h = regler_h, $fn = 24);
    }
}
