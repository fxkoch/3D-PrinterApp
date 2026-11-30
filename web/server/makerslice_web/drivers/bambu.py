"""Bambu LAN (P1S, A1): MQTT/TLS 8883 (user bblp + access code), FTPS 990 implicit TLS with session reuse, .gcode.3mf
with printer_model_id, project_file start, camera TLS 6000 (80-byte login, 16-byte header + JPEG). Port of Bambu.kt and
BambuCamera.kt. Protocol as documented by the community (OpenBambuAPI, bambulabs_api, ha-bambulab)."""
from __future__ import annotations

import asyncio
import contextlib
import ftplib
import json
import logging
import re
import socket
import ssl
import struct
import threading
import time
import uuid
import zipfile
from collections.abc import AsyncIterator, Callable
from pathlib import Path

from .. import constants
from ..errors import PrinterError, UnreachableError, UnsupportedError
from ..status import PrinterStatus
from .base import AMBIGUOUS_PLATES, NOT_READABLE, Driver, GcodeTooLarge, GcodeUnavailable, Progress
from .mqtt import MqttSession, network_reason, printer_tls_context

log = logging.getLogger("makerslice.bambu")

MQTT_PORT, FTPS_PORT, CAMERA_PORT = 8883, 990, 6000
SILENCE_LIMIT = 60.0
AUTHORIZATION_HINT = ("Bambu-Drucker mit aktueller Firmware nehmen Befehle anderer Apps nur im LAN-Modus mit eingeschaltetem "
                      "Entwicklermodus an (Drucker: Einstellungen → WLAN → LAN-Modus, dann „Entwicklermodus“).")

# Only for the virtual printers in the tests: MQTT port (from the host field) -> other ports. Empty in operation.
TEST_PORTS: dict[int, dict[str, int]] = {}


# --- FTPS (BambuFtps) ---------------------------------------------------------------------------------------------------

class UploadCancelled(Exception):
    pass


class _ImplicitFTPS(ftplib.FTP_TLS):
    """Implicit FTPS (TLS from the first byte) whose data channel reuses the control channel's TLS session – the
    printer insists on it."""

    def connect(self, host="", port=0, timeout=-999, source_address=None):  # noqa: D401
        self.host, self.port = host, port
        if timeout != -999:
            self.timeout = timeout
        sock = socket.create_connection((host, port), self.timeout)
        self.af = sock.family
        self.sock = self.context.wrap_socket(sock, server_hostname=None)
        self.file = self.sock.makefile("r", encoding=self.encoding)
        self.welcome = self.getresp()
        return self.welcome

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            try:
                conn = self.context.wrap_socket(conn, server_hostname=None, session=self.sock.session)
            except ssl.SSLError:
                raise
            except (ValueError, TypeError):
                conn = self.context.wrap_socket(conn, server_hostname=None)
        return conn, size


def _ftps_context() -> ssl.SSLContext:
    ctx = printer_tls_context()
    # TLS 1.2: session reuse on the data channel works reliably there.
    ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def ftps_upload(host: str, port: int, access_code: str, src: Path, remote: str,
                progress: Callable[[int, int], None]) -> None:
    """Stores `src` as `remote` in the printer's root folder (blocking – runs in a worker thread)."""
    total = src.stat().st_size
    ftp = _ImplicitFTPS(context=_ftps_context(), timeout=30)
    try:
        try:
            ftp.connect(host, port, timeout=10)
        except (OSError, ssl.SSLError) as e:
            raise UnreachableError(network_reason(e)) from e
        try:
            ftp.login("bblp", access_code, secure=False)
        except ftplib.error_perm as e:
            raise PrinterError("Zugangscode falsch." if str(e).startswith("530") else str(e)) from e
        ftp.voidcmd("PBSZ 0")
        ftp.voidcmd("PROT P")
        ftp._prot_p = True
        ftp.voidcmd("TYPE I")
        sent = 0
        try:
            conn = ftp.transfercmd(f"STOR {remote}")
        except ftplib.Error as e:
            raise PrinterError(f"Datei konnte nicht gespeichert werden – ist eine microSD-Karte im Drucker? ({e})") from e
        with conn, open(src, "rb") as f:
            while chunk := f.read(256 * 1024):
                conn.sendall(chunk)
                sent += len(chunk)
                progress(sent, total)
            # A clean TLS end (close_notify) tells the server the file is complete.
            with contextlib.suppress(OSError, ValueError):
                conn.settimeout(10)
                conn.unwrap()
        try:
            resp = ftp.voidresp()
        except ftplib.Error as e:
            raise PrinterError(f"Datei konnte nicht gespeichert werden – ist eine microSD-Karte im Drucker? ({e})") from e
        if not resp.startswith(("226", "250")):
            raise PrinterError(f"Datei konnte nicht gespeichert werden ({resp})")
        with contextlib.suppress(Exception):
            ftp.quit()
    except (OSError, EOFError) as e:
        raise UnreachableError(network_reason(e)) from e
    finally:
        with contextlib.suppress(Exception):
            ftp.close()


