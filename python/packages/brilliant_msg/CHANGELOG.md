## Unreleased

* `RxPhoto(is_raw=True)`: the first raw photo after `attach()` no longer gets the cached JPEG header twice, which made it fail to decode (or come out 623 bytes too long with `upright=False`)
* `RxPhoto`: a photo that fails to decode no longer makes every later photo fail until the next `attach()`, and a photo that starts arriving before the previous one is processed is no longer mixed into it
* `RxPhoto`: the JPEG header of a damaged photo is no longer saved for raw photos. If the first full photo at a quality and resolution had lost data from its header, every raw photo there was broken until the app restarted; now the next good full photo supplies the header. `has_jpeg_header()` now stays false on Halo, whose header is 629 bytes: `frame.camera.read_raw()` returns sensor data there, not a JPEG without its header, so raw photos only work on Frame

## 7.3.0

* `camera.lua`, `audio.lua`: photo and audio packets carry at most 240 data bytes (less if the MTU is smaller), so each notification fits one 251-byte Bluetooth link-layer packet, including over the EATT bearers Android uses. They were sized to the MTU (up to 508 bytes), taking two link-layer packets each. From a Halo dev kit at a 15 ms interval, photos arrived faster this way: iPhone 14 48 vs 42 kB/s, Pixel 7 Pro 80 vs 75 kB/s. Sizes are read per call; `audio.lua` read the MTU once when loaded
* `camera.lua`: new non-blocking capture: `start_capture(settings)`, then `send_pending(n)` each loop pass until it returns false (`is_sending()` reports a capture in progress), so the loop can do other work between photo packets. `capture_and_send()` still blocks until the photo is sent
* `audio_video` example: sends photos with the non-blocking capture, one packet per loop pass after any ready audio, and asks for a 15 ms connection interval while streaming (Halo firmware 0.8.21+), which doubles throughput on hosts that default to 30 ms

## 7.2.0

* New `RxClick` (with `ClickType`) receiving Halo button clicks (`SINGLE`/`DOUBLE`/`LONG`, message code `0x0B` by default), matching the Flutter and WebBluetooth SDKs
* New `TxTextPage` with `RectangularTextLayout` and `CircularTextLayout`: lays text out along the chords of Halo's round display and rasterizes one 1-bit `TxSprite` per line. The page header is byte-identical to the Flutter and WebBluetooth `TxTextPage`
* New device-side `text_page.lua` / `text_page.min.lua` (added to all three SDKs) that renders `TxTextPage` pages at their per-line offsets. `text_sprite_block.lua` stacks lines by `line_height` and ignores per-line x/y, so circular pages drawn through it never followed the circle
* Every `Rx*` receiver now hands data to its queue through the event loop captured in `attach()` (`call_soon_threadsafe`) instead of calling `asyncio.create_task()` inside `handle_data()`. The Halo emulator invokes data handlers from its Lua thread, where `create_task()` has no running loop, so every IMU/tap/audio/photo/metering message was silently dropped. Receivers wired directly from the running loop keep working: the loop is resolved on demand
* `TxTextPage`: when not even one line fits the layout, `measure_next_page()` now drops the text so `has_more_text` turns false; previously it stayed true and a paging loop never ended
* `RxPhoto` logs an error when a completed image fails to process (e.g. a raw image with no stored JPEG header); previously the exception was lost
* `data.lua`: a message that finished arriving while `process_raw_items()` was running could be lost. The item counter was reset after copying a fixed range, so an item queued by a receive callback during the copy was orphaned. With messages arriving back to back this dropped the last strip of about 1 image in 50. The queue now has a separate head and tail and never drops an item
* `data.lua`: the full `collectgarbage('collect')` after each batch of messages now runs on Frame only. On Halo it cost tens of milliseconds per image; Lua's incremental collector keeps the heap bounded (it peaked at 85 KB streaming 128x128 images, was 62 KB)
* Progressive sprite examples: on Halo, draw only the strip that just arrived. Halo keeps its framebuffer between draws, so redrawing every strip received so far is only needed on Frame

