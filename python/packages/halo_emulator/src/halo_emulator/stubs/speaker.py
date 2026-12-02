"""frame.speaker.* stubs — no audio output, firmware-faithful validation.

Mirrors firmware 0.8.9 lua_speaker.c: start() config validation including
the per-stream `gain` and `budget` loudness fields added in 0.8.9, volume()
getter/setter semantics, play() stream-state checks. No audio is produced.
"""
from __future__ import annotations

from typing import Any

from halo_emulator.stubs import _lua
from halo_emulator.stubs._lua import check_table, is_table, opt_integer

# frame.speaker.stats() counters, in firmware order. The emulator plays no
# audio, so only the ones a script drives directly ever move: starts,
# restarts, updates, pcm_bytes and frames_decoded.
_STATS_KEYS = (
    "starts", "restarts", "updates", "ble_writes", "ble_bytes",
    "ble_rejected", "ble_rejected_bytes", "ble_flushed_bytes", "ring_bytes",
    "ring_peak", "frames_decoded", "frames_plc", "frames_muted",
    "mute_events", "decode_errors", "bytes_misaligned",
    "frames_dropped_stop", "frames_write_failed", "pcm_bytes",
    "pcm_bytes_failed", "blocks_played", "silence_blocks",
    "blocks_discarded", "drain_timeouts", "i2s_errors",
)

# LE Audio playback defaults (build configuration)
_LE_AUDIO_BUDGET = 0
_LE_AUDIO_GAIN = 6


