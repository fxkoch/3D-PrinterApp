"""HTML descriptions of the portals as plain text (API.md 14.2): tags removed, paragraphs/headings/line breaks as new
lines, list items as "• ", entities resolved, blank lines merged, at most 6000 characters. The page only shows text."""
from __future__ import annotations

import re
from html.parser import HTMLParser

BLOCK = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "tr", "table", "blockquote", "pre", "hr",
         "section", "article", "figure"}
SKIP = {"script", "style", "iframe", "noscript", "svg", "template"}
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in SKIP:
            self.skip += 1
        elif tag == "br":
            self.out.append("\n")
        elif tag in BLOCK:
            self.out.append("\n")
            if tag == "li":
                self.out.append("• ")

    def handle_startendtag(self, tag: str, attrs) -> None:
        if tag in ("br", "hr"):
            self.out.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in BLOCK:
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.out.append(data)


def html_to_text(html: str | None, limit: int = 6000) -> str | None:
    if not html or not isinstance(html, str):
        return None
    p = _Text()
    try:
        p.feed(html[:400_000])
        p.close()
    except Exception:  # noqa: BLE001 – broken HTML: fall back to stripping tags
        p.out = [re.sub(r"<[^>]*>", " ", html[:400_000])]
    text = CONTROL.sub("", "".join(p.out).replace("\xa0", " ").replace("\r", ""))
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    out: list[str] = []
    for line in lines:
        if not line and (not out or not out[-1]):
            continue
        out.append(line)
    text = "\n".join(out).strip()
    if len(text) > limit:
        cut = text[:limit].rsplit(" ", 1)[0].rstrip()
        text = cut + " …"
    return text or None


def clean_line(s, limit: int) -> str | None:
    """One line of text from the portals (titles, names): control characters out, trimmed, shortened."""
    if not isinstance(s, str):
        return None
    s = re.sub(r"\s+", " ", CONTROL.sub("", s)).strip()
    return s[:limit] or None
