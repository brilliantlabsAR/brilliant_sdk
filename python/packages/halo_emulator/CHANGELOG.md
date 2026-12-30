## 3.1.0

### Added

* `frame.watchdog.last_reset()`, added to Halo firmware after 0.8.34. On a
  device it returns a table describing the last watchdog reset, reset after a
  CPU fault or CPU lockup, or `nil` if there has been none. The emulator never takes such a reset, so it
  always returns `nil`

### Changed

* `frame.camera.read()` serves JPEGs in the format Halo's encoder produces: the same 629-byte header and
  quantization tables, 4:4:4 colour, and a restart marker after every row of blocks. It served Pillow's
  default format, whose header is 623 bytes, like Frame's

### Fixed

* `EmulatorBrilliantMsg` now passes one tab-separated string per Lua
  `print()` to handlers attached after `connect()`, just as it does at app
  start. `detach_print_response_handler()` stops delivery in the current VM

## 3.0.0

### Added

* `frame.ancs` (iOS notifications): the callbacks, `is_available()`,
  `is_subscribed()`, `get_notification_attributes()`, `get_app_attributes()`
  and `perform_action()`, with the firmware's event tables, defaults, error
  text and queue lengths. A test plays the phone with
  `HaloEmulator.set_ancs_available()`, `inject_ancs_notification()`,
  `set_ancs_app_name()`, `inject_ancs_error()` and `get_ancs_actions()`
* `frame.memory()`, added in Halo firmware 0.8.34: returns `total`, `free`,
  `largest`, `peak` and `lua` in bytes, plus `regions.internal` and
  `regions.itcm`. `lua` is the real size of the emulator's Lua VM; the heap
  figures model the device's two heaps around it, with baselines measured on a
  Halo Dev Kit, and drop while `frame.microphone` is running: an idle
  emulator reports an idle device's free memory. The emulator does not
  enforce the limit

* `frame.camera`: `capture`, `image_ready`, `read`, `read_raw`, `power_save`,
  `is_awake` and the `mpix` table, following the firmware's state machine
  (asleep after every VM start, asynchronous capture, firmware's error
  messages). `read()` serves a 640x480 JPEG and `read_raw()` the Bayer frame
  of a built-in test card or of the picture given to the new
  `HaloEmulator.set_camera_image()`; `inject_camera_capture_error()` makes
  the next capture fail. The `mpix` pipeline and controls are checked and
  stored but do not change the picture
* `halo` global, the same table as `frame`, as on firmware
* Functions added to Halo firmware since 0.8.12. Each validates its arguments
  as firmware does, stores the setting and returns the firmware's table; none
  produces audio:
  * `frame.bluetooth.le_audio([on | {speaker=, mic=}])` (firmware 0.8.28)
  * `frame.speaker.stats([reset])` (0.8.17): `starts`, `restarts`, `updates`,
    `pcm_bytes` and `frames_decoded` count; the other counters stay 0
  * `frame.speaker.invert([cfg])` (0.8.26) and `frame.speaker.le_audio([cfg])`
    (0.8.20)
  * `frame.microphone.le_audio([cfg])` (0.8.33)
  * `frame.microphone.aec_tune([cfg])` (0.8.18), with all 32 tuning
    parameters
* `frame.sound.play()` / `play_async()` validate the `budget` and `gain`
  options added in firmware 0.8.28
* `HaloEmulator.set_bluetooth_connected()` and `set_le_audio_active()`: test
  hooks for a dropped connection and for a phone holding the speaker or
  microphone over LE Audio

### Changed
* `frame.FIRMWARE_VERSION` is `"0.8.34-emulator"` (was `"0.8.12-emulator"`):
  the emulator has been reconciled, function by function, with Halo firmware
  0.8.34. The README lists the differences that remain
* `io`, `os` and lupa's `python` globals are hidden: firmware opens only the
  base, `coroutine`, `table`, `string`, `math`, `utf8` and `debug` libraries,
  so an app calling `os.time()` or `io.open()` fails on the device and now
  fails in the emulator too. Use `frame.time` and `frame.file`
* Arguments beyond the ones a `frame.*` function takes are ignored, as on
  firmware (they raised a `TypeError`)
* An error raised by a `frame.*` function or `require()` is a Lua string
  that starts with the position of the calling Lua code
  (`[string "..."]:3: not connected`), as `luaL_error` gives it on the
  device. It used to reach `pcall` as a Python exception object, so
  `err:match(...)` or `"failed: " .. err` only failed in the emulator. Code
  that compares the whole error string must match on the message. One
  difference remains: after `return frame.f(...)` (a tail call) the emulator
  adds no position, where the device reports that line
