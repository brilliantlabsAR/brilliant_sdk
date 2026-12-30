"""frame.camera.* stubs — no sensor, firmware-faithful state machine.

Mirrors Halo firmware lua_camera.c: the camera is asleep after every VM
start, capture() is asynchronous, read() serves the JPEG and read_raw() the
640x480 Bayer frame. The pictures come from a built-in test card or from
HaloEmulator.set_camera_image(). frame.camera.mpix has the libmpix v1.2.0
binding's surface; its pipeline and controls are stored but do not change
the picture.
"""
from __future__ import annotations

import functools
import io
import random
import time
from typing import Any

from PIL import Image, ImageDraw

from halo_emulator.stubs._lua import (
    check_integer,
    check_integer_named,
    check_string_named,
    check_table,
    is_table,
    lua_typename,
)

WIDTH, HEIGHT = 640, 480
# Firmware's JPEG buffer; a picture never exceeds it
JPEG_BUFFER_SIZE = 131072

# The firmware encoder's (libmpix JPEGENC) quantization tables at MEDIUM, in
# row order: the example tables of the JPEG standard
_QUANT_LUMA = (
    16, 11, 10, 16, 24, 40, 51, 61, 12, 12, 14, 19, 26, 58, 60, 55,
    14, 13, 16, 24, 40, 57, 69, 56, 14, 17, 22, 29, 51, 87, 80, 62,
    18, 22, 37, 56, 68, 109, 103, 77, 24, 35, 55, 64, 81, 104, 113, 92,
    49, 64, 78, 87, 103, 121, 120, 101, 72, 92, 95, 98, 112, 100, 103, 99,
)
_QUANT_CHROMA = (
    17, 18, 24, 47, 99, 99, 99, 99, 18, 21, 26, 66, 99, 99, 99, 99,
    24, 26, 56, 99, 99, 99, 99, 99, 47, 66, 99, 99, 99, 99, 99, 99,
) + (99,) * 32

# capture{quality=} names -> encoder level, whose tables are the ones above
# divided by 4 or 2, as they are, or doubled. LOW and VERY_LOW are the same
# level on firmware too
_QUALITY = {"VERY_HIGH": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3, "VERY_LOW": 3}
_MAX_LEVEL = 3


