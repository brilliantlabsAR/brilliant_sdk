"""Argument handling and state that firmware's C code defines, module by
module: the errors an app sees on the device must be the ones it sees here."""
from __future__ import annotations

import re

import lz4.block
import lz4.frame
import pytest


@pytest.fixture
def lua(emulator):
    emulator.connect()
    return emulator.execute_lua


def err(lua, call: str) -> str:
    e = lua(f"local ok, e = pcall(function() {call} end) assert(not ok) return e")
    return re.sub(r'^\[string "[^"]*"\]:\d+: ', "", e) if isinstance(e, str) else e


# ------------------------------------------------------------------ runtime

def test_error_carries_the_callers_position(lua):
    e = lua("local ok, e = pcall(function() frame.time.utc(-1) end) return e")
    assert re.fullmatch(r'\[string ".*"\]:1: timestamp must be non-negative', e)
    # Called straight from pcall there is no Lua caller, so no position
    assert lua("local ok, e = pcall(frame.time.utc, -1) return e") == (
        "timestamp must be non-negative"
    )


def test_error_position_is_the_calling_line(lua):
    assert lua(
        "local function f()\n"
        "  local x = 1\n"
        "  frame.time.utc(-1)\n"
        "end\n"
        "local ok, e = pcall(f) return e"
    ).endswith(":3: timestamp must be non-negative")
    # After a tail call the calling line is gone: no position, not a wrong one
    assert lua(
        "local function f()\n"
        "  return frame.time.utc(-1)\n"
        "end\n"
        "local ok, e = pcall(f) return e"
    ) == "timestamp must be non-negative"
    assert lua(
        "local function f()\n\n"
        "  local m = require('nope')\n"
        "end\n"
        "local ok, e = pcall(f) return e"
    ).endswith(":3: cannot open file: nope.lua")


def test_numeric_strings_follow_lua(lua):
    assert err(lua, "frame.time.utc('inf')") == (
        "bad argument #1 to 'utc' (number expected, got string)"
    )
    assert err(lua, "frame.time.utc('1_000')") == (
        "bad argument #1 to 'utc' (number expected, got string)"
    )
    assert lua("return frame.time.utc('0x10')") == 16
    assert lua("return frame.time.utc(' 0x1p4 ')") == 16
    lua("frame.imu.tap_config({threshold='0x10'})")
    assert lua("return frame.imu.tap_config().threshold") == 16


def test_events_before_a_vm_start_are_flushed(emulator, tmp_path):
    (tmp_path / "main.lua").write_text(
        "frame.bluetooth.receive_callback(function(d) frame.bluetooth.send(d) end)\n"
        "frame.button.single(function() frame.bluetooth.send('btn') end)\n"
        "frame.sleep(0.2) frame.bluetooth.send('done')\n"
        "frame.bluetooth.receive_callback(nil) frame.button.single(nil)"
    )
    emulator.inject_bluetooth_data(b"early")
    emulator.inject_button_single()
    emulator.start()
    emulator.wait(timeout=3.0)
    assert emulator.get_bluetooth_sent() == [b"done"]


def test_constants(lua):
    assert lua("return frame.HARDWARE_VERSION") == "halo"
    assert lua("return frame.SE_REVISION") is None
    assert re.fullmatch(r"2CF7F1[0-9A-F]{10}", lua("return frame.get_eui()"))


# ------------------------------------------------- f() is not f(nil)

@pytest.mark.parametrize("setter", [
    "frame.button.single", "frame.button.double", "frame.button.long",
    "frame.imu.tap_callback", "frame.bluetooth.receive_callback",
    "frame.compression.process_function",
    "frame.ancs.notification_callback", "frame.ancs.attributes_callback",
    "frame.ancs.app_attributes_callback", "frame.ancs.action_callback",
    "frame.ancs.availability_callback",
])
def test_callback_setter(lua, setter):
    lua(f"{setter}(function() end)")
    lua(f"{setter}(nil)")  # clears
    assert err(lua, f"{setter}()") == "expected function or nil"
    assert err(lua, f"{setter}(5)") == "expected function or nil"


