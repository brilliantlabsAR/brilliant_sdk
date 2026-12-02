"""frame.sound.* stubs — sfxr sound-effect API surface (no audio output).

Mirrors firmware 0.8.8 lua_sound.c / sfxr.c: preset names, option defaults
and validation, blocking play vs play_async, and the (true) /
(nil, errstring, errcode) return convention.
"""
from __future__ import annotations

import threading
import time
from typing import Any

from halo_emulator.stubs import _lua
from halo_emulator.stubs._lua import check_integer, check_table

# Preset table from firmware sfxr.c
SOUND_PRESETS = ("pickup", "laser", "explosion", "powerup", "hit", "jump", "blip")

_ENOENT = -2
_EBUSY = -16
_EINVAL = -22


class SoundStub:
    def __init__(self, stop_event: threading.Event) -> None:
        self._stop_event = stop_event
        self._playing_until: float = 0.0
        self._speaker: Any = None  # SpeakerStub, set by build_lua_runtime

    @staticmethod
    def _read_options(opts: Any, func: str) -> tuple[int, int, int]:
        sample_rate, duration_ms, volume = 16000, 1000, 20
        if opts is not None:
            check_table(opts, 2, func)

            def field(name: str, default: int) -> int:
                # luaL_checkinteger on the field: nil keeps the default
                value = opts[name]
                return default if value is None else check_integer(value, -1, func)

            field("seed", 0)  # checked; the emulator synthesizes nothing
            sample_rate = field("sample_rate", sample_rate)
            duration_ms = field("duration_ms", duration_ms)
            volume = field("volume", volume)
            # Loudness fields added in firmware 0.8.28; same ranges as
            # frame.speaker.start{}, checked before the sample rate
            budget = field("budget", 0)
            gain = field("gain", 0)
            if budget != 0 and not 10 <= budget <= 100:
                raise ValueError("budget must be 10-100")
            if not 0 <= gain <= 12:
                raise ValueError("gain must be 0-12 dB")
        if sample_rate not in (8000, 16000):
            raise ValueError("sample_rate must be 8000 or 16000")
        return sample_rate, duration_ms, volume

    def _start(
        self, name: Any, opts: Any, func: str
    ) -> tuple[None, str, int] | None:
        name = _lua.check_string(name, 1, func)
        if isinstance(name, bytes):
            name = name.decode("latin-1")
        _rate, duration_ms, volume = self._read_options(opts, func)
        # Zero or negative means "the default"
        if duration_ms <= 0:
            duration_ms = 1000
        if volume < 0:
            volume = 20
        bad_args = duration_ms > 10000 or volume > 100
        unknown = name not in SOUND_PRESETS
        # play looks the preset up first; play_async checks the options first
        if func == "play":
            bad_args = bad_args and not unknown
        if bad_args:
            return (None, "invalid sound arguments", _EINVAL)
        if unknown:
            return (None, "unknown sound preset", _ENOENT)
        # One owner at a time: a frame.speaker stream or a sound that is
        # still playing keeps the speaker
        if self.is_playing():
            return (None, "speaker is busy", _EBUSY)
        if self._speaker is not None and self._speaker._streaming:
            if func == "play":
                return (None, "speaker is busy", _EBUSY)
            # play_async only queues the sound; its worker then fails to
            # get the speaker and plays nothing, without telling Lua
            return None
        self._playing_until = time.monotonic() + duration_ms / 1000.0
        return None  # success; duration already armed

    def play(self, name: Any = None, opts: Any = None) -> object:
        """Blocking play: returns after the sound's duration has elapsed."""
        err = self._start(name, opts, "play")
        if err is not None:
            return err
        # Block like the hardware does, but stay stoppable
        while time.monotonic() < self._playing_until:
            if self._stop_event.is_set():
                break
            time.sleep(0.005)
        return True

    def play_async(self, name: Any = None, opts: Any = None) -> object:
        err = self._start(name, opts, "play_async")
        if err is not None:
            return err
        return True

    def stop(self) -> None:
        self._playing_until = 0.0

    def is_playing(self) -> bool:
        return time.monotonic() < self._playing_until
