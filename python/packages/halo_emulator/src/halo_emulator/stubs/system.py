"""frame.* system-level stubs (sleep, battery, wakeup, etc.)."""
from __future__ import annotations

import logging
import time
import threading
from typing import Callable, Any

from halo_emulator.event_queue import EventQueue, Event
from halo_emulator.stubs import _lua


class EmulatorStopException(Exception):
    """Raised inside frame.sleep() to break out of a running Lua loop."""


class EmulatorRestartException(Exception):
    """Raised by frame.light_sleep() on wake: the firmware restarts the Lua
    VM and runs main.lua from the top, so the emulator restarts the script."""


_log = logging.getLogger("halo_emulator")


def call_protected(what: str, callback: Callable, *args: Any) -> None:
    """Run a Lua callback as the firmware does: under pcall. An error is
    logged and the script keeps running. A stop or restart raised inside
    the callback (frame.sleep(), frame.light_sleep(), ...) still unwinds."""
    try:
        callback(*args)
    except (EmulatorStopException, EmulatorRestartException):
        raise
    except Exception as exc:
        _log.error("%s callback error: %s", what, exc)


# frame.memory() model. Region sizes are the Halo's two heaps; the baseline
# figures were measured on a Halo Dev Kit at idle and with the microphone
# running. The emulator's own Lua VM is unbounded, so these numbers are a
# model of the device, not a limit the emulator enforces.
_MEM_INTERNAL_TOTAL = 352_256
_MEM_ITCM_TOTAL = 458_752
# In use on an idle device: firmware plus the idle Lua VM. The emulator's own
# idle VM is a different size (it carries the stub bindings), so the model
# counts only what the VM has grown by since it was built: an idle emulator
# reports the free memory an idle device does (764,800)
_MEM_INTERNAL_FIRMWARE = 46_096
_MEM_ITCM_FIRMWARE = 112
# Extra held by firmware while the microphone is running
_MEM_INTERNAL_MIC = 25_888
_MEM_ITCM_MIC = 65_544
# The internal heap is fragmented: its largest free block is about this
# fraction of its free bytes (273,600 of 306,160 at idle). ITCM is not.
_MEM_INTERNAL_LARGEST_NUM = 273_600
_MEM_INTERNAL_LARGEST_DEN = 306_160
# Never report a full heap: firmware would have raised "not enough memory"
_MEM_MIN_FREE = 1_024


# Order in which the firmware's hook drains its event sources (Bluetooth
# data, button, tap, ANCS); events of one source keep their order
_SOURCE_ORDER = {
    "ble": 0,
    "button_single": 1, "button_double": 1, "button_long": 1,
    "imu_tap": 2,
    "ancs": 4,
}

# Event type -> frame.wakeup_source() value
_WAKE_SOURCES = {
    "ble": "ble",
    "button_single": "button",
    "button_double": "button",
    "button_long": "button",
    "imu_tap": "imu",
}


