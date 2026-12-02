"""Helpers for reading Lua arguments the way the firmware's C code does."""
from __future__ import annotations

from typing import Any

import lupa.lua54 as lupa


def lua_typename(value: Any) -> str:
    """Lua's name for the type of a value received from Lua."""
    if value is None:
        return "nil"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, (str, bytes)):
        return "string"
    return lupa.lua_type(value) or "userdata"


def is_table(value: Any) -> bool:
    return lupa.lua_type(value) == "table"


def is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def check_table(value: Any, arg: int, func: str) -> None:
    """luaL_checktype(L, arg, LUA_TTABLE)."""
    if not is_table(value):
        raise TypeError(
            f"bad argument #{arg} to '{func}' "
            f"(table expected, got {lua_typename(value)})"
        )


def to_integer(value: Any) -> int:
    """lua_tointeger: a float with a fractional part converts to 0."""
    if isinstance(value, float):
        # also covers NaN and infinity
        if not value.is_integer() or not -(2.0 ** 63) <= value < 2.0 ** 63:
            return 0
        return int(value)
    return int(value)


def truthy(value: Any) -> bool:
    """lua_toboolean: only nil and false are false."""
    return value is not None and value is not False


def _str_to_number(value: Any) -> Any:
    """A string that reads as a number, as lua_isnumber accepts it."""
    if isinstance(value, bytes):
        value = value.decode("latin-1")
    if isinstance(value, str):
        text = value.strip()
        try:
            return int(text, 0)
        except ValueError:
            pass
        try:
            return float(text)
        except ValueError:
            pass
    return value


def check_integer(value: Any, arg: int, func: str) -> int:
    """luaL_checkinteger: a number, or a string that reads as one; a float
    must be integral and fit 64 bits."""
    number = _str_to_number(value)
    if isinstance(number, bool) or not isinstance(number, (int, float)):
        raise TypeError(
            f"bad argument #{arg} to '{func}' "
            f"(number expected, got {got_name(value, arg)})"
        )
    if isinstance(number, float):
        if not number.is_integer() or not -(2.0 ** 63) <= number < 2.0 ** 63:
            raise TypeError(
                f"bad argument #{arg} to '{func}' "
                "(number has no integer representation)"
            )
        return int(number)
    return number


def opt_integer(value: Any, default: int) -> int:
    """`lua_isnumber(v) ? lua_tointeger(v) : default`: a number, or a string
    that reads as one, is converted; anything else is ignored."""
    if isinstance(value, (str, bytes)):
        try:
            value = float(value)
        except ValueError:
            return default
    if not is_number(value):
        return default
    return to_integer(value)


# How many arguments Lua passed to the stub that is running. The guard in
# lua_runtime sets it before each call. Read it at the top of a stub, before
# anything that can run a Lua callback (which would overwrite it).
_nargs = 0


def set_nargs(n: int) -> None:
    global _nargs
    _nargs = n


def nargs() -> int:
    """Argument count of the current stub call, as lua_gettop() gives it.

    Lets a stub tell `f()` from `f(nil)`, which firmware does with
    lua_isnil / lua_isnone and the luaL_check* functions.
    """
    return _nargs


def got_name(value: Any, arg: int) -> str:
    """The type name luaL_typeerror reports: "no value" for an argument
    that was not passed, "nil" for one passed as nil."""
    if value is None and arg > _nargs:
        return "no value"
    return lua_typename(value)


def check_number(value: Any, arg: int, func: str) -> Any:
    """luaL_checknumber: a number, or a string that reads as one."""
    number = _str_to_number(value)
    if isinstance(number, bool) or not isinstance(number, (int, float)):
        raise TypeError(
            f"bad argument #{arg} to '{func}' "
            f"(number expected, got {got_name(value, arg)})"
        )
    return number


def check_string(value: Any, arg: int, func: str) -> Any:
    """luaL_checkstring: a string, or a number (which Lua converts)."""
    if isinstance(value, (str, bytes)):
        return value
    if is_number(value):
        return number_text(value)
    raise TypeError(
        f"bad argument #{arg} to '{func}' "
        f"(string expected, got {got_name(value, arg)})"
    )


def number_text(value: Any) -> str:
    """A number as lua_tostring writes it (%d, or %.14g for a float)."""
    if isinstance(value, float):
        if value != value:
            return "nan" if str(value) == "nan" else "-nan"
        if value in (float("inf"), float("-inf")):
            return "inf" if value > 0 else "-inf"
        text = "%.14g" % value
        if text.lstrip("-").isdigit():
            text += ".0"
        return text
    return str(value)


def check_callback(value: Any, message: str = "expected function or nil") -> None:
    """A callback setter's argument check: a function registers, an explicit
    nil clears, and anything else (including no argument at all, which
    lua_isnil does not match) is an error."""
    if value is None:
        if _nargs >= 1:
            return
    elif lua_typename(value) == "function":
        return
    raise TypeError(message)
