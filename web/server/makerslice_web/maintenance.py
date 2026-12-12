"""Wear and maintenance per printer: filament through each nozzle (abrasive glow / CF / GF counted apart), prints since
the plate was cleaned, days since the Z lead screws were greased. Fed at the end of every print (hub.take_spools);
"Erledigt" on the page starts a counter again. maintenance.json in the state directory."""
from __future__ import annotations

import contextlib
import json
import time
from pathlib import Path

ABRASIVE = ("GLOW", "CF", "GF", "MARBLE")
# Grams of abrasive filament after which a nozzle should be looked at: stainless/brass wears quickly (glow lettering
# came out thinner after a few hundred grams), hardened steel lasts many kilograms.
ABRASIVE_LIMIT = {"hardened": 3000.0, "normal": 250.0}
CLEAN_EVERY = 8          # prints – PEI with a thin glue film: wash, fresh film
LUBE_DAYS = 90           # Z lead screws (community advice for the U1: quarterly)
DAY = 86400.0


def is_abrasive(material: str | None) -> bool:
    t = (material or "").upper()
    return any(k in t for k in ABRASIVE)


class Maintenance:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: dict[str, dict] = {}
        with contextlib.suppress(OSError, ValueError):
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self.data = {k: v for k, v in raw.items() if isinstance(v, dict)}

    def _save(self) -> None:
        with contextlib.suppress(OSError):
            tmp = self.path.with_name(".maintenance.json.tmp")
            tmp.write_text(json.dumps(self.data))
            tmp.replace(self.path)

    def _printer(self, pid: str) -> dict:
        p = self.data.setdefault(pid, {})
        p.setdefault("heads", {})
        p.setdefault("prints", 0)
        p.setdefault("lubed", time.time())        # start counting from the first use
        return p

    def add_print(self, pid: str, grams: list[float], materials: list[str | None]) -> None:
        p = self._printer(pid)
        p["prints"] += 1
        for h, g in enumerate(grams[:4]):
            if g <= 0:
                continue
            head = p["heads"].setdefault(str(h), {"grams": 0.0, "abrasive": 0.0, "since": time.time()})
            head["grams"] = round(head["grams"] + g, 1)
            if is_abrasive(materials[h] if h < len(materials) else None):
                head["abrasive"] = round(head["abrasive"] + g, 1)
        self._save()

    def done(self, pid: str, what: str, head: int | None = None) -> None:
        p = self._printer(pid)
        if what == "nozzle" and head is not None:
            p["heads"][str(head)] = {"grams": 0.0, "abrasive": 0.0, "since": time.time()}
        elif what == "clean":
            p["prints"] = 0
        elif what == "lube":
            p["lubed"] = time.time()
        self._save()

    def items(self, pid: str, hardened: list[int] | None = None) -> list[dict]:
        """[{id, title, detail, due, what, head?}] for the page – due ones first."""
        p = self.data.get(pid)
        if not p:
            return []
        out = []
        for h in range(4):
            head = p.get("heads", {}).get(str(h))
            if not head or head["grams"] <= 0:
                continue
            hard = h in (hardened or [])
            limit = ABRASIVE_LIMIT["hardened" if hard else "normal"]
            due = head["abrasive"] >= limit
            detail = f"{head['grams'] / 1000:.2f} kg seit dem Zurücksetzen"
            if head["abrasive"] > 0:
                detail += f", davon {round(head['abrasive'])} g abrasiv (Glow/CF) – {'gehärtete' if hard else 'normale'} Düse"
            if due:
                detail += ". Düse prüfen: Austritt rund und scharf? Sonst tauschen." if hard else \
                    ". Normale Düsen nutzen sich mit Glow/CF schnell ab – prüfen oder gehärtete Düse einsetzen."
            out.append({"id": f"nozzle{h}", "title": f"Düse Kopf {h + 1}", "detail": detail, "due": due,
                        "what": "nozzle", "head": h})
        prints = p.get("prints", 0)
        out.append({"id": "clean", "title": "Druckplatte", "due": prints >= CLEAN_EVERY, "what": "clean",
                    "detail": f"{prints} Drucke seit dem letzten Reinigen" + (
                        " – mit Spülmittel waschen, trocknen, dünn Klebestift (glatte PEI bei PETG)." if prints >= CLEAN_EVERY else ".")})
        days = int((time.time() - p.get("lubed", time.time())) / DAY)
        out.append({"id": "lube", "title": "Z-Spindeln schmieren", "due": days >= LUBE_DAYS, "what": "lube",
                    "detail": f"vor {days} Tagen" + (" – ein Tropfen Spindelfett je Spindel, Z einmal ganz hoch und runter fahren."
                                                    if days >= LUBE_DAYS else f" (alle {LUBE_DAYS} Tage).")})
        return sorted(out, key=lambda x: not x["due"])