class SpeakerStub:
    def __init__(self) -> None:
        self._runtime: Any = None  # lupa runtime, set by build_lua_runtime
        self._volume: int = 50
        self._streaming: bool = False
        # Format and budget of the running stream, to tell a restart from
        # an update; LC3 bytes per frame per channel (0 for PCM)
        self._format: tuple | None = None
        self._lc3_frame_bytes: int = 0
        self._use_lc3: bool = False
        self._channels: int = 1
        # Counters since boot, and their value at the last stats(true)
        self._stats: dict[str, int] = dict.fromkeys(_STATS_KEYS, 0)
        self._stats_base: dict[str, int] = dict(self._stats)
        self._invert_left: bool = False
        self._invert_right: bool = False
        self._le_budget: int = _LE_AUDIO_BUDGET
        self._le_gain: int = _LE_AUDIO_GAIN
        self._sound: Any = None  # SoundStub, set by build_lua_runtime
        self._bluetooth: Any = None  # BluetoothStub, likewise

    def reset(self) -> None:
        """VM start: the firmware stops the stream."""
        self._streaming = False
        self._format = None

    def start(self, cfg: Any = None) -> None:
        # start() while streaming is a legal stop-and-reconfigure on firmware
        if not is_table(cfg):
            raise ValueError("Expected a configuration table")

        def opt(name: str, default: int) -> int:
            # lua_isnumber ? lua_tointeger : default
            return opt_integer(cfg[name], default)

        # Firmware treats any encoder other than "lc3" as pcm — no validation
        use_lc3 = cfg["encoder"] in ("lc3", b"lc3")

        sample_rate = opt("sample_rate", 8000)
        if sample_rate not in (8000, 16000):
            raise ValueError("Sample rate must be 8000 or 16000")

        channels = opt("channels", 1)
        if channels not in (1, 2):
            raise ValueError("Channels must be 1 or 2")

        bit_depth = opt("bit_depth", 16)
        if bit_depth != 16:
            raise ValueError("Bit depth must be 16")

        duration = bitrate = 0
        if use_lc3:
            duration = opt("duration", 1000)
            if duration not in (750, 1000):
                raise ValueError("LC3 duration must be 750 or 1000")
            bitrate = opt("bitrate", 16000)
            if bitrate % 8000 != 0 or bitrate > 96000:
                raise ValueError("Bitrate must be multiple of 8000 and <= 96000")

        volume = opt("volume", 50)
        if not 0 <= volume <= 100:
            raise ValueError("Volume must be 0-100")

        gain = opt("gain", 0)
        if not 0 <= gain <= 12:
            raise ValueError("Gain must be 0-12 dB")

        budget = opt("budget", 0)
        if budget != 0 and not 10 <= budget <= 100:
            raise ValueError("Budget must be 10-100")

        # A start on a running stream with the same format and budget only
        # updates volume and gain; anything else (re)starts the stream
        fmt = (use_lc3, sample_rate, channels, duration, bitrate, budget)
        if not self._streaming and (
            (self._sound is not None and self._sound.is_playing())
            or (self._bluetooth is not None
                and self._bluetooth._le_speaker_active)
        ):
            raise RuntimeError(
                "Failed to initialize speaker (may be occupied by LE Audio)"
            )
        if self._streaming and fmt == self._format:
            self._stats["updates"] += 1
        else:
            if self._streaming:
                self._stats["restarts"] += 1
            self._stats["starts"] += 1
        self._format = fmt
        self._channels = channels
        # duration is in 10 us units (1000 = 10 ms)
        self._use_lc3 = use_lc3
        self._lc3_frame_bytes = max(0, bitrate * duration // 800000)
        self._volume = volume
        self._streaming = True

    def play(self, data: Any = None) -> None:
        data = _lua.check_string(data, 1, "play")
        if not self._streaming:
            raise ValueError("Speaker not started")
        # empty data returns cleanly on firmware; audio itself is not emulated
        size = len(data)
        if size == 0:
            return
        if self._use_lc3:
            total = self._lc3_frame_bytes * self._channels
            if total == 0 or size % total != 0:
                raise ValueError(
                    f"Invalid LC3 data size: {size} "
                    f"(expected multiple of {total})"
                )
            self._stats["frames_decoded"] += size // self._lc3_frame_bytes
        else:
            self._stats["pcm_bytes"] += size

    def volume(self, val: Any = None) -> int | None:
        if _lua.nargs() == 0:
            return self._volume
        if not self._streaming:
            raise ValueError("Speaker not initialized")
        val = _lua.check_integer(val, 1, "volume")
        if not 0 <= val <= 100:
            raise ValueError("Volume must be 0-100")
        self._volume = val
        return None

    def stop(self) -> None:
        # no-op when already stopped, as on firmware
        self._streaming = False

    def stats(self, reset: Any = None) -> Any:
        """frame.speaker.stats([reset]) — firmware 0.8.17. Counters since
        boot or the last stats(true); ring_bytes and ring_peak are levels."""
        t = self._runtime.table()
        t["streaming"] = self._streaming
        for key in _STATS_KEYS:
            if key in ("ring_bytes", "ring_peak"):
                t[key] = self._stats[key]
            else:
                t[key] = self._stats[key] - self._stats_base[key]
        if reset is not None and reset is not False:
            self._stats_base = dict(self._stats)
        return t

    def invert(self, cfg: Any = None) -> Any:
        """frame.speaker.invert([{left=, right=, save=}]) — firmware 0.8.26.
        `save` only chooses whether the setting outlives a reboot."""
        if cfg is not None:
            check_table(cfg, 1, "invert")
            left, right, save = cfg["left"], cfg["right"], cfg["save"]
            for value in (left, right, save):
                if value is not None and not isinstance(value, bool):
                    raise ValueError("left, right and save must be booleans")
            if left is not None:
                self._invert_left = left
            if right is not None:
                self._invert_right = right
        t = self._runtime.table()
        t["left"] = self._invert_left
        t["right"] = self._invert_right
        return t

    def le_audio(self, cfg: Any = None) -> Any:
        """frame.speaker.le_audio([{budget=, gain=}]) — firmware 0.8.20.
        A field left out goes back to its build default."""
        if _lua.nargs() > 0:
            check_table(cfg, 1, "le_audio")
            # -1 (and a field left out) means "the build default"
            budget = opt_integer(cfg["budget"], -1)
            gain = opt_integer(cfg["gain"], -1)
            if (budget < -1 or budget > 100 or 0 < budget < 10
                    or gain < -1 or gain > 12):
                raise ValueError("budget must be 0 or 10-100, gain 0-12 dB")
            self._le_budget = _LE_AUDIO_BUDGET if budget < 0 else budget
            self._le_gain = _LE_AUDIO_GAIN if gain < 0 else gain
        t = self._runtime.table()
        t["budget"] = self._le_budget
        t["gain"] = self._le_gain
        return t