def test_getter_setters_tell_no_argument_from_nil(lua):
    assert err(lua, "frame.sleep(nil)") == (
        "bad argument #1 to 'sleep' (number expected, got nil)"
    )
    assert err(lua, "frame.standby(nil)") == (
        "bad argument #1 to 'standby' (number expected, got nil)"
    )
    assert err(lua, "frame.time.utc(nil)") == (
        "bad argument #1 to 'utc' (number expected, got nil)"
    )
    assert err(lua, "frame.time.zone(nil)") == (
        "bad argument #1 to 'zone' (string expected, got nil)"
    )
    assert err(lua, "frame.stay_awake(nil)") == (
        "bad argument #1 to 'stay_awake' (boolean expected, got nil)"
    )
    assert err(lua, "frame.speaker.volume(nil)") == "Speaker not initialized"
    assert err(lua, "frame.microphone.gain(nil)") == "Microphone not initialized"
    # aec(nil) and voice(nil) are setters: false, and nothing returned
    lua("frame.microphone.aec(true) frame.microphone.aec(nil)")
    assert lua("return frame.microphone.aec()") is False


# ------------------------------------------------------------------ system

def test_stay_awake(lua, emulator):
    assert lua("return frame.stay_awake()") is False
    lua("frame.stay_awake(true)")
    assert lua("return frame.stay_awake()") is True
    assert err(lua, "frame.stay_awake(1)") == (
        "bad argument #1 to 'stay_awake' (boolean expected, got number)"
    )
    assert err(lua, "frame.stay_awake(true, 1)") == "expected 0 or 1 arguments"
    emulator.connect()  # a new VM starts with it off
    assert emulator.execute_lua("return frame.stay_awake()") is False


def test_sleep_arguments(lua):
    assert err(lua, "frame.sleep(-1)") == "sleep duration must be non-negative"
    assert err(lua, "frame.standby(-1)") == "timeout must be non-negative"
    assert err(lua, "frame.light_sleep(-1)") == "timeout must be non-negative"
    assert err(lua, "frame.sleep('abc')") == (
        "bad argument #1 to 'sleep' (number expected, got string)"
    )
    lua("frame.sleep('0.01')")  # a numeric string is a number


def test_battery_and_raw_are_floats(lua, emulator):
    assert lua("return math.type(frame.battery_level())") == "float"
    assert lua("return math.type(frame.battery_voltage())") == "float"
    assert lua("return math.type(frame.imu.raw().compass.x)") == "float"
    assert lua("return math.type(frame.imu.raw().accelerometer.z)") == "float"
    assert lua("return frame.wakeup_source()") == "unknown"
    emulator.set_battery_charging(True)
    assert err(lua, "frame.ship_mode()") == "cannot enter ship mode while charging"


# ------------------------------------------------------------------ imu

def test_tap_config_errors(lua):
    assert err(lua, "frame.imu.tap_config(5)") == "expected table or nil"
    assert err(lua, "frame.imu.tap_config({threshold=2000})") == (
        "failed to set threshold: -22"
    )
    assert err(lua, "frame.imu.tap_config({threshold=true})") == (
        "threshold must be a number"
    )
    assert err(lua, "frame.imu.tap_config({mode='bogus'})") == (
        "bad field 'mode' (invalid option 'bogus')"
    )
    assert err(lua, "frame.imu.tap_config({axis=7})") == (
        "bad field 'axis' (invalid option '7')"
    )
    assert err(lua, "frame.imu.tap_config({axis=true})") == (
        "bad field 'axis' (string expected, got boolean)"
    )
    # 0 is true in Lua; a fractional float converts to 0
    lua("frame.imu.tap_config({wait_for_timeout=0, max_peaks=3.5})")
    assert lua("return frame.imu.tap_config().wait_for_timeout") is True
    assert lua("return frame.imu.tap_config().max_peaks") == 0
    # mode is applied before threshold fails
    err(lua, "frame.imu.tap_config({mode='robust', threshold=5000})")
    assert lua("return frame.imu.tap_config().mode") == "robust"


