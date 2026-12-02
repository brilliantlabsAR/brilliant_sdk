"""frame.file and require(), against Halo firmware's lua_file.c."""
from __future__ import annotations

import re

import pytest


@pytest.fixture
def lua(emulator):
    emulator.connect()
    return emulator.execute_lua


def err(lua, call: str) -> str:
    # A stub error carries the caller's position, as luaL_error gives it;
    # the tests compare the message
    e = lua(f"local ok, e = pcall(function() {call} end) assert(not ok) return e")
    return re.sub(r'^\[string "[^"]*"\]:\d+: ', "", e) if isinstance(e, str) else e


def write(lua, name: str, data: str) -> None:
    lua(f"local f = frame.file.open('{name}', 'w') f:write({data!r}) f:close()")


# ------------------------------------------------------------------ read

def test_read_line_strips_the_newline(lua):
    write(lua, "t", "hello\n\nlast")
    assert lua(
        "local f = frame.file.open('t') "
        "local a, b, c, d = f:read(), f:read(), f:read(), f:read() f:close() "
        "return a, b, c, d"
    ) == ("hello", "", "last", None)


def test_files_are_binary(lua):
    """No newline translation: \\r\\n keeps its \\r."""
    write(lua, "t", "a\r\nb\rc\n")
    assert lua(
        "local f = frame.file.open('t') local a, b = f:read(), f:read() "
        "f:close() return a, b"
    ) == ("a\r", "b\rc")


def test_read_byte_count(lua):
    write(lua, "t", "abcdef\x00\xff")
    assert lua(
        "local f = frame.file.open('t') "
        "local a, b, c, d, e = f:read(3), f:read(0), f:read(-1), f:read(100), f:read(1) "
        "f:close() return a, b, c, #d, e"
    ) == ("abc", "", "", 5, None)


# ------------------------------------------------------------------ open / write

def test_open_modes(lua):
    for mode in ("rb", "wb", "ab", "r+", "w", "a"):
        if mode[0] != "r":
            lua(f"frame.file.open('m', '{mode}'):close()")
    lua("frame.file.open('m', 'rb'):close() frame.file.open('m', 'r+'):close()")
    assert err(lua, "frame.file.open('m', 'x')") == "mode must be 'r', 'w', or 'a'"


def test_open_errors(lua, tmp_path):
    assert err(lua, "frame.file.open('missing')") == "cannot open file 'missing': -2"
    # A missing directory is not created
    assert err(lua, "frame.file.open('nodir/f', 'w')") == "cannot open file 'nodir/f': -2"
    assert not (tmp_path / "nodir").exists()


def test_write_and_append_handles_can_read(lua):
    assert lua(
        "local f = frame.file.open('t', 'w') f:write('abc') f:close() "
        "f = frame.file.open('t', 'a') local first = f:read(1) f:write('def') "
        "f:close() f = frame.file.open('t') local all = f:read(100) f:close() "
        "return first, all"
    ) == ("a", "abcdef")


def test_write_rules(lua):
    write(lua, "t", "x")
    assert err(lua, "local f = frame.file.open('t') f:write('y')") == (
        "file opened in read-only mode"
    )
    assert err(lua, "local f = frame.file.open('t', 'w') f:write({})") == (
        "bad argument #2 to 'write' (string expected, got table)"
    )
    # Numbers are written as Lua prints them
    assert lua(
        "local f = frame.file.open('n', 'w') f:write(5) f:write(1.5) f:close() "
        "f = frame.file.open('n') local s = f:read() f:close() return s"
    ) == "51.5"


def test_closed_file(lua):
    write(lua, "t", "x")
    lua("f = frame.file.open('t') f:close() f:close()")  # double close is fine
    assert err(lua, "f:read()") == "attempt to use a closed file"
    assert err(lua, "f:write('x')") == "attempt to use a closed file"


def test_handle_supports_close_attribute(lua):
    write(lua, "t", "x")
    assert lua(
        "do local f <close> = frame.file.open('t') g = f end "
        "return (pcall(g.read, g))"
    ) is False


# ------------------------------------------------------------------ directories

def test_listdir_shape(lua):
    write(lua, "b.txt", "12345")
    lua("frame.file.mkdir('adir')")
    assert lua(
        "local l = frame.file.listdir('') "
        "return #l, l[1].name, l[1].size, l[1].type, l[2].name, l[2].size, "
        "l[2].type, math.type(l[2].size)"
    ) == (2, "adir", 0, 2, "b.txt", 5, 1, "integer")
    assert lua("return #frame.file.listdir('/')") == 2  # leading slash is the root
    assert err(lua, "frame.file.listdir()") == (
        "bad argument #1 to 'listdir' (string expected, got no value)"
    )
    assert err(lua, "frame.file.listdir('nope')") == "directory not found: -2"


def test_mkdir_remove_rename(lua, tmp_path):
    lua("frame.file.mkdir('a/b/c')")
    assert (tmp_path / "a/b/c").is_dir()
    write(lua, "f", "x")
    lua("frame.file.mkdir('f')")  # over an existing file: silently succeeds
    lua("frame.file.rename('f', 'g')")
    assert (tmp_path / "g").is_file()
    assert err(lua, "frame.file.rename('f', 'h')") == "error renaming file/directory: -2"
    lua("frame.file.remove('g')")
    assert err(lua, "frame.file.remove('g')") == "error removing file/directory: -2"
    assert err(lua, "frame.file.remove('a')").startswith("error removing file/directory: -")


