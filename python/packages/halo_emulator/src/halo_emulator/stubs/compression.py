"""frame.compression.* stubs — LZ4 decompression, as lua_compression.c does it."""
from __future__ import annotations

import struct
from typing import Any, Callable

from halo_emulator.stubs import _lua
from halo_emulator.stubs.system import (
    EmulatorRestartException,
    EmulatorStopException,
)

_LZ4F_MAGIC = 0x184D2204
_LZ4F_MAGIC_SKIPPABLE = 0x184D2A50
_EINVAL = 22


class RawLuaError(Exception):
    """An error value to raise in Lua exactly as it is (lua_error): the
    guard adds no position and does not turn it into a string."""

    def __init__(self, value: Any) -> None:
        super().__init__(str(value))
        self.value = value


class CompressionStub:
    def __init__(self) -> None:
        self._process_fn: Callable | None = None
        self._runtime: Any = None  # lupa runtime, set by build_lua_runtime
        self._pcall: Callable | None = None

    def process_function(self, func: Callable | None = None) -> None:
        _lua.check_callback(func)
        self._process_fn = func

    def reset(self) -> None:
        """VM start: the firmware drops the process function."""
        self._process_fn = None
        self._pcall = None

    @staticmethod
    def _header_size(raw: bytes) -> int:
        if len(raw) < 5:
            return -20
        magic = struct.unpack_from("<I", raw)[0]
        if magic & 0xFFFFFFF0 == _LZ4F_MAGIC_SKIPPABLE:
            return 8
        if magic != _LZ4F_MAGIC:
            return -21
        flg = raw[4]
        return 7 + (8 if flg & 0x08 else 0) + (4 if flg & 0x01 else 0)

    def decompress(self, data: Any = None, block_size: Any = None) -> None:
        """One LZ4 block at a time into a `block_size` buffer, one callback
        per block. As on the device there is no support for stored
        (incompressible) blocks, block checksums or blocks that depend on
        the one before, and a block larger than `block_size` fails."""
        import lz4.block

        data = _lua.check_string(data, 1, "decompress")
        raw = data if isinstance(data, bytes) else data.encode("latin-1")
        block_size = _lua.check_integer(block_size, 2, "decompress")
        if block_size <= 0:
            raise ValueError("block_size must be greater than 0")
        if block_size > 1024 * 1024:
            raise ValueError("block_size too large (max 1MB)")
        if self._process_fn is None:
            raise RuntimeError("no process_function registered")

        pos = self._header_size(raw)
        if pos < 0:
            raise ValueError(f"decompression failed: {pos}")
        if self._pcall is None:
            self._pcall = self._runtime.eval(
                "function(f, d) local ok, e = pcall(f, d) return ok, e end"
            )
        while pos + 4 <= len(raw):
            size = struct.unpack_from("<I", raw, pos)[0]
            if size == 0:
                break  # end of frame
            if pos + 4 + size > len(raw):
                # also a stored block: its size has the top bit set
                raise ValueError(f"decompression failed: -{_EINVAL}")
            try:
                out = lz4.block.decompress(
                    raw[pos + 4: pos + 4 + size], uncompressed_size=block_size
                )
            except lz4.block.LZ4BlockError:
                # LZ4_decompress_safe's code is a position in the block,
                # which the host library does not report
                raise ValueError("decompression failed: -1") from None
            if not out:
                return  # a block of no bytes ends the decode, without error
            result = self._pcall(self._process_fn, out.decode("latin-1"))
            ok, err = result if isinstance(result, tuple) else (result, None)
            if not ok:
                if isinstance(
                    err, (EmulatorStopException, EmulatorRestartException)
                ):
                    raise err
                raise RawLuaError(err)  # the callback's own error value
            pos += size + 4
