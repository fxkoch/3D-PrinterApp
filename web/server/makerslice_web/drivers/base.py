"""Driver interface (port of PrinterDriver.kt): status, pause/resume/cancel, temperatures, light, speed, files,
start_file, upload(path, name, start_print, progress), recent_events, camera, capabilities, close.

Shared helpers: one aiohttp client session for all drivers, a streamed multipart body read from a file (with
progress, known Content-Length – no chunked encoding the printers might not understand) and German network errors."""
from __future__ import annotations

import asyncio
import contextlib
import os
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path

import aiohttp

from ..errors import PrinterError, PrinterTimeout, UnreachableError, UnsupportedError
from ..models import PrinterConnection
from ..status import PrinterStatus
from .mqtt import network_reason

Progress = Callable[[int, int], None]
BLOCK = 256 * 1024

_session: aiohttp.ClientSession | None = None


def http() -> aiohttp.ClientSession:
    """Shared client session (short timeouts: the printers are in the home network)."""
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=None, connect=8, sock_connect=8, sock_read=15),
            connector=aiohttp.TCPConnector(limit=16, limit_per_host=4, ttl_dns_cache=60),
            auto_decompress=True, skip_auto_headers=("User-Agent",), headers={"User-Agent": "MakerSlice-Web"})
    return _session


async def close_http() -> None:
    global _session
    if _session is not None:
        await _session.close()
        _session = None


async def read_body(stream: aiohttp.StreamReader, limit: int) -> bytes:
    """The whole response body, but never more than limit + 1 bytes (the caller checks the size).

    aiohttp's StreamReader.read(n) returns whatever has arrived so far – often just the first TCP segment – so a
    single read(n) cuts pictures and longer JSON answers short."""
    buf = bytearray()
    while len(buf) <= limit:
        chunk = await stream.read(min(64 * 1024, limit + 1 - len(buf)))
        if not chunk:
            break
        buf += chunk
    return bytes(buf)


def wrap_network(e: BaseException) -> PrinterError:
    if isinstance(e, PrinterError):
        return e
    if isinstance(e, (asyncio.TimeoutError, TimeoutError)):
        return PrinterTimeout()
    if isinstance(e, aiohttp.ClientConnectorError):
        return UnreachableError(network_reason(e.os_error))
    if isinstance(e, (aiohttp.ServerDisconnectedError, aiohttp.ClientPayloadError)):
        return UnreachableError("Verbindung vom Drucker getrennt")
    if isinstance(e, aiohttp.ClientError):
        return UnreachableError(str(e) or type(e).__name__)
    if isinstance(e, OSError):
        return UnreachableError(network_reason(e))
    return PrinterError(str(e))


@dataclass
class MultipartFile:
    """multipart/form-data with fields and one file streamed from disk."""
    fields: list[tuple[str, str]]
    file_field: str
    file_name: str
    path: Path

    def __post_init__(self) -> None:
        self.boundary = "----MakerSlice" + uuid.uuid4().hex
        head = b""
        for name, value in self.fields:
            head += (f"--{self.boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n").encode()
        fname = self.file_name.replace('"', "_")
        head += (f"--{self.boundary}\r\nContent-Disposition: form-data; name=\"{self.file_field}\"; filename=\"{fname}\"\r\n"
                 "Content-Type: application/octet-stream\r\n\r\n").encode()
        self.head = head
        self.tail = f"\r\n--{self.boundary}--\r\n".encode()
        self.file_size = self.path.stat().st_size

    @property
    def content_type(self) -> str:
        return f"multipart/form-data; boundary={self.boundary}"

    @property
    def length(self) -> int:
        return len(self.head) + self.file_size + len(self.tail)

    async def body(self, progress: Progress | None) -> AsyncIterator[bytes]:
        yield self.head
        sent = 0
        with open(self.path, "rb") as f:
            while True:
                chunk = await asyncio.to_thread(f.read, BLOCK)
                if not chunk:
                    break
                sent += len(chunk)
                yield chunk
                if progress:
                    progress(sent, self.file_size)
        yield self.tail


class GcodeUnavailable(PrinterError):
    """The print file cannot be read for the 3D preview (API.md 19.1); the message is shown as is."""


class GcodeTooLarge(GcodeUnavailable):
    def __init__(self) -> None:
        super().__init__("Die Druckdatei ist zu groß für die Vorschau.")


