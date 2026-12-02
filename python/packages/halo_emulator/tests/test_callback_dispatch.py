"""When callbacks run. The firmware delivers an event on the Lua thread at
the next VM instruction after it arrives: anywhere in running Lua code, but
not inside a blocking call such as frame.sleep(), and still after the
script's main chunk has returned."""
from __future__ import annotations

import time


def wait_for(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return False


def test_callback_interrupts_a_busy_loop(emulator, tmp_path):
    (tmp_path / "main.lua").write_text(
        "local got\n"
        "frame.button.single(function() got = true end)\n"
        "frame.bluetooth.send('ready')\n"
        "while not got do end\n"  # no frame.* call in the loop
        "frame.bluetooth.send('seen')\n"
    )
    emulator.start()
    assert wait_for(lambda: emulator.get_bluetooth_sent() == [b"ready"])
    emulator.inject_button_single()
    assert wait_for(lambda: emulator.get_bluetooth_sent() == [b"ready", b"seen"])
    emulator.stop()


def test_nothing_is_delivered_inside_sleep(emulator, tmp_path):
    (tmp_path / "main.lua").write_text(
        "local t0 = frame.time.utc()\n"
        "frame.bluetooth.receive_callback(function(d)\n"
        "  frame.bluetooth.send(frame.time.utc() - t0 >= 0.4 and 'late' or 'early')\n"
        "end)\n"
        "frame.bluetooth.send('ready')\n"
        "frame.sleep(0.5)\n"
        "frame.bluetooth.send('woke')\n"
    )
    emulator.start()
    assert wait_for(lambda: emulator.get_bluetooth_sent() == [b"ready"])
    emulator.inject_bluetooth_data(b"x")
    time.sleep(0.2)
    assert emulator.get_bluetooth_sent() == [b"ready"]  # still asleep
    assert wait_for(lambda: len(emulator.get_bluetooth_sent()) == 3)
    # Delivered as the sleep returned, before the statement after it
    assert emulator.get_bluetooth_sent() == [b"ready", b"late", b"woke"]
    emulator.stop()


def test_callback_runs_after_the_frame_call_that_was_in_progress(emulator):
    emulator.connect()
    emulator.execute_lua("frame.button.single(function() N = (N or 0) + 1 end)")
    emulator.inject_button_single()
    assert emulator.execute_lua("return N") is None  # no frame.* call yet
    assert emulator.execute_lua("frame.display.clear() return N") == 1


def test_callback_only_app_keeps_running(emulator, tmp_path):
    (tmp_path / "main.lua").write_text(
        "frame.button.single(function() frame.bluetooth.send('single') end)\n"
        "frame.bluetooth.receive_callback(function(d) frame.bluetooth.send(d) end)\n"
        "frame.bluetooth.send('ready')\n"  # and the main chunk ends
    )
    emulator.start()
    assert wait_for(lambda: emulator.get_bluetooth_sent() == [b"ready"])
    time.sleep(0.05)
    assert emulator.is_running()
    emulator.inject_button_single()
    emulator.inject_bluetooth_data(b"echo")
    assert wait_for(lambda: len(emulator.get_bluetooth_sent()) == 3)
    assert emulator.get_bluetooth_sent() == [b"ready", b"single", b"echo"]
    emulator.stop()
    assert not emulator.is_running()


def test_script_without_callbacks_still_ends(emulator, tmp_path):
    (tmp_path / "main.lua").write_text("frame.bluetooth.send('done')")
    emulator.start()
    emulator.wait(timeout=3.0)
    assert not emulator.is_running()


def test_callback_only_app_ends_when_it_clears_its_callbacks(emulator, tmp_path):
    (tmp_path / "main.lua").write_text(
        "frame.button.single(function()\n"
        "  frame.bluetooth.send('bye') frame.button.single(nil)\n"
        "end)\n"
    )
    emulator.start()
    time.sleep(0.1)
    emulator.inject_button_single()
    emulator.wait(timeout=3.0)
    assert emulator.get_bluetooth_sent() == [b"bye"]
    assert not emulator.is_running()


def test_stop_breaks_a_busy_loop(emulator, tmp_path):
    (tmp_path / "main.lua").write_text("while true do end")
    emulator.start()
    time.sleep(0.05)
    emulator.stop()
    assert not emulator.is_running()
    assert emulator.get_error() is None


def test_stop_breaks_a_busy_loop_that_catches_errors(emulator, tmp_path):
    (tmp_path / "main.lua").write_text(
        "while true do pcall(function() for i = 1, 1000 do end end) end"
    )
    emulator.start()
    time.sleep(0.05)
    emulator.stop()
    assert not emulator.is_running()


def test_callbacks_do_not_nest(emulator, tmp_path):
    (tmp_path / "main.lua").write_text(
        "local depth, worst = 0, 0\n"
        "frame.button.single(function()\n"
        "  depth = depth + 1 worst = math.max(worst, depth)\n"
        "  frame.sleep(0.05)\n"   # a second press arrives in here
        "  for i = 1, 2000 do end\n"
        "  depth = depth - 1\n"
        "  frame.bluetooth.send(tostring(worst))\n"
        "end)\n"
        "while true do frame.sleep(0.01) end\n"
    )
    emulator.start()
    time.sleep(0.1)
    emulator.inject_button_single()
    time.sleep(0.02)
    emulator.inject_button_single()
    assert wait_for(lambda: len(emulator.get_bluetooth_sent()) == 2)
    assert emulator.get_bluetooth_sent() == [b"1", b"1"]
    emulator.stop()


def test_light_sleep_from_an_idle_callback_restarts_the_script(emulator, tmp_path):
    (tmp_path / "main.lua").write_text(
        "frame.bluetooth.send('boot')\n"
        "frame.button.single(function() frame.light_sleep(0.05) end)\n"
    )
    emulator.start()
    time.sleep(0.1)
    emulator.inject_button_single()
    assert wait_for(lambda: emulator.get_bluetooth_sent() == [b"boot", b"boot"])
    emulator.stop()


def test_callback_in_a_coroutine_heavy_loop(emulator, tmp_path):
    (tmp_path / "main.lua").write_text(
        "local got\n"
        "frame.button.single(function() got = true end)\n"
        "frame.bluetooth.send('ready')\n"
        "local co = coroutine.wrap(function()\n"
        "  while true do for i = 1, 100 do end coroutine.yield() end\n"
        "end)\n"
        "while not got do co() end\n"
        "frame.bluetooth.send('seen')\n"
    )
    emulator.start()
    assert wait_for(lambda: emulator.get_bluetooth_sent() == [b"ready"])
    emulator.inject_button_single()
    assert wait_for(lambda: emulator.get_bluetooth_sent() == [b"ready", b"seen"])
    emulator.stop()


def test_execute_lua_after_stop(emulator, tmp_path):
    (tmp_path / "main.lua").write_text("X = 42 while true do end")
    emulator.start()
    time.sleep(0.05)
    emulator.stop()
    # The stopped runtime can still be inspected
    assert emulator.execute_lua(
        "local n = 0 for i = 1, 5000 do n = n + 1 end "
        "frame.display.clear() return X + n"
    ) == 5042
