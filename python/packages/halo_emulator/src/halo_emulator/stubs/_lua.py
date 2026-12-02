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
        return int(value) if value.is_integer() else 0
    return int(value)


def truthy(value: Any) -> bool:
    """lua_toboolean: only nil and false are false."""
    return value is not None and value is not False


def check_integer(value: Any, arg: int, func: str) -> int:
    """luaL_checkinteger: a float is accepted only if it is integral."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        got = "no value" if value is None else lua_typename(value)
        raise TypeError(
            f"bad argument #{arg} to '{func}' (number expected, got {got})"
        )
    if isinstance(value, float):
        if not value.is_integer():
            raise TypeError(
                f"bad argument #{arg} to '{func}' "
                "(number has no integer representation)"
            )
        return int(value)
    return value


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
