"""Minimal MQTT 3.1.1 client over TLS for the Anycubic and Bambu brokers (QoS 0, PUBACK for QoS 1) – an asyncio port of
android …/printer/Mqtt.kt (MqttCodec + MqttSession). The printers use self-signed certificates that differ per device,
so the certificate is not checked; the connection stays encrypted and only runs inside the home network.

Written on asyncio streams instead of paho-mqtt: no extra threads, one small task per connection."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import ssl
import struct
from collections.abc import Callable

from ..errors import PrinterError, UnreachableError

log = logging.getLogger("makerslice.mqtt")


def printer_tls_context() -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    # Some printer firmware only offers older cipher suites.
    with contextlib.suppress(ssl.SSLError):
        ctx.set_ciphers("DEFAULT:@SECLEVEL=1")
    return ctx


def network_reason(e: BaseException) -> str:
    """Readable German reason for a network error (networkReason in Mqtt.kt)."""
    if isinstance(e, (asyncio.TimeoutError, TimeoutError)):
        return "Zeitüberschreitung – ist der Drucker eingeschaltet?"
    if isinstance(e, ssl.SSLError):
        return f"Verschlüsselte Verbindung fehlgeschlagen ({e.reason or 'TLS'})"
    if isinstance(e, ConnectionRefusedError):
        return "Verbindung abgelehnt – läuft der Dienst am Drucker (LAN-Modus an)?"
    if isinstance(e, OSError) and e.errno in (65, 113, 101, 51):
        return "Keine Verbindung – ist der Drucker im Heimnetz?"
    if isinstance(e, OSError) and getattr(e, "strerror", None) and "Name" in str(e.strerror):
        return "Adresse unbekannt – stimmt die IP-Adresse?"
    if isinstance(e, (ConnectionError, asyncio.IncompleteReadError, EOFError)):
        return "Verbindung vom Drucker getrennt"
    return str(e) or type(e).__name__


def _string(s: str) -> bytes:
    b = s.encode()
    return struct.pack(">H", len(b)) + b


def _packet(header: int, body: bytes) -> bytes:
    n = len(body)
    length = bytearray()
    while True:
        byte = n % 128
        n //= 128
        length.append(byte | (0x80 if n else 0))
        if not n:
            break
    return bytes([header]) + bytes(length) + body


def connect_packet(client_id: str, username: str | None, password: str | None, keep_alive: int) -> bytes:
    flags = 0x02 | (0x80 if username is not None else 0) | (0x40 if password is not None else 0)
    body = _string("MQTT") + bytes([4, flags]) + struct.pack(">H", keep_alive) + _string(client_id)
    if username is not None:
        body += _string(username)
    if password is not None:
        body += _string(password)
    return _packet(0x10, body)


PINGREQ = bytes([0xC0, 0])
DISCONNECT = bytes([0xE0, 0])


class MqttSession:
    """One MQTT connection with its reader task. Messages arrive in `on_message(topic, payload)` on the event loop;
    `on_closed(reason)` is called once when the connection ends (not after close())."""

    def __init__(self, host: str, port: int, on_message: Callable[[str, bytes], None],
                 on_closed: Callable[[str | None], None]) -> None:
        self.host, self.port = host, port
        self.on_message, self.on_closed = on_message, on_closed
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._tasks: list[asyncio.Task] = []
        self._closed = False
        self._packet_id = 1
        self._connack: asyncio.Future | None = None

    @property
    def is_open(self) -> bool:
        return self._writer is not None and not self._closed

    async def open(self, client_id: str, username: str | None, password: str | None,
                   rejected: Callable[[int], str]) -> None:
        loop = asyncio.get_running_loop()
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port, ssl=printer_tls_context(), server_hostname=None,
                                        limit=4 * 1024 * 1024), 10)
        except (OSError, asyncio.TimeoutError, ssl.SSLError) as e:
            raise UnreachableError(network_reason(e)) from e
        self._connack = loop.create_future()
        self._writer.write(connect_packet(client_id, username, password, keep_alive=60))
        self._tasks = [asyncio.create_task(self._read_loop()), asyncio.create_task(self._ping_loop())]
        try:
            code = await asyncio.wait_for(asyncio.shield(self._connack), 12)
        except asyncio.TimeoutError:
            await self.close()
            raise UnreachableError("Keine Antwort vom MQTT-Broker") from None
        except BaseException:
            await self.close()
            raise
        if code < 0:
            await self.close()
            raise UnreachableError("Verbindung vom Drucker getrennt")
        if code != 0:
            await self.close()
            raise PrinterError(rejected(code))

    async def _read_loop(self) -> None:
        reason = None
        r = self._reader
        assert r is not None
        try:
            while not self._closed:
                # 90 s without anything (pings go out every 30 s) means the connection is dead.
                header = (await asyncio.wait_for(r.readexactly(1), 90))[0]
                length, mult = 0, 1
                for _ in range(4):
                    b = (await r.readexactly(1))[0]
                    length += (b & 0x7F) * mult
                    mult *= 128
                    if not b & 0x80:
                        break
                if length > 8 * 1024 * 1024:
                    raise ConnectionError("MQTT-Paket zu groß")
                body = await r.readexactly(length) if length else b""
                kind = header >> 4
                if kind == 2:  # CONNACK
                    if self._connack and not self._connack.done():
                        self._connack.set_result(body[1] if len(body) >= 2 else -1)
                elif kind == 3:  # PUBLISH
                    qos = (header >> 1) & 3
                    n = struct.unpack(">H", body[:2])[0]
                    topic = body[2:2 + n].decode("utf-8", "replace")
                    pos = 2 + n
                    if qos:
                        pid = body[pos:pos + 2]
                        pos += 2
                        self._send(bytes([0x40, 2]) + pid)
                    try:
                        self.on_message(topic, body[pos:])
                    except Exception:  # noqa: BLE001 – a bad message must not end the connection
                        log.exception("MQTT-Nachricht nicht verarbeitet")
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            reason = network_reason(e)
        if self._connack and not self._connack.done():
            self._connack.set_result(-1)
        if not self._closed:
            self._closed = True
            self._close_transport()
            self.on_closed(reason)

    async def _ping_loop(self) -> None:
        while not self._closed:
            await asyncio.sleep(30)
            with contextlib.suppress(Exception):
                self._send(PINGREQ)

    def _send(self, data: bytes) -> None:
        if self._writer is None or self._closed:
            raise UnreachableError("Nicht verbunden")
        self._writer.write(data)

    def subscribe(self, topic: str) -> None:
        self._packet_id = 1 if self._packet_id >= 65535 else self._packet_id + 1
        self._send(_packet(0x82, struct.pack(">H", self._packet_id) + _string(topic) + bytes([0])))

    def publish(self, topic: str, payload: bytes) -> None:
        self._send(_packet(0x30, _string(topic) + payload))

    async def drain(self) -> None:
        if self._writer is not None and not self._closed:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._writer.drain(), 10)

    def _close_transport(self) -> None:
        if self._writer is not None:
            with contextlib.suppress(Exception):
                self._writer.close()

    async def close(self) -> None:
        if not self._closed:
            self._closed = True
            with contextlib.suppress(Exception):
                if self._writer is not None:
                    self._writer.write(DISCONNECT)
            self._close_transport()
        current = asyncio.current_task()
        for t in self._tasks:
            if t is not current:
                t.cancel()
        for t in self._tasks:
            if t is not current:
                with contextlib.suppress(BaseException):
                    await t
        self._tasks = []
