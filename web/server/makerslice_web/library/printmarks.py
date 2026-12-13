"""„Bereits gedruckt“ in der Bibliothek (API.md 15.1): die Druckaufträge der Drucker (Moonraker-Verlauf) gegen die
G-Codes der Bibliothek – gleicher Dateiname und dieselbe Slicer-Zeitschätzung = diese Fassung. Gleicher Name mit
anderer Schätzung = eine frühere Fassung (neu geslict unter gleichem Namen). Modelle zeigen, was aus ihnen gedruckt
wurde (G-Codes mit parentId)."""
from __future__ import annotations


def _same_version(it: dict, job: dict) -> bool:
    est = (it.get("estimate") or {}).get("seconds")
    if est and job.get("estimate"):
        return abs(float(est) - float(job["estimate"])) <= 2
    return (job.get("start") or 0) >= (it.get("added") or 0) - 120      # nothing to compare: printed after it came


def marks(items: list[dict], jobs: list[dict]) -> dict[str, dict]:
    """{itemId: {state: done|printing|cancelled|older, at, count, printer}} – only items with something to say."""
    by_file: dict[str, list[dict]] = {}
    for j in jobs:
        by_file.setdefault(j["file"].rsplit("/", 1)[-1], []).append(j)
    out: dict[str, dict] = {}
    for it in items:
        if it.get("format") != "gcode" and it.get("kind") != "slicedProject":
            continue
        js = by_file.get(it.get("fileName") or "", [])
        same = [j for j in js if _same_version(it, j)]
        done = [j for j in same if j["status"] == "completed"]
        if any(j["status"] == "in_progress" for j in same):
            out[it["id"]] = {"state": "printing", "at": None, "count": len(done),
                             "printer": next(j["printer"] for j in same if j["status"] == "in_progress")}
        elif done:
            last = max(done, key=lambda j: j.get("end") or 0)
            out[it["id"]] = {"state": "done", "at": last.get("end"), "count": len(done), "printer": last["printer"]}
        elif any(j["status"] == "cancelled" for j in same):
            last = max((j for j in same if j["status"] == "cancelled"), key=lambda j: j.get("end") or 0)
            out[it["id"]] = {"state": "cancelled", "at": last.get("end"), "count": 0, "printer": last["printer"]}
        else:
            older = [j for j in js if j["status"] == "completed"]
            if older:
                last = max(older, key=lambda j: j.get("end") or 0)
                out[it["id"]] = {"state": "older", "at": last.get("end"), "count": 0, "printer": last["printer"]}
    # models: what was printed from them (their G-codes)
    for it in items:
        if it.get("format") == "gcode" or it["id"] in out:
            continue
        kids = [out[c["id"]] for c in items if c.get("parentId") == it["id"] and out.get(c["id"], {}).get("state") == "done"]
        if kids:
            last = max(kids, key=lambda m: m.get("at") or 0)
            out[it["id"]] = {"state": "child", "at": last["at"], "count": sum(k["count"] for k in kids), "printer": last["printer"]}
    return out
