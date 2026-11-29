"""Printer drivers, one per connection kind (moonraker, anycubicLAN, bambuLAN); make(connection) -> Driver."""
from __future__ import annotations

from ..models import PrinterConnection
from .base import Driver


def make(conn: PrinterConnection) -> Driver:
    if conn.kind == "anycubicLAN":
        from .anycubic import AnycubicDriver
        return AnycubicDriver(conn)
    if conn.kind == "bambuLAN":
        from .bambu import BambuDriver
        return BambuDriver(conn)
    from .moonraker import MoonrakerDriver
    return MoonrakerDriver(conn)