def _encode_jpeg(img: Image.Image, level: int) -> bytes:
    """Encode like the firmware: 4:4:4 with a restart marker after every row
    of blocks, and the same 629-byte header."""
    buf = io.BytesIO()
    img.save(
        buf, format="JPEG", subsampling=0, restart_marker_rows=1,
        qtables=[[(q << level) >> 2 for q in table]
                 for table in (_QUANT_LUMA, _QUANT_CHROMA)],
    )
    jpeg = bytearray(buf.getvalue())
    # The firmware's encoder leaves the pixel density at 0 dpi and numbers the
    # colour components from 0, in the frame header and the scan header
    jpeg[13:18] = b"\x01\x00\x00\x00\x00"
    sof = jpeg.index(b"\xff\xc0\x00\x11")
    sos = jpeg.index(b"\xff\xda\x00\x0c")
    for i in range(3):
        jpeg[sof + 10 + 3 * i] = i
        jpeg[sos + 5 + 2 * i] = i
    # Pillow writes the restart interval just before the scan header; firmware
    # puts it before the frame header, and ends the last row with a restart
    # marker too
    dri = jpeg[sos - 6:sos]
    last_row = bytes([0xFF, 0xD0 + (img.height // 8 - 1) % 8])
    return bytes(
        jpeg[:sof] + dri + jpeg[sof:sos - 6] + jpeg[sos:-2] + last_row + jpeg[-2:]
    )

# ---- frame.camera.mpix tables (libmpix v1.2.0, in enum order) ----

# operation -> number of parameters; the index is the operation id
_MPIX_OPS: tuple[tuple[str, int], ...] = (
    ("convert", 1), ("correct_black_level", 0), ("correct_color_matrix", 0),
    ("correct_fused", 0), ("correct_gamma", 0), ("correct_white_balance", 0),
    ("crop", 4), ("debayer_1x1", 0), ("debayer_2x2", 0), ("debayer_3x3", 0),
    ("debayer_ir_5x3", 0), ("jpeg_encode", 0), ("kernel_convolve_3x3", 1),
    ("kernel_convolve_5x5", 1), ("kernel_denoise_3x3", 0),
    ("kernel_denoise_5x5", 0), ("palette_decode", 0), ("palette_encode", 1),
    ("qoi_encode", 0), ("resize_subsample", 2),
)
_MPIX_CIDS = (
    "BLACK_LEVEL", "GAMMA_LEVEL", "RED_BALANCE", "BLUE_BALANCE",
    "JPEG_QUALITY", "COLOR_MATRIX_0", "COLOR_MATRIX_1", "COLOR_MATRIX_2",
    "COLOR_MATRIX_3", "COLOR_MATRIX_4", "COLOR_MATRIX_5", "COLOR_MATRIX_6",
    "COLOR_MATRIX_7", "COLOR_MATRIX_8",
)
_MPIX_KERNELS = ("EDGE_DETECT", "GAUSSIAN_BLUR", "IDENTITY", "SHARPEN")
_MPIX_FORMATS = {
    "RGB332": "RGB1", "RGB565": "RGBP", "RGB565X": "RGBR", "RGB24": "RGB3",
    "XRGB32": "BX24", "YUV12": "YUVC", "YUV24": "YUV3", "YUYV": "YUYV",
    "GREY": "GREY", "Y10": "Y10 ", "Y12": "Y12 ", "Y14": "Y14 ",
    "Y16": "Y16 ", "SBGGR8": "BA81", "SGBRG8": "GBRG", "SGRBG8": "GRBG",
    "SRGGB8": "RGGB", "SRGGI8": "RGI8", "SGRIG8": "GRI8", "SBGGI8": "BGI8",
    "SGBIG8": "GBI8", "SGIRG8": "GIR8", "SIGGR8": "IGR8", "SGIBG8": "GIB8",
    "SIGGB8": "IGB8", "SRGGI10": "RGI0", "SGRIG10": "GRI0",
    "SBGGI10": "BGI0", "SGBIG10": "GBI0", "SGIRG10": "GIR0",
    "SIGGR10": "IGR0", "SGIBG10": "GIB0", "SIGGB10": "IGB0",
    "PALETTE1": "PLT1", "PALETTE2": "PLT2", "PALETTE3": "PLT3",
    "PALETTE4": "PLT4", "PALETTE5": "PLT5", "PALETTE6": "PLT6",
    "PALETTE7": "PLT7", "PALETTE8": "PLT8", "JPEG": "JPEG", "QOI": "QOIF",
}
_MPIX_PIPELINE_SIZE = 32
_INT32_MIN, _INT32_MAX = -(2**31), 2**31 - 1


def _fourcc(code: str) -> int:
    a, b, c, d = (ord(ch) for ch in code)
    return a | b << 8 | c << 16 | d << 24


@functools.lru_cache(maxsize=1)
def _test_card() -> Image.Image:
    """Colour bars over a grey ramp, with a little fixed noise so that it
    compresses to a JPEG of about the size a real scene does."""
    img = Image.new("RGB", (WIDTH, HEIGHT))
    draw = ImageDraw.Draw(img)
    bars = (
        (255, 255, 255), (255, 255, 0), (0, 255, 255), (0, 255, 0),
        (255, 0, 255), (255, 0, 0), (0, 0, 255), (0, 0, 0),
    )
    bar_w = WIDTH // len(bars)
    for i, colour in enumerate(bars):
        draw.rectangle([i * bar_w, 0, (i + 1) * bar_w - 1, 359], fill=colour)
    for x in range(WIDTH):
        level = x * 255 // (WIDTH - 1)
        draw.line([x, 360, x, HEIGHT - 1], fill=(level, level, level))
    draw.text((16, 16), "halo-emulator camera", fill=(0, 0, 0))
    noise = Image.frombytes(
        "L", (WIDTH, HEIGHT), random.Random(1).randbytes(WIDTH * HEIGHT)
    ).convert("RGB")
    return Image.blend(img, noise, 0.08)


def _to_bayer(img: Image.Image) -> bytes:
    """640x480 RGB -> SBGGR8: rows alternate B G B G / G R G R."""
    r, g, b = (band.tobytes() for band in img.split())
    out = bytearray(WIDTH * HEIGHT)
    for y in range(HEIGHT):
        row = slice(y * WIDTH, (y + 1) * WIDTH)
        line = bytearray(g[row])
        if y % 2 == 0:
            line[0::2] = b[row][0::2]
        else:
            line[1::2] = r[row][1::2]
        out[row] = line
    return bytes(out)


def _check_int(value: Any, arg: int, func: str) -> int:
    """luaL_checkinteger, including its conversion of numeric strings."""
    if isinstance(value, (str, bytes)):
        try:
            text = value.decode("latin-1") if isinstance(value, bytes) else value
            value = int(text, 0) if text.strip().lstrip("-").isdigit() else float(text)
        except ValueError:
            pass
    return check_integer(value, arg, func)


class CameraStub:
    def __init__(self) -> None:
        self._runtime: Any = None  # lupa runtime, set by build_lua_runtime
        self._active: bool = False  # asleep after every VM start
        self._wake_error: int = 0
        self._quality: str = "VERY_HIGH"  # kept between captures
        self._image: Image.Image | None = None  # None = test card
        self._raw_cache: bytes | None = None
        # Seconds a capture takes (warm-up frames and JPEG encode)
        self.capture_delay: float = 0.05
        self._ready_at: float | None = None  # None = nothing captured
        self._jpeg: bytes = b""
        self._jpeg_pos: int = 0
        self._raw: bytes | None = None
        self._raw_pos: int = 0
        self._capture_error: tuple[str, int] | None = None
        self._next_capture_error: tuple[str, int] | None = None
        self._ctrls: list[int] = [0] * len(_MPIX_CIDS)
        self._pipeline: list[int] = []

    def reset(self) -> None:
        """VM start: the camera is asleep again and the last picture is
        gone (the quality setting is kept)."""
        self._active = False
        self._ready_at = None
        self._jpeg, self._jpeg_pos = b"", 0
        self._raw, self._raw_pos = None, 0
        self._capture_error = None

    # ---- called from Python (test / host) ----

    def set_image(self, image: Any) -> None:
        if image is None:
            self._image = None
        else:
            if isinstance(image, (bytes, bytearray)):
                image = Image.open(io.BytesIO(bytes(image)))
            elif not isinstance(image, Image.Image):
                image = Image.open(image)
            self._image = image.convert("RGB").resize((WIDTH, HEIGHT))
        self._raw_cache = None

    def fail_next_capture(self, stage: str, err: int) -> None:
        self._next_capture_error = (str(stage), int(err))

    def _source(self) -> Image.Image:
        return self._image if self._image is not None else _test_card()

    def _encode(self, level: int) -> bytes:
        while True:
            jpeg = _encode_jpeg(self._source(), level)
            if len(jpeg) <= JPEG_BUFFER_SIZE or level == _MAX_LEVEL:
                return jpeg
            level += 1

    def _ready(self) -> bool:
        return self._ready_at is not None and time.monotonic() >= self._ready_at

    # ---- called from Lua ----

    def power_save(self, flag: Any = None) -> None:
        if not isinstance(flag, bool):
            raise ValueError("value must be true or false")
        # Waking is instant here. power_save(true) keeps a finished picture
        # readable but cancels a capture still in progress, as on firmware
        if flag and not self._ready():
            self._ready_at = None
        self._active = not flag

    def is_awake(self) -> bool:
        if self._active and self._wake_error:
            raise RuntimeError(f"camera failed to wake: {self._wake_error}")
        return self._active

    def capture(self, cfg: Any = None) -> None:
        if not self._active:
            raise RuntimeError("camera is asleep")
        if self._wake_error:
            raise RuntimeError(f"camera failed to wake: {self._wake_error}")
        # firmware indexes the argument without checking it: a string has
        # no such fields (so the defaults apply), anything else is an error
        if isinstance(cfg, (str, bytes)):
            resolution = quality = None
        elif not is_table(cfg):
            raise TypeError(
                f"attempt to index a {lua_typename(cfg)} value"
            )
        else:
            resolution, quality = cfg["resolution"], cfg["quality"]
        if resolution is not None:
            if check_integer_named(resolution, "field 'resolution'") != WIDTH:
                raise ValueError("camera resolution not supported")
        if quality is not None:
            quality = check_string_named(quality, "field 'quality'")
            if quality not in _QUALITY:
                raise ValueError(
                    "quality must be either VERY_HIGH, HIGH, MEDIUM, LOW "
                    "or VERY_LOW"
                )
            self._quality = quality

        self._capture_error = None
        self._ready_at = None
        if self._next_capture_error is not None:
            self._capture_error = self._next_capture_error
            self._next_capture_error = None
            return
        self._jpeg = self._encode(_QUALITY[self._quality])
        self._jpeg_pos = 0
        if self._raw_cache is None:
            self._raw_cache = _to_bayer(self._source())
        self._raw = self._raw_cache
        self._raw_pos = 0
        self._ready_at = time.monotonic() + self.capture_delay

    def image_ready(self) -> bool:
        if not self._active:
            raise RuntimeError("camera is asleep")
        if self._capture_error is not None:
            stage, err = self._capture_error
            self._capture_error = None
            raise RuntimeError(f"Capture error occurred ({stage}, err {err})")
        return self._ready()

    @staticmethod
    def _count(byte_count: Any, func: str) -> int:
        n = _check_int(byte_count, 1, func)
        if n <= 0:
            raise ValueError("bytes must be greater than 0")
        return n

    def read(self, byte_count: Any = None) -> str | None:
        n = self._count(byte_count, "read")
        if not self._ready() or self._jpeg_pos >= len(self._jpeg):
            return None
        chunk = self._jpeg[self._jpeg_pos:self._jpeg_pos + n]
        self._jpeg_pos += len(chunk)
        return chunk.decode("latin-1")

    def read_raw(self, byte_count: Any = None) -> str | None:
        n = self._count(byte_count, "read_raw")
        if self._raw is None:
            raise RuntimeError("raw buffer not set")
        if self._raw_pos >= len(self._raw):
            return None
        chunk = self._raw[self._raw_pos:self._raw_pos + n]
        self._raw_pos += len(chunk)
        return chunk.decode("latin-1")

    # ---- frame.camera.mpix ----

    def mpix_set_ctrl(self, cid: Any = None, value: Any = None) -> None:
        cid = _check_int(cid, 1, "set_ctrl")
        if not 0 <= cid < len(_MPIX_CIDS):
            raise ValueError(
                f"CID value {cid} out of range [0, {len(_MPIX_CIDS) - 1}]"
            )
        value = _check_int(value, 2, "set_ctrl")
        if not _INT32_MIN <= value <= _INT32_MAX:
            raise ValueError(
                f"value {value} not in range [{_INT32_MIN}, {_INT32_MAX}]"
            )
        self._ctrls[cid] = value

    def mpix_set_pipeline(self, pipeline: Any = None) -> None:
        check_table(pipeline, 1, "set_pipeline")
        count = len(pipeline)
        # The device's buffer keeps the length in its first element
        if count > _MPIX_PIPELINE_SIZE - 1:
            raise ValueError(
                f"too many values ({count}), max is {_MPIX_PIPELINE_SIZE - 1}"
            )
        # Every value is checked before the pipeline changes
        ints = []
        for i in range(1, count + 1):
            v = _check_int(pipeline[i], -1, "set_pipeline")
            if not _INT32_MIN <= v <= _INT32_MAX:
                raise ValueError(
                    f"value {v} not in range [{_INT32_MIN}, {_INT32_MAX}]"
                )
            ints.append(v)
        self._pipeline = ints

    def mpix_get_stats(self) -> Any:
        """Statistics of the last frame; the emulator computes none."""
        rt = self._runtime
        t = rt.table()
        for name in ("y_histogram", "y_histogram_vals"):
            hist = rt.table()
            for i in range(1, 65):
                hist[i] = 0
            t[name] = hist
        for name in ("y_histogram_total", "nvals"):
            t[name] = 0
        for stat in ("rgb_average", "rgb_min", "rgb_max"):
            for ch in "rgb":
                t[f"{stat}_{ch}"] = 0
        return t

    def _mpix_op(self, op_id: int, name: str, nb: int) -> Any:
        def op(pipeline: Any = None, *params: Any) -> None:
            if not is_table(pipeline):
                raise TypeError(
                    f"attempt to get length of a {lua_typename(pipeline)} value"
                )
            if len(params) != nb:
                raise ValueError(
                    f"Expected {nb} parameters for operation {name.upper()}, "
                    f"got {len(params)}"
                )
            values = [
                _check_int(p, i + 2, name) for i, p in enumerate(params)
            ]
            n = len(pipeline)
            pipeline[n + 1] = op_id
            for i, v in enumerate(values):
                pipeline[n + 2 + i] = v
        return op

    def mpix_table(self) -> Any:
        rt = self._runtime
        t = rt.table()
        t["set_ctrl"] = self.mpix_set_ctrl
        t["set_pipeline"] = self.mpix_set_pipeline
        t["get_stats"] = self.mpix_get_stats
        fmt = rt.table()
        for name, code in _MPIX_FORMATS.items():
            fmt[name] = _fourcc(code)
        t["fmt"] = fmt
        cid = rt.table()
        for i, name in enumerate(_MPIX_CIDS):
            cid[name] = i
        t["cid"] = cid
        kernel = rt.table()
        for i, name in enumerate(_MPIX_KERNELS):
            kernel[name] = i
        t["kernel"] = kernel
        ops = rt.table()
        for i, (name, nb) in enumerate(_MPIX_OPS):
            ops[name] = self._mpix_op(i, name, nb)
        t["op"] = ops
        return t
