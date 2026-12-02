"""frame.file.* stubs — the device's filesystem, sandboxed to a directory.

Mirrors Halo firmware lua_file.c: files are binary, a handle reads a line
(without its newline) or a byte count, "w" and "a" handles can be read as
well as written, and errors carry the firmware's text with a negative errno.
"""
from __future__ import annotations

import errno
import shutil
from pathlib import Path
from typing import Any, Callable

from halo_emulator.stubs._lua import is_number, lua_typename, to_integer


def _code(exc: OSError) -> int:
    """The negative errno the firmware reports for an OS error."""
    return -(exc.errno or errno.EIO)


class LuaFileHandle:
    """An open file. Its methods are called from Lua as f:read(), so each
    takes the handle table itself as its first argument."""

    def __init__(self, fobj: Any, writable: bool, tostring: Callable) -> None:
        self._f = fobj
        self._writable = writable
        self._tostring = tostring

    def _check_open(self) -> None:
        if self._f is None:
            raise ValueError("attempt to use a closed file")

    def read(self, _self: Any = None, count: Any = None) -> str | None:
        """read() returns the next line without its newline; read(n) up to
        n bytes. Both return nil at end of file."""
        self._check_open()
        if is_number(count):
            want = to_integer(count)
            if want <= 0:
                return ""
            data = self._f.read(want)
            return data.decode("latin-1") if data else None
        line = self._f.readline()
        if not line:
            return None
        if line.endswith(b"\n"):
            line = line[:-1]
        return line.decode("latin-1")

    def write(self, _self: Any = None, data: Any = None) -> None:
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
        self._f.write(data)
        # Reads and writes share one position, as on the device
        self._f.flush()

    def close(self, _self: Any = None) -> None:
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

    def _safe(self, name: Any) -> Path:
        # The firmware prefixes the mount point, so "/a" and "a" are the
        # same file
        p = (self._root / str(name).lstrip("/")).resolve()
        if p != self._root and self._root not in p.parents:
            raise PermissionError(f"Path escape: {name!r}")
        return p

    def open(self, name: Any = None, mode: Any = None) -> Any:
        mode = "r" if mode is None else str(mode)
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
        handle = LuaFileHandle(fobj, mode[0] != "r", rt.globals().tostring)
        methods = rt.table()
        methods["read"] = self._guard(handle.read)
        methods["write"] = self._guard(handle.write)
        methods["close"] = self._guard(handle.close)
        meta = rt.table()
        meta["__index"] = methods
        meta["__close"] = methods["close"]  # local f <close> = ...
        # No __gc: when Lua collects the handle its methods go with it,
        # which drops the last reference to the Python file and closes it
        meta["__name"] = "FILE*"
        return rt.globals().setmetatable(rt.table(), meta)

    def remove(self, name: Any = None) -> None:
        p = self._safe(name)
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
        src, dst = self._safe(old), self._safe(new)
        try:
            src.rename(dst)
        except OSError as exc:
            raise OSError(
                f"error renaming file/directory: {_code(exc)}"
            ) from None

    def listdir(self, path: Any = None) -> Any:
        """A Lua array of {name=, size=, type=}: type 1 is a file, 2 a
        directory."""
        if not isinstance(path, (str, bytes)) and not is_number(path):
            got = "no value" if path is None else lua_typename(path)
            raise TypeError(
                f"bad argument #1 to 'listdir' (string expected, got {got})"
            )
        directory = self._safe(path)
        try:
            items = sorted(directory.iterdir(), key=lambda p: p.name)
        except OSError as exc:
            raise OSError(f"directory not found: {_code(exc)}") from None
        result = self._runtime.table()
        for i, item in enumerate(items, start=1):
            entry = self._runtime.table()
            is_dir = item.is_dir()
            entry["name"] = item.name
            entry["size"] = 0 if is_dir else item.stat().st_size
            entry["type"] = 2 if is_dir else 1
            result[i] = entry
        return result

    def mkdir(self, path: Any = None) -> None:
        """Creates each missing component; one that already exists is left
        alone, whatever it is."""
        p = self._safe(path)
        if p.exists():
            return
        try:
            p.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise OSError(f"error creating directory: {_code(exc)}") from None
