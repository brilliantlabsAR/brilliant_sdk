"""frame.microphone.* stubs — no audio capture, full API surface.

Mirrors firmware 0.8.8 lua_microphone.c: start() config validation,
strictly non-blocking read() semantics (nil when stopped, "" when no data,
partial reads), status(), aec()/voice() toggles and diag().
Feed test audio in with HaloEmulator.inject_microphone_data().
"""
from __future__ import annotations

import math
import struct
import threading
from typing import Any, Callable

from halo_emulator.stubs import _lua
from halo_emulator.stubs._lua import (
    check_integer,
    check_table,
    is_number,
    is_table,
    opt_integer,
    truthy,
)

# Capture ring size on the device
_RING_BYTES = 65536

# Gain used by start{} when none was ever set with gain(n)
_DEFAULT_GAIN = 1

# LE Audio (phone call) microphone defaults (build configuration)
_LE_AUDIO_GAIN = 18
_LE_AUDIO_AEC = True

# frame.microphone.aec_tune() parameters: name -> (is_float, min, max, default)
_AEC_TUNE: dict[str, tuple[bool, float, float, float]] = {
    "sup_beta": (True, 0, 20, 1.0),
    "sup_floor": (True, 0, 1, 0.15),
    "onset_gcap": (True, 0, 1, 0.02),
    "onset_beta": (True, 0, 20, 4.0),
    "onset_floor": (True, 0, 1, 0.02),
    "onset_ms": (False, 0, 10000, 900),
    "onset_hold_ms": (False, 0, 10000, 400),
    "rearm_ms": (False, 20, 60000, 1000),
    "onset_gate_lift": (False, 0, 2, 2),
    "steady_gcap": (True, 0, 1, 0.15),
    "gate_kappa": (True, 0, 4, 0.46),
    "gate_fast_a": (True, 0.001, 1, 0.5),
    "gate_floor_a": (True, 0.0001, 1, 0.01),
    "gate_ratio": (True, 1, 100, 2.0),
    "gate_absfloor": (True, 0, 1e6, 0.9),
    "gate_hang_ms": (False, 0, 10000, 1800),
    "gate_mid_a": (True, 0.001, 1, 0.08),
    "gate_edge_abs": (True, 0, 1e6, 0.6),
    "gate_edge_ratio": (True, 1, 100, 1.4),
    "gate_pref_min": (True, 0, 1e6, 0.05),
    "playback_hold_ms": (False, 0, 10000, 400),
    "fd_mu": (True, 0.05, 1, 0.25),
    "gate_band_hz": (False, 0, 8000, 1000),
    "cap_split_hz": (False, 0, 8000, 750),
    "cap_lo_gcap": (True, 0, 1, 0.6),
    "cap_hi_split_hz": (False, 0, 8000, 1600),
    "cap_hi_gcap": (True, 0, 1, 0.051),
    "gate_kappa_hf": (True, 0, 10, 0.15),
    "gate_hf_hz": (False, 500, 7984, 3000),
    "gate_hf_ratio": (True, 0, 100, 3.0),
    "dtd_mult": (True, 0, 1000, 10.0),
    "dtd_init": (True, 0.05, 2.0, 0.25),
}


def _aec_tune_defaults() -> dict[str, float]:
    return {k: (float(v[3]) if v[0] else int(v[3])) for k, v in _AEC_TUNE.items()}


