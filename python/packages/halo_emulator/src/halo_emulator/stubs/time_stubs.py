"""frame.time.* stubs — mirrors firmware 0.8.8 lua_time.c."""
from __future__ import annotations

import datetime
import re
import time as _time
from typing import Any

from halo_emulator.stubs import _lua

# The firmware takes an optional sign, then sscanf("%u:%u"): blanks before
# either number are skipped, each may carry a sign of its own (a negative
# one wraps to a huge unsigned value) and anything after the minutes is
# ignored
_ZONE_RE = re.compile(r"^([+-]?)\s*([+-]?)(\d+):\s*([+-]?)(\d+)")

# The last second the host can break down, less the largest zone offset
_MAX_TIME = 253402300799 - 14 * 3600


class TimeStub:
    def __init__(self, runtime: Any) -> None:
        self._runtime = runtime
        self._tz_offset_minutes: int = 0  # signed total, -720..+840
        # Until the app sets the clock it reads uptime (boot = epoch 0)
        self._utc_base: float = -_time.monotonic()

    # ------------------------------------------------------------------ utc

    def utc(self, timestamp: Any = None) -> float:
        if _lua.nargs() == 0:
            return self._utc_base + _time.monotonic()
        timestamp = float(_lua.check_number(timestamp, 1, "utc"))
        if timestamp < 0:
            raise ValueError("timestamp must be non-negative")
        self._utc_base = timestamp - _time.monotonic()
        # Firmware echoes the set value back
        return timestamp

    # ------------------------------------------------------------------ zone

    def _format_zone(self) -> str:
        total = self._tz_offset_minutes
        magnitude = abs(total)
        sign = "-" if total < 0 else "+"
        return f"{sign}{magnitude // 60:02d}:{magnitude % 60:02d}"

    def zone(self, offset: Any = None) -> str:
        """Get, or set and return, the timezone offset ("±HH:MM").

        Both getter and setter return the normalised stored zone, as the
        firmware does since 0.8.8.
        """
        if _lua.nargs() == 0:
            return self._format_zone()
        offset = _lua.check_string(offset, 1, "zone")
        if isinstance(offset, bytes):
            offset = offset.decode("latin-1")
        m = _ZONE_RE.match(offset)
        if not m:
            raise ValueError("time zone must be in format '+HH:MM' or '-HH:MM'")
        sign = -1 if m.group(1) == "-" else 1
        hour = int(m.group(3))
        minute = int(m.group(5))
        if m.group(2) == "-" and hour:
            hour = 2 ** 32 - hour
        if m.group(4) == "-" and minute:
            minute = 2 ** 32 - minute
        if (sign > 0 and hour > 14) or (sign < 0 and hour > 12):
            raise ValueError("hour must be between -12 and +14")
        if minute not in (0, 30, 45):
            raise ValueError("minute must be 0, 30, or 45")
        if hour == (14 if sign > 0 else 12) and minute != 0:
            raise ValueError("UTC-12 and UTC+14 must have 0 minutes")
        # One signed total, so the sign applies to the minutes as well
        self._tz_offset_minutes = sign * (hour * 60 + minute)
        return self._format_zone()

    # ------------------------------------------------------------------ date

    def date(self, timestamp: Any = None) -> Any:
        if _lua.nargs() == 0:
            ts = self._utc_base + _time.monotonic()
        else:
            ts = float(_lua.check_number(timestamp, 1, "date"))
            if ts < 0:
                raise ValueError("timestamp must be non-negative")
        # Firmware converts to a 64-bit time_t; keep within what the host
        # can break down (a NaN reads as 0)
        ts = int(min(ts, _MAX_TIME)) if ts == ts else 0
        # Firmware applies the zone offset to the UTC timestamp, then
        # breaks it down with gmtime (no host-local timezone involved).
        local = ts + self._tz_offset_minutes * 60
        dt = datetime.datetime.fromtimestamp(local, tz=datetime.timezone.utc)
        t = self._runtime.table()
        t.second = dt.second
        t.minute = dt.minute
        t.hour = dt.hour
        t.day = dt.day
        t.month = dt.month
        t.year = dt.year
        t.weekday = (dt.weekday() + 1) % 7  # firmware: 0 = Sunday
        t["day of year"] = dt.timetuple().tm_yday - 1  # firmware: 0-365
        t["is daylight saving"] = False
        return t
