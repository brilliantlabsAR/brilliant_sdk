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