def test_imu_config(lua):
    assert err(lua, "frame.imu.config()") == "expected table argument"
    lua("frame.imu.config({accelerometer={sampling_frequency=100, full_scale=4}})")
    assert err(
        lua, "frame.imu.config({accelerometer={sampling_frequency=7}})"
    ) == "failed to set accelerometer sampling frequency: -22"
    assert err(
        lua, "frame.imu.config({accelerometer={full_scale=3}})"
    ) == "failed to set accelerometer full scale: -22"


# ------------------------------------------------------------------ time

def test_time(lua):
    # Until it is set the clock reads uptime, not the host's time
    assert lua("return frame.time.utc()") < 3600
    assert lua("return frame.time.date().year") == 1970
    assert lua("return frame.time.utc(1700000000)") == 1700000000
    assert lua("return frame.time.date().year") == 2023
    assert err(lua, "frame.time.utc('abc')") == (
        "bad argument #1 to 'utc' (number expected, got string)"
    )
    assert err(lua, "frame.time.zone(true)") == (
        "bad argument #1 to 'zone' (string expected, got boolean)"
    )
    # One or two hour digits, a colon, two minute digits and nothing else
    assert lua("return frame.time.zone('8:00')") == "+08:00"
    assert lua("return frame.time.zone('-5:30')") == "-05:30"
    for bad in ("+-5:00", "+08:00junk", "+05:45:10", " +08:00", "+ 8:30",
                "+8:0", "+008:00", "+08:00\\n"):
        assert err(lua, f"frame.time.zone('{bad}')") == (
            "time zone must be in format '+HH:MM' or '-HH:MM'"
        ), bad
    assert err(lua, "frame.time.zone('abc')") == (
        "time zone must be in format '+HH:MM' or '-HH:MM'"
    )
    assert lua("return frame.time.date(1e18).year") > 9000
    lua("frame.time.zone('+00:00')")
    assert lua("return frame.time.date(0/0).year") == 1970
    assert lua("return frame.time.zone('+08:00\\0junk')") == "+08:00"
    assert err(lua, "frame.time.zone('+15:00')") == (
        "hour must be between -12 and +14"
    )


def test_review_leftovers(lua):
    lua("frame.imu.config({magnetometer={full_scale=8, sampling_frequency=100}})")
    assert err(lua, "frame.display.brightness(nil)") == (
        "bad argument #1 to 'brightness' (number expected, got nil)"
    )
    assert err(lua, "frame.display.power_save(nil)") == "argument must be boolean"
    assert err(lua, "frame.file.open(nil)") == (
        "bad argument #1 to 'open' (string expected, got nil)"
    )
    assert err(lua, "frame.file.open()") == (
        "bad argument #1 to 'open' (string expected, got no value)"
    )


# ------------------------------------------------------------------ compression

def lz4_frame(*blocks: bytes) -> bytes:
    """A frame of independent blocks, as the SDK's compressed sprites are."""
    out = b"\x04\x22\x4d\x18\x60\x40\x82"
    for block in blocks:
        packed = lz4.block.compress(block, store_size=False)
        out += len(packed).to_bytes(4, "little") + packed
    return out + b"\x00\x00\x00\x00"


def lua_bytes(data: bytes) -> str:
    return '"' + "".join(f"\\{b}" for b in data) + '"'


def test_decompress_one_callback_per_block(lua):
    data = lz4_frame(b"a" * 300, b"b" * 200)
    lua("sizes = {} frame.compression.process_function("
        "function(d) sizes[#sizes + 1] = #d end)")
    lua(f"frame.compression.decompress({lua_bytes(data)}, 300)")
    assert lua("return table.concat(sizes, ',')") == "300,200"
    # A block that does not fit block_size fails; it is not re-chunked
    assert err(
        lua, f"frame.compression.decompress({lua_bytes(data)}, 100)"
    ).startswith("decompression failed: -")


