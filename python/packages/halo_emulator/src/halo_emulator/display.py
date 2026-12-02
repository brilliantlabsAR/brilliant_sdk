"""256×256 RGBA display framebuffer with PIL-based drawing.

Behavior mirrors Halo firmware 0.8.8 (modules/halo/src/lua_display.c and
modules/canvas/canvas.c): RGB global palette, non-wrapping palette_offset,
Dogica GFX fonts, 1-based coordinates low-clamped to 1.
"""
from __future__ import annotations

import math
import struct
import threading
from typing import Sequence

import numpy as np
from PIL import Image, ImageDraw

from halo_emulator.stubs import _lua
from halo_emulator.stubs._lua import (
    check_integer,
    check_table,
    is_number,
    lua_typename,
    opt_integer,
    truthy,
)

from halo_emulator.gfx_fonts import FONT_LIST, GfxFont

# Named palette entries (0-based, matching the firmware's assign_color index)
PALETTE_NAMES: dict[str, int] = {
    "VOID": 0,
    "WHITE": 1,
    "GREY": 2,
    "RED": 3,
    "PINK": 4,
    "DARKBROWN": 5,
    "BROWN": 6,
    "ORANGE": 7,
    "YELLOW": 8,
    "DARKGREEN": 9,
    "GREEN": 10,
    "LIGHTGREEN": 11,
    "NIGHTBLUE": 12,
    "SEABLUE": 13,
    "SKYBLUE": 14,
    "CLOUDBLUE": 15,
}

# Firmware default palette (lua_display.c, stored as RGB since 0.8.8)
_DEFAULT_PALETTE: list[tuple[int, int, int]] = [
    (0, 0, 0),        # 0 VOID
    (255, 255, 255),  # 1 WHITE
    (128, 128, 128),  # 2 GREY
    (255, 0, 0),      # 3 RED
    (255, 192, 203),  # 4 PINK
    (101, 67, 33),    # 5 DARKBROWN
    (150, 75, 0),     # 6 BROWN
    (255, 165, 0),    # 7 ORANGE
    (255, 255, 0),    # 8 YELLOW
    (0, 100, 0),      # 9 DARKGREEN
    (0, 255, 0),      # 10 GREEN
    (144, 238, 144),  # 11 LIGHTGREEN
    (25, 25, 112),    # 12 NIGHTBLUE
    (0, 0, 205),      # 13 SEABLUE
    (135, 206, 235),  # 14 SKYBLUE
    (240, 248, 255),  # 15 CLOUDBLUE
]

WIDTH = 256
HEIGHT = 256

# set_brightness level (-2..2) <-> percent, as in the firmware
_BRIGHTNESS_LEVEL_TO_PERCENT = {-2: 10, -1: 25, 0: 50, 1: 75, 2: 100}
_BRIGHTNESS_PERCENT_TO_LEVEL = {10: -2, 25: -1, 50: 0, 75: 1, 100: 2}


def _rgb_from_int(color: int) -> tuple[int, int, int]:
    """Convert 0xRRGGBB integer to (r, g, b) tuple."""
    r = (color >> 16) & 0xFF
    g = (color >> 8) & 0xFF
    b = color & 0xFF
    return (r, g, b)


def _clamp_u8(value: int) -> int:
    return 0 if value < 0 else 255 if value > 255 else value


