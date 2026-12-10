"""Build the lupa Lua 5.4 runtime and register all frame.* stubs."""
from __future__ import annotations

import inspect
import threading
from pathlib import Path
from typing import Any, Callable

import lupa.lua54 as lupa

from halo_emulator.display import DisplayBuffer
from halo_emulator.event_queue import EventQueue
from halo_emulator.stubs import _lua
from halo_emulator.stubs.bluetooth import BluetoothStub
from halo_emulator.stubs.ancs import AncsStub
from halo_emulator.stubs.button import ButtonStub
from halo_emulator.stubs.camera import CameraStub
from halo_emulator.stubs.compression import CompressionStub, RawLuaError
from halo_emulator.stubs.file_stubs import FileStub
from halo_emulator.stubs.imu import ImuStub
from halo_emulator.stubs.microphone import MicrophoneStub
from halo_emulator.stubs.sound import SoundStub
from halo_emulator.stubs.speaker import SpeakerStub
from halo_emulator.stubs.system import (
    EmulatorRestartException,
    EmulatorStopException,
    SystemStub,
)
from halo_emulator.stubs.time_stubs import TimeStub


# Lua half of the stub guard: turns a failed call into a Lua error with the
# position luaL_error would give it.
_GUARD_LUA = """
local getinfo, running = debug.getinfo, coroutine.running
return function(dispatch)
    return function(guard)
        return function(...)
            local r = table.pack(guard(select('#', ...), ...))
            if r[1] then
                -- r[2]: an event arrived. The firmware delivers it at the
                -- next VM instruction, which is the one after this call
                -- (on the main thread: see the note at the hook)
                if r[2] and select(2, running()) then dispatch() end
                return table.unpack(r, 3, r.n)
            end
            -- r[3]: an error value to raise untouched (lua_error).
            -- Otherwise the message gets the caller's position, as
            -- luaL_error gives it. After `return frame.f()` the caller's
            -- frame is gone (a C function is not tail-called, this wrapper
            -- is), so no position is added rather than the wrong one.
            if r[3] or getinfo(1, 't').istailcall then
                error(r[2], 0)
            end
            error(r[2], 2)
        end
    end
end
"""

# Delivers events to a script that is busy in plain Lua: the firmware's hook
# fires on the very next instruction; checking every thousand is the same to
# a script. Having a hook at all makes the VM take its slow path, so a loop
# of pure Lua runs at roughly half speed; code that calls frame.* functions
# is barely affected.
#
# The firmware arms its hook on the main Lua state only, so nothing is
# delivered while a coroutine runs: it is delivered once the main thread runs
# again. A coroutine still gets a hook here, which only stops or restarts
# the script, so stop() ends a loop inside one.
_HOOK_LUA = """
local dispatch, pending, check_stop = ...
local sethook = debug.sethook
local COUNT = 1000
local function hook()
    local p = pending()
    if p then
        -- p == 2: the script is being stopped or restarted and caught the
        -- error with pcall. Raise it again on every instruction until the
        -- script has unwound, as the firmware does.
        if p == 2 then sethook(hook, '', 1) end
        dispatch()
    end
end
sethook(hook, '', COUNT)

local create, resume = coroutine.create, coroutine.resume
local running = coroutine.running
local pack, unpack, error, type = table.pack, table.unpack, error, type
local function cohook() check_stop() end
local function new(f)
    local co = create(f)
    sethook(co, cohook, '', COUNT)
    return co
end
-- Back on the main thread after a coroutine ran: what arrived meanwhile is
-- delivered now, at the main thread's next instruction
local function back(...)
    if pending() and select(2, running()) then dispatch() end
    return ...
end
coroutine.create = new
coroutine.resume = function(...)
    return back(resume(...))
end
coroutine.wrap = function(f)
    local co = new(f)
    return function(...)
        local r = pack(resume(co, ...))
        if r[1] then
            return back(unpack(r, 2, r.n))
        end
        -- as coroutine.wrap: a string error gets the caller's position
        error(r[2], type(r[2]) == 'string' and 2 or 0)
    end
end
-- puts the main hook back to its normal rate (after a stop was unwound)
return function() sethook(hook, '', COUNT) end
"""


def _max_positional(fn: Callable) -> int | None:
    """How many positional arguments *fn* takes, or None if unbounded."""
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return None
    if any(p.kind is p.VAR_POSITIONAL for p in params):
        return None
    return sum(
        1 for p in params
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
    )


