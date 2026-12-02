"""frame.button.* stubs."""
from __future__ import annotations

from typing import Callable

from halo_emulator.stubs import _lua
from halo_emulator.stubs.system import call_protected


class ButtonStub:
    def __init__(self) -> None:
        self._single_cb: Callable | None = None
        self._double_cb: Callable | None = None
        self._long_cb: Callable | None = None

    # ---- called from Lua ----

    def single(self, func: Callable | None = None) -> None:
        _lua.check_callback(func)
        self._single_cb = func

    def double(self, func: Callable | None = None) -> None:
        _lua.check_callback(func)
        self._double_cb = func

    def long(self, func: Callable | None = None) -> None:
        _lua.check_callback(func)
        self._long_cb = func

    def reset(self) -> None:
        """VM start: the firmware drops every registered callback."""
        self._single_cb = self._double_cb = self._long_cb = None

    # ---- called from event dispatch (Lua thread) ----

    def fire_single(self) -> None:
        if self._single_cb is not None:
            call_protected("Button", self._single_cb)

    def fire_double(self) -> None:
        if self._double_cb is not None:
            call_protected("Button", self._double_cb)

    def fire_long(self) -> None:
        if self._long_cb is not None:
            call_protected("Button", self._long_cb)
