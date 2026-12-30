import asyncio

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