def _make_guard(fn: Callable, system: SystemStub) -> Callable:
    """Python half of the stub guard.

    Makes a stub behave like the firmware's C function when it is called
    from Lua: an exception becomes a Lua error whose value is a string (so
    `pcall` hands the app a string, not a Python object), and arguments
    beyond the ones the function takes are ignored. A stop or restart is
    not an error: it unwinds the script, and is raised again by every later
    frame.* call if the script caught it with pcall.
    """
    max_args = _max_positional(fn)

    def guard(nargs: int, *args: Any) -> tuple:
        # Also how stop() reaches a callback, where nothing is dispatched
        system.check_stop()
        # Lua passes its argument count, since a trailing nil and a missing
        # argument both arrive here as None (see _lua.nargs)
        _lua.set_nargs(nargs)
        if max_args is not None and len(args) > max_args:
            args = args[:max_args]
        try:
            result = fn(*args)
        except (EmulatorStopException, EmulatorRestartException) as exc:
            system._interrupt = exc
            raise
        except RawLuaError as exc:
            return (False, exc.value, True)
        except Exception as exc:
            return (False, str(exc))
        finally:
            # A stub called from Python (a test, the emulator itself) is a
            # call with no arguments it did not pass
            _lua.set_nargs(0)
        pending = system.pending()
        if isinstance(result, tuple):
            return (True, pending, *result)
        return (True, pending, result)

    return guard


def _guard_table(rt: Any, table: Any, system: SystemStub, wrap: Any) -> None:
    """Replace every Python callable in *table* (recursively) with its
    guarded Lua function."""
    for key, value in list(table.items()):
        kind = lupa.lua_type(value)
        if kind == "table":
            _guard_table(rt, value, system, wrap)
        elif kind is None and callable(value):
            table[key] = wrap(_make_guard(value, system))


