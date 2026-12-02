"""frame.display drawing and argument handling against the firmware's
canvas.c / lua_display.c. Pixel counts are those of the firmware's
algorithms."""
from __future__ import annotations

import pytest

WHITE = 0xFFFFFF


@pytest.fixture
def lua(emulator):
    emulator.connect()
    return emulator.execute_lua


def err(lua, call: str) -> str:
    return lua(f"local ok, e = pcall(function() {call} end) assert(not ok) return e")


def lit(emulator) -> set[tuple[int, int]]:
    """0-based coordinates of every non-black pixel."""
    img = emulator.get_framebuffer().convert("RGB")
    px = img.load()
    return {
        (x, y) for y in range(img.height) for x in range(img.width)
        if px[x, y] != (0, 0, 0)
    }


def test_fractional_coordinates_are_an_error(lua):
    assert err(lua, "frame.display.text('a', 10.5, 20)") == (
        "bad argument #2 to 'text' (number has no integer representation)"
    )
    assert err(lua, "frame.display.line(1, 1, 255 / 2, 10, 0xFFFFFF)") == (
        "bad argument #3 to 'line' (number has no integer representation)"
    )
    assert err(lua, "frame.display.set_pixel(1, 1)") == (
        "bad argument #3 to 'set_pixel' (number expected, got no value)"
    )
    # An integral float is fine
    lua("frame.display.set_pixel(128.0, 256 / 2, 0xFFFFFF)")
    assert err(lua, "frame.display.text(nil, 1, 1)") == (
        "bad argument #1 to 'text' (string expected, got no value)"
    )


@pytest.mark.parametrize("radius,count", [(2, 13), (10, 317), (30, 2821)])
def test_filled_circle_matches_firmware_spans(emulator, lua, radius, count):
    lua(f"frame.display.circle(100, 100, {radius}, {WHITE}, true)")
    assert len(lit(emulator)) == count


def test_circle_edge_cases(emulator, lua):
    lua(f"frame.display.circle(50, 50, -3, {WHITE})")  # single pixel
    assert lit(emulator) == {(49, 49)}
    lua("frame.display.clear()")
    lua(f"frame.display.circle(50, 50, 3, {WHITE}, 0)")  # 0 is true in Lua
    assert (49, 49) in lit(emulator)


def test_polygon_fill_rules(emulator, lua):
    # Four points: an outline, not a filled shape
    lua(f"frame.display.polygon({{11, 11, 101, 11, 101, 101, 11, 101}}, {WHITE})")
    pixels = lit(emulator)
    assert (55, 55) not in pixels and (10, 10) in pixels and (100, 55) in pixels
    assert len(pixels) == 4 * 90
    # Three points: filled
    lua("frame.display.clear()")
    lua(f"frame.display.polygon({{11, 11, 101, 11, 11, 101}}, {WHITE})")
    assert (30, 30) in lit(emulator)
    # Two points: the segment, with no gaps
    lua("frame.display.clear()")
    lua(f"frame.display.polygon({{11, 11, 101, 51}}, {WHITE})")
    assert len(lit(emulator)) == 91
    assert err(lua, "frame.display.polygon(5, 0)") == (
        "bad argument #1 to 'polygon' (table expected, got number)"
    )


def test_rect_outline_running_off_screen_follows_the_edge(emulator, lua):
    lua(f"frame.display.rect(201, 201, 100, 100, {WHITE}, false)")
    pixels = lit(emulator)
    assert (255, 230) in pixels and (230, 255) in pixels  # right, bottom
    assert (230, 230) not in pixels


def test_diagonal_line_is_bresenham_and_clipped(emulator, lua):
    lua(f"frame.display.line(1, 1, 11, 6, {WHITE})")
    pixels = lit(emulator)
    assert len(pixels) == 11 and {(0, 0), (10, 5)} <= pixels
    lua("frame.display.clear()")
    # An endpoint far off screen: only the visible part is walked
    lua(f"frame.display.line(11, 11, 401, 301, {WHITE})")
    pixels = lit(emulator)
    assert (10, 10) in pixels and max(x for x, _ in pixels) == 255
    assert len(pixels) == 246


def test_bitmap_rules(emulator, lua):
    red = "string.char(255, 0, 0)"
    # RGB888 ignores the scale options
    lua(f"frame.display.bitmap(10, 10, 1, 0, 0, {red}, {{x_scale=4, y_scale=4}})")
    assert lit(emulator) == {(9, 9)}
    # ...but they are still checked
    assert err(lua, f"frame.display.bitmap(1, 1, 1, 0, 0, {red}, {{x_scale=300}})") == (
        "scale factors must not exceed the display size"
    )
    assert err(lua, f"frame.display.bitmap(1, 1, 1, 0, 0, {red}, {{x_scale=2.5}})") == (
        "scale factors must be positive integers"
    )
    assert err(lua, f"frame.display.bitmap(1, 1, 0, 0, 0, {red})") == (
        "width must be between 1 and 32767"
    )
    # palette_offset may be nil
    lua("frame.display.bitmap(20, 20, 8, 2, nil, string.char(0xFF))")
    assert (19, 19) in lit(emulator)


def test_set_pan_is_stored_as_int8_unclamped(lua):
    lua("frame.display.set_pan(100, -100)")
    assert lua("return frame.display.get_pan()") == (100, -100)
    lua("frame.display.set_pan(200, 0)")
    assert lua("return frame.display.get_pan()") == (-56, 0)


def test_power_save_is_on_at_boot(lua):
    assert lua("return frame.display.power_save()") is True
    lua("frame.display.power_save(false)")
    assert lua("return frame.display.power_save()") is False


def test_text_stops_at_nul(emulator, lua):
    lua("frame.display.text('A', 1, 1)")
    one = lit(emulator)
    lua("frame.display.clear()")
    lua("frame.display.text('A\\0BCDEF', 1, 1)")
    assert lit(emulator) == one
