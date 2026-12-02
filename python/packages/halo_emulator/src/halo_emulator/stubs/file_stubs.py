"""frame.file.* stubs — the device's filesystem, sandboxed to a directory.

Mirrors Halo firmware lua_file.c: files are binary, a handle reads a line
(without its newline) or a byte count, "w" and "a" handles can be read as
well as written, and errors carry the firmware's text with a negative errno
(Zephyr's number where the host's differs).
"""
from __future__ import annotations

import errno
import os
import shutil
from pathlib import Path
from typing import Any, Callable

from halo_emulator.stubs import _lua
from halo_emulator.stubs._lua import is_number, lua_typename, to_integer


# Zephyr's errno where the host's differs (the common ones, 2, 17, 20, 21,
# 22 and 28, are the same everywhere)
_ZEPHYR_ERRNO = {"ENOTEMPTY": 90, "ENAMETOOLONG": 5, "ELOOP": 5}

_MOUNT = "/lfs"

# One metatable for every handle, as on firmware: a method looks its
# receiver up, so f.read() without the handle is the firmware's error and
# a.read(b) reads from b. The map is weak-keyed: when Lua collects a
# handle its Python file is dropped and closed (a __gc metamethod calling
# into Python is not safe during VM teardown).
_HANDLE_LUA = """
local setmetatable, type, error = setmetatable, type, error
local handles = setmetatable({}, {__mode = 'k'})
local function method(name)
    return function(self, ...)
        local h = handles[self]
        if not h then
            error("bad argument #1 to '" .. name .. "' (FILE* expected, got "
                  .. (self == nil and 'no value' or type(self)) .. ")", 0)
        end
        return h[name](...)
    end
end
local methods = {read = method('read'), write = method('write'),
                 close = method('close')}
local meta = {__index = methods, __close = methods.close, __name = 'FILE*'}
return function(impl)
    local handle = setmetatable({}, meta)
    handles[handle] = impl
    return handle
end
"""


def _code(exc: OSError) -> int:
    """The negative errno the firmware reports for an OS error."""
    name = errno.errorcode.get(exc.errno or errno.EIO, "EIO")
    return -_ZEPHYR_ERRNO.get(name, exc.errno or errno.EIO)


def _check_string(value: Any, arg: int, func: str) -> str:
    """luaL_checkstring: a string, or a number as Lua would print it."""
    if isinstance(value, bytes):
        return value.decode("latin-1")
    if isinstance(value, str):
        return value
    if is_number(value):
        return repr(value) if isinstance(value, float) else str(value)
    got = _lua.got_name(value, arg)
    raise TypeError(
        f"bad argument #{arg} to '{func}' (string expected, got {got})"
    )


def _as_count(value: Any) -> int | None:
    """lua_isnumber/lua_tointeger for read(n): None if not a number."""
    if isinstance(value, (str, bytes)):
        try:
            value = float(value)
        except ValueError:
            return None
    return to_integer(value) if is_number(value) else None


class LuaFileHandle:
    """An open file: the Python side of a Lua file handle."""

    def __init__(
        self, fobj: Any, writable: bool, append: bool, tostring: Callable
    ) -> None:
        self._f = fobj
        self._writable = writable
        self._append = append
        self._tostring = tostring

    def _check_open(self) -> None:
        if self._f is None:
            raise ValueError("attempt to use a closed file")

    def read(self, count: Any = None) -> str | None:
        """read() returns the next line without its newline; read(n) up to
        n bytes. Both return nil at end of file."""
        self._check_open()
        want = _as_count(count)
        if want is not None:
            if want <= 0:
                return ""
            left = os.fstat(self._f.fileno()).st_size - self._f.tell()
            data = self._f.read(min(want, left)) if left > 0 else b""
            return data.decode("latin-1") if data else None
        line = self._f.readline()
        if not line:
            return None
        if line.endswith(b"\n"):
            line = line[:-1]
        return line.decode("latin-1")

    def write(self, data: Any = None) -> None:
        self._check_open()
        if not self._writable:
            raise ValueError("file opened in read-only mode")
        if is_number(data):
            data = self._tostring(data)
        if isinstance(data, str):
            data = data.encode("latin-1")
        if not isinstance(data, bytes):
            raise TypeError(
                "bad argument #2 to 'write' "
                f"(string expected, got {lua_typename(data)})"
            )
        if self._append:
            # the position moves to the end even for an empty write
            self._f.seek(0, os.SEEK_END)
        self._f.write(data)
        # Reads and writes share one position, as on the device
        self._f.flush()

    def close(self) -> None:
        if self._f is not None:
            self._f.close()
            self._f = None