def test_decompress_arguments(lua):
    data = lua_bytes(lz4_frame(b"x" * 64))
    assert err(lua, f"frame.compression.decompress({data}, 64)") == (
        "no process_function registered"
    )
    # Whatever the process function returns is discarded
    lua("frame.compression.process_function(function(d) return 1, 2, 3 end)")
    lua(f"frame.compression.decompress({data}, 64)")
    assert err(lua, f"frame.compression.decompress({data}, 0)") == (
        "block_size must be greater than 0"
    )
    assert err(lua, f"frame.compression.decompress({data}, 2000000)") == (
        "block_size too large (max 1MB)"
    )
    assert err(lua, f"frame.compression.decompress({data}, 10.5)") == (
        "bad argument #2 to 'decompress' (number has no integer representation)"
    )
    assert err(lua, "frame.compression.decompress('abc', 64)") == (
        "decompression failed: -20"
    )
    assert err(lua, "frame.compression.decompress('abcdef', 64)") == (
        "decompression failed: -21"
    )
    assert err(lua, "frame.compression.decompress('abcdefgh', 64)") == (
        "decompression failed: -21"
    )


def decompressed(lua, data: bytes, block_size: int = 4096) -> bytes:
    lua("out = {} frame.compression.process_function("
        "function(d) out[#out + 1] = d end)")
    lua(f"frame.compression.decompress({lua_bytes(data)}, {block_size})")
    return lua("return table.concat(out)").encode("latin-1")


def test_decompress_frame_features(lua):
    import os
    noise = os.urandom(256)
    # An incompressible payload is a stored block
    assert decompressed(lua, lz4.frame.compress(noise)) == noise
    text = bytes(range(256)) * 12
    # Checksums are skipped; linked blocks decode against the one before
    for kwargs in (
        {"block_checksum": True, "content_checksum": True},
        {"store_size": True},
    ):
        frame = lz4.frame.compress(text, **kwargs)
        assert decompressed(lua, frame, 65536) == text, kwargs
    # Linked blocks decode against the block before them
    long = bytes(range(256)) * 700  # three 64 KiB blocks
    frame = lz4.frame.compress(
        long, block_linked=True, block_size=lz4.frame.BLOCKSIZE_MAX64KB
    )
    assert decompressed(lua, frame, 65536) == long
    assert lua("return #out") == 3
    # Skippable frames are skipped; frames may follow one another; bytes
    # after a complete frame are ignored
    one, two = lz4_frame(b"a" * 100), lz4_frame(b"b" * 50)
    skip = (0x184D2A50).to_bytes(4, "little") + (3).to_bytes(4, "little") + b"xyz"
    assert decompressed(lua, skip + one + two + b"trailing") == b"a" * 100 + b"b" * 50
    assert decompressed(lua, one + b"xy") == b"a" * 100
    assert decompressed(lua, skip) == b""  # nothing to decode is not an error
    # An empty stored block is skipped and the decode goes on
    empty = (0x80000000).to_bytes(4, "little")
    assert decompressed(lua, one[:7] + empty + one[7:]) == b"a" * 100
    # A process function cleared part-way drops the blocks after it
    lua("n = 0 frame.compression.process_function(function(d) n = n + 1 "
        "frame.compression.process_function(nil) end)")
    lua(f"frame.compression.decompress({lua_bytes(lz4_frame(b'a' * 9, b'b' * 9))}, 64)")
    assert lua("return n") == 1


def test_decompress_errors(lua):
    frame = lz4_frame(b"a" * 100)
    lua("n = 0 frame.compression.process_function(function(d) n = n + 1 end)")

    def fails(data: bytes, block_size: int = 4096) -> str:
        return err(lua, f"frame.compression.decompress({lua_bytes(data)}, {block_size})")

    assert fails(frame[:5]) == "decompression failed: -20"   # header cut short
    assert fails(frame[:6]) == "decompression failed: -20"
    assert fails(frame[:-4]) == "decompression failed: -20"  # no end mark
    assert lua("return n") == 1  # the complete block was delivered first
    assert fails(frame[:-8]) == "decompression failed: -20"  # block cut short
    assert fails(b"abcd" + frame[4:]) == "decompression failed: -21"
    assert fails(b"") == "decompression failed: -20"
    skip = (0x184D2A50).to_bytes(4, "little") + (3).to_bytes(4, "little") + b"xyz"
    assert fails(skip[:-1]) == "decompression failed: -20"
    assert fails(skip + b"garbage") == "decompression failed: -21"
    checked = lz4.frame.compress(b"a" * 100, content_checksum=True)
    assert fails(checked[:-4]) == "decompression failed: -20"
    # Unsupported frame version, or a dictionary id
    assert fails(frame[:4] + b"\x20" + frame[5:]) == "decompression failed: -134"
    assert fails(frame[:4] + b"\x61" + frame[5:] + b"1234") == (
        "decompression failed: -134"
    )
    # A block larger than block_size, compressed or stored
    assert fails(frame, 50) == "decompression failed: -22"
    import os
    assert fails(lz4.frame.compress(os.urandom(256)), 100) == (
        "decompression failed: -22"
    )


