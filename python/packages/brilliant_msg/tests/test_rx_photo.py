import asyncio
import io

import pytest
from PIL import Image

from brilliant_msg.rx_photo import RxPhoto


class FakeFrame:
    def register_data_response_handler(self, owner, flags, cb): pass
    def unregister_data_response_handler(self, owner): pass


async def test_raw_photo_gets_cached_header_once(monkeypatch):
    header = b"H" * 623
    monkeypatch.setattr(RxPhoto, "_jpeg_header_map", {"HIGH_720": header})
    rx = RxPhoto(is_raw=True, upright=False, quality="HIGH", resolution=720)
    queue = await rx.attach(FakeFrame())

    # first and second photo after attach() must be assembled the same way
    for body in (b"first", b"second"):
        rx.handle_data(bytes([rx.final_chunk_flag]) + body)
        assert await asyncio.wait_for(queue.get(), timeout=2.0) == header + body


async def test_photo_after_a_corrupt_one_is_delivered():
    buf = io.BytesIO()
    Image.new("RGB", (64, 32)).save(buf, format="JPEG")
    rx = RxPhoto(upright=True)
    queue = await rx.attach(FakeFrame())

    rx.handle_data(bytes([rx.final_chunk_flag]) + b"not a jpeg")
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(queue.get(), timeout=0.2)

    rx.handle_data(bytes([rx.final_chunk_flag]) + buf.getvalue())
    photo = await asyncio.wait_for(queue.get(), timeout=2.0)
    assert Image.open(io.BytesIO(photo)).size == (32, 64)


async def test_back_to_back_photos_are_kept_apart():
    rx = RxPhoto(upright=False)
    queue = await rx.attach(FakeFrame())

    # the second photo arrives before the event loop has processed the first
    rx.handle_data(bytes([rx.final_chunk_flag]) + b"first")
    rx.handle_data(bytes([rx.non_final_chunk_flag]) + b"sec")
    rx.handle_data(bytes([rx.final_chunk_flag]) + b"ond")

    assert await asyncio.wait_for(queue.get(), timeout=2.0) == b"first"
    assert await asyncio.wait_for(queue.get(), timeout=2.0) == b"second"


def frame_jpeg_header() -> bytes:
    """A header with the segment layout Frame's firmware sends (623 bytes)"""
    header = b"\xff\xd8"
    for marker, length in ((0xE0, 16), (0xDB, 67), (0xDB, 67), (0xC0, 17), (0xC4, 31),
                           (0xC4, 31), (0xC4, 181), (0xC4, 181), (0xDA, 12)):
        header += bytes([0xFF, marker]) + length.to_bytes(2, "big") + bytes(length - 2)
    return header


async def test_header_of_a_damaged_photo_is_not_cached(monkeypatch):
    monkeypatch.setattr(RxPhoto, "_jpeg_header_map", {})
    header = frame_jpeg_header()
    assert len(header) == 623
    body = b"scan data" * 100
    good = header + body
    full = RxPhoto(upright=False, quality="HIGH", resolution=720)
    queue = await full.attach(FakeFrame())

    # a packet lost from the header, a photo cut short, an empty photo
    for damaged in (good[:240] + good[480:], good[:300], b""):
        full.handle_data(bytes([full.final_chunk_flag]) + damaged)
        await asyncio.wait_for(queue.get(), timeout=2.0)
        assert not RxPhoto.has_jpeg_header("HIGH", 720)

    # the next good photo supplies the header, and raw photos then work
    full.handle_data(bytes([full.final_chunk_flag]) + good)
    await asyncio.wait_for(queue.get(), timeout=2.0)
    assert RxPhoto.has_jpeg_header("HIGH", 720)

    raw = RxPhoto(is_raw=True, upright=False, quality="HIGH", resolution=720)
    queue = await raw.attach(FakeFrame())
    raw.handle_data(bytes([raw.final_chunk_flag]) + body)
    assert await asyncio.wait_for(queue.get(), timeout=2.0) == good