class FileStub:
    def __init__(self, sandbox_dir: Path) -> None:
        self._root = sandbox_dir.resolve()
        self._runtime: Any = None  # lupa runtime, set by build_lua_runtime
        # Turns a Python callable into a guarded Lua function; set by
        # build_lua_runtime
        self._guard: Callable[[Callable], Any] | None = None
        self._new_handle: Any = None
        self._handle_rt: Any = None

    def _safe(self, name: str, too_long: str = "filename too long") -> Path:
        # The firmware prefixes the mount point, so "/a" and "a" are the
        # same file, and builds the path in a 256-byte buffer
        if len(_MOUNT) + 1 + len(name) >= 256:
            raise ValueError(too_long)
        # Lua strings are bytes (latin-1 here); the host name is whatever
        # those bytes mean to the host
        host = os.fsdecode(name.encode("latin-1", "surrogateescape"))
        p = (self._root / host.lstrip("/")).resolve()
        if p != self._root and self._root not in p.parents:
            raise PermissionError(f"Path escape: {name!r}")
        return p

    def read_module(self, filename: str) -> str | None:
        """Source of a module for require(), or None if it cannot be
        opened (which includes a name that leaves the sandbox)."""
        try:
            return self._safe(filename).read_bytes().decode("latin-1")
        except (OSError, ValueError):
            return None

    def open(self, name: Any = None, mode: Any = None) -> Any:
        name = _check_string(name, 1, "open")
        mode = "r" if mode is None else _check_string(mode, 2, "open")
        # Only the first character counts: "rb", "wb" and "r+" are accepted
        py_mode = {"r": "rb", "w": "w+b", "a": "a+b"}.get(mode[:1])
        if py_mode is None:
            raise ValueError("mode must be 'r', 'w', or 'a'")
        path = self._safe(name)
        try:
            fobj = path.open(py_mode)
        except OSError as exc:
            raise OSError(f"cannot open file '{name}': {_code(exc)}") from None
        if mode[0] == "a":
            fobj.seek(0)  # reads start at the top; writes still append
        rt = self._runtime
        if self._handle_rt is not rt:
            self._new_handle = rt.execute(_HANDLE_LUA)
            self._tostring = rt.globals().tostring
            self._handle_rt = rt
        handle = LuaFileHandle(fobj, mode[0] != "r", mode[0] == "a", self._tostring)
        impl = rt.table()
        impl["read"] = self._guard(handle.read)
        impl["write"] = self._guard(handle.write)
        impl["close"] = self._guard(handle.close)
        return self._new_handle(impl)

    def remove(self, name: Any = None) -> None:
        p = self._safe(_check_string(name, 1, "remove"))
        try:
            if p.is_dir():
                p.rmdir()
            else:
                p.unlink()
        except OSError as exc:
            raise OSError(
                f"error removing file/directory: {_code(exc)}"
            ) from None

    def remove_all(self) -> None:
        for item in self._root.iterdir():
            if item.is_dir():
                shutil.rmtree(item)
            else:
                item.unlink()

    def rename(self, old: Any = None, new: Any = None) -> None:
        old = _check_string(old, 1, "rename")
        new = _check_string(new, 2, "rename")
        src = self._safe(old, "source filename too long")
        dst = self._safe(new, "destination filename too long")
        try:
            os.replace(src, dst)
        except OSError as exc:
            raise OSError(
                f"error renaming file/directory: {_code(exc)}"
            ) from None

    def listdir(self, path: Any = None) -> Any:
        """A Lua array of {name=, size=, type=}: type 1 is a file, 2 a
        directory."""
        directory = self._safe(_check_string(path, 1, "listdir"), "path too long")
        try:
            items = sorted(directory.iterdir(), key=lambda p: p.name)
        except OSError as exc:
            raise OSError(f"directory not found: {_code(exc)}") from None
        result = self._runtime.table()
        for i, item in enumerate(items, start=1):
            entry = self._runtime.table()
            is_dir = item.is_dir()
            try:
                size = 0 if is_dir else item.stat().st_size
            except OSError:  # e.g. a dangling symlink on the host
                size = 0
            entry["name"] = os.fsencode(item.name).decode("latin-1")
            entry["size"] = size
            entry["type"] = 2 if is_dir else 1
            result[i] = entry
        return result

    def mkdir(self, path: Any = None) -> None:
        """Creates each missing component; one that already exists is left
        alone, whatever it is."""
        p = self._safe(_check_string(path, 1, "mkdir"), "path too long")
        if p.exists():
            return
        try:
            p.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise OSError(f"error creating directory: {_code(exc)}") from None