## 7.1.2

* Widened the Pillow requirement from `>=11.1.0,<12.0.0` to `>=11.1.0,<13.0.0`, so `brilliant-msg` installs alongside Pillow 12
* `__version__` is now read from the installed package metadata. 7.1.1 reported `"7.0.0"`

## 7.1.1

* Raised the `brilliant-ble` floor to `>=3.2.0`. 7.1.0's `connect()` calls `BrilliantBle.drain_print_channel()`, which only exists from `brilliant-ble` 3.2.0 — under the previous `>=3.0.0` floor a fresh install could resolve 3.1.1 and fail with `AttributeError` on connect. No other changes

## 7.1.0

True-up against Halo firmware 0.8.8.

* `tap.lua` forwards Halo's native tap kind (`'single'`/`'double'`/`'triple'`) as a payload byte (1/2/3); on Frame the bare flag byte is still sent per tap
* `RxTap` emits the native kind directly when present (Halo 0.8.8 fires one callback per gesture, so timing aggregation would have under-counted); timing aggregation remains the Frame fallback
* `plain_text.lua` synced with the Halo-aware version: on Halo the palette offset maps to the firmware default palette's RGB value (Halo's `frame.display.text` takes an RGB color)
* Sprite wire-format comments corrected to include the `compressed` byte
* `openai_realtime` example wraps text for Halo's Dogica 8px font (30 chars/line, was 21 for the old FreeMono font)

## 7.0.0

* First release of `brilliant-msg`, renamed from `frame-msg`; replace `uv add frame-msg` with `uv add brilliant-msg`
* `FrameMsg` renamed to `BrilliantMsg`; update imports from `frame_msg` to `brilliant_msg`
* Adds support for Brilliant Labs Halo in addition to Brilliant Labs Frame

## 6.0.0

* Added Halo device support across all message types, Lua libraries, and examples
* New `halo_emulator` sibling package — a Lua 5.3 emulator for testing Halo apps without hardware

### Breaking changes

* **`data.lua` — queue-based message ordering**: the Frameside main loop now uses an ordered queue instead of a keyed block table, guaranteeing messages are processed in arrival order. `process_raw_items()` now returns a list of `(flag, raw_bytes)` pairs instead of updating `app_data` via registered parsers. The `app_data_block`, `app_data`, and `parsers` tables have been removed. ACK bytes (`\x01\x00\x00` for success, `\x01\x00\x01` for error) are now sent back to the host after each message is enqueued, enabling `send_data(await_data=True)` in `frame-ble 2.0.0` to use receiver-paced flow control. Existing Lua `frame_app.lua` files that called `data.process_raw_items()` and dispatched via `data.app_data` or registered `data.parsers` must be updated.
* **`imu.lua`**: IMU data is now packed as 6 × `float32` (was 6 × `int16`). Frame accelerometer values are divided by 4096 to convert raw 14-bit integers to g-force; Halo uses a different axis mapping and scale factor (÷1000). Any Lua code that reads the packed IMU bytes directly must be updated.
* **`RxIMU`**: `IMUData`, `IMURawData`, and `SensorBuffer` all use `float` (was `int`). `unpack('<6f', ...)` replaces `unpack('<6h', ...)`.
* **`TxTextSpriteBlock`**: `text` has been removed from the constructor (it remains as a deprecated no-op field). Call `create_text_sprites(text)` to obtain a `List[TxSprite]` — callers decide how many lines to send and when. `pack()` now emits a 6-byte header `[0xFF, width_hi, width_lo, line_height_hi, line_height_lo, max_display_lines]` — the previous header included per-sprite x/y offset tables. `max_display_rows` renamed to `max_display_lines`.
* **`TxSprite` wire format**: a `compressed` flag byte (`0x00` = uncompressed) has been inserted at header offset 5, shifting `bpp` to offset 6 and `num_colors` to offset 7. The matching `sprite.lua` and `image_sprite_block.lua` have been updated accordingly.

