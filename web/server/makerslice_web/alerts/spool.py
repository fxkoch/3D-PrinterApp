"""Hand-over to netzpi's Telegram bot through its spool folder (API.md 18.3 – the Pi owner's interface).

/var/spool/netzpi-meldungen is root-owned with mode 1733: the service can create files but not list the folder, and it
never tries to. Per message: optional picture <name>.jpg (written completely, fsync, rename) BEFORE <name>.json
(UTF-8, ≤ 16 KB, validated first – netzpi silently deletes invalid files). No Telegram code here."""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import time
from pathlib import Path

log = logging.getLogger("makerslice.spool")

NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
MAX_JSON = 16 * 1024
MAX_PICTURE = 1024 * 1024
LEVELS = ("alarm", "warnung", "info")
CONTROL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f]")


class InvalidMessage(ValueError):
    pass


def clean(text, limit: int) -> str:
    """Plain text: control characters except \\n removed, at most `limit` characters."""
    return CONTROL.sub("", str(text or "")).strip()[:limit]


def new_name(now: float | None = None) -> str:
    return f"makerslice-{int(now if now is not None else time.time())}-{secrets.token_hex(4)}"


SOURCES = ("makerslice", "makerslice-zugang")   # own source for guest access: logins must not eat the print-alarm quota


def build_message(*, stufe: str, art: str, drucker: str | None, titel: str, text: str, zeit: float,
                  bild: str | None, name: str, quelle: str = "makerslice") -> bytes:
    """The validated JSON bytes; raises InvalidMessage when netzpi would reject it."""
    if not NAME_RE.match(name):
        raise InvalidMessage("name")
    if stufe not in LEVELS:
        raise InvalidMessage("stufe")
    if quelle not in SOURCES:
        raise InvalidMessage("quelle")
    msg = {"v": 1, "quelle": quelle, "stufe": stufe, "art": clean(art, 40) or "info",
           "titel": clean(titel, 120).replace("\n", " "), "text": clean(text, 1500), "zeit": int(zeit)}
    if drucker:
        msg["drucker"] = clean(drucker, 60).replace("\n", " ")
    if not msg["titel"]:
        raise InvalidMessage("titel")
    if bild is not None:
        if bild != f"{name}.jpg":
            raise InvalidMessage("bild")
        msg["bild"] = bild
    data = json.dumps(msg, ensure_ascii=False).encode("utf-8")
    while len(data) > MAX_JSON and msg["text"]:
        msg["text"] = msg["text"][: len(msg["text"]) // 2]
        data = json.dumps(msg, ensure_ascii=False).encode("utf-8")
    if len(data) > MAX_JSON:
        raise InvalidMessage("size")
    return data


def _write(path: Path, data: bytes) -> None:
    """<path>.tmp, fsync, rename – the reader only ever sees complete files."""
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class Spool:
    def __init__(self, folder: Path) -> None:
        self.folder = folder

    @property
    def available(self) -> bool:
        try:
            return self.folder.is_dir() and os.access(self.folder, os.W_OK | os.X_OK)
        except OSError:
            return False

    def deliver(self, *, stufe: str, art: str, drucker: str | None, titel: str, text: str,
                picture: bytes | None = None, now: float | None = None, quelle: str = "makerslice") -> str:
        """Writes picture (if any, ≤ 1 MB JPEG) and message; returns the name. Blocking – run in a worker thread."""
        now = time.time() if now is None else now
        name = new_name(now)
        bild = None
        if picture is not None and picture[:2] == b"\xff\xd8" and len(picture) <= MAX_PICTURE:
            bild = f"{name}.jpg"
        data = build_message(stufe=stufe, art=art, drucker=drucker, titel=titel, text=text, zeit=now, bild=bild,
                             name=name, quelle=quelle)
        if bild is not None:
            try:
                _write(self.folder / bild, picture)
            except OSError as e:
                log.warning("Bild für netzpi nicht geschrieben (%s) – Meldung ohne Bild", e.strerror or e)
                bild = None
                data = build_message(stufe=stufe, art=art, drucker=drucker, titel=titel, text=text, zeit=now,
                                     bild=None, name=name, quelle=quelle)
        _write(self.folder / f"{name}.json", data)
        return name