def test_decompress_reraises_the_callbacks_error(lua):
    data = lua_bytes(lz4_frame(b"x" * 64))
    lua("frame.compression.process_function(function() error({code = 7}) end)")
    assert lua(
        f"local ok, e = pcall(frame.compression.decompress, {data}, 64) "
        "return type(e) == 'table' and e.code"
    ) == 7


# ------------------------------------------------------------------ bluetooth

def test_bluetooth_send(lua, emulator):
    assert err(lua, "frame.bluetooth.send(nil)") == (
        "bad argument #1 to 'send' (string expected, got nil)"
    )
    assert err(lua, "frame.bluetooth.send({})") == (
        "bad argument #1 to 'send' (string expected, got table)"
    )
    n = lua("return frame.bluetooth.max_length()")
    lua(f"frame.bluetooth.send(string.rep('x', {n} * 2 + 10))")
    assert [len(p) for p in emulator.get_bluetooth_sent()] == [n, n, 10]
    emulator.set_bluetooth_connected(False)
    assert err(lua, "frame.bluetooth.send('x')") == "not connected"


def test_bluetooth_settings(lua, emulator):
    lua("frame.bluetooth.connection_interval(8)")
    assert lua("return frame.bluetooth.connection_interval()") == 7.5
    assert err(lua, "frame.bluetooth.receive_buffer_size(2048.5)") == (
        "bad argument #1 to 'receive_buffer_size' "
        "(number has no integer representation)"
    )
    lua("frame.bluetooth.receive_buffer_size(8192)")
    emulator.connect()
    assert emulator.execute_lua(
        "return frame.bluetooth.receive_buffer_size()"
    ) == 4096


def test_le_audio_takes_over_a_running_microphone(lua, emulator):
    lua("frame.microphone.start{}")
    emulator.set_le_audio_active(mic=True)
    assert err(lua, "frame.microphone.read(64)") == (
        "Microphone taken over by LE Audio"
    )
    assert lua("return frame.microphone.read(64)") is None


def test_le_audio_active(lua, emulator):
    emulator.set_le_audio_active(speaker=True, mic=True)
    assert lua("return frame.bluetooth.le_audio().speaker_active") is True
    assert lua("return frame.microphone.status()") == "le_audio"
    # The configuration is checked first, then the driver refuses the mic
    assert err(lua, "frame.microphone.start{sample_rate=1}") == (
        "Sample rate must be 8000 or 16000"
    )
    assert err(lua, "frame.microphone.start{}") == (
        "Failed to initialize microphone (may be occupied by LE Audio)"
    )
    assert err(lua, "frame.speaker.start{}") == (
        "Failed to initialize speaker (may be occupied by LE Audio)"
    )


# ------------------------------------------------------------------ audio

def test_vm_restart_stops_audio(lua, emulator):
    lua("frame.speaker.start{} frame.microphone.start{voice=true}")
    emulator.connect()
    lua = emulator.execute_lua
    assert lua("return frame.speaker.stats().streaming") is False
    assert lua("return frame.microphone.status()") == "stopped"
    assert lua("return frame.microphone.voice()") is False


