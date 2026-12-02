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
_LZ4F_MIN_HEADER_SIZE = 7  # magic, FLG, BD, header checksum
_FLG_VERSION_MASK, _FLG_VERSION_01 = 0xC0, 0x40
_FLG_BLOCK_INDEP = 0x20
_FLG_BLOCK_CHECKSUM = 0x10
_FLG_CONTENT_SIZE = 0x08
_FLG_CONTENT_CHECKSUM = 0x04
_FLG_DICT_ID = 0x01
_BLOCK_UNCOMPRESSED = 0x80000000

# decompress() error codes
_TRUNCATED = -20
_BAD_MAGIC = -21
_EINVAL = -22
_ENOTSUP = -134


class _Failed(Exception):
    """Decoding stopped with this firmware status code."""

    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.status = status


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

    def decompress(self, data: Any = None, block_size: Any = None) -> None:
        """Decode LZ4 frames into a `block_size` buffer, one callback per
        block, as the firmware's decoder does.

        Compressed and stored blocks are supported. Block and content
        checksums are skipped, not verified. A linked block may refer back
        into the block before it and no further. Skippable frames are
        skipped, several frames may follow one another, and bytes after a
        complete frame are ignored. A block larger than `block_size` fails.
        """
        data = _lua.check_string(data, 1, "decompress")
        raw = data if isinstance(data, bytes) else data.encode("latin-1")
        block_size = _lua.check_integer(block_size, 2, "decompress")
        if block_size <= 0:
            raise ValueError("block_size must be greater than 0")
        if block_size > 1024 * 1024:
            raise ValueError("block_size too large (max 1MB)")
        if self._process_fn is None:
            raise RuntimeError("no process_function registered")
        if self._pcall is None:
            self._pcall = self._runtime.eval(
                "function(f, d) local ok, e = pcall(f, d) return ok, e end"
            )
        try:
            self._decode(raw, block_size)
        except _Failed as e:
            raise ValueError(f"decompression failed: {e.status}") from None

    def _deliver(self, out: bytes) -> None:
        if self._process_fn is None:
            return  # cleared by the callback itself: later blocks are dropped
        result = self._pcall(self._process_fn, out.decode("latin-1"))
        ok, err = result if isinstance(result, tuple) else (result, None)
        if not ok:
            if isinstance(err, (EmulatorStopException, EmulatorRestartException)):
                raise err
            raise RawLuaError(err)  # the callback's own error value

    def _decode(self, raw: bytes, block_size: int) -> None:
        """decompress_lz4() in lua_compression.c."""
        import lz4.block

        end = len(raw)
        if end < 4:
            raise _Failed(_TRUNCATED)
        pos = 0
        decoded_frame = False
        while pos < end:
            magic = struct.unpack_from("<I", raw, pos)[0] if end - pos >= 4 else 0
            skippable = magic & 0xFFFFFFF0 == _LZ4F_MAGIC_SKIPPABLE
            if decoded_frame and magic != _LZ4F_MAGIC and not skippable:
                return  # trailing bytes after a complete frame are ignored
            if end - pos < 4:
                raise _Failed(_TRUNCATED)
            if skippable:
                if end - pos < 8:
                    raise _Failed(_TRUNCATED)
                length = struct.unpack_from("<I", raw, pos + 4)[0]
                if end - pos - 8 < length:
                    raise _Failed(_TRUNCATED)
                pos += 8 + length
                continue
            if magic != _LZ4F_MAGIC:
                raise _Failed(_BAD_MAGIC)
            if end - pos < _LZ4F_MIN_HEADER_SIZE:
                raise _Failed(_TRUNCATED)
            flg = raw[pos + 4]
            header_size = (
                _LZ4F_MIN_HEADER_SIZE
                + (8 if flg & _FLG_CONTENT_SIZE else 0)
                + (4 if flg & _FLG_DICT_ID else 0)
            )
            if end - pos < header_size:
                raise _Failed(_TRUNCATED)
            if flg & _FLG_VERSION_MASK != _FLG_VERSION_01 or flg & _FLG_DICT_ID:
                raise _Failed(_ENOTSUP)
            linked = not flg & _FLG_BLOCK_INDEP
            block_checksum = 4 if flg & _FLG_BLOCK_CHECKSUM else 0
            prev: bytes | None = None
            ended = False
            pos += header_size
            while end - pos >= 4:
                word = struct.unpack_from("<I", raw, pos)[0]
                pos += 4
                if word == 0:  # end mark, then the optional content checksum
                    if flg & _FLG_CONTENT_CHECKSUM:
                        if end - pos < 4:
                            break
                        pos += 4
                    ended = True
                    break
                size = word & ~_BLOCK_UNCOMPRESSED
                if end - pos < size + block_checksum:
                    raise _Failed(_TRUNCATED)
                block = raw[pos:pos + size]
                if word & _BLOCK_UNCOMPRESSED:
                    if size > block_size:
                        raise _Failed(_EINVAL)
                    out = block
                else:
                    try:
                        if linked and prev is not None:
                            out = lz4.block.decompress(
                                block, uncompressed_size=block_size, dict=prev
                            )
                        else:
                            out = lz4.block.decompress(
                                block, uncompressed_size=block_size
                            )
                    except lz4.block.LZ4BlockError:
                        raise _Failed(_EINVAL) from None
                pos += size + block_checksum
                if out:  # a block of no bytes is skipped
                    self._deliver(bytes(out))
                if linked:
                    prev = bytes(out)
            if not ended:
                raise _Failed(_TRUNCATED)
            decoded_frame = True
