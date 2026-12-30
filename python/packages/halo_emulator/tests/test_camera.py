"""frame.camera: the firmware's state machine, picture data, and the SDK's
device-side camera library running end to end."""
from __future__ import annotations

import hashlib
import re

import io
import time
from pathlib import Path

import pytest
from PIL import Image

CAMERA_LUA = (
    Path(__file__).parents[2]
    / "brilliant_msg/src/brilliant_msg/lua/camera.lua"
)


@pytest.fixture
def lua(emulator):
    emulator.connect()
    emulator._camera.capture_delay = 0.0
    return emulator.execute_lua


def err(lua, call: str) -> str:
    # A stub error carries the caller's position, as luaL_error gives it;
    # the tests compare the message
    e = lua(f"local ok, e = pcall(function() {call} end) assert(not ok) return e")
    return re.sub(r'^\[string "[^"]*"\]:\d+: ', "", e) if isinstance(e, str) else e


def read_all(lua, fn: str = "read") -> bytes:
    data = lua(
        "local parts = {} "
        f"while true do local d = frame.camera.{fn}(4096) "
        "if d == nil then break end parts[#parts + 1] = d end "
        "return table.concat(parts)"
    )
    return data.encode("latin-1")


def test_camera_asleep_until_woken(lua):
    assert lua("return frame.camera.is_awake()") is False
    assert err(lua, "frame.camera.capture{}") == "camera is asleep"
    assert err(lua, "frame.camera.image_ready()") == "camera is asleep"
    assert err(lua, "frame.camera.power_save()") == "value must be true or false"
    lua("frame.camera.power_save(false)")
    assert lua("return frame.camera.is_awake()") is True
    assert lua("return frame.camera.image_ready()") is False


def test_camera_asleep_again_after_vm_restart(emulator):
    emulator.connect()
    emulator.execute_lua("frame.camera.power_save(false)")
    emulator.connect()
    assert emulator.execute_lua("return frame.camera.is_awake()") is False


def test_capture_validation(lua):
    lua("frame.camera.power_save(false)")
    assert err(lua, "frame.camera.capture{resolution=320}") == "camera resolution not supported"
    assert err(lua, "frame.camera.capture{quality='BEST'}") == (
        "quality must be either VERY_HIGH, HIGH, MEDIUM, LOW or VERY_LOW"
    )
    assert err(lua, "frame.camera.read(0)") == "bytes must be greater than 0"
    assert err(lua, "frame.camera.read_raw(16)") == "raw buffer not set"
    assert lua("return frame.camera.read(16)") is None  # nothing captured


def test_capture_is_asynchronous(emulator):
    emulator.connect()
    emulator._camera.capture_delay = 60  # no race with a slow runner
    lua = emulator.execute_lua
    lua("frame.camera.power_save(false) frame.camera.capture{}")
    assert lua("return frame.camera.image_ready()") is False
    assert lua("return frame.camera.read(16)") is None
    emulator._camera.capture_delay = 0.05
    lua("frame.camera.capture{}")
    time.sleep(0.1)
    assert lua("return frame.camera.image_ready()") is True


def test_sleeping_the_camera_cancels_a_capture_in_progress(emulator):
    emulator.connect()
    emulator._camera.capture_delay = 60
    lua = emulator.execute_lua
    lua("frame.camera.power_save(false) frame.camera.capture{}")
    lua("frame.camera.power_save(true)")
    emulator._camera.capture_delay = 0
    assert lua("return frame.camera.read(16)") is None
    lua("frame.camera.power_save(false)")
    assert lua("return frame.camera.image_ready()") is False


def test_vm_restart_drops_the_picture(emulator):
    emulator.connect()
    emulator._camera.capture_delay = 0
    lua = emulator.execute_lua
    lua("frame.camera.power_save(false) frame.camera.capture{quality='LOW'}")
    assert lua("return frame.camera.image_ready()") is True
    emulator.connect()
    assert lua("return frame.camera.read(16)") is None
    assert err(lua, "frame.camera.read_raw(16)") == "raw buffer not set"
    lua("frame.camera.power_save(false)")
    assert lua("return frame.camera.image_ready()") is False