# --- 3D preview: read the print's .gcode.3mf (API.md 19.1, read only) -----------------------------------------------

PLATE_GCODE = re.compile(r"^Metadata/plate_(\d+)\.gcode$")
NAME_PLATE = re.compile(r"_plate_?(\d+)(?:\.gcode)?\.3mf$", re.IGNORECASE)


def _ftps_login(host: str, port: int, access_code: str) -> _ImplicitFTPS:
    ftp = _ImplicitFTPS(context=_ftps_context(), timeout=30)
    try:
        ftp.connect(host, port, timeout=10)
    except (OSError, ssl.SSLError) as e:
        raise UnreachableError(network_reason(e)) from e
    try:
        ftp.login("bblp", access_code, secure=False)
    except ftplib.error_perm as e:
        raise PrinterError("Zugangscode falsch." if str(e).startswith("530") else str(e)) from e
    ftp.voidcmd("PBSZ 0")
    ftp.voidcmd("PROT P")
    ftp._prot_p = True
    ftp.voidcmd("TYPE I")
    return ftp


def preview_candidates(file_name: str) -> list[str]:
    """Remote paths to try for the print file: /<name> and /cache/<name> – only .3mf packages."""
    name = file_name.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not name.lower().endswith(".3mf") or name in (".", "..") or any(c in name for c in "\r\n\0"):
        return []
    return [f"/{name}", f"/cache/{name}"]


def ftps_stat(host: str, port: int, access_code: str, file_name: str) -> tuple[str, int, float | None] | None:
    """(remote path, size, mtime) of the first candidate that exists (SIZE, MDTM), else None. Blocking."""
    ftp = _ftps_login(host, port, access_code)
    try:
        for remote in preview_candidates(file_name):
            try:
                size = ftp.size(remote)
            except (ftplib.error_perm, ftplib.error_reply):
                continue
            if size is None:
                continue
            mtime = None
            with contextlib.suppress(ftplib.Error, ValueError):
                resp = ftp.voidcmd(f"MDTM {remote}")
                stamp = resp.split()[-1][:14]
                mtime = time.mktime(time.strptime(stamp, "%Y%m%d%H%M%S")) - time.timezone
            return remote, int(size), mtime
        return None
    except (OSError, EOFError) as e:
        raise UnreachableError(network_reason(e)) from e
    finally:
        with contextlib.suppress(Exception):
            ftp.close()