class MicrophoneStub:
    def __init__(self) -> None:
        self._runtime: Any = None  # lupa runtime, set by build_lua_runtime
        # Gain of the running stream, and the one saved by gain(n)
        self._gain: int = _DEFAULT_GAIN
        self._saved_gain: int | None = None
        self._le_gain: int = _LE_AUDIO_GAIN
        self._le_aec: bool = _LE_AUDIO_AEC
        self._aec_tune: dict[str, float] = _aec_tune_defaults()
        self._aad_cb: Callable | None = None
        self._streaming: bool = False
        self._aec: bool = False
        self._voice: bool = False
        self._use_lc3: bool = False
        self._taken_over: bool = False
        self._bluetooth: Any = None  # BluetoothStub, set by build_lua_runtime
        self._buffer = bytearray()
        self._buffer_lock = threading.Lock()

    def reset(self) -> None:
        """VM start: the firmware drops the AAD callback, stops the stream
        and clears the voice filter (the echo canceller setting stays)."""
        self._aad_cb = None
        self._streaming = False
        self._voice = False
        self._taken_over = False
        with self._buffer_lock:
            self._buffer.clear()

    def start(self, cfg: Any = None) -> None:
        """Follows lua_microphone.c step by step: the order decides what a
        failed call leaves behind."""
        if not is_table(cfg):
            raise ValueError("Expected a configuration table")

        # Reconfiguration: a running stream is torn down before the new
        # config is read, so a start{} that fails leaves the mic stopped
        if self._streaming:
            self._streaming = False
            with self._buffer_lock:
                self._buffer.clear()

        # Any encoder other than "lc3" is PCM
        use_lc3 = cfg["encoder"] in ("lc3", b"lc3")

        sample_rate = opt_integer(cfg["sample_rate"], 8000)
        if sample_rate not in (8000, 16000):
            raise ValueError("Sample rate must be 8000 or 16000")

        bit_depth = opt_integer(cfg["bit_depth"], 16)
        if bit_depth not in (8, 16):
            raise ValueError("Bit depth must be 8 or 16")
        if use_lc3 and bit_depth != 16:
            raise ValueError(
                "Bit depth applies to PCM only (LC3 encodes 16-bit input)"
            )

        # (channels is read but not checked here: a count the driver
        # rejects fails later, which the emulator does not model)

        # Without a gain field the stream uses the gain saved by gain(n)
        saved = _DEFAULT_GAIN if self._saved_gain is None else self._saved_gain
        gain = opt_integer(cfg["gain"], saved)
        if not -10 <= gain <= 10:
            raise ValueError("Gain must be -10 to 10")

        # Applied before the LC3 checks. A field left out means false:
        # start{} does not keep the last value
        self._voice = truthy(cfg["voice"])
        self._aec = truthy(cfg["aec"])

        if use_lc3:
            duration = opt_integer(cfg["duration"], 1000)
            if duration not in (750, 1000):
                raise ValueError("LC3 duration must be 750 or 1000")
            bitrate = opt_integer(cfg["bitrate"], 16000)
            if bitrate % 8000 != 0 or bitrate > 96000:
                raise ValueError("Bitrate must be multiple of 8000 and <= 96000")

        # Everything is checked before the driver is asked for the mic
        if self._bluetooth is not None and self._bluetooth._le_mic_active:
            raise RuntimeError(
                "Failed to initialize microphone (may be occupied by LE Audio)"
            )

        self._gain = gain
        self._use_lc3 = use_lc3
        self._streaming = True

    def read(self, byte_count: Any = None) -> str | None:
        n = check_integer(byte_count, 1, "read")
        if self._taken_over:
            # Reported once, by the first read after a phone took the mic
            self._taken_over = False
            raise RuntimeError("Microphone taken over by LE Audio")
        if n == 0 or n % 2 != 0:
            raise ValueError("Bytes must be positive and even")
        # The count is unsigned on firmware, so a negative one is huge
        if n < 0 or n > 4096:
            raise ValueError("Bytes exceeds maximum of 4096")
        if not self._streaming:
            return None
        with self._buffer_lock:
            if not self._buffer:
                return ""  # streaming but nothing buffered
            to_read = min(len(self._buffer), n)
            if not self._use_lc3:
                to_read -= to_read % 2  # PCM keeps 16-bit sample alignment
            if to_read == 0:
                return ""
            chunk = bytes(self._buffer[:to_read])
            del self._buffer[:to_read]
        return chunk.decode("latin-1")

    def gain(self, val: Any = None) -> int | None:
        if _lua.nargs() == 0:
            # The running stream's gain, else the saved one
            if self._streaming:
                return self._gain
            return _DEFAULT_GAIN if self._saved_gain is None else self._saved_gain
        if not self._streaming:
            raise ValueError("Microphone not initialized")
        val = check_integer(val, 1, "gain")
        if not -10 <= val <= 10:
            raise ValueError("Gain must be -10 to 10")
        self._gain = self._saved_gain = val
        return None

    def le_audio(self, cfg: Any = None) -> Any:
        """frame.microphone.le_audio([{gain=, aec=}]): the microphone a phone
        hears during a call. A field left out goes back to its default."""
        if _lua.nargs() > 0:
            check_table(cfg, 1, "le_audio")
            # -1 (and a field left out) means "the build default"
            gain, aec = opt_integer(cfg["gain"], -1), cfg["aec"]
            if not -1 <= gain <= 30:
                raise ValueError("gain must be 0-30 dB")
            self._le_gain = _LE_AUDIO_GAIN if gain < 0 else gain
            self._le_aec = _LE_AUDIO_AEC if aec is None else truthy(aec)
        t = self._runtime.table()
        t["gain"] = self._le_gain
        t["aec"] = self._le_aec
        return t

    def aec_tune(self, arg: Any = None) -> Any:
        """frame.microphone.aec_tune([table | 'defaults']) — firmware 0.8.18.
        Stores and validates the echo-canceller tuning; it has no effect on
        the (absent) audio. Kept across VM restarts, as on the device."""
        if isinstance(arg, (str, bytes)):
            if arg not in ("defaults", b"defaults"):
                raise ValueError("aec_tune: expected a table or 'defaults'")
            self._aec_tune = _aec_tune_defaults()
        elif _lua.nargs() > 0:
            check_table(arg, 1, "aec_tune")
            new = dict(self._aec_tune)
            for key, value in arg.items():
                name = key if isinstance(key, str) else "?"
                spec = _AEC_TUNE.get(name)
                if spec is None:
                    raise ValueError(f"aec_tune: unknown key '{name}'")
                is_float, lo, hi, _default = spec
                if not is_number(value):
                    raise ValueError(f"aec_tune: {name} must be a number")
                if is_float:
                    # firmware compares and stores a 32-bit float
                    try:
                        value = struct.unpack("f", struct.pack("f", value))[0]
                    except OverflowError:
                        value = math.inf
                    if not lo <= value <= hi:  # NaN fails too
                        raise ValueError(
                            f"aec_tune: {name} must be in [{lo:g}, {hi:g}]"
                        )
                    new[name] = float(f"{value:.7g}")
                else:
                    if (not math.isfinite(value) or value != int(value)
                            or not lo <= value <= hi):
                        raise ValueError(
                            f"aec_tune: {name} must be an integer in "
                            f"[{int(lo)}, {int(hi)}]"
                        )
                    new[name] = int(value)
            # Checks across fields; nothing is applied unless all pass
            if new["onset_hold_ms"] > new["onset_ms"]:
                raise ValueError("aec_tune: onset_hold_ms must be <= onset_ms")
            if new["gate_band_hz"] != 0 and not 500 <= new["gate_band_hz"] <= 8000:
                raise ValueError(
                    "aec_tune: gate_band_hz must be 0 or in [500, 8000]"
                )
            if (new["cap_split_hz"] != 0 and new["cap_hi_split_hz"] != 0
                    and new["cap_hi_split_hz"] <= new["cap_split_hz"]):
                raise ValueError(
                    "aec_tune: cap_hi_split_hz must be 0 or above cap_split_hz"
                )
            if (new["gate_band_hz"] != 0
                    and new["gate_hf_hz"] < new["gate_band_hz"]):
                raise ValueError("aec_tune: gate_hf_hz out of range")
            self._aec_tune = new
        t = self._runtime.table()
        for key, value in self._aec_tune.items():
            t[key] = value
        return t

    def stop(self) -> None:
        self._streaming = False
        with self._buffer_lock:
            self._buffer.clear()

    def status(self) -> str:
        if self._bluetooth is not None and self._bluetooth._le_mic_active:
            return "le_audio"
        return "streaming" if self._streaming else "stopped"

    def aec(self, enable: Any = None) -> bool | None:
        if _lua.nargs() == 0:
            return self._aec
        self._aec = truthy(enable)
        return None

    def voice(self, enable: Any = None) -> bool | None:
        if _lua.nargs() == 0:
            return self._voice
        self._voice = truthy(enable)
        return None

    def diag(self, cmd: Any = None) -> Any:
        cmd = _lua.check_string(cmd, 1, "diag")
        if isinstance(cmd, bytes):
            cmd = cmd.decode("latin-1")
        if cmd == "stats":
            # Real firmware returns canceller/PDM/clock probe counters;
            # the emulator returns an empty table.
            return self._runtime.table() if self._runtime is not None else {}
        if cmd == "zero":
            return None
        raise ValueError(f"unknown diag command '{cmd}'")

    def aad_callback(
        self,
        func: Callable | None = None,
        threshold: Any = None,
        silent_period: Any = None,
    ) -> None:
        # The previous callback is dropped first, so a call that fails
        # leaves none registered
        self._aad_cb = None
        _lua.check_callback(func, "Expected function or nil")
        if func is None:
            return
        threshold = opt_integer(threshold, 90)
        if not 60 <= threshold <= 100:
            raise ValueError("Threshold must be between 60 and 100 dB")
        silent_period = opt_integer(silent_period, 1000)
        if not 0 <= silent_period <= 10000:
            raise ValueError("Silent period must be between 0 and 10000 ms")
        self._aad_cb = func

    # ---- called from Python (test / host injection) ----

    def inject_data(self, data: bytes) -> None:
        """Queue capture bytes for the Lua script to read()."""
        with self._buffer_lock:
            # The device's ring holds 64 KiB. When a chunk does not fit,
            # the oldest data is discarded a whole chunk at a time
            space = _RING_BYTES - len(self._buffer)
            if data and len(data) > space:
                short = len(data) - space
                discard = -(-short // len(data)) * len(data)
                del self._buffer[:discard]
                space = _RING_BYTES - len(self._buffer)
            self._buffer.extend(data[:space])