### Non-breaking changes and additions

* `sprite.lua` / `image_sprite_block.lua`: palette assignment now uses integer indices (0–15) on Halo and color-name strings on Frame, via `frame.HARDWARE_VERSION` detection
* `text_sprite_block.lua`: simplified scrolling using `table.remove`; `line_height` uint16 in header replaces per-sprite x/y offsets
* `audio.lua`: `MTU` reduced by 1 byte to reserve space for the leading flag byte
* `FrameMsg.print_short_text()`: device-aware — uses `frame.display.clear()` + offset text on Halo, `frame.display.text(…,1,1)` on Frame
* `TxSprite.from_indexed_png_bytes()`: improved palette size detection for programmatically-created PNGs where Pillow does not encode `bits` metadata
* New examples: `speaker_lc3.py` (send LC3 audio to Halo speaker), `sound_effects.py` (SFXR sound effects), `audio_stream.py` (real-time audio streaming)
* Project migrated to `uv` workspace; use `uv add frame-msg` to install

## 5.2.1

* Fixed RxAudio.to_wav_bytes() to correctly handle Frame's signed 8-bit samples

## 5.2.0

* Fixed audio.lua to allow caller to specify desired sample rate and bit depth
* Changed default to audio recording to 8kHz, 8-bit (from 8kHz, 16-bit) due to bandwidth requirements

## 5.1.1

* Corrected new defaults for auto exposure algorithm to match firmware v25.080.0838 also in `camera.lua`

## 5.1.0

* Added `TxSpriteCoords` message for indicating the placement of a sprite at specified coordinates using a palette offset.

## 5.0.3

* Fixed Python version dependency issue - numpy 2.2.3 requires Python >= 3.10, updated project Python version minimum from 3.7 to 3.10.

## 5.0.2

* Docs: added ReadTheDocs API Reference and updated README

## 5.0.1

* Corrected new defaults for auto exposure algorithm to match firmware v25.080.0838

## 5.0.0

* Added support for `rgb_gain_limit` parameter to cap maximum per-channel gain for Frame camera

## 4.2.0

* Corrected `pyproject.toml` to include existing dependencies on `lz4`, `numpy`, `pillow`, `frame-ble`

## 4.1.0

* Updated camera exposure defaults. Added Rx classes for subscribing to auto exposure results and metering data.

## 4.0.0

* Allow multiple Rx classes to register for Frame data responses and specify their msg_code filter.

## 3.0.0

* Initial version of `FrameMsg` wrapper for FrameBle with added lifecycle and convenience functions for loading standard Lua helpers
* Reworked receive (Rx) handlers to attach and detach from the data response stream (only one Rx listener supported at the moment)
* Added `RxAudio` and `audio.lua` for handling streaming audio from Frame

## 2.2.0

* Added `RxTap` and the corresponding `tap.lua` library to receive taps and multi-taps from Frame

## 2.1.0

* Added support for lz4 compression of sprites and image sprite blocks
* Modified acknowledgement byte from data handler to return 0 for successful processing and 1 for error
* Set guidance in comments for photo capture resolution to 256-720 - low values for resolution near 100 cause issues with the subsequent photo capture

## 2.0.0

* Breaking: removed redundant `msg_code` attribute from Tx classes - pass the `msg_code` independently to `frame.send_message()`

## 1.0.1

* Fixed bug in image sprite block packing.
  TxSprite, TxImageSpriteBlock, RxPhoto available.

## 1.0.0

* First PyPI package release. TxSprite available, most Tx/Rx types unavailable.

## 0.1.0

* Initial version adapted from [the Flutter implementation](https://pub.dev/packages/frame_msg)
