"""Anycubic LAN (Kobra S1 stock firmware): GET :18910/info, signed POST handshake, AES-128-CBC credentials, MQTT/TLS 9883,
HTTP upload, FLV camera. Port of AnycubicHandshake.kt and AnycubicLanClient.kt.

Addresses the printer reports about itself (control URL, broker, upload URL, camera) are always used with the host
the user entered – the service never follows a printer to another address."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import logging
import secrets
import string
import time
import uuid
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import aiohttp

from ..errors import PrinterError, UnreachableError, UnsupportedError
from ..status import PrinterStatus, num
from .aes import aes128_cbc_decrypt
from .base import Driver, MultipartFile, Progress, http, read_body, wrap_network
from .mqtt import MqttSession

log = logging.getLogger("makerslice.anycubic")

DISCOVERY_PORT = 18910
TOPIC_PREFIX = "anycubic/anycubicCloud/v1"
SILENCE_LIMIT = 60.0
DROPPED_TEXT = ("Der Drucker hat den Auftrag nach dem Start wieder verworfen (Datei hochgeladen). Meist ist die Datei noch "
                "nicht fertig gespeichert oder das Filament lässt sich nicht einziehen. Meldung am Drucker-Display lesen, "
                "dann erneut drucken.")


class LanModeOff(PrinterError):
    def __init__(self) -> None:
        super().__init__("Der LAN-Modus ist am Drucker ausgeschaltet. Einstellungen → Netzwerk → LAN-Modus einschalten.")


def md5_hex(text: str | bytes) -> str:
    return hashlib.md5(text.encode() if isinstance(text, str) else text).hexdigest()


def signature(token: str, ts: int, nonce: str) -> str:
    """`md5_hex(md5_hex(token[:16]) + ts + nonce)`."""
    return md5_hex(md5_hex(token[:16]) + str(ts) + nonce)


def parse_discovery(o: dict) -> dict:
    if o.get("ctrlType") == "cloud":
        raise LanModeOff()
    token = o.get("token")
    if not isinstance(token, str) or len(token) != 32:
        raise PrinterError("Drucker wird nicht unterstützt: Token fehlt")
    ctrl = o.get("ctrlInfoUrl")
    if not isinstance(ctrl, str) or not ctrl:
        raise PrinterError("Drucker wird nicht unterstützt: Steuer-URL fehlt")
    model = num(o.get("modelId"))
    if model is None:
        raise PrinterError("Drucker wird nicht unterstützt: modelId fehlt")
    return {"token": token, "ctrl": ctrl, "modelId": int(model), "modelName": o.get("modelName")}


def parse_control(o: dict, d: dict) -> dict:
    code = num(o.get("code"))
    if code != 200:
        raise PrinterError(f"Der Drucker hat die Verbindung abgelehnt: {o.get('message') or f'Code {int(code or -1)}'}")
    data = o.get("data") if isinstance(o.get("data"), dict) else {}
    info, iv_source = data.get("info"), data.get("token")
    if not isinstance(info, str) or not isinstance(iv_source, str):
        raise PrinterError("Unerwartete Antwort vom Drucker: Zugangsdaten fehlen")
    key = d["token"].encode()[16:32]
    iv = iv_source.encode()[:16].ljust(16, b"\0")
    try:
        plain = aes128_cbc_decrypt(base64.b64decode(info), key, iv)
        creds = json.loads(plain)
    except (ValueError, TypeError):
        raise PrinterError("Unerwartete Antwort vom Drucker: Entschlüsselung fehlgeschlagen") from None
    if not isinstance(creds, dict):
        raise PrinterError("Unerwartete Antwort vom Drucker: Zugangsdaten unvollständig")
    broker, user, pw, device = (creds.get(k) for k in ("broker", "username", "password", "deviceId"))
    if not all(isinstance(x, str) for x in (broker, user, pw, device)) or any(c in device for c in "/#+"):
        raise PrinterError("Unerwartete Antwort vom Drucker: Zugangsdaten unvollständig")
    try:
        port = urlsplit(broker).port or 9883
    except ValueError:
        raise PrinterError("Unerwartete Antwort vom Drucker: Broker-Adresse ungültig") from None
    return {"port": port, "username": user, "password": pw, "deviceId": device, "modelId": d["modelId"],
            "modelName": d.get("modelName")}


def with_host(url: str, host: str) -> str:
    """The same URL at the address the printer was reached under."""
    p = urlsplit(url)
    if p.scheme not in ("http", "https"):
        raise PrinterError("Unerwartete Antwort vom Drucker: Adresse ungültig")
    netloc = host + (f":{p.port}" if p.port else "")
    return urlunsplit((p.scheme, netloc, p.path, p.query, ""))


def start_data(file_name: str, md5: str, size: int) -> dict:
    """MQTT payload "data" that starts an uploaded file (no slot mapping: the printer uses its own assignment)."""
    zero = {"status": 0, "count": 0, "type": 0}
    return {"taskid": "-1", "url": "", "filename": file_name, "md5": md5, "filepath": None, "filetype": 1,
            "project_type": 1, "filesize": size,
            "task_settings": {"auto_leveling": 1, "vibration_compensation": 0, "flow_calibration": 0, "dry_mode": 0,
                              "ai_settings": dict(zero), "timelapse": dict(zero),
                              "drying_settings": {"status": 0, "target_temp": 0, "duration": 0, "remain_time": 0},
                              "model_objects_skip_parts": []}}


class AnycubicDriver(Driver):
    kind = "anycubicLAN"
    speed_control = "modes"
    camera_kind = "flv"

    def __init__(self, conn) -> None:
        super().__init__(conn)
        self.host = conn.host_only
        self._lock = asyncio.Lock()
        self._session: MqttSession | None = None
        self._creds: dict | None = None
        self._waiters: dict[str, asyncio.Future] = {}
        self._cached = PrinterStatus()
        self._info = asyncio.Event()
        self._upload_url: str | None = None
        self._last_message = 0.0
        self._last_query = 0.0
        self._closed = False

    # --- connection ----------------------------------------------------------------------------------------------------
    async def handshake(self) -> dict:
        try:
            async with http().get(f"http://{self.host}:{DISCOVERY_PORT}/info") as r:
                if r.status != 200:
                    raise PrinterError(f"Unerwartete Antwort vom Drucker: HTTP {r.status}")
                info = json.loads(await read_body(r.content, 64 * 1024))
            d = parse_discovery(info if isinstance(info, dict) else {})
            ts = int(time.time() * 1000)
            nonce = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(6))
            did = "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(32))
            ctrl = with_host(d["ctrl"], self.host)
            sep = "&" if "?" in ctrl else "?"
            url = f"{ctrl}{sep}ts={ts}&nonce={nonce}&sign={signature(d['token'], ts, nonce)}&did={did}"
            async with http().post(url, data=b"") as r:
                if r.status != 200:
                    raise PrinterError(f"Unerwartete Antwort vom Drucker: HTTP {r.status}")
                ctrl_body = json.loads(await read_body(r.content, 64 * 1024))
            return parse_control(ctrl_body if isinstance(ctrl_body, dict) else {}, d)
        except ValueError:
            raise PrinterError("Unerwartete Antwort vom Drucker: keine gültigen Daten") from None
        except PrinterError:
            raise
        except Exception as e:  # noqa: BLE001
            raise wrap_network(e) from e

    async def _ensure_connected(self) -> None:
        async with self._lock:
            if self._session is not None and self._session.is_open:
                return
            if self._closed:
                raise UnreachableError("Verbindung beendet")
            creds = await self.handshake()
            self._creds = creds
            s = MqttSession(self.host, creds["port"], self._on_message, self._on_closed)
            await s.open("makerslice-" + uuid.uuid4().hex[:8], creds["username"], creds["password"],
                         lambda code: f"Der Drucker hat die Verbindung abgelehnt: MQTT-Code {code}")
            if self._closed:
                await s.close()
                raise UnreachableError("Verbindung beendet")
            self._session = s
            self._last_message = time.monotonic()
            s.subscribe(f"{TOPIC_PREFIX}/printer/public/{creds['modelId']}/{creds['deviceId']}/#")
            self.log("info", f"Verbunden mit {creds.get('modelName') or 'Anycubic-Drucker'}")
            self._query_all()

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
        if topic.endswith("/response"):
            mid = o.get("msgid")
            code = int(num(o.get("code")) if num(o.get("code")) is not None else -1)
            if code not in (-1, 0, 200):     # -1: a bare {"msgid"} receipt – no news (380 warnings in one print)
                self.log("warning", "Antwort des Druckers: " + payload[:600].decode("utf-8", "replace"))
            f = self._waiters.pop(mid, None) if isinstance(mid, str) else None
            if f is not None and not f.done():
                f.set_result((code, o.get("msg") if isinstance(o.get("msg"), str) else ""))
            return
        parts = topic.split("/")
        if len(parts) < 2 or parts[-1] != "report":
            return
        typ = parts[-2]
        data = o.get("data") if isinstance(o.get("data"), dict) else {}
        code = num(o.get("code"))
        if code is not None and code not in (200.0, 0.0):
            self.log("error", f"{typ}: {o.get('msg') or 'Fehler'} (Code {int(code)})")
        if o.get("state") == "failed":
            self.log("error", f"{typ}: Befehl abgelehnt – {o.get('msg') or ''}")
        self._cached.apply_anycubic(typ, data)
        if typ == "info":
            self._info.set()
            urls = data.get("urls") if isinstance(data.get("urls"), dict) else {}
            if isinstance(urls.get("fileUploadurl"), str):
                self._upload_url = urls["fileUploadurl"]

    def _topic(self, kind: str, typ: str) -> str | None:
        c = self._creds
        return f"{TOPIC_PREFIX}/{kind}/printer/{c['modelId']}/{c['deviceId']}/{typ}" if c else None

    @staticmethod
    def _message(typ: str, action: str, data, msgid: str) -> bytes:
        return json.dumps({"type": typ, "action": action, "timestamp": int(time.time() * 1000), "msgid": msgid,
                           "data": data}).encode()

    def _publish(self, typ: str, action: str, data=None) -> None:
        t = self._topic("web", typ)
        if t and self._session is not None:
            with contextlib.suppress(Exception):
                self._session.publish(t, self._message(typ, action, data, str(uuid.uuid4())))

    def _query_all(self) -> None:
        self._last_query = time.monotonic()
        for t in ("info", "tempature", "fan", "light"):
            self._publish(t, "query")
        self._publish("multiColorBox", "getInfo")

    async def _command_result(self, typ: str, action: str, data, kind: str = "web") -> tuple[int, str]:
        await self._ensure_connected()
        mid = str(uuid.uuid4())
        fut = asyncio.get_running_loop().create_future()
        self._waiters[mid] = fut
        t = self._topic(kind, typ)
        if t is None or self._session is None:
            self._waiters.pop(mid, None)
            raise UnreachableError("Nicht verbunden")
        self._session.publish(t, self._message(typ, action, data, mid))
        try:
            return await asyncio.wait_for(fut, 10)
        except asyncio.TimeoutError:
            self._waiters.pop(mid, None)
            raise UnreachableError("Keine Bestätigung vom Drucker") from None

    async def _command(self, typ: str, action: str, data) -> None:
        code, msg = await self._command_result(typ, action, data)
        if code not in (0, 200):
            self.log("error", f"{typ}/{action} abgelehnt (Code {code}{': ' + msg if msg else ''})")
            raise PrinterError(f"Befehl {action} abgelehnt" + (f" ({msg})" if msg else ""))

    async def _requery(self, times: int, wait: float, done: Callable[[PrinterStatus], bool]) -> bool:
        for _ in range(times):
            self._query_all()
            await asyncio.sleep(wait)
            if done(self._cached):
                return True
        return False

    # --- status ------------------------------------------------------------------------------------------------------
    async def status(self) -> PrinterStatus:
        await self._ensure_connected()
        if time.monotonic() - self._last_message > SILENCE_LIMIT:
            await self._drop()
            raise UnreachableError("Der Drucker meldet sich nicht mehr – ausgeschaltet oder ohne WLAN?")
        if time.monotonic() - self._last_query > 10:
            self._query_all()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._info.wait(), 1.5)
        s = self._cached.clone()
        self.last_status = s
        return s

    async def _drop(self) -> None:
        if self._session is not None:
            await self._session.close()
        self._session = None
        self._info.clear()

    # --- commands ----------------------------------------------------------------------------------------------------
    def _task(self) -> dict:
        return {"taskid": self._cached.taskId or "-1"}

    async def pause(self) -> None:
        await self._command("print", "pause", self._task())

    async def resume(self) -> None:
        await self._command("print", "resume", self._task())

    async def cancel(self) -> None:
        """"stop" (Kobra S1); while a job starts the printer may refuse it, then the older "cancel" is tried."""
        await self._ensure_connected()
        tasks = list(dict.fromkeys([self._cached.taskId or "-1", "-1"]))
        last = (-1, "")
        for action in ("stop", "cancel"):
            for task in tasks:
                last = await self._command_result("print", action, {"taskid": task})
                if last[0] in (0, 200):
                    if await self._requery(10, 0.8, lambda s: s.isIdle or not s.is_active):
                        return
                    self.log("warning", "Abbrechen: Der Drucker hat den Befehl angenommen, arbeitet aber weiter")
        raise PrinterError("Es läuft kein Auftrag, der Drucker ist im Leerlauf." if self._cached.isIdle else
                           f"Der Drucker hat das Abbrechen nicht angenommen (Code {last[0]}). Bitte am Drucker-Display abbrechen.")

    async def _preheat(self, bed: int | None, nozzle: int | None) -> None:
        """In LAN mode the Kobra only takes temperatures as part of a job ("print/update"); idle it may ignore them."""
        settings = {}
        if bed is not None:
            settings["target_hotbed_temp"] = bed
        if nozzle is not None:
            settings["target_nozzle_temp"] = nozzle
        await self._command("print", "update", {"taskid": "-1", "settings": settings})

        def done(s: PrinterStatus) -> bool:
            tool = s.tools[0].target if s.tools else 0.0
            return (nozzle is None or abs(tool - nozzle) < 1) and (bed is None or abs(s.bed.target - bed) < 1)
        if not await self._requery(6, 1.0, done):
            raise PrinterError("Der Drucker hat die Temperatur nicht übernommen. Der Kobra S1 nimmt im LAN-Modus "
                               "Temperaturen nur während eines Drucks an – bitte am Drucker-Display vorheizen.")

    async def set_bed_temperature(self, t: int) -> None:
        await self._preheat(t, None)

    async def set_tool_temperature(self, tool: int, t: int) -> None:
        await self._preheat(None, t)

    async def set_speed_mode(self, mode: int) -> None:
        m = max(1, min(3, mode))
        if not self._cached.is_active:
            raise UnsupportedError("Das Tempo lässt sich nur während eines Drucks ändern.")
        await self._command("print", "update", {"taskid": "-1", "settings": {"print_speed_mode": m}})
        if not await self._requery(5, 1.0, lambda s: s.speedMode == m):
            raise PrinterError("Der Drucker hat die Tempo-Stufe nicht übernommen. Bitte am Drucker-Display umstellen.")

    async def set_light(self, on: bool) -> None:
        await self._command("light", "control", {"type": 2, "status": 1 if on else 0, "brightness": 100 if on else 0})

    # --- upload ------------------------------------------------------------------------------------------------------
    async def upload(self, path: Path, name: str, start_print: bool, progress: Progress,
                     starting: Callable[[], None]) -> None:
        await self._ensure_connected()
        if self._upload_url is None:
            self._publish("info", "query")
            for _ in range(30):
                if self._upload_url:
                    break
                await asyncio.sleep(0.1)
        if not self._upload_url:
            raise PrinterError("Der Drucker hat keine Upload-Adresse gemeldet")
        url = with_host(self._upload_url, self.host)
        if not name.endswith(".gcode"):
            name += ".gcode"
        mp = MultipartFile([("filename", name)], "gcode", name, path)
        try:
            async with http().post(url, data=mp.body(progress), timeout=aiohttp.ClientTimeout(
                    total=None, connect=8, sock_read=300),
                    headers={"Content-Type": mp.content_type, "Content-Length": str(mp.length),
                             "User-Agent": "AnycubicSlicerNext/1.3.9.4", "X-File-Length": str(mp.file_size)}) as r:
                body = await read_body(r.content, 64 * 1024)
                status = r.status
        except Exception as e:  # noqa: BLE001
            raise wrap_network(e) from e
        if not 200 <= status < 300:
            self.log("error", "Upload fehlgeschlagen")
            raise PrinterError(f"Upload fehlgeschlagen (HTTP {status})")
        with contextlib.suppress(ValueError):
            o = json.loads(body)
            c = num(o.get("code")) if isinstance(o, dict) else None
            if c is not None and c not in (200.0, 0.0):
                raise PrinterError(o.get("message") or "Upload abgelehnt")
        self.log("info", f"Datei {name} hochgeladen ({mp.file_size // 1024} KB)")
        if not start_print:
            return
        starting()
        md5 = await asyncio.to_thread(_file_md5, path)
        # The printer writes the file to its storage first; starting at once ends with "SD busy" (code 11535).
        await asyncio.sleep(5)
        data = start_data(name, md5, mp.file_size)
        stem = name.rsplit(".", 1)[0]
        attempt = 0
        while True:
            answer, msg = await self._command_result("print", "start", data, kind="slicer")
            accepted = answer in (0, 200)
            if not accepted:
                self.log("warning", f"print/start: Antwortcode {answer} – prüfe, ob der Druck trotzdem läuft")
                accepted = await self._requery(20, 1.0, lambda s: s.state == "printing" and (
                    (s.fileName or "").startswith(stem) or (s.tools[0].target if s.tools else 0) > 0 or s.bed.target > 0))
            if accepted:
                # The printer can accept the start and drop the job again a few seconds later.
                seen, dropped = False, False
                for second in range(20):
                    self._query_all()
                    await asyncio.sleep(1)
                    st = self._cached.state
                    if st in ("printing", "paused"):
                        seen = True
                    if st in ("standby", "error", "cancelled") and (seen or second >= 10):
                        dropped = True
                        break
                if not dropped:
                    break
                self.log("error", "Der Drucker hat den Auftrag nach dem Start wieder verworfen")
                raise PrinterError(DROPPED_TEXT)
            attempt += 1
            busy = answer == 11535 or "busy" in msg.lower()
            if not busy or attempt >= 4:
                raise PrinterError(
                    f"Der Drucker ist noch mit der Datei beschäftigt (Code {answer}). Kurz warten und erneut drucken – die "
                    "Datei ist hochgeladen." if busy else
                    "Der Drucker hat den Start abgelehnt" + (f" ({msg})" if msg else "") + ". Läuft noch ein anderer Auftrag?")
            self.log("info", f"Drucker beschäftigt – neuer Startversuch in 6 s ({attempt}/3)")
            await asyncio.sleep(6)
        self.log("info", f"Druck von {name} gestartet")

    # --- camera (FLV pass-through) -----------------------------------------------------------------------------------
    async def flv_stream(self) -> AsyncIterator[bytes]:
        """Starts the camera, yields the FLV stream of the printer and stops the camera afterwards."""
        await self._ensure_connected()
        if not self._cached.cameraStreamUrl:
            self._publish("info", "query")
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._info.wait(), 3)
        url = self._cached.cameraStreamUrl
        if not url:
            raise UnsupportedError("Der Drucker meldet keine Kamera.")
        url = with_host(url, self.host)
        await self._command("video", "startCapture", None)
        try:
            async with http().get(url, timeout=aiohttp.ClientTimeout(total=None, connect=8, sock_read=20)) as r:
                if r.status != 200:
                    raise PrinterError(f"Die Kamera antwortet mit HTTP {r.status}")
                async for chunk in r.content.iter_chunked(64 * 1024):
                    yield chunk
        except PrinterError:
            raise
        except Exception as e:  # noqa: BLE001
            raise wrap_network(e) from e
        finally:
            if self._session is not None and self._session.is_open:
                self._publish("video", "stopCapture")

    async def close(self) -> None:
        self._closed = True
        self._fail_waiters("Verbindung beendet")
        await self._drop()


def _file_md5(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()