def test_argument_types(lua, emulator):
    assert err(lua, "frame.camera.read()") == (
        "bad argument #1 to 'read' (number expected, got no value)"
    )
    assert err(lua, "frame.camera.read(1.5)") == (
        "bad argument #1 to 'read' (number has no integer representation)"
    )
    m = "frame.camera.mpix"
    assert "number expected, got no value" in err(lua, f"{m}.set_ctrl(0)")
    assert "no integer representation" in err(lua, f"{m}.set_pipeline({{1.5}})")
    assert "no integer representation" in err(lua, f"{m}.op.convert({{}}, 1.5)")
    assert err(lua, f"{m}.set_pipeline(5)") == (
        "bad argument #1 to 'set_pipeline' (table expected, got number)"
    )
    assert err(lua, f"{m}.set_pipeline()") == (
        "bad argument #1 to 'set_pipeline' (table expected, got no value)"
    )
    assert err(lua, f"{m}.set_pipeline('abc')") == (
        "bad argument #1 to 'set_pipeline' (table expected, got string)"
    )
    # 31 values fit: the device keeps the length in the 32nd slot
    fill = "local p = {} for i = 1, %d do p[i] = 0 end "
    lua(fill % 31 + f"{m}.set_pipeline(p)")
    assert err(lua, fill % 32 + f"{m}.set_pipeline(p)") == (
        "too many values (32), max is 31"
    )
    assert err(lua, fill % 40 + f"{m}.set_pipeline(p)") == (
        "too many values (40), max is 31"
    )
    assert err(lua, f"{m}.set_pipeline({{2^40}})") == (
        "value 1099511627776 not in range [-2147483648, 2147483647]"
    )
    assert err(lua, f"{m}.set_pipeline({{-2^40}})") == (
        "value -1099511627776 not in range [-2147483648, 2147483647]"
    )
    # A bad value leaves the pipeline as it was
    emulator._camera._pipeline = [1, 2]
    err(lua, f"{m}.set_pipeline({{7, 2^40}})")
    assert emulator._camera._pipeline == [1, 2]
    # capture: a string has no fields, so the defaults apply
    lua("frame.camera.power_save(false) frame.camera.capture('x')")
    lua("frame.camera.capture{resolution='640'}")
    assert err(lua, "frame.camera.capture{resolution=true}") == (
        "bad field 'resolution' (number expected, got boolean)"
    )
    assert err(lua, "frame.camera.capture{quality={}}") == (
        "bad field 'quality' (string expected, got table)"
    )


# sha256 of the first 629 bytes of photos from a Halo (firmware 0.8.34)
HALO_JPEG_HEADERS = {
    "VERY_HIGH": "3a6097727cedf0bb2a0c194f5c53bd4fbeab0f5e82baad262f4134c699e718ef",
    "HIGH": "c1083dc480e058393879eabc4b7cebb7614bae734e403b9f3d48f9e2d299f95a",
    "MEDIUM": "d686d4c938f7766c09eebd75add2e16f2faee14eb4debffc35a570d045c78ef9",
    "LOW": "e2b7b90046de9a1269fa329c841d1aba5ccc112a7bd95ccfcd005372c3facdbd",
    "VERY_LOW": "e2b7b90046de9a1269fa329c841d1aba5ccc112a7bd95ccfcd005372c3facdbd",
}


@pytest.mark.parametrize("quality", HALO_JPEG_HEADERS)
def test_jpeg_has_the_same_header_and_restart_markers_as_a_halo(lua, quality):
    lua(f"frame.camera.power_save(false) frame.camera.capture{{quality='{quality}'}}")
    jpeg = read_all(lua)
    assert hashlib.sha256(jpeg[:629]).hexdigest() == HALO_JPEG_HEADERS[quality]
    # one restart marker after each of the 60 rows of blocks, the last included
    assert re.findall(rb"\xff([\xd0-\xd7])", jpeg[629:]) == [
        bytes([0xD0 + row % 8]) for row in range(60)
    ]
    assert jpeg.endswith(b"\xff\xd3\xff\xd9")
    Image.open(io.BytesIO(jpeg)).load()


def test_read_serves_a_jpeg_and_read_raw_a_bayer_frame(lua):
    lua("frame.camera.power_save(false) frame.camera.capture{quality='MEDIUM'}")
    assert lua("return frame.camera.image_ready()") is True
    jpeg = read_all(lua)
    img = Image.open(io.BytesIO(jpeg))
    assert img.format == "JPEG" and img.size == (640, 480)
    assert len(jpeg) <= 131072
    assert lua("return frame.camera.read(16)") is None  # exhausted
    assert len(read_all(lua, "read_raw")) == 640 * 480
    # A finished picture stays readable after the camera goes to sleep
    lua("frame.camera.capture{}")
    assert lua("return frame.camera.image_ready()") is True
    lua("frame.camera.power_save(true)")
    assert len(read_all(lua)) > 0