def ftps_download(host: str, port: int, access_code: str, remote: str, target: Path, limit: int,
                  progress: Callable[[int, int], None], cancelled: threading.Event) -> None:
    """RETR `remote` into `target` in 256 KB blocks (blocking – worker thread)."""
    ftp = _ftps_login(host, port, access_code)
    try:
        total = ftp.size(remote) or 0
        if total > limit:
            raise GcodeTooLarge()
        done = 0
        with ftp.transfercmd(f"RETR {remote}") as conn, open(target, "wb") as f:
            while chunk := conn.recv(256 * 1024):
                if cancelled.is_set():
                    raise UploadCancelled()
                done += len(chunk)
                if done > limit:
                    raise GcodeTooLarge()
                f.write(chunk)
                progress(done, total)
        with contextlib.suppress(Exception):
            ftp.voidresp()
    except ftplib.Error as e:
        raise GcodeUnavailable(NOT_READABLE) from e
    except (OSError, EOFError) as e:
        raise UnreachableError(network_reason(e)) from e
    finally:
        with contextlib.suppress(Exception):
            ftp.close()


def extract_plate_gcode(package: Path, file_name: str, target: Path, limit: int) -> Path:
    """Streams the one Metadata/plate_<n>.gcode out of the 3MF (with several plates only the one the name names)."""
    try:
        with zipfile.ZipFile(package) as z:
            plates = {int(m.group(1)): zi for zi in z.infolist() if (m := PLATE_GCODE.match(zi.filename))}
            if not plates:
                raise GcodeUnavailable(NOT_READABLE)
            if len(plates) == 1:
                zi = next(iter(plates.values()))
            else:
                m = NAME_PLATE.search(file_name)
                if not m or int(m.group(1)) not in plates:
                    raise GcodeUnavailable(AMBIGUOUS_PLATES)
                zi = plates[int(m.group(1))]
            if zi.file_size > limit:
                raise GcodeTooLarge()
            done = 0
            with z.open(zi) as src, open(target, "wb") as dst:
                while chunk := src.read(1024 * 1024):
                    done += len(chunk)
                    if done > limit:
                        raise GcodeTooLarge()
                    dst.write(chunk)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, ValueError) as e:
        raise GcodeUnavailable(NOT_READABLE) from e
    return target


def read_package(path: Path) -> tuple[str, int]:
    """MD5 of plate 1 (its .md5 member) and the filament count from slice_info.config."""
    with zipfile.ZipFile(path) as z:
        try:
            md5 = z.read("Metadata/plate_1.gcode.md5")[:64].decode().strip().upper()
        except KeyError:
            raise PrinterError("Die Datei enthält keinen gesliceten Druck (Metadata/plate_1.gcode fehlt).") from None
        cfg = ""
        with contextlib.suppress(KeyError):
            info = z.getinfo("Metadata/slice_info.config")
            if info.file_size < 4 * 1024 * 1024:
                cfg = z.read(info).decode("utf-8", "replace")
    ids = [int(x) for x in re.findall(r'<filament id="(\d+)"', cfg)]
    return md5, max(ids) if ids else 1


def camera_auth_packet(access_code: str) -> bytes:
    """16-byte header (0x40, 0x3000, 0, 0) and user name and access code, 32 bytes each."""
    return struct.pack("<IIII", 0x40, 0x3000, 0, 0) + b"bblp".ljust(32, b"\0") + access_code.encode()[:32].ljust(32, b"\0")


# --- Driver -------------------------------------------------------------------------------------------------------------

