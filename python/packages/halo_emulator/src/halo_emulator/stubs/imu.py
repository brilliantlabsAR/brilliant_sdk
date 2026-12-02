"""frame.imu.* stubs."""
from __future__ import annotations

from typing import Any, Callable

TAP_KINDS = ("single", "double", "triple")

# Firmware defaults (bma580_driver.c tap detector config, 0.8.8)
_TAP_CONFIG_DEFAULTS: dict[str, Any] = {
    "mode": "normal",
    "axis": "z",
    "threshold": 200,
    "max_peaks": 6,
    "gesture_duration": 30,
    "wait_for_timeout": True,
    "peak_duration": 4,
    "shock_duration": 6,
    "quiet_between_taps": 8,
    "quiet_after_gesture": 6,
}

# Valid ranges for the integer tap_config fields
_TAP_CONFIG_RANGES: dict[str, tuple[int, int]] = {
    "threshold": (0, 1023),
    "max_peaks": (0, 7),
    "gesture_duration": (0, 63),
    "peak_duration": (0, 15),
    "shock_duration": (0, 15),
    "quiet_between_taps": (0, 15),
    "quiet_after_gesture": (0, 15),
}

# The order the firmware applies them in
_TAP_CONFIG_KEYS = (
    "threshold", "max_peaks", "gesture_duration", "wait_for_timeout",
    "peak_duration", "shock_duration", "quiet_between_taps",
    "quiet_after_gesture",
)

_TAP_MODES = ("sensitive", "normal", "robust")
_TAP_AXES = ("x", "y", "z")


from halo_emulator.stubs import _lua
from halo_emulator.stubs.system import call_protected

# Accelerometer rates and ranges the driver accepts (bma580_driver.c)
_ACCEL_RATES = (1, 3, 6, 12, 25, 50, 100, 200, 400, 800, 1600)
_ACCEL_SCALES = (2, 4, 8, 16)


class ImuStub:
    def __init__(self, runtime: Any) -> None:
        """
        `runtime` is the lupa LuaRuntime instance, needed to construct Lua tables
        so that Lua code can call pairs() on the returned values.
        """
        self._runtime = runtime
        self._tap_cb: Callable | None = None
        self._tap_config: dict[str, Any] = dict(_TAP_CONFIG_DEFAULTS)
        self._pitch: float = 0.0
        self._roll: float = 0.0
        self._compass = {"x": 0, "y": 0, "z": 0}
        self._accel = {"x": 0, "y": 0, "z": 0}

    # ---- called from Lua ----

    def tap_callback(self, func: Callable | None = None) -> None:
        _lua.check_callback(func)
        self._tap_cb = func

    def _check_option(self, value: Any, options: tuple[str, ...]) -> str:
        """luaL_checkoption(L, -1, NULL, options)."""
        if _lua.is_number(value):
            value = _lua.number_text(value)
        if isinstance(value, bytes):
            value = value.decode("latin-1")
        if not isinstance(value, str):
            raise TypeError(
                "bad argument #-1 to 'tap_config' "
                f"(string expected, got {_lua.lua_typename(value)})"
            )
        if value not in options:
            raise ValueError(
                f"bad argument #-1 to 'tap_config' (invalid option '{value}')"
            )
        return value

    def tap_config(self, options: Any = None) -> Any:
        """Get or update the tap-detector tuning (firmware tap_config()).

        With a table it applies the fields and returns nothing; a field that
        fails leaves the ones before it applied, as on the device.
        """
        if options is None:
            t = self._runtime.table()
            for key, val in self._tap_config.items():
                t[key] = val
            return t
        if not _lua.is_table(options):
            raise TypeError("expected table or nil")
        mode = options["mode"]
        if mode is not None:
            self._tap_config["mode"] = self._check_option(mode, _TAP_MODES)
        axis = options["axis"]
        if axis is not None:
            self._tap_config["axis"] = self._check_option(axis, _TAP_AXES)
        for key in _TAP_CONFIG_KEYS:
            val = options[key]
            if val is None:
                continue
            if key == "wait_for_timeout":
                self._tap_config[key] = _lua.truthy(val)
                continue
            if _lua.lua_typename(_lua._str_to_number(val)) != "number":
                raise TypeError(f"{key} must be a number")
            val = _lua.opt_integer(val, 0)
            lo, hi = _TAP_CONFIG_RANGES[key]
            if not lo <= val <= hi:
                raise ValueError(f"failed to set {key}: -22")
            self._tap_config[key] = val
        return None

    def direction(self) -> Any:
        t = self._runtime.table()
        t.pitch = self._pitch
        t.roll = self._roll
        # heading is a deliberate stub on the firmware: always 0.0
        # (compute a compass heading host-side from raw()).
        t.heading = 0.0
        return t

    def raw(self) -> Any:
        compass = self._runtime.table()
        compass.x = float(self._compass["x"])
        compass.y = float(self._compass["y"])
        compass.z = float(self._compass["z"])
        accel = self._runtime.table()
        accel.x = float(self._accel["x"])
        accel.y = float(self._accel["y"])
        accel.z = float(self._accel["z"])
        t = self._runtime.table()
        t.compass = compass
        t.accelerometer = accel
        return t

    def config(self, options: Any = None) -> None:
        """Validated as the driver does; the emulator has no sample rate."""
        if not _lua.is_table(options):
            raise TypeError("expected table argument")
        accel = options["accelerometer"]
        if _lua.is_table(accel):
            for key, label, valid in (
                ("sampling_frequency", "sampling frequency", _ACCEL_RATES),
                ("full_scale", "full scale", _ACCEL_SCALES),
            ):
                val = accel[key]
                if _lua.lua_typename(_lua._str_to_number(val)) != "number":
                    continue
                if _lua.opt_integer(val, 0) not in valid:
                    raise ValueError(
                        f"failed to set accelerometer {label}: -22"
                    )
        magnetometer = options["magnetometer"]
        if _lua.is_table(magnetometer) and _lua.is_number(
            _lua._str_to_number(magnetometer["full_scale"])
        ):
            # The magnetometer driver has no settable range (-ENOTSUP);
            # its sampling frequency is accepted
            raise ValueError("failed to set magnetometer full scale: -134")

    # ---- called from event dispatch (Lua thread) ----

    def fire_tap(self, kind: str = "single") -> None:
        """One callback per gesture, with the tap kind — as firmware 0.8.8."""
        if self._tap_cb is not None:
            call_protected("Tap", self._tap_cb, kind)

    def reset(self) -> None:
        """VM start: the firmware drops the tap callback (tap_config stays)."""
        self._tap_cb = None

    # ---- called from Python (test / REPL) ----

    def set_direction(self, pitch: float, roll: float, heading: float = 0.0) -> None:
        # `heading` is accepted for backwards compatibility but ignored:
        # the firmware always reports heading = 0.0.
        self._pitch = float(pitch)
        self._roll = float(roll)

    def set_raw(
        self,
        compass: tuple[float, float, float],
        accel: tuple[float, float, float],
    ) -> None:
        self._compass = {"x": compass[0], "y": compass[1], "z": compass[2]}
        self._accel = {"x": accel[0], "y": accel[1], "z": accel[2]}