def test_speaker_has_one_owner(lua):
    lua("frame.speaker.start{}")
    assert lua(
        "local a, b, c = frame.sound.play('blip') return b .. ' ' .. c"
    ) == "speaker is busy -16"
    assert lua(
        "local a, b, c = frame.sound.play_async('blip') return b .. ' ' .. c"
    ) == "speaker is busy -16"
    lua("frame.speaker.stop()")
    assert lua("return frame.sound.play_async('blip', {duration_ms=500})") is True
    assert lua(
        "local a, b, c = frame.sound.play_async('blip') return b .. ' ' .. c"
    ) == "speaker is busy -16"
    assert err(lua, "frame.speaker.start{}") == (
        "Failed to initialize speaker (may be occupied by LE Audio)"
    )


def test_sound_arguments(lua):
    assert lua(
        "local a, b, c = frame.sound.play('blip', {volume=200}) "
        "return b .. ' ' .. c"
    ) == "invalid sound arguments -22"
    assert lua(
        "local a, b, c = frame.sound.play_async('blip', {duration_ms=20000}) "
        "return b .. ' ' .. c"
    ) == "invalid sound arguments -22"
    assert err(lua, "frame.sound.play(nil)") == (
        "bad argument #1 to 'play' (string expected, got nil)"
    )
    assert err(lua, "frame.sound.play_async('blip', 5)") == (
        "bad argument #2 to 'play_async' (table expected, got number)"
    )
    # Both functions look the name up before they check the options
    for func in ("play", "play_async"):
        assert lua(
            f"local a, b, c = frame.sound.{func}('nosuch', {{duration_ms=99999}}) "
            "return b .. ' ' .. c"
        ) == "unknown sound preset -2"
    assert err(lua, "frame.sound.play('blip', {seed='x'})") == (
        "bad field 'seed' (number expected, got string)"
    )
    assert err(lua, "frame.sound.play_async('blip', {volume={}})") == (
        "bad field 'volume' (number expected, got table)"
    )


def test_speaker_arguments(lua):
    # A field that is not a number is ignored; a fractional one converts to 0
    lua("frame.speaker.start{sample_rate='abc'}")
    assert err(lua, "frame.speaker.start{sample_rate=16000.5}") == (
        "Sample rate must be 8000 or 16000"
    )
    assert err(lua, "frame.speaker.volume(50.5)") == (
        "bad argument #1 to 'volume' (number has no integer representation)"
    )
    assert err(lua, "frame.speaker.play({})") == (
        "bad argument #1 to 'play' (string expected, got table)"
    )


def test_microphone_arguments(lua, emulator):
    assert err(lua, "frame.microphone.read(2.5)") == (
        "bad argument #1 to 'read' (number has no integer representation)"
    )
    assert err(lua, "frame.microphone.read(-2)") == "Bytes must be positive and even"
    assert err(lua, "frame.microphone.read(3)") == "Bytes must be positive and even"
    assert err(lua, "frame.microphone.read(8192)") == "Bytes exceeds maximum of 4096"
    assert err(lua, "frame.microphone.diag(nil)") == (
        "bad argument #1 to 'diag' (string expected, got nil)"
    )
    lua("frame.microphone.aad_callback(function() end, 90, 1000)")
    assert err(lua, "frame.microphone.aad_callback(function() end, 10)") == (
        "Threshold must be between 60 and 100 dB"
    )
    assert err(lua, "frame.microphone.aad_callback(5)") == "expected function or nil"
    # A call that fails keeps the callback registered before it
    assert emulator._microphone._aad_cb is not None
    lua("frame.microphone.aad_callback(nil)")
    assert emulator._microphone._aad_cb is None
    # LC3 reads are byte-accurate; PCM reads keep sample alignment
    lua("frame.microphone.start{encoder='lc3'}")
    emulator.inject_microphone_data(b"x" * 15)
    assert lua("return #frame.microphone.read(20)") == 15
    lua("frame.microphone.start{}")
    emulator.inject_microphone_data(b"x" * 15)
    assert lua("return #frame.microphone.read(20)") == 14
    # The ring holds 64 KiB and drops the oldest data
    emulator.inject_microphone_data(b"y" * 70000)
    total = lua(
        "local n = 0 while true do local d = frame.microphone.read(4096) "
        "if #d == 0 then break end n = n + #d end return n"
    )
    assert total == 65536