def _ycbcr_to_rgb(y: int, cb: int, cr: int) -> tuple[int, int, int]:
    """Convert 4-bit Y, 3-bit Cb/Cr to RGB888 (firmware ycbcr_to_rgb888_fast)."""
    y_scaled = (y * 219 // 15) + 16
    cb_scaled = (cb * 224 // 7) + 16
    cr_scaled = (cr * 224 // 7) + 16
    cb_offset = cb_scaled - 128
    cr_offset = cr_scaled - 128
    r = y_scaled + ((91881 * cr_offset) >> 16)
    g = y_scaled - ((22554 * cb_offset + 46788 * cr_offset) >> 16)
    b = y_scaled + ((116130 * cb_offset) >> 16)
    return (_clamp_u8(r), _clamp_u8(g), _clamp_u8(b))


def _unpack_1bit(data: bytes) -> list[int]:
    arr = np.frombuffer(data, dtype=np.uint8)
    return list(np.unpackbits(arr))


def _unpack_2bit(data: bytes) -> list[int]:
    result = []
    for byte in data:
        result.append((byte >> 6) & 0x3)
        result.append((byte >> 4) & 0x3)
        result.append((byte >> 2) & 0x3)
        result.append(byte & 0x3)
    return result


def _unpack_4bit(data: bytes) -> list[int]:
    result = []
    for byte in data:
        result.append((byte >> 4) & 0xF)
        result.append(byte & 0xF)
    return result


def _low_clamp(v: int) -> int:
    """Firmware clamps 1-based coordinates low to 1 (no high clamp)."""
    return 1 if v < 1 else v


def _c_int(value: object, arg: int, func: str) -> int:
    """`int v = luaL_checkinteger(L, n)`: checked, then cut to 32 bits."""
    v = check_integer(value, arg, func)
    return (v + 0x80000000) % 0x100000000 - 0x80000000


def _f32(v: float) -> float:
    """Round to a 32-bit float, as each firmware float operation does."""
    try:
        return struct.unpack("f", struct.pack("f", v))[0]
    except OverflowError:
        return math.inf if v > 0 else -math.inf


def _lua_number_text(v: object) -> str:
    """A number as Lua's tostring prints it (%d, or %.14g)."""
    if isinstance(v, float):
        text = "%.14g" % v
        if text.lstrip("-").isdigit():
            text += ".0"
        return text
    return str(v)


def _clip_round(v: float, limit: int) -> int:
    i = math.floor(v + 0.5)
    return 0 if i < 0 else (limit - 1 if i > limit - 1 else i)


def _clip_line(
    x0: int, y0: int, x1: int, y1: int
) -> tuple[int, int, int, int] | None:
    """canvas.c clip_line_to_screen: Liang-Barsky clip of a segment to the
    panel, endpoints rounded to pixels. None if nothing is visible."""
    dx, dy = float(x1 - x0), float(y1 - y0)
    p = (-dx, dx, -dy, dy)
    q = (x0 + 0.5, WIDTH - 0.5 - x0, y0 + 0.5, HEIGHT - 0.5 - y0)
    t0, t1 = 0.0, 1.0
    for pi, qi in zip(p, q):
        if pi == 0.0:
            if qi < 0.0:
                return None
            continue
        t = qi / pi
        if pi < 0.0:
            if t > t1:
                return None
            t0 = max(t0, t)
        else:
            if t < t0:
                return None
            t1 = min(t1, t)
    return (
        _clip_round(x0 + t0 * dx, WIDTH), _clip_round(y0 + t0 * dy, HEIGHT),
        _clip_round(x0 + t1 * dx, WIDTH), _clip_round(y0 + t1 * dy, HEIGHT),
    )



class DisplayBuffer:
    """256×256 RGBA display with a 16-entry palette and PIL-based drawing.

    Halo draws directly to display memory — there is no double-buffering.
    Every draw call is immediately visible; ``show()`` is a no-op.
    """

    def __init__(self) -> None:
        self._palette: list[tuple[int, int, int]] = list(_DEFAULT_PALETTE)
        self._display: Image.Image = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 255))
        self._draw: ImageDraw.ImageDraw = ImageDraw.Draw(self._display)
        self._lock = threading.RLock()
        self._brightness_percent: int = 50
        self._pan_x: int = 0
        self._pan_y: int = 0
        # power_save state. The panel is suspended after the boot splash,
        # so a freshly booted device reports true until power_save(false)
        self._suspended: bool = True
        self._font_id: int = 0  # Dogica
        self._font_mult: int = 1  # (size/8) * scale
        self._runtime = None  # lupa runtime, set by build_lua_runtime

    # ------------------------------------------------------------------ palette

    def _resolve_index(self, index: int | str) -> int:
        """Resolve a palette index (0-based int or named string), as firmware does."""
        if isinstance(index, str):
            name = index.upper()
            if name not in PALETTE_NAMES:
                raise ValueError(f"invalid color name: {index}")
            return PALETTE_NAMES[name]
        i = int(index)
        if i < 0 or i > 15:
            raise ValueError("color_index must be between 0 and 15")
        return i

    def assign_color(self, index: int | str, r: int, g: int, b: int) -> None:
        i = self._resolve_index(index)
        r, g, b = int(r), int(g), int(b)
        if not all(0 <= v <= 255 for v in (r, g, b)):
            raise ValueError("RGB values must be between 0 and 255")
        self._palette[i] = (r, g, b)

    def assign_color_ycbcr(self, index: int | str, y: int, cb: int, cr: int) -> None:
        i = self._resolve_index(index)
        y, cb, cr = int(y), int(cb), int(cr)
        if not 0 <= y <= 15:
            raise ValueError("Y value must be between 0 and 15 (4-bit)")
        if not 0 <= cb <= 7:
            raise ValueError("Cb value must be between 0 and 7 (3-bit)")
        if not 0 <= cr <= 7:
            raise ValueError("Cr value must be between 0 and 7 (3-bit)")
        self._palette[i] = _ycbcr_to_rgb(y, cb, cr)

    # ------------------------------------------------------------------ clear/show

    def clear(self, color: int = 0) -> None:
        """Clear display to a 0xRRGGBB color (default black)."""
        rgb = _rgb_from_int(int(color))
        with self._lock:
            self._display.paste(rgb + (255,), [0, 0, WIDTH, HEIGHT])
            self._draw = ImageDraw.Draw(self._display)

    def show(self, enable: bool = True) -> None:
        """No-op. Halo draws directly to display memory; there is no buffer flip."""

    def get_image(self) -> Image.Image:
        """Return a copy of the current display contents as a PIL Image."""
        with self._lock:
            return self._display.copy()

    # ------------------------------------------------------------------ primitives

    # Ports of the firmware's canvas.c, on 0-based panel coordinates, so
    # that shapes light exactly the pixels they do on the device.

    def _plot(self, x: int, y: int, fill: tuple) -> None:
        if 0 <= x < WIDTH and 0 <= y < HEIGHT:
            self._display.putpixel((x, y), fill)

    def _canvas_line(self, x0: int, y0: int, x1: int, y1: int, fill: tuple) -> None:
        if y0 == y1:
            if x0 > x1:
                x0, x1 = x1, x0
            x0, x1 = max(x0, 0), min(x1, WIDTH - 1)
            if 0 <= y0 < HEIGHT and x0 <= x1:
                self._draw.rectangle([x0, y0, x1, y0], fill=fill)
            return
        if x0 == x1:
            if y0 > y1:
                y0, y1 = y1, y0
            y0, y1 = max(y0, 0), min(y1, HEIGHT - 1)
            if 0 <= x0 < WIDTH and y0 <= y1:
                self._draw.rectangle([x0, y0, x0, y1], fill=fill)
            return
        clipped = _clip_line(x0, y0, x1, y1)
        if clipped is None:
            return
        x0, y0, x1, y1 = clipped
        dx, dy = abs(x1 - x0), abs(y1 - y0)
        sx = 1 if x0 < x1 else -1
        sy = 1 if y0 < y1 else -1
        err = dx - dy
        while True:
            self._plot(x0, y0, fill)
            if x0 == x1 and y0 == y1:
                break
            e2 = 2 * err
            if e2 > -dy:
                err -= dy
                x0 += sx
            if e2 < dx:
                err += dx
                y0 += sy

    def _canvas_rect(
        self, x: int, y: int, w: int, h: int, fill: tuple, filled: bool
    ) -> None:
        if w <= 0 or h <= 0:
            return
        x_end, y_end = x + w - 1, y + h - 1
        # Clamped to the panel first, so the outline of a rectangle that
        # runs off screen is drawn along the screen edge
        x, y = max(x, 0), max(y, 0)
        x_end, y_end = min(x_end, WIDTH - 1), min(y_end, HEIGHT - 1)
        if x_end < x or y_end < y:
            return
        if filled:
            self._draw.rectangle([x, y, x_end, y_end], fill=fill)
        else:
            self._canvas_line(x, y, x_end, y, fill)
            self._canvas_line(x, y_end, x_end, y_end, fill)
            self._canvas_line(x, y, x, y_end, fill)
            self._canvas_line(x_end, y, x_end, y_end, fill)

    def _canvas_circle(
        self, cx: int, cy: int, r: int, fill: tuple, filled: bool
    ) -> None:
        if r <= 0:
            self._plot(cx, cy, fill)
            return
        if cx + r < 0 or cx - r >= WIDTH or cy + r < 0 or cy - r >= HEIGHT:
            return
        ty_start, ty_end = max(cy - r, 0), min(cy + r, HEIGHT - 1)
        if filled:
            for ty in range(ty_start, ty_end + 1):
                # truncated double sqrt, as firmware computes it
                chord = int(math.sqrt(float(r * r - (ty - cy) ** 2)))
                start_x, end_x = max(cx - chord, 0), min(cx + chord, WIDTH - 1)
                if start_x <= end_x:
                    self._canvas_line(start_x, ty, end_x, ty, fill)
            return
        if r <= 4 * (WIDTH + HEIGHT):
            # Midpoint algorithm
            x, y, d = 0, r, 3 - 2 * r
            while y >= x:
                for px, py in (
                    (cx + x, cy + y), (cx - x, cy + y),
                    (cx + x, cy - y), (cx - x, cy - y),
                    (cx + y, cy + x), (cx - y, cy + x),
                    (cx + y, cy - x), (cx - y, cy - x),
                ):
                    self._plot(px, py, fill)
                if d < 0:
                    d += 4 * x + 6
                else:
                    d += 4 * (x - y) + 10
                    y -= 1
                x += 1
            return
        # Very large outline: only where it crosses the visible rows/columns
        for ty in range(ty_start, ty_end + 1):
            half = int(math.sqrt(r * r - (ty - cy) ** 2) + 0.5)
            self._plot(cx - half, ty, fill)
            self._plot(cx + half, ty, fill)
        for tx in range(max(cx - r, 0), min(cx + r, WIDTH - 1) + 1):
            half = int(math.sqrt(r * r - (tx - cx) ** 2) + 0.5)
            self._plot(tx, cy - half, fill)
            self._plot(tx, cy + half, fill)

    def _canvas_polygon(self, pts: list[tuple[int, int]], fill: tuple) -> None:
        count = len(pts)
        if count < 2:
            return
        if count == 2:
            self._canvas_line(*pts[0], *pts[1], fill)
            return
        if count > 3:
            # Only a triangle is filled; anything larger is an outline
            for i in range(count):
                self._canvas_line(*pts[i], *pts[(i + 1) % count], fill)
            return
        top, mid, bot = pts
        if top[1] > mid[1]:
            top, mid = mid, top
        if top[1] > bot[1]:
            top, bot = bot, top
        if mid[1] > bot[1]:
            mid, bot = bot, mid
        min_y, max_y = top[1], bot[1]
        if min_y >= HEIGHT or max_y < 0:
            return
        min_y, max_y = max(min_y, 0), min(max_y, HEIGHT - 1)
        # 32-bit float arithmetic, one rounding per operation: doubles put
        # edge pixels of roughly one triangle in twelve somewhere else
        slope_top = slope_bot = 0.0
        if mid[1] != top[1]:
            slope_top = _f32((mid[0] - top[0]) / (mid[1] - top[1]))
        if bot[1] != mid[1]:
            slope_bot = _f32((bot[0] - mid[0]) / (bot[1] - mid[1]))
        # All three points on one row: firmware divides by zero, and the
        # resulting NaN right edge converts to 0
        flat = bot[1] == top[1]
        slope_right = 0.0 if flat else _f32((bot[0] - top[0]) / (bot[1] - top[1]))
        for y in range(min_y, max_y + 1):
            if mid[1] < y <= bot[1]:
                x_left = _f32(mid[0] + _f32(slope_bot * (y - mid[1])))
            else:
                x_left = _f32(top[0] + _f32(slope_top * (y - top[1])))
            x_right = _f32(top[0] + _f32(slope_right * (y - top[1])))
            if flat:
                x_right = 0.0
            elif x_left > x_right:
                x_left, x_right = x_right, x_left
            start_x, end_x = max(int(x_left), 0), min(int(x_right), WIDTH - 1)
            if start_x <= end_x:
                self._canvas_line(start_x, y, end_x, y, fill)

    def set_pixel(self, x: int = None, y: int = None, color: int = None) -> None:
        px = _low_clamp(_c_int(x, 1, "set_pixel")) - 1
        py = _low_clamp(_c_int(y, 2, "set_pixel")) - 1
        rgb = _rgb_from_int(_c_int(color, 3, "set_pixel"))
        self._plot(px, py, rgb + (255,))

    def line(
        self, x0: int = None, y0: int = None, x1: int = None, y1: int = None,
        color: int = None,
    ) -> None:
        c = [
            _low_clamp(_c_int(v, i, "line")) - 1
            for i, v in enumerate((x0, y0, x1, y1), start=1)
        ]
        rgb = _rgb_from_int(_c_int(color, 5, "line"))
        self._canvas_line(*c, rgb + (255,))

    def rect(
        self, x: int = None, y: int = None, w: int = None, h: int = None,
        color: int = None, filled: object = False,
    ) -> None:
        x0 = _low_clamp(_c_int(x, 1, "rect")) - 1
        y0 = _low_clamp(_c_int(y, 2, "rect")) - 1
        w = _c_int(w, 3, "rect")
        h = _c_int(h, 4, "rect")
        rgb = _rgb_from_int(_c_int(color, 5, "rect"))
        self._canvas_rect(x0, y0, w, h, rgb + (255,), truthy(filled))

    def circle(
        self, cx: int = None, cy: int = None, r: int = None, color: int = None,
        filled: object = False,
    ) -> None:
        cx0 = _low_clamp(_c_int(cx, 1, "circle")) - 1
        cy0 = _low_clamp(_c_int(cy, 2, "circle")) - 1
        r = _c_int(r, 3, "circle")
        rgb = _rgb_from_int(_c_int(color, 4, "circle"))
        self._canvas_circle(cx0, cy0, r, rgb + (255,), truthy(filled))

    def polygon(self, points: object = None, color: int = None) -> None:
        """Draw a polygon: a triangle is filled, two points are a segment,
        and four or more points are an outline (as on firmware).

        `points` is a flat Lua table of alternating x, y coordinates:
        ``{x1, y1, x2, y2, x3, y3, ...}`` (1-based).
        """
        if isinstance(points, (list, tuple)):
            values = list(points)
        else:
            check_table(points, 1, "polygon")
            values = [points[i] for i in range(1, len(points) + 1)]  # type: ignore[index]
        rgb = _rgb_from_int(_c_int(color, 2, "polygon"))
        if len(values) > 64:
            raise ValueError("too many polygon points (max 64)")
        flat = []
        for v in values:
            if v is None:
                raise TypeError(
                    "bad argument #-1 to 'polygon' (number expected, got nil)"
                )
            flat.append(_low_clamp(_c_int(v, -1, "polygon")) - 1)
        coords = [(flat[i], flat[i + 1]) for i in range(0, len(flat) - 1, 2)]
        self._canvas_polygon(coords, rgb + (255,))

    # ------------------------------------------------------------------ text / font

    def set_font(self, font_id: int, size: int = 8, scale: int = 1) -> None:
        font_id, size, scale = int(font_id), int(size), int(scale)
        if font_id not in FONT_LIST:
            raise ValueError("invalid font id (must be 0-1)")
        if size < 8 or size % 8 != 0:
            raise ValueError("invalid font size (must be a multiple of 8)")
        if scale < 1 or (size // 8) * scale > 255:
            raise ValueError("invalid scale")
        self._font_id = font_id
        self._font_mult = (size // 8) * scale

    def get_font_list(self) -> object:
        """Return the firmware-shaped font table: {[0]="Dogica", [1]="DogicaBold"}."""
        if self._runtime is not None:
            t = self._runtime.table()
            for font_id, (name, _font) in FONT_LIST.items():
                t[font_id] = name
            return t
        return {font_id: name for font_id, (name, _font) in FONT_LIST.items()}

    def _draw_gfx_char(
        self, font: GfxFont, mult: int, c: int, x: int, y: int,
        rgb: tuple[int, int, int],
    ) -> int:
        """Port of canvas_draw_char: returns the x-advance in pixels.

        `x`, `y` are 0-based; `y` is the top of the cap-height box (the
        firmware measures ascent from 'H' and shifts to the baseline).
        Mirrors the firmware's inclusive-endpoint horizontal-run quirk at
        mult == 1, which paints one extra trailing pixel per run.
        """
        if c < font.first or c > font.last:
            return 0
        glyph = font.glyphs[c - font.first]
        ascent = font.glyphs[ord("H") - font.first].y_offset  # -7 for Dogica
        y -= ascent * mult  # baseline
        fill = rgb + (255,)

        def hline(x0: int, x1: int, yy: int) -> None:
            # canvas_draw_line: inclusive endpoints, clipped to the panel
            if yy < 0 or yy >= HEIGHT:
                return
            x0, x1 = max(0, x0), min(WIDTH - 1, x1)
            for px in range(x0, x1 + 1):
                self._display.putpixel((px, yy), fill)

        def rect_fill(x0: int, y0: int, w: int, h: int) -> None:
            if w <= 0 or h <= 0:
                return
            x1, y1 = x0 + w - 1, y0 + h - 1
            x0, y0 = max(0, x0), max(0, y0)
            x1, y1 = min(WIDTH - 1, x1), min(HEIGHT - 1, y1)
            if x0 <= x1 and y0 <= y1:
                self._draw.rectangle([x0, y0, x1, y1], fill=fill)

        bo = glyph.bitmap_offset
        bits = 0
        bit = 0
        xo, yo = glyph.x_offset, glyph.y_offset
        for yy in range(glyph.height):
            hpc = 0
            for xx in range(glyph.width):
                if bit == 0:
                    bits = font.bitmaps[bo]
                    bo += 1
                    bit = 0x80
                if bits & bit:
                    hpc += 1
                else:
                    if hpc:
                        if mult == 1:
                            hline(x + xo + xx - hpc, x + xo + xx, y + yo + yy)
                        else:
                            rect_fill(x + (xo + xx - hpc) * mult, y + (yo + yy) * mult,
                                      mult * hpc, mult)
                        hpc = 0
                bit >>= 1
            if hpc:
                xx = glyph.width
                if mult == 1:
                    hline(x + xo + xx - hpc, x + xo + xx, y + yo + yy)
                else:
                    rect_fill(x + (xo + xx - hpc) * mult, y + (yo + yy) * mult,
                              mult * hpc, mult)
        # firmware keeps the advance in a uint8_t
        return (glyph.x_advance * mult) & 0xFF

    def text(
        self, txt: str = None, x: int = None, y: int = None, color: int = None
    ) -> None:
        if is_number(txt):
            txt = _lua_number_text(txt)
        if isinstance(txt, bytes):
            txt = txt.decode("latin-1")
        if not isinstance(txt, str):
            got = _lua.got_name(txt, 1)
            raise TypeError(
                f"bad argument #1 to 'text' (string expected, got {got})"
            )
        px = _low_clamp(_c_int(x, 2, "text")) - 1
        py = _low_clamp(_c_int(y, 3, "text")) - 1
        rgb = _rgb_from_int(
            0xFFFFFF if color is None else _c_int(color, 4, "text")
        )
        font = FONT_LIST[self._font_id][1]
        # A C string: drawing stops at an embedded NUL
        for ch in txt.split("\0", 1)[0]:
            px += self._draw_gfx_char(font, self._font_mult, ord(ch), px, py, rgb)

    def char(
        self, codepoint: int = None, x: int = None, y: int = None, color: int = None
    ) -> None:
        codepoint = _c_int(codepoint, 1, "char") & 0xFFFF
        px = _low_clamp(_c_int(x, 2, "char")) - 1
        py = _low_clamp(_c_int(y, 3, "char")) - 1
        rgb = _rgb_from_int(_c_int(color, 4, "char"))
        font = FONT_LIST[self._font_id][1]
        self._draw_gfx_char(font, self._font_mult, codepoint, px, py, rgb)

    # ------------------------------------------------------------------ bitmap

    def bitmap(
        self,
        x: int = None, y: int = None,
        width: int = None,
        color_format: int = None,
        palette_offset: int = None,
        data: object = None,
        opts: object = None,
    ) -> None:
        """Draw an indexed-color or RGB888 bitmap."""
        # All positional arguments are read (and type-checked) first
        bx = _low_clamp(_c_int(x, 1, "bitmap")) - 1
        by = _low_clamp(_c_int(y, 2, "bitmap")) - 1
        w = _c_int(width, 3, "bitmap")
        fmt = _c_int(color_format, 4, "bitmap")
        offset = 0 if palette_offset is None else _c_int(palette_offset, 5, "bitmap")
        if isinstance(data, (bytes, bytearray)):
            raw = bytes(data)
        elif isinstance(data, str):
            raw = data.encode("latin-1")
        elif is_number(data):
            raw = _lua_number_text(data).encode("latin-1")
        else:
            got = _lua.got_name(data, 6)
            raise TypeError(
                f"bad argument #6 to 'bitmap' (string expected, got {got})"
            )

        x_scale = 1
        y_scale = 1
        custom_palette_data: bytes | None = None

        if opts is not None:
            # lua_tointeger: a non-number is ignored, 2.5 becomes 0
            try:
                xs = opts.x_scale  # type: ignore[union-attr]
                x_scale = opt_integer(xs, x_scale)
            except AttributeError:
                pass
            try:
                ys = opts.y_scale  # type: ignore[union-attr]
                y_scale = opt_integer(ys, y_scale)
            except AttributeError:
                pass
            try:
                pd = opts.palette_data  # type: ignore[union-attr]
                if pd is not None:
                    if isinstance(pd, (bytes, bytearray)):
                        custom_palette_data = bytes(pd)
                    else:
                        custom_palette_data = str(pd).encode("latin-1")
            except AttributeError:
                pass

        if x_scale < 1 or y_scale < 1:
            raise ValueError("scale factors must be positive integers")
        if x_scale > WIDTH or y_scale > HEIGHT:
            raise ValueError("scale factors must not exceed the display size")

        if fmt not in (0, 2, 4, 16):
            raise ValueError(f"unsupported color format: {fmt}. Must be 0, 2, 4, or 16")

        if offset < 0 or offset > 15:
            raise ValueError("palette_offset must be between 0 and 15")

        if w < 1 or w > 32767:
            raise ValueError("width must be between 1 and 32767")

        if fmt == 0:
            # RGB888: 3 bytes per pixel, no palette. Drawn 1:1: firmware
            # checks the scale options but does not apply them here
            num_pixels = len(raw) // 3
            h = num_pixels // w
            for row in range(h):
                for col in range(w):
                    idx = (row * w + col) * 3
                    px, py = bx + col, by + row
                    if 0 <= px < WIDTH and 0 <= py < HEIGHT:
                        self._display.putpixel(
                            (px, py), (raw[idx], raw[idx + 1], raw[idx + 2], 255)
                        )
            return

        # Palette-indexed: unpack pixels
        if fmt == 2:
            pixel_indices = _unpack_1bit(raw)
        elif fmt == 4:
            pixel_indices = _unpack_2bit(raw)
        else:
            pixel_indices = _unpack_4bit(raw)

        h = len(pixel_indices) // w
        if h <= 0:
            raise ValueError("invalid data length for given width and color format")

        # Build the 16-entry palette for this bitmap. A custom palette is
        # only honoured when it holds whole RGB triplets (as in firmware);
        # otherwise the global palette applies. Missing entries are
        # zero-filled.
        if (
            custom_palette_data is not None
            and len(custom_palette_data) >= 3
            and len(custom_palette_data) % 3 == 0
        ):
            local_pal = [
                (
                    custom_palette_data[i * 3],
                    custom_palette_data[i * 3 + 1],
                    custom_palette_data[i * 3 + 2],
                )
                for i in range(min(len(custom_palette_data) // 3, 16))
            ]
            local_pal += [(0, 0, 0)] * (16 - len(local_pal))
        else:
            local_pal = list(self._palette)

        for row in range(h):
            for col in range(w):
                pidx = pixel_indices[row * w + col]
                if pidx == 0:
                    continue  # palette entry 0 is transparent (matches hardware)
                # palette_offset shifts linearly and never wraps: an index
                # pushed past the palette is skipped, so an offset can
                # neither reach VOID nor alias back to a low colour.
                pidx += offset
                if pidx > 15:
                    continue
                r, g, b = local_pal[pidx]
                for dy in range(y_scale):
                    for dx in range(x_scale):
                        px = bx + col * x_scale + dx
                        py = by + row * y_scale + dy
                        if 0 <= px < WIDTH and 0 <= py < HEIGHT:
                            self._display.putpixel((px, py), (r, g, b, 255))

    # ------------------------------------------------------------------ brightness / pan / power

    def set_brightness(self, value: int) -> None:
        level = int(value)
        if level < -2 or level > 2:
            raise ValueError("brightness level must be between -2 and 2")
        self._brightness_percent = _BRIGHTNESS_LEVEL_TO_PERCENT[level]

    def get_brightness(self) -> int:
        # Firmware maps only the exact percents back; anything else reads 0
        return _BRIGHTNESS_PERCENT_TO_LEVEL.get(self._brightness_percent, 0)

    def brightness(self, value: Any = None) -> int | None:
        if value is None and _lua.nargs() == 0:
            return self._brightness_percent
        value = _lua.check_integer(value, 1, "brightness")
        if value < 0 or value > 100:
            raise ValueError("Brightness must be 0-100")
        self._brightness_percent = value
        return None

    def set_pan(self, x: int = None, y: int = None) -> None:
        # Stored as int8 and read back as stored; only the panel driver
        # limits the shift it applies (to +/-50)
        self._pan_x = (_c_int(x, 1, "set_pan") + 128) % 256 - 128
        self._pan_y = (_c_int(y, 2, "set_pan") + 128) % 256 - 128

    def get_pan(self) -> tuple[int, int]:
        return (self._pan_x, self._pan_y)

    def power_save(self, enable: object = None) -> bool | None:
        """Set power-save state, or return it (True = suspended) with no args.

        The emulator tracks the state but keeps rendering; on hardware a
        suspended panel shows nothing until ``power_save(false)``.
        """
        if enable is None and _lua.nargs() == 0:
            return self._suspended
        if not isinstance(enable, bool):
            raise ValueError("argument must be boolean")
        self._suspended = enable
        return None

    def width(self) -> int:
        return WIDTH

    def height(self) -> int:
        return HEIGHT
