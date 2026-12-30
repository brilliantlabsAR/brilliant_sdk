# Halo Emulator

A Python package that emulates the [Brilliant Labs Halo](https://brilliant.xyz/) smart glasses runtime, allowing developers to run and test Lua scripts on a virtual device — no hardware required.

## Overview

Halo glasses run user scripts in an on-device **Lua 5.4 VM** and expose a rich `frame.*` API covering display, Bluetooth, IMU, buttons, file I/O, audio, compression, and system control. The emulator embeds the same Lua 5.4 runtime ([lupa](https://github.com/scoder/lupa)) and replaces all `frame.*` calls with Python stubs, rendering display output to a 256×256 pixel buffer.

Key features:

- **Full Lua 5.4 runtime** — run unmodified Lua scripts
- **Virtual 256×256 display** — all drawing primitives, palette, text, and bitmap ops
- **Event injection** — trigger BLE data, button presses, and IMU taps from Python
- **Test-friendly** — inspect the framebuffer as a PIL Image and capture BLE sends
- **Interactive REPL** — `halo-emulator ./app/` opens a live pygame window and Python REPL
- **Sandboxed filesystem** — `frame.file.*` operations run against a real directory

The emulator follows **Halo firmware 0.8.34**: `frame.FIRMWARE_VERSION` is `"0.8.34-emulator"`. Each `frame.*` function was checked against that firmware's source for its arguments, return values, error messages and state; the remaining differences are listed under [Known differences](#known-differences-from-the-device).

## Installation

```bash
uv add halo-emulator
```

### Installing from the SDK repo

When working inside the full `brilliant_sdk` repo checkout, install all three
sibling packages as editable installs so the examples always use the local
`brilliant_msg` and `brilliant_ble` rather than whatever version is on PyPI:

```bash
cd python
uv sync --all-packages
```

The workspace configuration in `python/pyproject.toml` ensures `brilliant-ble` and
`brilliant-msg` resolve to the local packages rather than PyPI.

Dependencies: `lupa`, `numpy`, `pillow`, `lz4`, `pygame`

## Quick Start

### Running a Lua script

```python
from halo_emulator import HaloEmulator

emu = HaloEmulator(sandbox_dir='./my_app')
emu.load_directory('./my_app')   # copies .lua files into the sandbox
emu.start('main.lua')            # runs in a background thread

# ... do stuff ...

emu.stop()
```

### Using as a context manager

```python
with HaloEmulator(sandbox_dir='./my_app') as emu:
    emu.load_directory('./my_app')
    emu.start('main.lua')
    emu.wait(timeout=5.0)
    img = emu.get_framebuffer()
    img.save('output.png')
```

### Interactive REPL

```bash
halo-emulator ./my_app/
```

Opens a 512×512 pygame window (2× scaled) and drops into a Python REPL with `emulator` in scope. Keyboard shortcuts in the window:

| Key | Action |
|-----|--------|
| `Space` | Button single click |
| `D` | Button double click |
| `L` | Button long press |
| `T` | IMU tap (single) |
| `2` | IMU double tap |
| `3` | IMU triple tap |

```bash
halo-emulator ./my_app/ --script frame_app.lua   # specify entry point
halo-emulator ./my_app/ --headless               # REPL only, no window
halo-emulator --sandbox /tmp/sandbox             # explicit sandbox dir
```

## API Reference

### `HaloEmulator(sandbox_dir=None, *, print_handler=print)`

| Parameter | Description |
|-----------|-------------|
| `sandbox_dir` | Directory used as the Lua filesystem root. Created automatically if `None`. |
| `print_handler` | Called with each Lua `print()` line. Pass `None` to suppress output. |

### Lifecycle

```python
emu.load_file('frame_app.lua')      # copy a single file into the sandbox
emu.load_directory('./lua/')        # copy all .lua files from a directory
emu.start(script_name='main.lua')   # start Lua VM in background thread
emu.wait(timeout=5.0)               # block until script exits (raises on Lua error)
emu.stop()                          # signal VM to stop, join thread
emu.is_running()                    # → bool
emu.get_error()                     # → Exception | None
```

`HaloEmulator` also supports `__enter__`/`__exit__` for use as a context manager.

### Event Injection

These methods are thread-safe and can be called from any Python thread:

```python
emu.inject_bluetooth_data(b'\x0a\x00\x05Hello')  # triggers frame.bluetooth.receive_callback
emu.inject_button_single()                         # triggers frame.button.single callback
emu.set_ancs_available(True)                       # an iPhone connects (frame.ancs)
uid = emu.inject_ancs_notification('Mum', 'Call me')  # triggers the frame.ancs notification callback
emu.inject_button_double()                         # triggers frame.button.double callback
emu.inject_button_long()                           # triggers frame.button.long callback
emu.inject_imu_tap('double')                       # frame.imu.tap_callback('double')
emu.inject_microphone_data(b'...')                 # queue frame.microphone.read() data
```

Callbacks run on the Lua thread, when the firmware would run them: at the next
Lua instruction after the event arrives. That means while the script is
running (a busy loop is interrupted), as a `frame.*` call returns, and after
the script's main chunk has ended, but not inside a blocking call: an event
that arrives during `frame.sleep(5)` is delivered when the sleep returns. Use
a loop of short sleeps where the script waits for events.

Inject after `start()` or `connect()`, and give the script a moment to
register its callbacks: a VM start discards Bluetooth data, button presses and
taps that are still pending, and an event delivered while its callback is not
registered is dropped, both as on the device. Events of different kinds that
are pending together are delivered by kind (Bluetooth data, then buttons,
then taps, then ANCS), each kind in arrival order.

### Configuration

```python
emu.set_battery_level(42)                          # frame.battery_level() → 42
emu.set_battery_charging(True)                     # frame.battery_charging() → True
emu.set_imu_direction(pitch=15.0, roll=-5.0)       # frame.imu.direction() (heading is always 0.0)
emu.set_imu_raw(compass=(10, 20, 30), accel=(0, 0, 1000))  # frame.imu.raw()
emu.set_wakeup_source('button')                    # frame.wakeup_source() → 'button'
emu.set_bluetooth_connected(False)                 # frame.bluetooth.is_connected() → false; send() raises
emu.set_le_audio_active(speaker=True, mic=True)    # a phone holds the speaker / microphone
emu.set_camera_image('scene.jpg')                  # picture frame.camera.capture() takes
emu.inject_camera_capture_error('dequeue', -11)    # next capture fails in image_ready()
```

### Observation

```python
img = emu.get_framebuffer()          # → PIL.Image.Image (256×256 RGBA)
img.save('frame.png')

sent = emu.get_bluetooth_sent()      # → list[bytes] (all frame.bluetooth.send() calls)
emu.clear_bluetooth_sent()           # reset the captured list
```

## Writing Tests

```python
import time
import pytest
from halo_emulator import HaloEmulator

@pytest.fixture
def emulator(tmp_path):
    emu = HaloEmulator(sandbox_dir=tmp_path, print_handler=None)
    yield emu
    if emu.is_running():
        emu.stop()

def test_display_shows_text(emulator, tmp_path):
    (tmp_path / 'main.lua').write_text("""
        frame.display.clear(0)
        frame.display.text('Hello', 10, 10, 0xFFFFFF)
    """)
    emulator.start()
    emulator.wait(timeout=3.0)

    img = emulator.get_framebuffer()
    pixels = list(img.getdata())
    bright = sum(1 for r, g, b, a in pixels if r + g + b > 30)
    assert bright > 0

def test_ble_receive_triggers_callback(emulator, tmp_path):
    (tmp_path / 'main.lua').write_text("""
        frame.bluetooth.receive_callback(function(data)
            frame.bluetooth.send(data)  -- echo back
        end)
        while true do frame.sleep(0.01) end
    """)
    emulator.start()
    time.sleep(0.1)                              # let Lua register the callback

    emulator.inject_bluetooth_data(b'\x42\x01')
    time.sleep(0.3)

    assert b'\x42\x01' in emulator.get_bluetooth_sent()

def test_button_press_fires_callback(emulator, tmp_path):
    (tmp_path / 'main.lua').write_text("""
        frame.button.single(function()
            frame.bluetooth.send('\x01')
        end)
        while true do frame.sleep(0.01) end
    """)
    emulator.start()
    time.sleep(0.1)
    emulator.inject_button_single()
    time.sleep(0.2)
    assert b'\x01' in emulator.get_bluetooth_sent()
```

## Running Tests

Both `halo_emulator` and `brilliant_msg` have automated tests that run without hardware.

```bash
cd python

# Install all test dependencies
uv sync --all-packages --all-extras

# Run brilliant_msg tests (message packing/parsing, WAV conversion, handler dispatch)
uv run pytest packages/brilliant_msg/tests/

# Run halo_emulator tests (Lua VM, display, events)
uv run pytest packages/halo_emulator/tests/

# Run both together
uv run pytest packages/brilliant_msg/tests/ packages/halo_emulator/tests/
```

The `brilliant_ble` package has hardware integration tests that require a connected Frame or Halo device:

```bash
# Requires a connected device over BLE (skipped without BRILLIANT_DEVICE=1)
BRILLIANT_DEVICE=1 uv run pytest packages/brilliant_ble/tests/test_ble.py

# Standalone hardware scripts (not pytest):
uv run python packages/brilliant_ble/tests/test_display.py
```

## Supported `frame.*` API

The firmware exposes the same table as both `frame` and `halo`; so does the
emulator. As on the device, the Lua standard libraries available are base,
`coroutine`, `table`, `string`, `math`, `utf8` and `debug`: there is no `io`,
`os` or `package` global, so use `frame.time` and `frame.file` instead.

### Errors and callbacks
An error raised by a `frame.*` function is a plain Lua string, as on the
device, so `pcall` hands the app a message it can match or concatenate.
Arguments beyond the ones a function takes are ignored.

A script that registers callbacks and returns keeps running, as on the
device: the callbacks go on firing until `stop()`, and `wait()` and
`is_running()` report it as running. A script that leaves no callback
registered ends when its main chunk returns. In REPL mode (`connect()` and
`execute_lua()`), pending events are delivered during the next `execute_lua()`
call; nothing runs between calls.

Callbacks do not nest: one runs to completion before the next event is
delivered. Nothing is delivered while a coroutine is running; it is delivered
when the main thread runs again (the firmware's hook is on the main Lua
state). `stop()` also ends a script that never calls a `frame.*` function,
with one exception: a callback that loops without calling any `frame.*`
function cannot be interrupted, here or on the device.

`wait(timeout)` returns after the timeout if the script is still running,
which a script with callbacks registered always is; check `is_running()`.

An error inside a button, tap or Bluetooth receive callback does not stop the
script: it is logged (Python logger `halo_emulator`, level `ERROR`) and the
script carries on, as the firmware runs callbacks under `pcall`. Every
callback is dropped when the Lua VM restarts (`frame.light_sleep()` wake, or
a new `start()`/`connect()`), so the script must register them again.

An error raised by a `frame.*` function is a string that starts with the
position of the Lua code that called it (`[string "..."]:3: not connected`),
as on the device; match on the message, not the whole string. (After a tail
call, `return frame.f(...)`, the emulator adds no position; the device
reports that line.) Functions tell
a missing argument from `nil` as firmware does: `frame.button.single(nil)`
clears the callback and `frame.button.single()` is an error.

`pcall` cannot swallow a shutdown or restart: after `pcall(frame.reboot)` or
`pcall(frame.light_sleep, 5)` the next `frame.*` call unwinds the script.

### System
`sleep`, `light_sleep`, `standby`, `yield`, `stay_awake`, `reboot`, `battery_level`, `battery_voltage`, `battery_charging`, `wakeup_source`, `get_eui`, `get_se_revision`, `memory`, `watchdog.last_reset`

Sleep semantics follow firmware 0.8.8: `standby([s])` resumes in place after a
timeout or injected wake event; `light_sleep([s])` restarts the Lua VM and runs
the entry script from the top on wake (check `frame.wakeup_source()` there);
`sleep()` with no argument deep-sleeps and stops the emulator.
`frame.on_wakeup()` was removed in firmware 0.8.8 and is not provided.

`watchdog.last_reset()` (firmware after 0.8.34; test `if frame.watchdog then`)
returns the device's record of its last watchdog reset, reset after a CPU
fault or CPU lockup, or `nil` if there has been none. The emulator never takes such a reset, so it always
returns `nil`.

`memory()` (firmware 0.8.34 and later) returns the device's table: `total`,
`free`, `largest`, `peak` and `lua` in bytes, plus `regions.internal` and
`regions.itcm` with the first four each. `lua` is the real size of the
emulator's Lua VM (`collectgarbage("count") * 1024`); the rest models the
Halo's two heaps (352,256 + 458,752 bytes), with idle and microphone-running
figures measured on a Halo Dev Kit: an idle emulator reports an idle device's
free memory, and `free` and `largest` then move by what the app allocates. `peak` is the highest
use seen by a `frame.memory()` call. The emulator does not enforce the limit:
an allocation that would fail on the device with "not enough memory" succeeds
here, so check `largest` rather than relying on an error.

`stay_awake()` is false on every VM start, and `battery_level()` and
`battery_voltage()` return floats (`85.0`), as on the device.

Constants: `HARDWARE_VERSION` (`"halo"`, the device's value), `FIRMWARE_VERSION` (`"0.8.34-emulator"`), `GIT_TAG` (`"emulator"`). To tell the emulator from a device, test `frame.GIT_TAG == "emulator"`. The Secure Enclave revision is read with `frame.get_se_revision()` (`"0.0.0"` here); the firmware no longer sets a `frame.SE_REVISION` constant.

### Time — `frame.time.*`
`utc`, `zone`, `date`

Until the app sets the clock with `utc(timestamp)`, `utc()` is the time since
the emulator was created (so `date()` is in 1970), as a device reports uptime
until it is given the time.

### File — `frame.file.*`
`open`, `remove`, `remove_all`, `rename`, `listdir`, `mkdir`

Files live in the `sandbox_dir` and behave as on the device: they are binary
(no newline translation); `f:read()` returns the next line without its
newline and `f:read(n)` up to `n` bytes, both `nil` at end of file; only the
first character of the mode counts (`"rb"` and `"wb"` work), and a `"w"` or
`"a"` handle can be read as well as written; `open` does not create missing
directories; a handle works with `local f <close>`. `listdir(path)` returns
an array of `{name=, size=, type=}` (type 1 is a file, 2 a directory).
Errors carry the firmware's text with a negative errno, for example
`cannot open file 'x': -2`. A path that leaves the sandbox directory is the
emulator's own `Path escape` error.

`require(name)` loads `<name>.lua` from the root of the sandbox directory,
with the firmware's semantics: a dotted name is not a path (`data.min` is the
file `data.min.lua`), there is no other search path and no standard-library
fallback, and the file is loaded and run on **every** call (there is no
`package.loaded` cache, and no `package` global), returning the module's
first return value (`nil` for a module that returns nothing). This is what
lets `start_frame_app()` re-run an app that has already exited, and what makes
a re-uploaded module take effect immediately. It also means a module
`require()`d from two places is loaded twice — require stateful modules such
as `data.min` (which registers the Bluetooth receive callback) once, from the
app's main module, and pass them down. A failing module raises
`error loading module 'm': ...` or `error executing module 'm': ...`.

### Button — `frame.button.*`
`single(func)`, `double(func)`, `long(func)` — register/clear callbacks

### Bluetooth — `frame.bluetooth.*`
`is_connected`, `address`, `max_length`, `send`, `receive_callback`, `receive_buffer_size`, `connection_interval`, `le_audio`

`le_audio([on | {speaker=, mic=}])` stores which LE Audio directions a phone
may open and returns `{speaker, mic, speaker_active, mic_active}`. No phone
streams to the emulator, so the two `_active` flags are always `false`.

### IMU — `frame.imu.*`
`tap_callback(func)`, `tap_config([options])`, `direction()`, `raw()`, `config(options)`

Tap callbacks receive the gesture kind (`'single'`, `'double'` or `'triple'`) as
on firmware 0.8.8 — one callback per gesture. `tap_config()` stores and returns
the firmware's tap-detector tuning table (defaults included); the values do not
affect injected taps. `direction().heading` is always `0.0`, matching the
firmware's host-side-compass stub.

### Compression — `frame.compression.*`
`process_function(func)`, `decompress(data, block_size)` — LZ4 decompression

### Display — `frame.display.*`

| Function | Description |
|----------|-------------|
| `assign_color(index, r, g, b)` | Set palette entry (index 0-15 or name) |
| `assign_color_ycbcr(index, y, cb, cr)` | Set palette entry via 4:3:3 YCbCr |
| `text(text, x, y, color)` | Draw text (1-based, 0xRRGGBB, y = top of cap box) |
| `char(codepoint, x, y, color)` | Draw a single character (ASCII 0x20-0x7E) |
| `set_font(font_id, size, scale)` | Font 0=Dogica, 1=DogicaBold; size a multiple of 8 |
| `get_font_list()` | Returns `{[0]="Dogica", [1]="DogicaBold"}` |
| `set_pixel(x, y, color)` | Set a single pixel |
| `line(x0, y0, x1, y1, color)` | Draw a line |
| `rect(x, y, w, h, color, filled)` | Draw a rectangle |
| `circle(cx, cy, r, color, filled)` | Draw a circle |
| `polygon(points, color)` | 3 points: filled triangle; 2: a segment; 4 or more: outline only (max 64 coordinates) |
| `bitmap(x, y, width, format, offset, data, [opts])` | format 0 (RGB888, drawn 1:1: scale options are ignored), 2, 4 or 16 colors |
| `clear(color)` | Fill display with color |
| `show([enable])` | No-op — Halo draws directly to display memory (no buffer flip) |
| `width()` / `height()` | Returns 256 |
| `brightness([value])` | Get/set brightness percent (0-100) |
| `set_brightness(v)` / `get_brightness()` | Level -2..2 ↔ 10/25/50/75/100 % |
| `set_pan(x, y)` / `get_pan()` | Pan offset, limited to ±50 |
| `power_save([enable])` | Tracks state (getter returns it; `true` after boot, as on the device); rendering not gated |

Lines, rectangles, circles and polygons are ports of the firmware's drawing
routines, and text renders with the firmware's Dogica 8 px pixel fonts
(converted from the firmware sources), so emulator output is pixel-accurate.
Coordinates, sizes and colours must be integers, as on the device: `w / 2`
is a float in Lua and raises "number has no integer representation" unless
it is integral; use `w // 2`. A real device shows nothing until
`frame.display.power_save(false)`; the emulator draws regardless. Bitmap `palette_offset`
never wraps: source index 0 is transparent, and offset indices past 15 are
dropped, exactly as on the device.

Palette color names: `VOID`, `WHITE`, `GREY`, `RED`, `PINK`, `DARKBROWN`, `BROWN`, `ORANGE`, `YELLOW`, `DARKGREEN`, `GREEN`, `LIGHTGREEN`, `NIGHTBLUE`, `SEABLUE`, `SKYBLUE`, `CLOUDBLUE` — defaults match the firmware's RGB palette.

### Camera — `frame.camera.*` *(no sensor)*
`capture`, `image_ready`, `read`, `read_raw`, `power_save`, `is_awake`, `mpix`

Follows the firmware's state machine: the camera is asleep after every VM
start, so call `frame.camera.power_save(false)` first; `capture{}` is
asynchronous (`image_ready()` turns true about 50 ms later, set
`emu._camera.capture_delay` to change it); `read(n)` serves the JPEG and
`read_raw(n)` the 640x480 Bayer (BGGR) frame, each returning `nil` when
exhausted. The picture is a built-in test card, or whatever
`emu.set_camera_image()` was given (a PIL image, a path, or encoded image
bytes, scaled to 640x480). `quality` chooses the JPEG compression; with the
test card the sizes are close to a device's (about 78/42/23/12 KB). The JPEG
has the firmware encoder's format: the same 629-byte header and quantization
tables, 4:4:4 colour, and a restart marker after every row of blocks.
`emu.inject_camera_capture_error()` makes the next capture fail the way a
device reports a frame that never arrived. Starting a new VM drops the
picture, and `power_save(true)` cancels a capture still in progress.

`frame.camera.mpix` has the firmware's libmpix surface (`set_ctrl`,
`set_pipeline`, `get_stats`, and the `fmt`, `cid`, `kernel` and `op` tables)
with its argument checks. The pipeline and controls are stored but do not
change the picture, and `get_stats()` returns zeros.

### ANCS — `frame.ancs.*` *(iOS notifications; the test plays the phone)*

| Function | Description |
|----------|-------------|
| `availability_callback(func)` | Called with `true`/`false`: once after registering, then on each change |
| `notification_callback(func)` | Subscribes; called with `{event, uid, category, category_id, category_count, silent, important, pre_existing, positive_action, negative_action, [dropped]}`. `nil` unsubscribes |
| `get_notification_attributes(uid, [opts])` | Requests text for a notification; the result goes to `attributes_callback`. Default: `app_identifier`, `title` (64), `message` (256), `date` |
| `attributes_callback(func)` | Called with `{uid, ...attributes}` or `{uid, error}` |
| `get_app_attributes(app_identifier)` / `app_attributes_callback(func)` | App display name: `{app_identifier, display_name}` or `{app_identifier, error}` |
| `perform_action(uid, "positive"\|"negative")` / `action_callback(func)` | Result: `{uid, action, [error]}` |
| `is_available()` / `is_subscribed()` | Phone connected with ANCS / notification callback registered while available |

There is no phone until a test provides one. `emu.set_ancs_available(True)`
connects it, and `emu.inject_ancs_notification(title, message, ...)` posts
(or, with `event="modified"`/`"removed"` and a `uid`, changes or clears) a
notification and returns its uid. The phone keeps what it was given, so a
script that subscribes later is sent it with `pre_existing=true`, and
`get_notification_attributes()` returns its text (while subscribed:
without a notification callback the two get requests return
`false, "not_subscribed"`, as on a device).
`emu.set_ancs_app_name(id, name)` supplies app display names,
`emu.inject_ancs_error(request, error)` makes the next request fail, and
`emu.get_ancs_actions()` lists the actions the script performed. Requests
return `true`, or `false` and a reason: `"unavailable"` without a phone,
`"busy"` while an earlier request's result has not been delivered yet, or
`"not_subscribed"` for an attribute request with no notification callback.
Callbacks run when the script next yields in `frame.sleep()`, and at most
16 notifications are queued (`dropped` reports older ones that were lost).
A response over the firmware's 1024-byte buffer is `error="too_large"`.
Not emulated: pairing.

### Sound — `frame.sound.*` *(no audio output)*
`play(name, [opts])`, `play_async(name, [opts])`, `stop()`, `is_playing()` — the
sfxr presets (`pickup`, `laser`, `explosion`, `powerup`, `hit`, `jump`, `blip`)
and options (`sample_rate`, `duration_ms`, `volume`, `budget`, `gain`, `seed`)
are validated and timed as on firmware, but no audio is synthesized.

### Speaker — `frame.speaker.*` *(no-op)*
`start`, `play`, `volume`, `stop`, `stats`, `invert`, `le_audio` — accepted but
produce no audio output. `play()` checks an LC3 payload is a whole number of
frames, as firmware does. `stats([reset])` returns the firmware's counter
table; only the counters a script drives directly move (`starts`, `restarts`,
`updates`, `pcm_bytes`, `frames_decoded`), the rest stay 0. `invert()` and
`le_audio()` validate, store and return their settings.

### Microphone — `frame.microphone.*` *(no audio capture)*
`start`, `read`, `gain`, `le_audio`, `stop`, `status`, `aec`, `aec_tune`, `voice`, `diag`,
`aad_callback` —
`start()` validates its config as the firmware does; `read()` follows the
firmware's non-blocking semantics (`nil` when stopped, `""` when streaming with
no data, partial even-sized reads, 4096-byte cap). Feed capture bytes in with
`emulator.inject_microphone_data()`.

Gain follows the firmware: `start{}` without `gain` uses the gain last set
with `gain(n)` (1 if never set), `start{gain=n}` applies to that stream only,
and `gain(n)` needs a running stream and raises on a value outside -10..10.
`le_audio()` (call microphone gain and echo cancellation) and `aec_tune()`
(the 32 echo-canceller parameters, with the firmware's ranges, defaults and
cross-checks) validate, store and return their settings; they change nothing
else in the emulator.

## Known differences from the device

- **No hardware effects**: no audio is produced or captured, the camera returns a test card or a supplied picture, and the display's `power_save` state is tracked but the buffer keeps rendering.
- **Memory**: `frame.memory()` models the device's heaps but the Lua VM is not limited; an allocation that would fail on the device succeeds.
- **Script errors**: an error in the main chunk ends the script and is reported by `get_error()`; the device keeps the VM and its registered callbacks alive.
- **Error positions**: after a tail call (`return frame.f(...)`) an error has no position; the device reports that line. Chunk names differ (`[string "<python>"]`).
- **`print()`**: the print handler gets one tab-joined line per call; the device sends each argument separately with no newline.
- **Return counts**: a function that returns nothing on the device returns one `nil` (visible only through `select('#', ...)`).
- **`frame.microphone.diag('stats')`** returns an empty table.
- **`dofile` / `loadfile`** read the host filesystem, not the sandbox.
- **REPL mode** (`connect()` + `execute_lua()`): pending events are delivered during the next `execute_lua()` call; the device delivers them while idle.
- **Speed**: timing is the host's, and a loop of pure Lua runs at roughly half the host's speed because of the hook that delivers events.

## Architecture Notes

The Lua VM runs in a dedicated `threading.Thread`. Python never calls into lupa from another thread. Instead:

1. Python writes `Event` objects to a thread-safe `queue.Queue`
2. The Lua thread checks the queue as each `frame.*` call returns, and from a
   Lua count hook (every 1000 VM instructions) for code that calls none
3. Queued events are dispatched (Lua callbacks fired) from within the Lua
   thread, one callback at a time

This means Lua callback dispatch is always safe, and Python injection calls (`inject_*`) return immediately.

`frame.sleep(n)` blocks without dispatching, as on the device, and delivers
what arrived when it returns. `frame.yield()` returns at once, which gives
pending callbacks a place to run. The hook uses Lua's one debug-hook slot, as
the firmware's does: a script that calls `debug.sethook` itself replaces it.
Having the hook makes a loop of pure Lua run at roughly half speed; code that
calls `frame.*` functions is barely affected.

`emulator.stop()` sets a `threading.Event` that `frame.sleep()` checks, then raises an internal exception that propagates through lupa and terminates the Lua loop cleanly.

### Binary string encoding

The lupa runtime is configured with `encoding="latin-1"`. Lua strings are byte sequences; latin-1 is the only 1:1 encoding between bytes 0x00-0xFF and Python `str`. This is critical for BLE payloads that contain arbitrary bytes.