def build_lua_runtime(
    display: DisplayBuffer,
    bluetooth: BluetoothStub,
    button: ButtonStub,
    imu: ImuStub,
    system: SystemStub,
    time_stub: TimeStub,
    file_stub: FileStub,
    compression: CompressionStub,
    speaker: SpeakerStub,
    microphone: MicrophoneStub,
    sound: SoundStub,
    ancs: AncsStub,
    camera: CameraStub,
    sandbox_dir: Path,
) -> lupa.LuaRuntime:
    """
    Create a Lua 5.4 runtime and populate the global `frame` table with all
    Python stub implementations. Returns the ready-to-use LuaRuntime.
    """
    rt = lupa.LuaRuntime(unpack_returned_tuples=True, encoding="latin-1")

    # Inject runtime reference into stubs that need to build Lua tables
    imu._runtime = rt
    time_stub._runtime = rt
    display._runtime = rt
    microphone._runtime = rt
    system._runtime = rt
    system._microphone = microphone
    speaker._runtime = rt
    camera._runtime = rt
    file_stub._runtime = rt
    bluetooth._runtime = rt
    compression._runtime = rt
    # The speaker has one owner at a time, and LE Audio can hold either end
    sound._speaker = speaker
    speaker._sound = sound
    speaker._bluetooth = bluetooth
    microphone._bluetooth = bluetooth

    g = rt.globals()

    # ------------------------------------------------------------------ frame table

    frame = rt.table()

    # ---- constants ----
    frame.HARDWARE_VERSION = "halo"  # the firmware's board name
    # Firmware version whose behavior this emulator mirrors
    frame.FIRMWARE_VERSION = "0.8.34-emulator"
    frame.GIT_TAG = "emulator"

    # ---- system ----
    # (frame.on_wakeup was removed in firmware 0.8.8: standby() resumes in
    # place, light_sleep() restarts the VM and re-runs main.lua on wake.)
    frame.sleep = system.sleep
    frame.light_sleep = system.light_sleep
    frame.standby = system.standby
    frame.stay_awake = system.stay_awake
    frame.reboot = system.reboot
    frame.battery_level = system.battery_level
    frame.battery_voltage = system.battery_voltage
    frame.battery_charging = system.battery_charging
    frame.ship_mode = system.ship_mode
    frame.charge = system.charge
    frame.wakeup_source = system.wakeup_source
    frame.get_eui = system.get_eui
    frame.memory = system.memory
    frame.get_se_revision = system.get_se_revision
    watchdog = rt.table()
    watchdog.last_reset = system.watchdog_last_reset
    frame.watchdog = watchdog

    # frame.yield is a Lua keyword — must be set via execute() after registering frame
    g.frame = frame
    g._py_yield = system.yield_
    rt.execute("frame['yield'] = _py_yield; _py_yield = nil")

    # ---- time ----
    time_tbl = rt.table()
    time_tbl.utc = time_stub.utc
    time_tbl.zone = time_stub.zone
    time_tbl.date = time_stub.date
    frame.time = time_tbl

    # ---- file ----
    file_tbl = rt.table()
    file_tbl.open = file_stub.open
    file_tbl.remove = file_stub.remove
    file_tbl.remove_all = file_stub.remove_all
    file_tbl.rename = file_stub.rename
    file_tbl.listdir = file_stub.listdir
    file_tbl.mkdir = file_stub.mkdir
    frame.file = file_tbl

    # ---- button ----
    btn_tbl = rt.table()
    btn_tbl.single = button.single
    btn_tbl.double = button.double
    btn_tbl.long = button.long
    frame.button = btn_tbl

    # ---- bluetooth ----
    bt_tbl = rt.table()
    bt_tbl.is_connected = bluetooth.is_connected
    bt_tbl.address = bluetooth.address
    bt_tbl.max_length = bluetooth.max_length
    bt_tbl.send = bluetooth.send
    bt_tbl.receive_callback = bluetooth.receive_callback
    bt_tbl.receive_buffer_size = bluetooth.receive_buffer_size
    bt_tbl.connection_interval = bluetooth.connection_interval
    bt_tbl.le_audio = bluetooth.le_audio
    frame.bluetooth = bt_tbl

    # ---- imu ----
    imu_tbl = rt.table()
    imu_tbl.tap_callback = imu.tap_callback
    imu_tbl.tap_config = imu.tap_config
    imu_tbl.direction = imu.direction
    imu_tbl.raw = imu.raw
    imu_tbl.config = imu.config
    frame.imu = imu_tbl

    # ---- compression ----
    comp_tbl = rt.table()
    comp_tbl.process_function = compression.process_function
    comp_tbl.decompress = compression.decompress
    frame.compression = comp_tbl

    # ---- speaker (no-op) ----
    spk_tbl = rt.table()
    spk_tbl.start = speaker.start
    spk_tbl.play = speaker.play
    spk_tbl.volume = speaker.volume
    spk_tbl.stop = speaker.stop
    spk_tbl.stats = speaker.stats
    spk_tbl.invert = speaker.invert
    spk_tbl.le_audio = speaker.le_audio
    frame.speaker = spk_tbl

    # ---- microphone (no audio capture; inject data from Python) ----
    mic_tbl = rt.table()
    mic_tbl.start = microphone.start
    mic_tbl.read = microphone.read
    mic_tbl.gain = microphone.gain
    mic_tbl.le_audio = microphone.le_audio
    mic_tbl.aec_tune = microphone.aec_tune
    mic_tbl.stop = microphone.stop
    mic_tbl.status = microphone.status
    mic_tbl.aec = microphone.aec
    mic_tbl.voice = microphone.voice
    mic_tbl.diag = microphone.diag
    mic_tbl.aad_callback = microphone.aad_callback
    frame.microphone = mic_tbl

    # ---- sound (sfxr API surface, no audio output) ----
    snd_tbl = rt.table()
    snd_tbl.play = sound.play
    snd_tbl.play_async = sound.play_async
    snd_tbl.stop = sound.stop
    snd_tbl.is_playing = sound.is_playing
    frame.sound = snd_tbl

    # ---- camera (test card or injected image; no sensor) ----
    # ---- ancs (iOS notifications) ----
    ancs._runtime = rt
    ancs_tbl = rt.table()
    for name in (
        "notification_callback", "attributes_callback",
        "app_attributes_callback", "action_callback",
        "availability_callback", "is_available", "is_subscribed",
        "get_notification_attributes", "get_app_attributes",
        "perform_action",
    ):
        ancs_tbl[name] = getattr(ancs, name)
    frame.ancs = ancs_tbl

    cam_tbl = rt.table()
    cam_tbl.capture = camera.capture
    cam_tbl.image_ready = camera.image_ready
    cam_tbl.read = camera.read
    cam_tbl.read_raw = camera.read_raw
    cam_tbl.power_save = camera.power_save
    cam_tbl.is_awake = camera.is_awake
    cam_tbl.mpix = camera.mpix_table()
    frame.camera = cam_tbl

    # ---- display ----
    disp_tbl = rt.table()
    disp_tbl.assign_color = display.assign_color
    disp_tbl.assign_color_ycbcr = display.assign_color_ycbcr
    disp_tbl.bitmap = display.bitmap
    disp_tbl.text = display.text
    disp_tbl.char = display.char
    disp_tbl.set_font = display.set_font
    disp_tbl.get_font_list = display.get_font_list
    disp_tbl.set_pixel = display.set_pixel
    disp_tbl.line = display.line
    disp_tbl.rect = display.rect
    disp_tbl.circle = display.circle
    disp_tbl.polygon = display.polygon
    disp_tbl.clear = display.clear
    disp_tbl.show = display.show
    disp_tbl.power_save = display.power_save
    disp_tbl.width = display.width
    disp_tbl.height = display.height
    disp_tbl.set_brightness = display.set_brightness
    disp_tbl.get_brightness = display.get_brightness
    disp_tbl.brightness = display.brightness
    disp_tbl.set_pan = display.set_pan
    disp_tbl.get_pan = display.get_pan
    frame.display = disp_tbl

    # ---- final frame registration ----
    _wrap = rt.execute(_GUARD_LUA)(system.dispatch_pending)
    _arm = rt.eval("function(src, ...) return load(src)(...) end")
    system._arm_hook = _arm(
        _HOOK_LUA, system.dispatch_pending, system.pending, system.check_stop
    )
    file_stub._guard = lambda fn: _wrap(_make_guard(fn, system))
    _guard_table(rt, frame, system, _wrap)
    g.frame = frame
    # The firmware exposes the same table under both names
    g.halo = frame

    # ---- require() — load modules from sandbox_dir, as firmware does ----
    # The file is `<name>.lua` in the root of the filesystem, whatever dots
    # the name has (`data.min` is `data.min.lua`), and it is loaded and run
    # on every call: nothing is cached, so start_frame_app() can re-run an
    # app that exited cleanly and a re-uploaded module takes effect at once.
    # A module required from two places is loaded twice. There is no other
    # search path and no standard-library fallback.
    def _reraise_interrupt() -> None:
        # A module that stopped or restarted the emulator must unwind, not
        # be reported as a module error by the pcall in require()
        if system._interrupt is not None:
            raise system._interrupt

    g._py_reraise_interrupt = _reraise_interrupt
    g._py_read_module = _wrap(_make_guard(file_stub.read_module, system))
    rt.execute(f"""
local _read_module = _py_read_module
local _reraise_interrupt = _py_reraise_interrupt
local type, tostring, error, load, pcall = type, tostring, error, load, pcall
local getinfo = debug.getinfo
_py_read_module = nil
_py_reraise_interrupt = nil
require = function(modname)
    -- as in the stub guard: no position after `return require(...)`
    local level = getinfo(1, 't').istailcall and 0 or 2
    if type(modname) == 'number' then modname = tostring(modname) end
    if type(modname) ~= 'string' then
        error("bad argument #1 to 'require' (string expected, got "
              .. (modname == nil and 'no value' or type(modname)) .. ")", level)
    end
    local filename = modname .. '.lua'
    if #filename + 5 >= 256 then
        error('module name too long', level)
    end
    local src = _read_module(filename)
    if not src then
        error('cannot open file: ' .. filename, level)
    end
    local chunk, err = load(src, filename, 't')
    if not chunk then
        error("error loading module '" .. modname .. "': " .. tostring(err), level)
    end
    local ok, result = pcall(chunk)
    if not ok then
        _reraise_interrupt()
        error("error executing module '" .. modname .. "': "
              .. tostring(result), level)
    end
    return result
end
-- The firmware opens only base, coroutine, table, string, math, utf8 and
-- debug: no package library (no searchers, no path, no loaded cache), no
-- io and no os, and lupa's `python` bridge has no counterpart. An app that
-- touches any of them fails on the device, so it must fail here too.
package = nil
io = nil
os = nil
python = nil
""")

    # frame.memory() reports growth from here (twice: finalizers)
    rt.execute("collectgarbage() collectgarbage()")
    system._gc_count = None  # bound to the previous VM
    system._lua_baseline = int(rt.eval("collectgarbage('count')") * 1024)

    return rt