def test_quality_sets_size_and_persists(lua):
    lua("frame.camera.power_save(false) frame.camera.capture{quality='VERY_HIGH'}")
    high = len(read_all(lua))
    lua("frame.camera.capture{quality='LOW'}")
    low = len(read_all(lua))
    lua("frame.camera.capture{}")  # quality left out: keeps LOW
    assert len(read_all(lua)) == low < high


def test_set_camera_image(emulator, lua):
    emulator.set_camera_image(Image.new("RGB", (64, 48), (255, 0, 0)))
    lua("frame.camera.power_save(false) frame.camera.capture{}")
    img = Image.open(io.BytesIO(read_all(lua))).convert("RGB")
    assert img.size == (640, 480)
    r, g, b = img.getpixel((320, 240))
    assert r > 200 and g < 50 and b < 50
    # Bayer BGGR of pure red: only the odd-row, odd-column sites are lit
    raw = read_all(lua, "read_raw")
    assert raw[0] == 0 and raw[1] == 0 and raw[640] == 0 and raw[641] == 255


def test_capture_error_is_raised_once(emulator, lua):
    lua("frame.camera.power_save(false)")
    emulator.inject_camera_capture_error("dequeue", -11)
    lua("frame.camera.capture{}")
    assert err(lua, "frame.camera.image_ready()") == (
        "Capture error occurred (dequeue, err -11)"
    )
    assert lua("return frame.camera.image_ready()") is False
    lua("frame.camera.capture{}")
    assert lua("return frame.camera.image_ready()") is True


def test_mpix_surface(lua):
    assert lua(
        "local m = frame.camera.mpix local p = {} "
        "m.op.debayer_2x2(p) m.op.crop(p, 1, 2, 3, 4) m.op.jpeg_encode(p) "
        "m.set_pipeline(p) "
        "return #p, p[1], p[2], p[6], p[7]"
    ) == (7, 8, 6, 4, 11)
    assert lua(
        "local m = frame.camera.mpix "
        "return m.cid.BLACK_LEVEL, m.cid.COLOR_MATRIX_8, m.kernel.SHARPEN, m.fmt.JPEG"
    ) == (0, 13, 3, int.from_bytes(b"JPEG", "little"))
    lua("frame.camera.mpix.set_ctrl(frame.camera.mpix.cid.JPEG_QUALITY, 80)")
    m = "frame.camera.mpix"
    assert err(lua, f"{m}.set_ctrl(9999, 1)") == "CID value 9999 out of range [0, 13]"
    assert err(lua, f"{m}.set_ctrl(-1, 1)") == "CID value -1 out of range [0, 13]"
    lua(f"{m}.set_ctrl(13, 1)")
    assert err(lua, f"{m}.set_ctrl(14, 1)") == "CID value 14 out of range [0, 13]"
    assert err(lua, f"{m}.set_ctrl(0, 2^40)") == (
        "value 1099511627776 not in range [-2147483648, 2147483647]"
    )
    assert err(lua, "frame.camera.mpix.op.crop({}, 1)") == (
        "Expected 4 parameters for operation CROP, got 1"
    )
    assert lua(
        "local s = frame.camera.mpix.get_stats() "
        "return #s.y_histogram, math.type(s.nvals), s.rgb_max_b"
    ) == (64, "integer", 0)


def test_sdk_camera_library_end_to_end(emulator, tmp_path):
    """camera.lua's capture_and_send() delivers a decodable JPEG."""
    (tmp_path / "camera.lua").write_text(CAMERA_LUA.read_text())
    (tmp_path / "main.lua").write_text(
        "local camera = require('camera')\n"
        "frame.camera.power_save(false)\n"
        "camera.capture_and_send{resolution=640, quality='MEDIUM', pan=0}\n"
    )
    emulator.start()
    emulator.wait(timeout=5.0)
    sent = emulator.get_bluetooth_sent()
    assert sent[-1] == b"\x08"  # IMAGE_FINAL_MSG
    assert all(p[0] == 0x07 for p in sent[:-1])
    jpeg = b"".join(p[1:] for p in sent[:-1])
    assert Image.open(io.BytesIO(jpeg)).size == (640, 480)