class SystemStub:
    def __init__(
        self,
        event_queue: EventQueue,
        dispatch_fn: Callable[[Event], None],
        stop_event: threading.Event,
    ) -> None:
        self._event_queue = event_queue
        self._dispatch_fn = dispatch_fn
        self._stop_event = stop_event
        self._battery_level: int = 85
        self._battery_voltage: int = 4100  # mV
        self._battery_charging: bool = False
        self._wakeup_src: str = "unknown"  # cold boot
        self._eui: str = "2CF7F10000000001"
        self._stay_awake_flag: bool = False
        # A stop or restart that Lua code caught with pcall: every later
        # frame.* call raises it again, so the script still unwinds (the
        # firmware re-raises on every VM instruction). Cleared by the
        # emulator once the exception has reached it.
        self._interrupt: BaseException | None = None
        # True while callbacks are being delivered
        self._draining: bool = False
        # Installs the dispatch hook; set by build_lua_runtime
        self._arm_hook: Callable[[], None] | None = None
        self._runtime: Any = None  # lupa runtime, set by build_lua_runtime
        self._microphone: Any = None  # MicrophoneStub, set by build_lua_runtime
        self._gc_count: Callable[[], float] | None = None
        # Size of the Lua VM when it was built, set by build_lua_runtime
        self._lua_baseline: int = 0
        # High-water marks for frame.memory(): internal, itcm, combined
        self._mem_peak: list[int] = [0, 0, 0]

    # ---- callback dispatch -------------------------------------------
    # The firmware runs a callback on the Lua thread at the next VM
    # instruction after its event arrives, wherever the script is. No
    # instruction runs inside a blocking C function, so nothing is delivered
    # during frame.sleep(): it is delivered when the sleep returns. Here
    # the events are delivered when a frame.* call returns to Lua (see the
    # guard in lua_runtime) and from a count hook, which covers a loop that
    # calls no frame.* function.

    def pending(self) -> Any:
        """Whether an injected event (or a stop) waits for the Lua thread;
        2 when a stop or restart is unwinding the script."""
        if self._interrupt is not None:
            return 2
        if self._stop_event.is_set():
            return True
        return not self._draining and not self._event_queue.empty()

    def check_stop(self) -> None:
        """Raise if the script is being stopped or restarted. Works inside
        a callback and inside a coroutine, where nothing is dispatched."""
        if self._interrupt is not None:
            raise self._interrupt
        if self._stop_event.is_set():
            self._interrupt = EmulatorStopException("Emulator stopped")
            raise self._interrupt

    def dispatch_pending(self) -> None:
        """Deliver every queued event. Called on the Lua thread only. Not
        re-entered: a callback runs to completion before the next event."""
        self.check_stop()
        if self._draining:
            return
        self._draining = True
        try:
            while True:
                self.check_stop()
                events = self._event_queue.drain()
                if not events:
                    return
                if any(event.type == "stop" for event in events):
                    self._stop_event.set()
                    self.check_stop()
                # The firmware drains one source at a time, in this order
                events.sort(key=lambda e: _SOURCE_ORDER.get(e.type, 9))
                for event in events:
                    self._dispatch_fn(event)
        except (EmulatorStopException, EmulatorRestartException) as exc:
            self._interrupt = exc
            raise
        finally:
            self._draining = False

    def _poll(self, seconds: float) -> None:
        """Block for frame.sleep(): no callback runs until it returns."""
        if self._stop_event.wait(seconds):
            raise EmulatorStopException("Emulator stopped")

    # Sleep-mode wait: callbacks do NOT run while asleep; an injected event
    # is a wake source instead. Returns the wake source ("timeout" when the
    # deadline was reached, or None deadline = wait indefinitely).
    def _wait_for_wake(self, seconds: float | None) -> str:
        deadline = None if seconds is None else time.monotonic() + seconds
        # ANCS events are not a wake source, but they stay pending and are
        # delivered once the script runs again
        held = []
        try:
            while deadline is None or time.monotonic() < deadline:
                if self._stop_event.is_set():
                    raise EmulatorStopException("Emulator stopped")
                for event in self._event_queue.drain():
                    if event.type == "stop":
                        raise EmulatorStopException("Emulator stopped")
                    source = _WAKE_SOURCES.get(event.type)
                    if source is not None:
                        return source
                    if event.type == "ancs":
                        held.append(event)
                time.sleep(0.001)
            return "timeout"
        finally:
            for event in held[:1]:
                self._event_queue.put(event)

    def reset(self) -> None:
        """VM start: stay_awake goes back to false."""
        self._stay_awake_flag = False
        self._draining = False

    @staticmethod
    def _timeout(seconds: Any, func: str) -> float | None:
        """The optional timeout of light_sleep/standby: none (or 0) waits
        indefinitely."""
        if _lua.nargs() == 0:
            return None
        seconds = _lua.check_number(seconds, 1, func)
        if seconds < 0:
            raise ValueError("timeout must be non-negative")
        return float(seconds) if seconds * 1000 >= 1 else None

    def sleep(self, seconds: Any = None) -> None:
        """frame.sleep(s). With no argument (or 0) the firmware deep-sleeps
        (BLE dropped; wake behaves like a reboot) — the emulator stops."""
        if _lua.nargs() == 0:
            raise EmulatorStopException("frame.sleep() deep sleep (shutdown)")
        seconds = _lua.check_number(seconds, 1, "sleep")
        if seconds < 0:
            raise ValueError("sleep duration must be non-negative")
        if seconds == 0:
            raise EmulatorStopException("frame.sleep() deep sleep (shutdown)")
        self._poll(float(seconds))

    def light_sleep(self, seconds: Any = None) -> None:
        """Light sleep: on wake the firmware restarts the Lua VM and runs
        main.lua from the top — nothing after this call executes."""
        self._wakeup_src = self._wait_for_wake(
            self._timeout(seconds, "light_sleep")
        )
        raise EmulatorRestartException("light_sleep wake")

    def standby(self, seconds: Any = None) -> None:
        """Standby resumes in place: execution continues after the call."""
        self._wakeup_src = self._wait_for_wake(
            self._timeout(seconds, "standby")
        )

    def yield_(self) -> None:
        """frame.yield(): gives pending callbacks a place to run (they run
        as this call returns, like after any other frame.* call)."""
        if self._stop_event.is_set():
            raise EmulatorStopException("Emulator stopped")

    def stay_awake(self, enabled: Any = None) -> bool | None:
        n = _lua.nargs()
        if n > 1:
            raise TypeError("expected 0 or 1 arguments")
        if n == 0:
            return self._stay_awake_flag
        if not isinstance(enabled, bool):
            raise TypeError(
                "bad argument #1 to 'stay_awake' "
                f"(boolean expected, got {_lua.lua_typename(enabled)})"
            )
        self._stay_awake_flag = enabled
        return None

    def reboot(self) -> None:
        raise EmulatorStopException("frame.reboot() called")

    # Firmware pushes both battery readings as floats (85.0, 4100.0)
    def battery_level(self) -> float:
        return float(self._battery_level)

    def battery_voltage(self) -> float:
        return float(self._battery_voltage)

    def battery_charging(self) -> bool:
        return self._battery_charging

    def ship_mode(self) -> None:
        if self._battery_charging:
            raise RuntimeError("cannot enter ship mode while charging")
        raise EmulatorStopException("frame.ship_mode() called")

    def charge(self, enable: bool | None = None) -> None:
        pass

    def wakeup_source(self) -> str:
        return self._wakeup_src

    def get_eui(self) -> str:
        return self._eui

    def memory(self) -> Any:
        """frame.memory() (firmware 0.8.34): heap statistics in bytes.

        `lua` is the real size of the emulator's Lua VM. The rest models the
        Halo's two heaps: what the VM has grown by since it was built fills
        the internal heap first, then ITCM, on top of an idle device's use,
        and a running microphone holds what it does on the device.
        `peak` is the highest use seen by any frame.memory() call.
        """
        rt = self._runtime
        if self._gc_count is None:
            self._gc_count = rt.eval(
                "function() return collectgarbage('count') end"
            )
        lua_bytes = int(self._gc_count() * 1024)

        fw_internal = _MEM_INTERNAL_FIRMWARE
        fw_itcm = _MEM_ITCM_FIRMWARE
        if self._microphone is not None and self._microphone._streaming:
            fw_internal += _MEM_INTERNAL_MIC
            fw_itcm += _MEM_ITCM_MIC

        grown = max(0, lua_bytes - self._lua_baseline)
        lua_internal = min(
            grown, _MEM_INTERNAL_TOTAL - _MEM_MIN_FREE - fw_internal
        )
        lua_itcm = min(
            grown - lua_internal, _MEM_ITCM_TOTAL - _MEM_MIN_FREE - fw_itcm
        )
        used = (fw_internal + lua_internal, fw_itcm + lua_itcm)
        free = (_MEM_INTERNAL_TOTAL - used[0], _MEM_ITCM_TOTAL - used[1])
        largest = (
            free[0] * _MEM_INTERNAL_LARGEST_NUM // _MEM_INTERNAL_LARGEST_DEN,
            free[1],
        )
        peak = self._mem_peak
        peak[0] = max(peak[0], used[0])
        peak[1] = max(peak[1], used[1])
        peak[2] = max(peak[2], used[0] + used[1])

        def stats(total: int, free_: int, largest_: int, peak_: int) -> Any:
            t = rt.table()
            t["total"] = total
            t["free"] = free_
            t["largest"] = largest_
            t["peak"] = peak_
            return t

        result = stats(
            _MEM_INTERNAL_TOTAL + _MEM_ITCM_TOTAL,
            free[0] + free[1],
            max(largest),
            peak[2],
        )
        result["lua"] = lua_bytes
        regions = rt.table()
        regions["internal"] = stats(
            _MEM_INTERNAL_TOTAL, free[0], largest[0], peak[0]
        )
        regions["itcm"] = stats(_MEM_ITCM_TOTAL, free[1], largest[1], peak[1])
        result["regions"] = regions
        return result

    def get_se_revision(self) -> str:
        return "0.0.0"

    def watchdog_last_reset(self) -> None:
        """frame.watchdog.last_reset(): the record of the last reset that
        kept RAM (a watchdog reset after a hang, a reset after a CPU fault,
        or a CPU lockup). The emulator never takes one, so there is no record."""
        return None