* `frame.HARDWARE_VERSION` is `"halo"`, the device's value (was
  `"EMULATOR"`); `frame.SE_REVISION` is gone, as firmware only has
  `frame.get_se_revision()`. `frame.GIT_TAG == "emulator"` still identifies
  the emulator
* `frame.time.utc()` reads time since the emulator was created until the app
  sets the clock, as a device reads uptime. It read the host's clock, so
  `frame.time.date()` is now in 1970 until `utc(timestamp)` is called
* `frame.stay_awake()` starts false on every VM start (was true and kept),
  takes only a boolean, and rejects a second argument
* `frame.battery_level()`, `frame.battery_voltage()` and the values of
  `frame.imu.raw()` are floats; `frame.wakeup_source()` is `"unknown"` after
  a cold start (was `"timeout"`); `frame.get_eui()` is 16 hex digits
* `frame.imu.tap_config({...})` returns nothing (it returned the table); read
  the values back with `tap_config()`
* `frame.compression.decompress()` decodes one LZ4 block at a time into a
  `block_size` buffer with one callback per block, as firmware does. A block
  larger than `block_size` now fails (the output was re-chunked), and the
  errors are the firmware's: "decompression failed: -20" for truncated data,
  -21 for data that is not an LZ4 frame, -22 for a corrupt or oversized
  block, -134 for an unsupported frame. Stored blocks, linked blocks,
  checksums (skipped, not verified), skippable frames and several frames in
  a row are handled as firmware 0.8.34 handles them. An error in the process
  function is re-raised as it is
* `frame.bluetooth.send()` splits data into `max_length()`-byte packets,
  raises "not connected" when disconnected, and rejects values that are not
  strings or numbers (`send(nil)` sent the text "None")
* A VM start stops `frame.speaker` and `frame.microphone`, clears
  `microphone.voice()`, puts `bluetooth.receive_buffer_size()` back to 4096
  and discards Bluetooth data, button presses and taps that had not been
  delivered. Events injected before `start()` or `connect()` are therefore
  lost: inject them after the script has started
* The speaker has one owner: `frame.sound.play()` and `play_async()` return
  `nil, "speaker is busy", -16` while another sound is playing or a
  `frame.speaker` stream is running, and `frame.speaker.start{}` fails while
  a sound plays
* Errors in a table field or array element name it, as firmware 0.8.34
  does: "bad field 'quality' (string expected, got table)" from
  `camera.capture{}`, `sound.play()` options and `imu.tap_config{}`, and
  "bad point 3 (number expected, got string)" from `display.polygon()`
* `frame.ancs.get_notification_attributes()` and `get_app_attributes()`
  return `false, "not_subscribed"` when no notification callback is
  registered, and `"not_permitted"` is a possible callback error (the phone's
  user has not allowed notification sharing)
* `frame.camera.mpix.set_pipeline()` takes at most 31 values ("too many
  values (32), max is 31"), requires a table, and checks every value before
  it changes the pipeline; `set_ctrl()` rejects ids outside 0-13 and values
  outside 32 bits
* `frame.imu.config{magnetometer={full_scale=N}}` is accepted
* Callbacks run when firmware runs them: at the next Lua instruction after
  the event arrives. Before, they ran only inside `frame.sleep()` and
  `frame.yield()`. For existing scripts and tests this means:
  * an event that arrives during `frame.sleep(n)` is delivered when the sleep
    returns, not during it. A test that injects an event while the script
    sits in one long `frame.sleep(5)` now sees the callback after the sleep;
    use `while true do frame.sleep(0.01) end`
  * a loop that never sleeps receives its callbacks
  * a script that registers callbacks and returns keeps running and
    receiving them until `stop()` (it went dead when the main chunk ended);
    `wait()` blocks and `is_running()` stays true for such a script
  * an event is delivered as soon as any `frame.*` call returns, so one
    injected before the script has registered its callback is dropped
  * callbacks do not nest, nothing is delivered while a coroutine runs, and
    events of different kinds pending together are delivered by kind
    (Bluetooth data, buttons, taps, ANCS)
  * `wait(timeout)` returns after the timeout for a script that is still
    running
  * a loop of pure Lua runs at roughly half speed, the cost of the hook that
    delivers events to it
* `stop()` ends a script that is in a loop with no `frame.*` call, and
  `execute_lua()` works on the runtime of a stopped script
* A `frame.ancs` request's result arrives a few milliseconds after the call
  (it was queued at once), so a second request made straight away is "busy"
  as on the device

### Fixed

* `frame.display` draws with ports of the firmware's routines, so shapes
  light the pixels they do on the device:
  * `polygon()` fills only a triangle; four or more points are an outline
    (they were filled) and two points are a segment
  * a filled `circle()` uses the firmware's spans (the old fill was larger:
    349 pixels against 317 at radius 10); a zero or negative radius draws
    one pixel (a negative one raised)
  * the outline of a `rect()` that runs off screen follows the screen edge
  * diagonal `line()`s use the firmware's Bresenham walk and its clipping
    of off-screen endpoints
  * `bitmap()` format 0 (RGB888) ignores `x_scale`/`y_scale`, as firmware
    does; scale factors above 256 and widths outside 1-32767 are errors;
    `palette_offset` may be `nil`
  * `filled` follows Lua truthiness (`0` is true)
