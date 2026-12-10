"""frame.watchdog: the reset record of a device, which the emulator never has."""


def test_last_reset_is_nil(emulator):
    emulator.connect()
    assert emulator.execute_lua("return type(frame.watchdog)") == "table"
    assert emulator.execute_lua("return type(frame.watchdog.last_reset)") == "function"
    # One value, nil: there has been no watchdog or fault reset
    assert emulator.execute_lua(
        "return select('#', frame.watchdog.last_reset()), frame.watchdog.last_reset()"
    ) == (1, None)
    # Arguments are ignored, and halo is the same table as frame
    assert emulator.execute_lua("return frame.watchdog.last_reset(1, 'x')") is None
    assert emulator.execute_lua("return halo.watchdog == frame.watchdog") is True
