"""MakerWorld search and model details without login (API.md 14.1/14.3), parsed leniently like MakerWorld.swift /
ModelSearch.swift. Downloads need a Bambu account (library/imports.py, bambu_account.py)."""
from __future__ import annotations

from urllib.parse import quote

from ..outbound import Outbound
from .common import PortalFailed, call_json, d, img, l_bool, l_float, l_int, l_str, l_url, lst
from .text import clean_line, html_to_text

NAME = "MakerWorld"
ORDER_BY = {"relevance": None, "popular": "downloadCount", "newest": "createTime", "rating": "likeCount"}
PAID_NOTE = "Kostenpflichtig – nur auf MakerWorld erhältlich."


def page_url(design_id) -> str:
    return f"https://makerworld.com/de/models/{design_id}"


def search_url(base: str, q: str, offset: int, limit: int, order: str) -> str:
    if not q:
        return f"{base}/api/v1/search-service/select/design/nav?navKey=Trending&offset={offset}&limit={limit}"
    url = f"{base}/api/v1/search-service/select/design2?keyword={quote(q, safe='')}&offset={offset}&limit={limit}"
    if ORDER_BY.get(order):
        url += f"&orderBy={ORDER_BY[order]}"
    return url


def find_design_list(o, depth: int = 0) -> list[dict] | None:
    if depth >= 6:
        return None
    if isinstance(o, list) and o and isinstance(o[0], dict):
        probe = d(o[0].get("design")) or o[0]
        if "title" in probe and ("id" in probe or "designId" in probe):
            return [x for x in o if isinstance(x, dict)]
    if isinstance(o, dict):
        for key in ("hits", "designs", "list", "items", "data", "result"):
            if key in o and (found := find_design_list(o[key], depth + 1)) is not None:
                return found
        for v in o.values():
            if isinstance(v, (dict, list)) and (found := find_design_list(v, depth + 1)) is not None:
                return found
    return None


def parse_search(root, order: str) -> tuple[list[dict], int]:
    """(free results, size of the raw page)."""
    items = find_design_list(root) or []
    out = []
    for item in items:
        design = d(item.get("design")) or item
        did = l_int(design.get("id")) or l_int(design.get("designId"))
        title = clean_line(l_str(design.get("title")), 200)
        if did is None or not title:
            continue
        if l_bool(design.get("is_point_redeemable")) or l_bool(design.get("isPointRedeemable")) \
                or l_bool(design.get("nsfw")):
            continue
        creator = d(design.get("designCreator")) or d(design.get("creator"))
        cover = l_url(design.get("cover")) or l_url(design.get("coverUrl"))
        out.append({"source": "makerWorld", "id": str(did), "title": title,
                    "author": clean_line(l_str(creator.get("name")), 80),
                    "image": img(cover, 400), "likes": l_int(design.get("likeCount")),
                    "downloads": l_int(design.get("downloadCount")), "pageUrl": page_url(did),
                    "_created": l_str(design.get("createTime")) or ""})
    if order == "newest":
        # orderBy=createTime has no effect upstream (API.md 14.1): sort the page ourselves.
        out.sort(key=lambda r: r["_created"], reverse=True)
    for r in out:
        r.pop("_created", None)
    return out, len(items)


async def search(ob: Outbound, q: str, order: str, page: int, limit: int) -> tuple[list[dict], bool]:
    url = search_url(ob.base("makerworld"), q, page * limit, limit, order)
    data = await call_json(ob, NAME, "GET", url, headers={"Accept": "application/json"}, timeout=15)
    results, raw = parse_search(data, order)
    return results, raw >= limit


def _find_design(root, depth: int = 0) -> dict | None:
    if not isinstance(root, dict) or depth > 3:
        return None
    if "instances" not in root:
        for key in ("design", "data", "result"):
            if (found := _find_design(root.get(key), depth + 1)) is not None:
                return found
    return root if l_int(root.get("id")) is not None else None


def parse_design(root) -> dict | None:
    """ModelDetail (API.md 14.2) plus private `_…` fields for the import (raw cover, profile sizes)."""
    dd = _find_design(root)
    if dd is None:
        return None
    did = l_int(dd["id"])
    title = clean_line(l_str(dd.get("title")), 200) or f"Modell {did}"
    creator = d(dd.get("designCreator")) or d(dd.get("creator"))
    author = clean_line(l_str(creator.get("name")) or l_str(creator.get("nickname")), 80)
    lic_info = d(dd.get("licenseDescriptionInfo"))
    license_name = clean_line(l_str(dd.get("license")) or l_str(lic_info.get("title")), 120)
    license_text = html_to_text(l_str(lic_info.get("content")), 1500)
    cover = l_url(dd.get("coverUrl")) or l_url(dd.get("cover"))
    pictures = [l_url(p.get("url")) for p in lst(d(dd.get("designExtension")).get("design_pictures")) if isinstance(p, dict)]
    pictures = [p for p in pictures if p][:12] or ([cover] if cover else [])
    paid = l_bool(d(dd.get("paidSetting")).get("isPaid")) is True
    profiles = []
    for inst in lst(dd.get("instances")):
        if not isinstance(inst, dict) or (iid := l_int(inst.get("id"))) is None:
            continue
        info = d(d(inst.get("extention")).get("modelInfo"))
        materials = []
        for f in lst(inst.get("instanceFilaments")):
            if isinstance(f, dict):
                m = " ".join(x for x in (l_str(f.get("type")), l_str(f.get("color"))) if x)
                if m:
                    materials.append(m[:40])
        plates = l_int(inst.get("plateCnt"))
        if plates is None and isinstance(info.get("plates"), list):
            plates = len(info["plates"])
        printer = (l_str(d(info.get("compatibility")).get("devProductName")) or l_str(inst.get("printerName"))
                   or l_str(info.get("printerName")))
        profiles.append({
            "id": str(iid), "title": clean_line(l_str(inst.get("title")), 200) or f"Profil {iid}",
            "isDefault": l_bool(inst.get("isDefault")) is True, "image": img(l_url(inst.get("cover")), 200),
            "seconds": l_int(inst.get("prediction")), "plates": plates, "grams": l_float(inst.get("weight")),
            "materials": materials[:8], "printerName": clean_line(printer, 60),
            "size": l_int(d(info.get("f3mf")).get("size")), "needAms": l_bool(inst.get("needAms")) is True,
        })
    return {
        "source": "makerWorld", "id": str(did), "title": title, "author": author,
        "license": {"name": license_name, "text": license_text} if (license_name or license_text) else None,
        "description": html_to_text(l_str(dd.get("summary"))),
        "images": [img(p, 800) for p in pictures], "likes": l_int(dd.get("likeCount")),
        "downloads": l_int(dd.get("downloadCount")), "pageUrl": page_url(did), "paid": paid,
        "note": PAID_NOTE if paid else None, "profiles": [] if paid else profiles, "files": [],
        "_cover": cover, "_license": license_name,
    }


async def detail(ob: Outbound, design_id: str) -> dict:
    url = f"{ob.base('makerworld')}/api/v1/design-service/design/{design_id}"
    data = await call_json(ob, NAME, "GET", url, headers={"Accept": "application/json"}, timeout=15)
    model = parse_design(data)
    if model is None:
        raise PortalFailed(f"{NAME} antwortet nicht wie erwartet (HTTP 200).")
    return model
