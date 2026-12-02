"""frame.bluetooth.* stubs — captures sends, dispatches injected data."""
from __future__ import annotations

from typing import Any, Callable

from halo_emulator.stubs import _lua
from halo_emulator.stubs._lua import is_table

from halo_emulator.stubs.system import call_protected

class BluetoothStub:
    def __init__(self) -> None:
        self._connected: bool = True
        self._address_str: str = "AA:BB:CC:DD:EE:FF"
        self._max_len: int = 243  # typical BLE MTU minus overhead
        self._receive_cb: Callable | None = None
        self._receive_buffer_size: int = 4096
        self._interval_ms: float = 30.0
        self._sent: list[bytes] = []
        self._send_listeners: list[Callable[[bytes], None]] = []
        self._runtime: Any = None  # lupa runtime, set by build_lua_runtime
        # LE Audio: whether a phone may open each direction (until reboot)
        self._le_audio_speaker: bool = True
        self._le_audio_mic: bool = True
        # Whether a phone is streaming each direction right now (test hook)
        self._le_speaker_active: bool = False
        self._le_mic_active: bool = False

    # ---- called from Lua ----

    def is_connected(self) -> bool:
        return self._connected

    def address(self) -> str:
        return self._address_str

    def max_length(self) -> int:
        return self._max_len

    def send(self, data: object = None) -> None:
        """Called by Lua to send data to the host. Captured for test inspection."""
        data = _lua.check_string(data, 1, "send")
        raw = data if isinstance(data, bytes) else data.encode("latin-1")
        if not self._connected:
            raise RuntimeError("not connected")
        # One notification per max_length() bytes; an empty string
        # transmits nothing (and still succeeds)
        for i in range(0, len(raw), self._max_len):
            chunk = raw[i: i + self._max_len]
            self._sent.append(chunk)
            for listener in self._send_listeners:
                listener(chunk)

    def add_send_listener(self, listener: Callable[[bytes], None]) -> None:
        """Register a callback invoked (from the Lua thread) on every send."""
        self._send_listeners.append(listener)

    def receive_callback(self, func: Callable | None = None) -> None:
        """Called by Lua to register its incoming-data handler."""
        _lua.check_callback(func)
        self._receive_cb = func

    def receive_buffer_size(self, size: object = None) -> int:
        """Get or set the data receive queue size (firmware range 1024-65536)."""
        if size is not None:
            size = _lua.check_integer(size, 1, "receive_buffer_size")
            if not 1024 <= size <= 65536:
                raise ValueError("size must be between 1024 and 65536 bytes")
            self._receive_buffer_size = size
        return self._receive_buffer_size

    def connection_interval(self, ms: object = None) -> float | None:
        """Get the connection interval, or request one (granted at once here)."""
        if ms is None:
            return self._interval_ms if self._connected else None
        ms = float(_lua.check_number(ms, 1, "connection_interval"))
        if not 7.5 <= ms <= 1000:  # NaN fails too
            raise ValueError("interval must be between 7.5 and 1000 ms")
        if not self._connected:
            raise RuntimeError("not connected")
        # Held in 1.25 ms units, as the link layer does
        self._interval_ms = int(ms / 1.25 + 0.5) * 1.25
        return None

    def le_audio(self, arg: Any = None) -> Any:
        """frame.bluetooth.le_audio([on | {speaker=, mic=}]) — firmware
        0.8.28. No phone ever streams to the emulator, so the two `_active`
        flags are always false."""
        if isinstance(arg, bool):
            self._le_audio_speaker = self._le_audio_mic = arg
        elif is_table(arg):
            speaker, mic = arg["speaker"], arg["mic"]
            if speaker is not None and not isinstance(speaker, bool):
                raise ValueError("speaker must be a boolean")
            if mic is not None and not isinstance(mic, bool):
                raise ValueError("mic must be a boolean")
            if speaker is not None:
                self._le_audio_speaker = speaker
            if mic is not None:
                self._le_audio_mic = mic
        elif arg is not None:
            raise TypeError(
                "bad argument #1 to 'le_audio' "
                "(expected a boolean or {speaker=, mic=})"
            )
        t = self._runtime.table()
        t["speaker"] = self._le_audio_speaker
        t["mic"] = self._le_audio_mic
        t["speaker_active"] = self._le_speaker_active
        t["mic_active"] = self._le_mic_active
        return t

    # ---- called from Python (event dispatch) ----

    def dispatch(self, data: bytes) -> None:
        """Deliver bytes to the Lua receive_callback (called from Lua thread only)."""
        if self._receive_cb is not None:
            # Pass as a latin-1 string so Lua sees it as a byte string
            lua_str = data.decode("latin-1")
            call_protected("Bluetooth", self._receive_cb, lua_str)

    def reset(self) -> None:
        """VM start: the firmware drops the receive callback and puts the
        receive buffer back to its default size."""
        self._receive_cb = None
        self._receive_buffer_size = 4096

    # ---- test observation API ----

    def get_sent(self) -> list[bytes]:
        return list(self._sent)

    def clear_sent(self) -> None:
        self._sent.clear()
