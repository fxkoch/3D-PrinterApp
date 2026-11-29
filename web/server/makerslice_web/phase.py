"""PrintPhase and PrintRecovery (ports of PrinterKit/PrintPhase.swift and PrintRecovery.swift, texts verbatim)."""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .status import Heater, PrinterStatus

STEPS = ["preparing", "heating", "printing", "finishing", "done"]


def _r(x: float) -> int:
    """Swift's .rounded() (half away from zero) – Python's round() rounds half to even."""
    return int(x + 0.5) if x >= 0 else -int(-x + 0.5)


def _phase(step: str | None, title: str, detail: str | None) -> dict:
    return {"step": step, "stepIndex": STEPS.index(step) if step else None, "title": title, "detail": detail}


def phase(s: PrinterStatus) -> dict:
    def temp(h: Heater) -> str:
        return f"{_r(h.temperature)}/{_r(h.target)} °C"

    active = None
    if s.activeTool is not None and 0 <= s.activeTool < len(s.tools):
        active = s.tools[s.activeTool]
    elif s.tools:
        active = max(s.tools, key=lambda h: h.target)
    if s.state == "standby":
        return _phase(None, "Bereit", None)
    if s.state == "unknown":
        return _phase(None, "Status unbekannt", None)
    if s.state == "complete":
        return _phase("done", "Druck fertig", s.fileName)
    if s.state == "cancelled":
        return _phase(None, "Abgebrochen", s.stateMessage)
    if s.state == "error":
        return _phase(None, "Fehler", s.stateMessage)
    if s.state == "paused":
        layer = f"bei Schicht {s.currentLayer} von {s.totalLayers}" if s.currentLayer is not None and s.totalLayers is not None else None
        return _phase("printing", "Pausiert", layer)
    # printing
    nozzle_heating = active is not None and active.target > 0 and active.temperature < active.target - 5
    bed_heating = s.bed.target > 0 and s.bed.temperature < s.bed.target - 3
    started = (s.currentLayer or 0) > 0 or s.progress > 0.003
    if (nozzle_heating or bed_heating) and not started:
        parts = []
        if s.bed.target > 0:
            parts.append(f"Bett {temp(s.bed)}")
        if active is not None and active.target > 0:
            parts.append(f"Düse {temp(active)}")
        return _phase("heating", "Heizt auf", " · ".join(parts))
    if not started:
        return _phase("preparing", "Bereitet vor", "Kalibrieren, Leveln und erste Linien")
    if s.progress >= 0.995:
        return _phase("finishing", "Schließt den Druck ab", None)
    title = "Druckt"
    if s.currentLayer is not None and s.totalLayers:
        title = f"Druckt Schicht {s.currentLayer} von {s.totalLayers}"
    return _phase("printing", title, f"{_r(s.progress * 100)} %")


# --- PrintRecovery -------------------------------------------------------------------------------------------------

def cause_of(message: str | None) -> str:
    m = (message or "").lower()

    def has(words: list[str]) -> bool:
        return any(w in m for w in words)
    if has(["runaway", "heater", "mintemp", "maxtemp", "thermistor", "temperature", "temperatur", "heizer"]):
        return "heater"
    if has(["zermahl", "widerstand", "resistance", "grinding", "unterextrusion", "under-extrusion", "underextrusion",
            "coil-delta"]):
        return "grinding"
    if has(["runout", "run out", "out of filament", "no filament", "filament sensor", "filament", "material", "feed",
            "ausgegangen", "leer", "retract", "rückgang", "rueckgang", "abnormal", "slip"]):
        return "filamentOut"
    if has(["clog", "jam", "extru", "blocked", "verstopf", "grind", "skip"]):
        return "clog"
    if has(["detach", "adhesion", "spaghetti", "first layer", "lift", "warp", "haftung", "gelöst"]):
        return "adhesion"
    if has(["power", "strom", "outage"]):
        return "power"
    if has(["user", "benutzer", "pause"]):
        return "userPause"
    return "unknown"