NO_PREVIEW = "Für diesen Drucker gibt es keine Vorschau."
NOT_READABLE = "Die Druckdatei ist auf dem Drucker nicht lesbar."
AMBIGUOUS_PLATES = "Mehrere Platten im Druckauftrag – Vorschau nicht eindeutig."


@dataclass
class Event:
    level: str  # info | warning | error
    message: str
    time: float = 0.0

    def __post_init__(self) -> None:
        self.time = self.time or time.time()


class Driver:
    """Base class; one implementation per connection kind."""

    kind = ""
    speed_control = "none"  # none | modes | percent
    lists_files = False
    can_upload_only = True
    camera_kind: str | None = None  # snapshot | flv | None

    def __init__(self, conn: PrinterConnection) -> None:
        self.conn = conn
        self.events: deque[Event] = deque(maxlen=100)
        self.last_status: PrinterStatus | None = None

    # --- capabilities (API.md 4.1) ---------------------------------------------------------------------------------
    def has_light(self, status: PrinterStatus | None) -> bool:
        return True

    def capabilities(self, status: PrinterStatus | None) -> dict:
        from .. import machine_ops
        return {"temperatures": True, "light": self.has_light(status), "speed": self.speed_control,
                "files": self.lists_files, "uploadOnly": self.can_upload_only, "camera": self.camera_kind,
                **machine_ops.capabilities(self.conn, status)}

    def log(self, level: str, message: str) -> None:
        self.events.append(Event(level, message))

    def take_events(self) -> list[Event]:
        out = list(self.events)
        self.events.clear()
        return out

    # --- the interface ---------------------------------------------------------------------------------------------
    async def status(self) -> PrinterStatus:
        raise NotImplementedError

    async def pause(self) -> None:
        raise NotImplementedError

    async def resume(self) -> None:
        raise NotImplementedError

    async def cancel(self) -> None:
        raise NotImplementedError

    async def set_bed_temperature(self, t: int) -> None:
        raise NotImplementedError

    async def set_tool_temperature(self, tool: int, t: int) -> None:
        raise NotImplementedError

    async def set_light(self, on: bool) -> None:
        raise UnsupportedError("Dieser Drucker meldet kein Licht, das sich schalten lässt.")

    async def set_speed_mode(self, mode: int) -> None:
        raise UnsupportedError("Dieser Drucker lässt das Tempo nicht von hier aus ändern.")

    async def set_speed_percent(self, percent: int) -> None:
        raise UnsupportedError("Dieser Drucker lässt das Tempo nicht von hier aus ändern.")

    async def files(self) -> list[dict]:
        raise UnsupportedError("Dieser Drucker zeigt seine Dateien nicht an.")

    async def start_file(self, path: str) -> None:
        raise UnsupportedError("Dieser Drucker startet keine gespeicherten Dateien über MakerSlice.")

    async def upload(self, path: Path, name: str, start_print: bool, progress: Progress,
                     starting: Callable[[], None]) -> None:
        """Sends a ready print file (G-code, or a Bambu .gcode.3mf) from disk; calls `starting()` before the start."""
        raise NotImplementedError

    async def recent_events(self) -> list[Event]:
        """New printer messages since the last call (Moonraker console; the MQTT drivers' own notes)."""
        return self.take_events()

    # --- 3D preview (API.md 19.1, read only) -----------------------------------------------------------------------
    async def stat_gcode(self, path: str) -> tuple[int, float | None] | None:
        """(size, mtime) of the print file, None if it does not exist; raises UnsupportedError without a preview."""
        raise UnsupportedError(NO_PREVIEW)

    async def download_gcode(self, path: str, target: Path, limit: int, progress: Progress) -> Path:
        """Streams the print's pure G-code to `target` (≤ limit bytes) and returns the G-code file."""
        raise UnsupportedError(NO_PREVIEW)

    # --- camera ----------------------------------------------------------------------------------------------------
    async def camera_frames(self) -> AsyncIterator[bytes]:
        """Pictures while watched; the camera manager stops iterating when nobody watches."""
        raise UnsupportedError("Dieser Drucker hat keine Kamera, die MakerSlice zeigen kann.")
        yield b""  # pragma: no cover

    async def close(self) -> None:
        pass


def remove_quietly(path: Path) -> None:
    with contextlib.suppress(OSError):
        os.unlink(path)
