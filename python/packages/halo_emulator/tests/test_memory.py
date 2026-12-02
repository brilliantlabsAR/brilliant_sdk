"""frame.memory(): the same shape and invariants the firmware device test
checks (halo-firmware applications/halo/tests/test_memory.py)."""
from __future__ import annotations

# Flattens frame.memory() into "key=value" pairs, as the device test does.
# Collects twice: garbage with a finalizer (the Python objects lupa hands to
# Lua) is only freed by the cycle after the one that finalizes it.
_MEM = (
    "function _mem() collectgarbage() collectgarbage() local m = frame.memory() "
    "local i, t = m.regions.internal, m.regions.itcm "
    "return string.format('total=%d free=%d largest=%d peak=%d lua=%d "
    "i_total=%d i_free=%d i_largest=%d i_peak=%d "
    "t_total=%d t_free=%d t_largest=%d t_peak=%d gc=%d', "
    "m.total, m.free, m.largest, m.peak, m.lua, "
    "i.total, i.free, i.largest, i.peak, t.total, t.free, t.largest, t.peak, "
    "math.floor(collectgarbage('count') * 1024)) end"
)

BIG = 150_000
# The emulator models no allocator overhead, so small objects coming and
# going between two snapshots can mask a few bytes of a large allocation
SLACK = 1024


def _mem(emulator) -> dict[str, int]:
    value = emulator.execute_lua("return _mem()")
    return {k: int(v) for k, v in (kv.split("=") for kv in value.split())}


def _check_invariants(m: dict[str, int]) -> None:
    assert m["total"] == m["i_total"] + m["t_total"]
    assert m["free"] == m["i_free"] + m["t_free"]
    assert m["largest"] == max(m["i_largest"], m["t_largest"])
    for p in ("", "i_", "t_"):
        assert 0 < m[p + "largest"] <= m[p + "free"] <= m[p + "total"]
    assert m["peak"] >= m["total"] - m["free"]
    assert m["peak"] <= m["i_peak"] + m["t_peak"]
    assert abs(m["lua"] - m["gc"]) < 4096


def test_memory_shape(emulator):
    emulator.connect()
    assert emulator.execute_lua(
        "local m = frame.memory() "
        "for _, t in ipairs{m, m.regions.internal, m.regions.itcm} do "
        "for _, k in ipairs{'total', 'free', 'largest', 'peak'} do "
        "assert(math.type(t[k]) == 'integer', k) end end "
        "return math.type(m.lua)"
    ) == "integer"


def test_memory_idle_matches_device(emulator):
    emulator.connect()
    emulator.execute_lua(_MEM)
    m = _mem(emulator)
    _check_invariants(m)
    # Region sizes are the device's; idle free is close to a device's 764,800
    assert m["i_total"] == 352_256
    assert m["t_total"] == 458_752
    assert abs(m["free"] - 764_800) < 4_096
    assert m["largest"] == 458_640


def test_memory_tracks_lua_allocation(emulator):
    emulator.connect()
    emulator.execute_lua(_MEM)
    base = _mem(emulator)

    emulator.execute_lua(f"_big = string.rep('x', {BIG})")
    held = _mem(emulator)
    _check_invariants(held)
    assert held["free"] <= base["free"] - BIG + SLACK
    assert held["lua"] >= base["lua"] + BIG - SLACK
    assert held["peak"] >= base["peak"] + BIG - SLACK

    emulator.execute_lua("_big = nil")
    after = _mem(emulator)
    _check_invariants(after)
    assert after["free"] >= base["free"] - 8192
    assert after["largest"] >= held["largest"]
    assert after["peak"] == held["peak"]  # peak keeps the high-water mark


def test_memory_spills_into_itcm(emulator):
    """An allocation larger than the internal heap shows up in ITCM too."""
    emulator.connect()
    emulator.execute_lua(_MEM)
    emulator.execute_lua("_big = string.rep('x', 400000)")
    m = _mem(emulator)
    _check_invariants(m)
    assert m["t_free"] < 458_640
    assert m["largest"] == m["t_largest"]


def test_memory_microphone_takes_memory(emulator):
    emulator.connect()
    emulator.execute_lua(_MEM)
    idle = _mem(emulator)
    emulator.execute_lua("frame.microphone.start{}")
    running = _mem(emulator)
    _check_invariants(running)
    assert running["largest"] == 393_096
    assert idle["free"] - running["free"] > 80_000
    emulator.execute_lua("frame.microphone.stop()")
    assert _mem(emulator)["largest"] == idle["largest"]


def test_memory_follows_the_new_vm_after_a_restart(emulator):
    emulator.connect()
    emulator.execute_lua("KEEP = string.rep('x', 300000)")
    emulator.connect()
    emulator.execute_lua(_MEM)
    m = _mem(emulator)
    _check_invariants(m)
    assert m["free"] > 750_000