def test_cannot_escape_the_sandbox(lua):
    assert "Path escape" in err(lua, "frame.file.open('../x', 'w')")


# ------------------------------------------------------------------ require

def test_require_reads_only_the_flat_file(lua, tmp_path):
    (tmp_path / "data.min.lua").write_text("return 'flat'")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "m.lua").write_text("return 'nested'")
    assert lua("return require('data.min')") == "flat"
    # A dotted name is not a path
    assert err(lua, "require('sub.m')") == "cannot open file: sub.m.lua"
    assert err(lua, "require('missing')") == "cannot open file: missing.lua"


def test_require_error_messages(lua, tmp_path):
    (tmp_path / "bad.lua").write_text("x = = 1")
    (tmp_path / "boom.lua").write_text("\nerror('boom')")
    assert err(lua, "require('bad')").startswith(
        "error loading module 'bad': [string \"bad.lua\"]:1:"
    )
    assert err(lua, "require('boom')") == (
        "error executing module 'boom': [string \"boom.lua\"]:2: boom"
    )


def test_stop_inside_a_required_module_is_a_clean_stop(emulator, tmp_path):
    """Apps are started with require(): a module that reboots or is stopped
    must unwind, not be reported as a module error."""
    (tmp_path / "app.lua").write_text("frame.bluetooth.send('a') frame.reboot()")
    (tmp_path / "main.lua").write_text("require('app') frame.bluetooth.send('b')")
    emulator.start()
    emulator.wait(timeout=3.0)
    assert emulator.get_error() is None
    assert emulator.get_bluetooth_sent() == [b"a"]


# ------------------------------------------------------------ review cases

def test_methods_check_their_receiver(lua):
    write(lua, "a", "from a\n")
    write(lua, "b", "from b\n")
    assert err(lua, "local f = frame.file.open('a') f.read()") == (
        "bad argument #1 to 'read' (FILE* expected, got no value)"
    )
    assert err(lua, "local f = frame.file.open('a') f.close({})") == (
        "bad argument #1 to 'close' (FILE* expected, got table)"
    )
    assert lua(
        "local a, b = frame.file.open('a'), frame.file.open('b') "
        "local line = a.read(b) a:close() b:close() return line"
    ) == "from b"


def test_names_must_be_strings(lua):
    assert err(lua, "frame.file.open(nil, 'w')") == (
        "bad argument #1 to 'open' (string expected, got no value)"
    )
    assert err(lua, "frame.file.mkdir({})") == (
        "bad argument #1 to 'mkdir' (string expected, got table)"
    )
    assert err(lua, "frame.file.remove()") == (
        "bad argument #1 to 'remove' (string expected, got no value)"
    )
    assert err(lua, "frame.file.open('t', {})") == (
        "bad argument #2 to 'open' (string expected, got table)"
    )
    assert err(lua, f"frame.file.open('{'x' * 251}', 'w')") == "filename too long"


def test_not_empty_is_zephyrs_errno(lua):
    lua("frame.file.mkdir('x/y')")
    assert err(lua, "frame.file.remove('x')") == "error removing file/directory: -90"


def test_read_count_edge_cases(lua):
    write(lua, "t", "ab\ncd")
    assert lua(
        "local f = frame.file.open('t') local a = f:read('3') "
        "local b = f:read(math.maxinteger) local c = f:read(1) f:close() "
        "return a, b, c"
    ) == ("ab\n", "cd", None)


def test_append_handle_position(lua):
    write(lua, "t", "abc")
    assert lua(
        "local f = frame.file.open('t', 'a') local a = f:read(1) f:write('') "
        "local b = f:read(100) f:write('d') local c = f:read(1) f:close() "
        "return a, b, c"
    ) == ("a", None, None)
    assert lua("local f = frame.file.open('t') local s = f:read(9) f:close() return s") == "abcd"


def test_wb_truncates_and_ab_appends(lua):
    write(lua, "t", "abc")
    lua("local f = frame.file.open('t', 'ab') f:write('d') f:close()")
    lua("local f = frame.file.open('u', 'wb') f:write('long text') f:close()")
    lua("local f = frame.file.open('u', 'wb') f:write('x') f:close()")
    assert lua(
        "local f, g = frame.file.open('t'), frame.file.open('u') "
        "local a, b = f:read(9), g:read(9) f:close() g:close() return a, b"
    ) == ("abcd", "x")


def test_require_stays_in_the_sandbox_and_ignores_app_globals(emulator, lua, tmp_path):
    sandbox = emulator._file._root
    (sandbox.parent / "outside.lua").write_text("return 'escaped'")
    try:
        assert err(lua, "require('../outside')") == "cannot open file: ../outside.lua"
    finally:
        (sandbox.parent / "outside.lua").unlink()
    write(lua, "m.lua", "return 7")
    assert lua("load = nil error = nil local v = require('m') return v") == 7


def test_listdir_survives_a_dangling_symlink(emulator, lua):
    (emulator._file._root / "dangling").symlink_to("nowhere")
    assert lua("return frame.file.listdir('')[1].name") == "dangling"


def test_pcall_around_require_does_not_swallow_a_stop(emulator, tmp_path):
    (tmp_path / "app.lua").write_text("frame.bluetooth.send('a') frame.reboot()")
    (tmp_path / "main.lua").write_text(
        "pcall(require, 'app') frame.bluetooth.send('b')"
    )
    emulator.start()
    emulator.wait(timeout=3.0)
    assert emulator.get_error() is None
    assert emulator.get_bluetooth_sent() == [b"a"]