* `frame.display` integer arguments reject a float with a fractional part
  ("number has no integer representation"), as firmware does. They were
  truncated, so `x = w / 2` worked only in the emulator. `bitmap()` checks
  its positional arguments before its options, and `data` must be a string
* `frame.display.power_save()` returns `true` until `power_save(false)` is
  called, as on a freshly booted device (it started `false`)
* `frame.display.text()` stops at an embedded NUL and wraps the glyph
  advance at 8 bits
* `frame.file` follows firmware's file module:
  * files are binary, and `f:read()` returns the line without its trailing
    newline (it kept the newline and translated `\r\n`)
  * `f:read(n)` reads up to `n` bytes (it raised a `TypeError`)
  * `frame.file.listdir(path)` returns a Lua array of `{name, size, type}`
    (it returned a Python list of names that Lua could not iterate), and the
    path is required
  * `frame.file.open` looks only at the first character of the mode, so
    `"rb"` and `"wb"` work; `"w"` and `"a"` handles can also be read; a
    missing parent directory is an error, not created
  * a handle works with `local f <close>`
  * errors use the firmware's text and a negative errno (`cannot open file
    'x': -2`, `attempt to use a closed file`, `file opened in read-only
    mode`), with Zephyr's number where the host's differs (a directory
    that is not empty is -90); names must be strings and are limited to
    the firmware's 255-character path; a method called without its handle
    (`f.read()`) is an error; `mkdir` over an existing file succeeds; a leading `/` is the root
* `require()` reads only `<name>.lua` from the root of the sandbox, as
  firmware does. It used to try `data.min` as the path `data/min.lua` first
  and fall back to the stock Lua loader, so `require('os')` returned the
  library. A failing module raises `error loading module 'm': ...` or
  `error executing module 'm': ...`
* `frame.microphone` gain follows firmware: the default is 1 (was 0),
  `start{}` without `gain` uses the gain saved by `gain(n)` (it reset to 0),
  and `gain(n)` raises "Microphone not initialized" when stopped and
  "Gain must be -10 to 10" out of range (it clamped silently)
* `frame.microphone.start()` requires a table ("Expected a configuration
  table"), rejects `bit_depth=8` with the LC3 encoder, resets `aec` and
  `voice` to false when the field is left out, and uses the firmware's error
  text for gain and bitrate. Like firmware it stops a running stream before
  reading the new config (a failed `start{}` leaves the microphone stopped).
  An encoder other than `"pcm"` or `"lc3"` and a `channels` other than 1 or
  2 are errors
* `frame.speaker.start()` rejects any non-table argument (it only rejected
  `nil`) and an encoder other than `"pcm"` or `"lc3"`
* `frame.speaker.play()` in LC3 mode raises "Invalid LC3 data size" unless the
  payload is a whole number of frames
* An error inside a button, tap or Bluetooth receive callback no longer stops
  the script: it is logged to the `halo_emulator` logger and the script
  carries on, as firmware runs callbacks under `pcall`
* Button, tap, Bluetooth receive, compression and AAD callbacks are dropped
  when the Lua VM restarts (`frame.light_sleep()` wake, `start()`,
  `connect()`). Callbacks from before a light-sleep restart kept firing
* `pcall` no longer swallows `frame.reboot()`, deep `frame.sleep()`,
  `frame.ship_mode()` or the `frame.light_sleep()` restart: the next
  `frame.*` call unwinds the script
* Functions tell a missing argument from `nil`, as firmware does. Callback
  setters (`frame.button.*`, `imu.tap_callback`, `bluetooth.receive_callback`,
  `compression.process_function`, `microphone.aad_callback`) clear on `nil`
  and raise "expected function or nil" for no argument or a non-function;
  `frame.sleep(nil)`, `time.utc(nil)`, `speaker.volume(nil)`,
  `microphone.gain(nil)` and similar are setter calls with a bad argument,
  not getters
* Argument checks and error text follow firmware in `frame.sleep`,
  `light_sleep`, `standby` (negative and non-number values), `frame.time.*`
  (types; `zone` takes `±H:MM` or `±HH:MM` and nothing else), `imu.tap_config` (types, option
  names, "failed to set threshold: -22", the order fields are applied in),
  `imu.config` (table required; accelerometer rate and range checked),
  `speaker.start{}` fields, `speaker.volume`, `speaker.play`,
  `microphone.read`, `microphone.diag`, `microphone.aad_callback` (threshold
  60-100 dB, silent period 0-10000 ms), `bluetooth.receive_buffer_size`,
  `bluetooth.connection_interval` (stored in 1.25 ms units) and
  `frame.sound` (`duration_ms` over 10000 or `volume` over 100 return
  `nil, "invalid sound arguments", -22`)
* `frame.microphone.read()` is byte-accurate in LC3 mode (it dropped an odd
  last byte), and the capture buffer holds 64 KiB, discarding the oldest data
* `frame.ship_mode()` raises "cannot enter ship mode while charging"
* A string argument is read as a number by Lua's rules (`"0x10"` is 16,
  `"inf"` and `"1_000"` are not numbers)
* `frame.display.brightness(nil)` and `power_save(nil)` are errors, and a
  bad-argument message says "got nil" for an explicit `nil` and "got no
  value" for a missing argument
* A `stop()` after the script had ended no longer stops the next `start()`
  at its first `frame.sleep()`

## 2.3.0

### Added

* `frame.bluetooth.receive_buffer_size([bytes])` and
  `frame.bluetooth.connection_interval([ms])`, with firmware's argument ranges.
  The emulator grants a requested interval at once

### Fixed

* `EmulatorBrilliantMsg.upload_frame_app()` no longer raises `shutil.SameFileError` when the app file already lives in the sandbox directory (for example `HaloEmulator(sandbox_dir="./lua")` with `upload_frame_app("lua/app.lua")`); the copy is skipped

## 2.2.0

### Changed

* `frame.speaker` is no longer a pure no-op: `start()` validates its config
  as firmware does since 0.8.9 — sample rate 8000/16000, channels 1/2, bit depth
  16 only, LC3 duration 750/1000 and bitrate a multiple of 8000 up to 96000,
  volume 0-100, and the per-stream `gain` (0-12) and `budget` (10-100)
  loudness fields added in 0.8.9. `play()` errors when the speaker is not
  started, `volume(v)` errors when not started or out of range (it clamped
  before), and `stop()` stays a no-op when already stopped. Still no audio
  output

## 2.1.0

Tracks Halo firmware 0.8.12 (`frame.FIRMWARE_VERSION` now reports
`"0.8.12-emulator"`).

### Changed

* `require()` no longer caches modules in `package.loaded`, and the `package`
  global is hidden (`nil`, as on firmware, which has no package library),
  tracking the firmware change that reverts 0.8.8's cache:
  the file is loaded and run on every call, so `start_frame_app()` can
  re-run an app that exited cleanly and a rewritten module takes effect on
  the next `require()`. A module that returns nothing now yields `nil`
  (was `true`). A module required from two places is loaded twice — require
  stateful modules such as `data.min` once, from the app, and pass them down

## 2.0.1

### Fixed

* `print_handler` now always receives a `str`, as documented. Lua `print()` is
  emulated faithfully: each argument is passed through `tostring` and the
  results are tab-joined — previously the handler was installed as Lua's
  `print` directly and could receive raw values (numbers, tables, or the
  Python stop exception caught by an app's `pcall`)
* Installs on Python 3.14: the `pygame` dependency (no CPython 3.14 wheels)
  is replaced by the drop-in `pygame-ce` fork on Python >= 3.14 via
  environment markers; environments on Python <= 3.13 are unchanged

## 2.0.0

True-up against Halo firmware 0.8.8 (`frame.FIRMWARE_VERSION` now reports
`"0.8.8-emulator"`). Breaking where the firmware itself changed.

### Breaking

* Lua runtime upgraded from 5.3 to **Lua 5.4** (`lupa.lua54`), matching the firmware's vendored Lua 5.4.6
* `frame.on_wakeup()` removed (removed from firmware in 0.8.8). `standby()` resumes in place; `light_sleep()` restarts the Lua VM and re-runs the entry script from the top on wake
* `frame.sleep()` with no argument (or 0) now deep-sleeps: the emulator stops, matching the firmware's shutdown behavior
* `frame.imu.tap_callback` handlers now receive the gesture kind (`'single'`/`'double'`/`'triple'`); `inject_imu_tap()` takes an optional kind and fires one callback per gesture
* Default display palette replaced with the firmware's RGB defaults (the previous values were Frame-era approximations)
* `frame.display.assign_color`/`assign_color_ycbcr` integer indices are 0-based (0–15) as on firmware; they were treated as 1-based before
* `frame.display.bitmap` `palette_offset` no longer wraps: source index 0 is transparent, offset indices past 15 are dropped; `color_format` must be 0, 2, 4 or 16; the offset also applies to custom `palette_data`
* `frame.display.set_font` validates like firmware: font ids 0 (Dogica) / 1 (DogicaBold), size a positive multiple of 8; `get_font_list()` returns `{[0]="Dogica", [1]="DogicaBold"}`
* `frame.microphone.start` validates its config (sample rate 8000/16000, bit depth 8/16, LC3 duration 750/1000) and `read()` follows firmware semantics: `nil` when stopped, `""` when no data, partial even-sized reads, 4096-byte cap
* `frame.time.zone` validates and normalises offsets, applies the sign to minutes, and the setter returns the stored zone; `frame.time.date()` applies the zone offset to UTC (host timezone no longer leaks in) and gains `"day of year"` and `"is daylight saving"` keys (weekday is 0=Sunday)
* `require()` follows standard Lua semantics as on firmware: modules cached in `package.loaded`, the module's own value returned (`true` when it returns nothing)

### Added

* Text rendering with the firmware's Dogica/DogicaBold 8 px pixel fonts, converted from the firmware sources — pixel-accurate output including the top-of-cap-box `y` anchor
* `frame.sound.*`: `play`, `play_async`, `stop`, `is_playing` with the firmware's sfxr presets, option validation and timing (no audio synthesized)
* `frame.imu.tap_config([options])` with the firmware's defaults and validation
* `frame.microphone.status()`, `aec()`, `voice()`, `diag()`; `HaloEmulator.inject_microphone_data()` to feed `read()`
* `frame.display.power_save()` no-arg getter (returns `true` when suspended)
* `frame.time.utc(ts)` setter echoes the timestamp back, as firmware does
* `frame.bluetooth.send('')` transmits nothing (still succeeds), as firmware does
* `HaloEmulator.set_wakeup_source()`; CLI keys `2`/`3` inject double/triple taps

### Fixed

* Brightness getters now mirror firmware quirks: `get_brightness()` returns 0 for any percent that is not exactly 10/25/50/75/100
* Coordinates are low-clamped to 1 (no high clamp), matching the firmware's clipping
* Note: the 1.0.0 notes referred to the adapter as `EmulatorFrameMsg` and claimed sprite support; the class is `EmulatorBrilliantMsg`, and sprites render via `frame.display.bitmap()` (there is no separate sprite API on Halo)

## 1.0.0

* Initial release of the `halo_emulator` package — a Lua 5.3 emulator for [Brilliant Labs Halo](https://brilliant.xyz/) smart glasses
* Full Lua 5.3 runtime via [lupa](https://github.com/scoder/lupa); run unmodified Halo Lua scripts without hardware
* Virtual 256×256 pixel display with all `frame.display.*` primitives: text, bitmap, sprites, palette assignment, brightness, power save, and clear
* `frame.*` API stubs covering: display, Bluetooth, IMU, buttons (`frame.imu.tap_callback`), file I/O (`frame.file.*`), audio (`frame.microphone.*`, `frame.speaker.*`), LZ4 compression, and system control (`frame.sleep`, `frame.HARDWARE_VERSION`, `frame.FIRMWARE_VERSION`, etc.)
* `HaloEmulator` class: programmatic control of the virtual device — inject BLE data, trigger button presses and IMU taps, inspect the framebuffer as a PIL `Image`, and capture outbound BLE sends
* `EmulatorFrameMsg` adapter: drop-in replacement for `FrameMsg` for testing `frame_msg`-based host apps against the emulator without any BLE connection
* `VideoRecorder`: captures emulator display output as a video file
* Interactive REPL mode: `halo-emulator ./app/` opens a live pygame window and Python prompt
* Sandboxed filesystem: `frame.file.*` operations run against a real directory on disk
* Test-friendly design: inspect framebuffer state, assert on BLE sends, inject events from pytest
* CLI entry point: `halo-emulator`
* Dependencies: `lupa`, `numpy`, `pillow`, `lz4`, `pygame`
