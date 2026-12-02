"""Runtime behaviour shared by every frame.* stub: error values, callback
protection, VM-restart state and the globals the firmware does (not) have."""
from __future__ import annotations

import logging
import time


def test_stub_error_is_a_lua_string(emulator):
    """luaL_error from a C function: a string, with the position of the
    calling Lua code when there is one."""
    emulator.connect()
    assert emulator.execute_lua(
        "local ok, e = pcall(frame.display.set_font, 99, 8, 1) "
        "return type(e)"
    ) == "string"
    # String operations an app would use on a caught error work
    assert emulator.execute_lua(
        "local ok, e = pcall(frame.display.set_font, 99, 8, 1) "
        "return ('failed: ' .. e):match('invalid font id') ~= nil"
    ) is True


def test_stub_error_stops_an_unprotected_script(emulator, tmp_path):
    (tmp_path / "main.lua").write_text("frame.display.set_font(99, 8, 1)")
    emulator.start()
    emulator._lua_thread.join(timeout=3.0)
    assert "invalid font id" in str(emulator.get_error())


def test_extra_arguments_are_ignored(emulator):
    emulator.connect()
    assert emulator.execute_lua("return frame.display.width(1, 2, 3)") == 256
    emulator.execute_lua("frame.speaker.stop(1)")
    emulator.execute_lua("frame.bluetooth.receive_callback(function() end, 2)")


def test_multiple_return_values_survive_the_guard(emulator):
    emulator.connect()
    assert emulator.execute_lua(
        "return select('#', frame.sound.play('nope'))"
    ) == 3
    assert emulator.execute_lua("return frame.sound.play('nope')") == (
        None, "unknown sound preset", -2,
    )


def test_halo_is_an_alias_of_frame(emulator):
    emulator.connect()
    assert emulator.execute_lua("return halo == frame") is True
    assert emulator.execute_lua("return halo.display.width()") == 256


def test_io_os_and_python_globals_absent(emulator, tmp_path):
    emulator.connect()
    assert emulator.execute_lua(
        "return io == nil and os == nil and python == nil"
    ) is True
    # require() still loads sandbox modules without the io global
    (tmp_path / "mod.lua").write_text("return 7")
    assert emulator.execute_lua("return require('mod')") == 7


def test_callback_error_is_logged_and_script_continues(
    emulator, tmp_path, caplog
):
    (tmp_path / "main.lua").write_text(
        "frame.button.single(function() error('boom') end)\n"
        "frame.imu.tap_callback(function() error('tap boom') end)\n"
        "frame.bluetooth.receive_callback(function() error('ble boom') end)\n"
        "frame.button.double(function() frame.bluetooth.send('alive') end)\n"
        "while true do frame.sleep(0.01) end\n"
    )
    with caplog.at_level(logging.ERROR, logger="halo_emulator"):
        emulator.start()
        time.sleep(0.1)  # let the script register its callbacks
        emulator.inject_button_single()
        emulator.inject_imu_tap("single")
        emulator.inject_bluetooth_data(b"x")
        emulator.inject_button_double()
        deadline = time.monotonic() + 3.0
        while not emulator.get_bluetooth_sent() and time.monotonic() < deadline:
            time.sleep(0.01)
    assert emulator.get_bluetooth_sent() == [b"alive"]
    assert emulator.is_running()
    text = caplog.text
    assert "Button callback error" in text and "boom" in text
    assert "Tap callback error" in text
    assert "Bluetooth callback error" in text


def test_stop_inside_a_callback_still_stops(emulator, tmp_path):
    (tmp_path / "main.lua").write_text(
        "frame.button.single(function() frame.reboot() end)\n"
        "while true do frame.sleep(0.01) end\n"
    )
    emulator.start()
    emulator.inject_button_single()
    emulator.wait(timeout=3.0)
    assert not emulator.is_running()


def test_callbacks_cleared_on_light_sleep_restart(emulator, tmp_path):
    """The restarted VM has no callbacks until the script registers them."""
    (tmp_path / "main.lua").write_text(
        "local first = not pcall(frame.file.open, 'boot', 'r')\n"
        "if first then\n"
        "  local f = frame.file.open('boot', 'w') f:write('1') f:close()\n"
        "  frame.button.single(function() frame.bluetooth.send('stale') end)\n"
        "  frame.light_sleep(0.05)\n"
        "end\n"
        "frame.bluetooth.send('second')\n"
        "while true do frame.sleep(0.01) end\n"
    )
    emulator.start()
    deadline = time.monotonic() + 3.0
    while not emulator.get_bluetooth_sent() and time.monotonic() < deadline:
        time.sleep(0.01)
    emulator.inject_button_single()
    time.sleep(0.2)
    assert emulator.get_bluetooth_sent() == [b"second"]


def test_pcall_cannot_swallow_a_stop(emulator, tmp_path):
    """A caught stop is raised again by the next frame.* call."""
    (tmp_path / "main.lua").write_text(
        "pcall(frame.reboot)\n"
        "frame.bluetooth.send('still here')\n"
    )
    emulator.start()
    emulator.wait(timeout=3.0)
    assert emulator.get_bluetooth_sent() == []
    assert emulator.get_error() is None


def test_pcall_cannot_swallow_a_light_sleep_restart(emulator, tmp_path):
    (tmp_path / "main.lua").write_text(
        "local f = frame.file.open('n', 'a') f:write('x') f:close()\n"
        "local g = frame.file.open('n', 'r') local n = #g:read() g:close()\n"
        "if n == 1 then pcall(frame.light_sleep, 0.05) end\n"
        "frame.bluetooth.send(tostring(n))\n"
    )
    emulator.start()
    emulator.wait(timeout=3.0)
    # First run restarts at the send (nothing sent); second run sends "2"
    assert emulator.get_bluetooth_sent() == [b"2"]
