"""Printables GraphQL (public, no account): search, model detail, download link – API.md 14.1/14.3 and 15.5. Queries
as in ModelSearch.swift (`PrintablesClient`) and the research requests."""
from __future__ import annotations

import json

from ..outbound import Outbound
from .common import PortalFailed, call_json, d, img, l_bool, l_int, l_str, lst
from .text import clean_line, html_to_text

NAME = "Printables"
MEDIA = "https://media.printables.com/"
ORDERING = {"relevance": "best_match", "popular": "popular", "newest": "latest", "rating": "rating"}
PRINTABLE = ("stl", "3mf", "obj")

SEARCH = """query Search($q: String!, $limit: Int, $offset: Int) {
  searchPrints2(query: $q, limit: $limit, offset: $offset, ordering: %s) {
    items { id name slug price premium likesCount downloadCount image { filePath } user { publicUsername } }
  }
}"""
DETAIL = """query Detail($id: ID!) { print(id: $id) { id name slug summary description price premium
  license { name abbreviation } user { publicUsername } images { filePath } likesCount downloadCount
  stls { id name fileSize } gcodes { id name fileSize } } }"""
LINK = """mutation Link($id: ID!, $printId: ID!) {
  getDownloadLink(id: $id, printId: $printId, fileType: %s, source: model_detail) { ok errors { field messages } output { link ttl } }
}"""


def page_url(pid: str, slug: str | None) -> str:
    return f"https://www.printables.com/model/{pid}-{slug or ''}".rstrip("-")


def media(path: str | None) -> str | None:
    if not path or not isinstance(path, str) or path.startswith(("http:", "https:", "/")) or ".." in path:
        return None
    return MEDIA + path


async def _post(ob: Outbound, query: str, variables: dict) -> dict:
    data = await call_json(ob, NAME, "POST", f"{ob.base('printables')}/graphql/",
                           json_body={"query": query, "variables": variables},
                           headers={"Accept": "application/json"}, timeout=15)
    if not isinstance(data, dict) or not isinstance(data.get("data"), dict):
        raise PortalFailed(f"{NAME} antwortet nicht wie erwartet (HTTP 200).")
    return data["data"]


def parse_search(data: dict) -> tuple[list[dict], int]:
    items = lst(d(data.get("searchPrints2")).get("items"))
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        pid, name = l_str(item.get("id")), clean_line(l_str(item.get("name")), 200)
        if not pid or not name or not pid.isdigit():
            continue
        if item.get("price") is not None or l_bool(item.get("premium")):
            continue  # free models only
        out.append({"source": "printables", "id": pid, "title": name,
                    "author": clean_line(l_str(d(item.get("user")).get("publicUsername")), 80),
                    "image": img(media(l_str(d(item.get("image")).get("filePath"))), 400),
                    "likes": l_int(item.get("likesCount")), "downloads": l_int(item.get("downloadCount")),
                    "pageUrl": page_url(pid, l_str(item.get("slug")))})
    return out, len(items)


async def search(ob: Outbound, q: str, order: str, page: int, limit: int) -> tuple[list[dict], bool]:
    ordering = ORDERING.get(order, "best_match")
    if not q and ordering == "best_match":
        ordering = "popular"
    data = await _post(ob, SEARCH % ordering, {"q": q, "limit": limit, "offset": page * limit})
    results, raw = parse_search(data)
    return results, raw >= limit


def _ext(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def parse_detail(data: dict) -> dict | None:
    p = d(data.get("print"))
    pid = l_str(p.get("id"))
    if not pid or not pid.isdigit():
        return None
    files, other = [], []
    for f in lst(p.get("stls")):
        if not isinstance(f, dict) or not (fid := l_str(f.get("id"))) or not (name := clean_line(l_str(f.get("name")), 200)):
            continue
        ext = _ext(name)
        entry = {"id": fid, "name": name, "size": l_int(f.get("fileSize")), "format": ext or "?", "fileType": "stl",
                 "printable": ext in PRINTABLE}
        (files if entry["printable"] else other).append(entry)
    for f in lst(p.get("gcodes")):
        if not isinstance(f, dict) or not (fid := l_str(f.get("id"))) or not (name := clean_line(l_str(f.get("name")), 200)):
            continue
        files.append({"id": fid, "name": name, "size": l_int(f.get("fileSize")), "format": "gcode", "fileType": "gcode",
                      "printable": True})
    images = [media(l_str(i.get("filePath"))) for i in lst(p.get("images")) if isinstance(i, dict)]
    images = [i for i in images if i][:12]
    lic = d(p.get("license"))
    paid = p.get("price") is not None or l_bool(p.get("premium")) is True
    return {
        "source": "printables", "id": pid, "title": clean_line(l_str(p.get("name")), 200) or f"Modell {pid}",
        "author": clean_line(l_str(d(p.get("user")).get("publicUsername")), 80),
        "license": {"name": clean_line(l_str(lic.get("name")), 120), "text": None} if lic else None,
        "description": html_to_text(l_str(p.get("description"))) or html_to_text(l_str(p.get("summary"))),
        "images": [img(i, 800) for i in images], "likes": l_int(p.get("likesCount")),
        "downloads": l_int(p.get("downloadCount")), "pageUrl": page_url(pid, l_str(p.get("slug"))),
        "paid": paid, "note": "Kostenpflichtig – nur auf Printables erhältlich." if paid else None,
        "profiles": [], "files": [] if paid else files + other,
        "_cover": images[0] if images else None,
        "_license": clean_line(l_str(lic.get("abbreviation")) or l_str(lic.get("name")), 120),
    }


async def detail(ob: Outbound, model_id: str) -> dict:
    model = parse_detail(await _post(ob, DETAIL, {"id": model_id}))
    if model is None:
        raise PortalFailed(f"{NAME} antwortet nicht wie erwartet (HTTP 200).")
    return model


async def download_link(ob: Outbound, file_id: str, model_id: str, file_type: str) -> str:
    data = await _post(ob, LINK % ("gcode" if file_type == "gcode" else "stl"), {"id": file_id, "printId": model_id})
    answer = d(data.get("getDownloadLink"))
    out = d(answer.get("output"))
    link = l_str(out.get("link"))
    if not link:
        # Since December 2026 Printables hands out download links only after a browser check (Cloudflare Turnstile),
        # which MakerSlice must not and cannot answer – say what to do instead of a bare "no link".
        if "turnstile" in json.dumps(answer.get("errors") or []).lower():
            raise PortalFailed(f"{NAME} gibt Dateien nur noch nach einer Prüfung im Browser heraus. Bitte die Datei "
                               f"auf printables.com selbst herunterladen und hier in der Bibliothek hochladen.")
        raise PortalFailed(f"{NAME} hat keinen Download-Link geliefert.")
    return link