class BambuDriver(Driver):
    kind = "bambuLAN"
    speed_control = "modes"

    def __init__(self, conn) -> None:
        super().__init__(conn)
        self.host = conn.host_only.strip("[]")
        self.mqtt_port = conn.explicit_port or MQTT_PORT
        extra = TEST_PORTS.get(self.mqtt_port, {})
        self.ftps_port = extra.get("ftps", FTPS_PORT)
        self.camera_port = extra.get("camera", CAMERA_PORT)
        self.serial = (conn.serial or "").strip().upper()
        self.access_code = conn.secret
        self.is_a1 = conn.model == "bambuA1"
        self._lock = asyncio.Lock()
        self._session: MqttSession | None = None
        self._waiters: dict[str, asyncio.Future] = {}
        self._cached = PrinterStatus()
        self._report = asyncio.Event()
        self._last_message = 0.0
        self._last_pushall = 0.0
        self._last_ping = 0.0
        self._seq = 100
        self._closed = False

    @property
    def camera_kind(self) -> str | None:  # type: ignore[override]
        return "snapshot" if self.access_code else None

    def has_light(self, status: PrinterStatus | None) -> bool:
        return status is not None and status.lightOn is not None

    def _next_seq(self) -> str:
        self._seq += 1
        return str(self._seq)

    # --- connection ------------------------------------------------------------------------------------------------
    async def _ensure_connected(self) -> None:
        async with self._lock:
            if self._session is not None and self._session.is_open:
                return
            if self._closed:
                raise UnreachableError("Verbindung beendet")
            if not self.serial:
                raise PrinterError("Bitte die Seriennummer des Druckers eintragen (steht auf dem Typenschild).")
            if not self.access_code:
                raise PrinterError("Bitte den Zugangscode eintragen (Drucker: Einstellungen → WLAN / LAN-Modus).")
            s = MqttSession(self.host, self.mqtt_port, self._on_message, self._on_closed)
            try:
                await s.open("makerslice-" + uuid.uuid4().hex[:8], "bblp", self.access_code,
                             lambda code: "Zugangscode falsch." if code in (4, 5) else f"MQTT-Code {code}")
            except UnreachableError:
                raise UnreachableError("Keine Antwort vom Drucker – LAN-Modus an? Gleiches WLAN?") from None
            if self._closed:
                await s.close()
                raise UnreachableError("Verbindung beendet")
            self._session = s
            self._report.clear()
            self._last_message = time.monotonic()
            s.subscribe(f"device/{self.serial}/report")
            self.log("info", "Verbunden mit dem Drucker (LAN-Modus)")
            self._pushall()

    def _on_closed(self, reason: str | None) -> None:
        self._fail_waiters(reason or "Verbindung getrennt")
        self.log("warning", "Verbindung zum Drucker getrennt" + (f": {reason}" if reason else ""))

    def _fail_waiters(self, reason: str) -> None:
        for f in self._waiters.values():
            if not f.done():
                f.set_exception(UnreachableError(reason))
        self._waiters.clear()

    def _on_message(self, topic: str, payload: bytes) -> None:
        try:
            o = json.loads(payload)
        except ValueError:
            return
        if not isinstance(o, dict):
            return
        self._last_message = time.monotonic()
        p = o.get("print")
        if isinstance(p, dict):
            seq, result = p.get("sequence_id"), p.get("result")
            if (isinstance(seq, str) and isinstance(result, str) and "command" in p
                    and ("gcode_state" not in p or p.get("command") != "push_status")):
                f = self._waiters.pop(seq, None)
                if f is not None and not f.done():
                    f.set_result((result, p.get("reason") if isinstance(p.get("reason"), str) else ""))
            self._cached.apply_bambu(p)
            if self.is_a1:
                self._cached.chamber = None
                if self._cached.filamentBox:
                    self._cached.filamentBox.humidity = None
            if "gcode_state" in p:
                self._report.set()
        info = o.get("info")
        if isinstance(info, dict) and isinstance(info.get("module"), list):
            ota = next((m for m in info["module"] if isinstance(m, dict) and m.get("name") == "ota"), None)
            if ota and isinstance(ota.get("sw_ver"), str):
                self._cached.firmware = ota["sw_ver"]

    def _publish(self, o: dict) -> None:
        if self._session is not None:
            with contextlib.suppress(Exception):
                self._session.publish(f"device/{self.serial}/request", json.dumps(o).encode())

    def _pushall(self) -> None:
        """The full state – Bambu recommends asking for it rarely (it is large); changes come by themselves."""
        self._last_pushall = time.monotonic()
        self._publish({"pushing": {"sequence_id": self._next_seq(), "command": "pushall"}})
        self._ping()

    def _ping(self) -> None:
        self._last_ping = time.monotonic()
        self._publish({"info": {"sequence_id": self._next_seq(), "command": "get_version"}})

    async def _print_command(self, command: str, extra: dict | None = None) -> None:
        await self._ensure_connected()
        seq = self._next_seq()
        fut = asyncio.get_running_loop().create_future()
        self._waiters[seq] = fut
        self._publish({"print": {**(extra or {}), "sequence_id": seq, "command": command}})
        try:
            result, reason = await asyncio.wait_for(fut, 10)
        except asyncio.TimeoutError:
            self._waiters.pop(seq, None)
            raise PrinterError(f"Der Drucker hat den Befehl nicht bestätigt. {AUTHORIZATION_HINT}") from None
        if result != "success":
            self.log("error", f"{command} abgelehnt: {reason}")
            raise PrinterError(f"Befehl {command} abgelehnt" + (f" ({reason})" if reason else "") + f". {AUTHORIZATION_HINT}")

    # --- status ----------------------------------------------------------------------------------------------------
    async def status(self) -> PrinterStatus:
        await self._ensure_connected()
        now = time.monotonic()
        if now - self._last_message > SILENCE_LIMIT:
            await self._drop()
            raise UnreachableError("Der Drucker meldet sich nicht mehr – ausgeschaltet oder ohne WLAN?")
        if now - self._last_pushall > 300:
            self._pushall()
        elif now - self._last_ping > 20:
            self._ping()
        try:
            await asyncio.wait_for(self._report.wait(), 6)
        except asyncio.TimeoutError:
            raise PrinterError("Der Drucker sendet keinen Status. Stimmt die Seriennummer (Typenschild)? Ist der Drucker "
                               "eingeschaltet?") from None
        s = self._cached.clone()
        self.last_status = s
        return s

    async def _drop(self) -> None:
        if self._session is not None:
            await self._session.close()
        self._session = None
        self._report.clear()

    # --- commands --------------------------------------------------------------------------------------------------
    async def pause(self) -> None:
        await self._print_command("pause", {"param": ""})

    async def resume(self) -> None:
        await self._print_command("resume", {"param": ""})

    async def cancel(self) -> None:
        await self._print_command("stop", {"param": ""})

    async def _gcode_line(self, line: str) -> None:
        await self._print_command("gcode_line", {"param": line + "\n"})

    async def set_bed_temperature(self, t: int) -> None:
        await self._gcode_line(f"M140 S{t}")

    async def set_tool_temperature(self, tool: int, t: int) -> None:
        await self._gcode_line(f"M104 S{t}")

    async def set_speed_mode(self, mode: int) -> None:
        """"print_speed": 1 silent, 2 standard, 3 sport ("ludicrous" is not offered)."""
        await self._print_command("print_speed", {"param": str(max(1, min(3, mode)))})

    async def set_light(self, on: bool) -> None:
        if self._cached.lightOn is None:
            raise UnsupportedError("Dieser Drucker meldet kein Licht, das sich schalten lässt.")
        await self._ensure_connected()
        self._publish({"system": {"sequence_id": self._next_seq(), "command": "ledctrl", "led_node": "chamber_light",
                                  "led_mode": "on" if on else "off", "led_on_time": 500, "led_off_time": 500,
                                  "loop_times": 0, "interval_time": 0}})
        for i in range(30):
            await asyncio.sleep(0.2)
            if self._cached.lightOn == on:
                return
            if i == 10:
                self._pushall()
        raise PrinterError("Der Drucker hat das Licht nicht umgeschaltet.")

    # --- upload ----------------------------------------------------------------------------------------------------
    async def upload(self, path: Path, name: str, start_print: bool, progress: Progress,
                     starting: Callable[[], None]) -> None:
        md5, filaments = await asyncio.to_thread(read_package, path)
        await self._ensure_connected()
        base = re.sub(r"(?i)(\.gcode)?\.3mf$", "", name)
        # Never overwrite the file of a running job (the printer reads it from the SD card while printing).
        remote = f"{base}_{int(time.time())}.gcode.3mf" if self._cached.is_active else f"{base}.gcode.3mf"
        loop = asyncio.get_running_loop()
        cancelled = threading.Event()

        def report(sent: int, total: int) -> None:
            if cancelled.is_set():
                raise UploadCancelled()
            loop.call_soon_threadsafe(progress, sent, total)
        worker = asyncio.ensure_future(asyncio.to_thread(ftps_upload, self.host, self.ftps_port, self.access_code, path,
                                                         remote, report))
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError:
            # Stop the worker thread at the next block and wait for it, so no half upload keeps running.
            cancelled.set()
            with contextlib.suppress(BaseException):
                await worker
            raise
        self.log("info", f"Datei {remote} hochgeladen ({path.stat().st_size // 1024} KB)")
        if not start_print:
            return
        starting()
        has_ams = bool(self._cached.filaments)
        await self._print_command("project_file", {
            "param": "Metadata/plate_1.gcode", "project_id": "0", "profile_id": "0", "task_id": "0", "subtask_id": "0",
            "subtask_name": base, "file": "", "url": f"file:///sdcard/{remote}", "md5": md5, "timelapse": False,
            "bed_type": "auto", "bed_leveling": True, "flow_cali": False, "vibration_cali": True, "layer_inspect": False,
            "use_ams": has_ams,
            # Filament n of the file → AMS slot n (as the slicer assigned them); without AMS the external spool (254).
            "ams_mapping": list(range(min(filaments, 16))) if has_ams else [254]})
        self.log("info", f"Druck von {base} gestartet")

    # --- camera ----------------------------------------------------------------------------------------------------
    # --- 3D preview (API.md 19.1, read only) ------------------------------------------------------------------------
    async def stat_gcode(self, path: str) -> tuple[int, float | None] | None:
        if not preview_candidates(path):
            raise GcodeUnavailable(NOT_READABLE)
        found = await asyncio.to_thread(ftps_stat, self.host, self.ftps_port, self.access_code, path)
        if found is None:
            return None
        self._preview_remote = found[0]
        return found[1], found[2]

    async def download_gcode(self, path: str, target: Path, limit: int, progress: Progress) -> Path:
        remote = getattr(self, "_preview_remote", None)
        if remote is None:
            found = await asyncio.to_thread(ftps_stat, self.host, self.ftps_port, self.access_code, path)
            if found is None:
                raise GcodeUnavailable(NOT_READABLE)
            remote = found[0]
        package = target.with_name(target.name + ".3mf")
        cancelled = threading.Event()
        try:
            await asyncio.shield(asyncio.to_thread(ftps_download, self.host, self.ftps_port, self.access_code, remote,
                                                   package, limit, progress, cancelled))
            return await asyncio.to_thread(extract_plate_gcode, package, path, target, limit)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        finally:
            package.unlink(missing_ok=True)

    async def camera_frames(self) -> AsyncIterator[bytes]:
        if not self.access_code:
            raise UnsupportedError("Für die Kamera braucht MakerSlice den Zugangscode.")
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(
                self.host, self.camera_port, ssl=printer_tls_context(), limit=256 * 1024), 8)
        except (OSError, asyncio.TimeoutError, ssl.SSLError) as e:
            raise UnreachableError(network_reason(e)) from e
        try:
            writer.write(camera_auth_packet(self.access_code))
            await writer.drain()
            while True:
                header = await asyncio.wait_for(reader.readexactly(16), 15)
                size = struct.unpack("<I", header[:4])[0]
                if size <= 0 or size > 8_000_000:
                    raise UnreachableError("Unerwartete Daten von der Kamera")
                jpeg = await asyncio.wait_for(reader.readexactly(size), 15)
                if jpeg[:2] == b"\xff\xd8" and size <= constants.CAMERA_FRAME_LIMIT:
                    yield jpeg
                del jpeg
        except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError, asyncio.TimeoutError) as e:
            raise UnreachableError(network_reason(e)) from e
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(writer.wait_closed(), 2)

    async def close(self) -> None:
        self._closed = True
        self._fail_waiters("Verbindung beendet")
        await self._drop()
