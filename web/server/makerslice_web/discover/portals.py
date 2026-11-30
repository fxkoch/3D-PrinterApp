"""The portal list of the app (App/MakerSlice/Model/Portals.swift), grouped – API.md 14.5."""
from __future__ import annotations

GROUPS = [("maker", "Von den Druckerherstellern"), ("popular", "Beliebt"), ("more", "Weitere Quellen")]

# (name, url, SF symbol, group, note, printer model)
PORTALS = [
    ("Anycubic Maker Online", "https://www.makeronline.com/en/", "a.circle", "maker",
     "Die Modellbibliothek von Anycubic (auch in Slicer Next eingebaut). Kostenlose Modelle, passend für den Kobra S1.", "kobraS1"),
    ("Snapmaker Modelle", "https://models.snapmaker.com", "s.circle", "maker",
     "Die Modellbibliothek von Snapmaker (auch in Snapmaker Orca und der Snapmaker-App): druckfertige, oft mehrfarbige "
     "Modelle für den U1.", "snapmakerU1"),
    ("Creality Cloud", "https://www.crealitycloud.com/", "cloud", "maker", "Modellbibliothek von Creality.", None),
    ("MakerWorld", "https://makerworld.com/de", "cube.transparent", "popular",
     "Bambu Lab – 3MF mit Druckprofilen, viele Mehrfarb-Modelle. Anmeldung nötig für den Download.", None),
    ("Printables", "https://www.printables.com/", "printer", "popular", "Prusa – große Community, Downloads ohne Konto.", None),
    ("Thingiverse", "https://www.thingiverse.com/", "wrench.and.screwdriver", "popular",
     "Der Klassiker. Für Downloads ist ein Konto nötig.", None),
    ("Thangs", "https://thangs.com/", "magnifyingglass", "popular", "Durchsucht viele Portale gleichzeitig.", None),
    ("MyMiniFactory", "https://www.myminifactory.com/", "figure.stand", "popular",
     "Geprüfte, druckbare Modelle, viele Miniaturen.", None),
    ("Cults3D", "https://cults3d.com/de", "sparkles", "popular",
     "Design und Kunst; viele Modelle kostenpflichtig, es gibt auch Gratis-Modelle.", None),
    ("Yeggi", "https://www.yeggi.com/", "text.magnifyingglass", "more",
     "Meta-Suche über viele Portale (verlinkt auf die Quellen).", None),
    ("STLFinder", "https://www.stlfinder.com/", "doc.text.magnifyingglass", "more",
     "Suchmaschine für STL-Dateien aus vielen Portalen.", None),
    ("GrabCAD", "https://grabcad.com/library", "gearshape.2", "more", "Technische Bauteile von Ingenieuren. Konto nötig.", None),
    ("Pinshape", "https://www.pinshape.com/", "pin", "more", "Community für Design und Funktionsteile.", None),
    ("CGTrader (gratis)", "https://www.cgtrader.com/free-3d-print-models", "square.stack.3d.up", "more",
     "Gratis-Druckmodelle von CGTrader.", None),
    ("NIH 3D", "https://3d.nih.gov/", "cross.case", "more", "Wissenschaft und Medizin, kostenlos vom US-Gesundheitsinstitut.", None),
    ("Smithsonian 3D", "https://3d.si.edu/", "building.columns", "more", "Museumsstücke als 3D-Scans, frei nutzbar.", None),
    ("Sketchfab", "https://sketchfab.com/features/free-3d-models", "rotate.3d", "more",
     "Freie 3D-Modelle (Download je nach Lizenz).", None),
    ("Instructables", "https://www.instructables.com/3D-Printing/", "lightbulb", "more",
     "Bauanleitungen mit druckbaren Dateien.", None),
]


def grouped() -> list[dict]:
    return [{"id": gid, "title": title,
             "items": [{"name": n, "url": u, "icon": icon, "forModel": model, "note": note}
                       for (n, u, icon, g, note, model) in PORTALS if g == gid]}
            for gid, title in GROUPS]