def recovery(s: PrinterStatus) -> dict | None:
    if s.state not in ("paused", "error") or s.isIdle:
        return None
    percent = _r(s.progress * 100)
    layer = f"Schicht {s.currentLayer} von {s.totalLayers}" if s.currentLayer is not None and s.totalLayers is not None else None
    cause = cause_of(s.stateMessage)
    heaters_off = bool(s.tools) and all(t.target <= 0 for t in s.tools) and s.bed.target <= 0
    nozzle_cold = heaters_off and max((t.temperature for t in s.tools), default=0) < 60
    reasons = [f"Der Druck steht bei {layer} ({percent} %)." if layer else f"Der Druck steht bei {percent} %."]
    if s.stateMessage:
        reasons.append(f"Meldung des Druckers: „{s.stateMessage}“")
    speed = s.speedPercent if s.speedPercent is not None else 100
    too_fast = speed > 150
    speed_step = f"Tempo steht auf {int(speed)} %: zuerst auf 100 % stellen (Live-Ansicht → Tempo)."
    if too_fast:
        reasons.append(f"Der Drucker läuft mit {int(speed)} % Tempo. So schnell kann kein Extruder fördern.")

    def result(verdict: str, title: str, steps: list[str]) -> dict:
        if too_fast and speed_step not in steps:
            steps = [speed_step, *steps]
        return {"verdict": verdict, "title": title, "reasons": list(reasons), "steps": steps}

    if cause == "heater":
        reasons.append("Ein Heizungsfehler kann ein Sicherheitsproblem sein.")
        return result("discard", "Abbrechen und Heizung prüfen",
                      ["Drucker ausschalten und abkühlen lassen.", "Temperatursensor und Stecker an Düse und Bett prüfen.",
                       "Erst nach dem Test neu starten."])
    if cause == "adhesion":
        reasons.append("Ein vom Bett gelöstes Teil wird beim Weiterdrucken nicht besser.")
        return result("discard", "Verwerfen und neu drucken",
                      ["Abbrechen, Bett reinigen (Isopropanol).", "Neu starten, ggf. mit Brim oder anderer Druckplatte."])
    if nozzle_cold and s.progress > 0.02:
        reasons.append("Düse und Bett sind schon kalt: das Teil ist abgekühlt, die nächste Schicht haftet schlecht.")
        if s.progress >= 0.85:
            return result("checkFirst", "Teil prüfen, dann entscheiden",
                          ["Ist das Teil noch fest auf dem Bett und unverzogen?",
                           "Wenn ja: Bett und Düse aufheizen, dann Fortsetzen – eine sichtbare Naht bleibt.",
                           f"Sonst abbrechen; bei {percent} % ist das Teil eventuell schon brauchbar."])
        return result("discard", "Besser neu drucken",
                      ["Abbrechen und das Teil neu starten – ein kaltes Teil hält an der Naht meist nicht."])
    if s.progress < 0.05:
        reasons.append("Erst wenig gedruckt – Neustart kostet kaum Zeit und Filament.")
        return result("discard", "Abbrechen und neu starten", ["Ursache beheben (Filament, Düse, Haftung).", "Druck neu starten."])
    if cause == "grinding":
        reasons.append("Das Filament ist noch da, kommt aber nicht durch: Die Stelle ist zu dünn gedruckt. Weiterdrucken "
                       "geht, wenn die Ursache behoben ist.")
        return result("checkFirst", "Ursache beheben, Teil prüfen",
                      ["Spule prüfen: läuft sie frei, kein Knoten, nichts verklemmt im ACE.",
                       "Schlauch zum Druckkopf auf Knicke prüfen.",
                       "Düse prüfen: kommt beim Extrudieren ein gleichmäßiger Faden? Sonst Kaltzug (Cold Pull).",
                       "Fehlen mehrere Schichten am Teil, lieber abbrechen. Sonst „Fortsetzen“; die dünne Stelle bleibt sichtbar."])
    if cause == "filamentOut":
        msg = (s.stateMessage or "").lower()
        retract = any(w in msg for w in ["retract", "rückgang", "rueckgang", "abnormal", "slip"])
        reasons.append(
            "Das Filament wurde unerwartet zurückgezogen oder rutscht – meist ein verheddertes oder klemmendes Filament, ein "
            "geknickter Schlauch oder ein zu glattes Filamentende. Das lässt sich beheben, das Teil bleibt warm und fest."
            if retract else "Filament leer oder nicht nachgeführt: lässt sich beheben, das Teil bleibt warm und fest.")
        return result("resume", "Fortsetzen ist sinnvoll",
                      ["Neues Filament desselben Typs einlegen (am ACE/Wechsler den Slot prüfen).",
                       "Prüfen, dass es bis zur Düse läuft und sauber extrudiert.", "Dann „Fortsetzen“."])
    if cause == "clog":
        if s.progress > 0.6:
            reasons.append("Schon weit fortgeschritten, ein Düsenproblem lässt sich oft beheben.")
            return result("checkFirst", "Düse reinigen, Teil prüfen",
                          ["Abgesetzte Lücken im Teil ansehen: fehlen mehrere Schichten, abbrechen.",
                           "Düse reinigen (Cold Pull) oder wechseln.", "Dann „Fortsetzen“; Fehlstelle bleibt sichtbar."])
        reasons.append("Bei verstopfter Düse fehlen meist schon Schichten – das Teil ist geschwächt.")
        return result("discard", "Düse reparieren, dann neu drucken",
                      ["Abbrechen.", "Düse reinigen (Cold Pull) oder wechseln.", "Druck neu starten."])
    if cause == "power":
        return result("checkFirst", "Teil prüfen, dann entscheiden",
                      ["Teil auf dem Bett prüfen (fest, nicht verschoben).",
                       "Aufheizen lassen und Fortsetzen nur, wenn alles sitzt."])
    if s.state == "error":
        reasons.append("Die Ursache ist nicht eindeutig.")
        return result("checkFirst", "Erst Ursache klären",
                      ["Am Drucker die Fehlermeldung lesen.", "Teil und Filament prüfen.",
                       "Nur fortsetzen, wenn der Fehler behoben ist."])
    return result("resume", "Fortsetzen ist unkritisch",
                  ["Bei einer kurzen Pause reicht „Fortsetzen“.", "Bei langer Pause vorher Düse aufheizen und Tropfen entfernen."])
