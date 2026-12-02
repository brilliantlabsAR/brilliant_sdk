"""frame.ancs against Halo firmware lua_ancs.c. The test plays the phone."""
from __future__ import annotations

import pytest

# Collects everything the callbacks receive into the global LOG
SETUP = """
LOG = {}
local function rec(kind) return function(v) LOG[#LOG + 1] = {kind, v} end end
frame.ancs.availability_callback(rec('avail'))
frame.ancs.notification_callback(rec('notif'))
frame.ancs.attributes_callback(rec('attrs'))
frame.ancs.app_attributes_callback(rec('app'))
frame.ancs.action_callback(rec('action'))
"""


@pytest.fixture
def lua(emulator):
    emulator.connect()
    return emulator.execute_lua


def pump(lua):
    lua("frame.sleep(0.01)")


def err(lua, call: str) -> str:
    return lua(f"local ok, e = pcall(function() {call} end) assert(not ok) return e")


def test_surface_and_idle_state(lua):
    for name in (
        "notification_callback", "attributes_callback",
        "app_attributes_callback", "action_callback", "availability_callback",
        "is_available", "is_subscribed", "get_notification_attributes",
        "get_app_attributes", "perform_action",
    ):
        assert lua(f"return type(frame.ancs.{name})") == "function"
    assert lua("return frame.ancs.is_available(), frame.ancs.is_subscribed()") == (
        False, False,
    )
    # No phone: requests are refused with a reason, not an error
    assert lua("return frame.ancs.get_notification_attributes(1)") == (False, "unavailable")
    assert lua("return frame.ancs.get_app_attributes('com.apple.MobileSMS')") == (
        False, "unavailable",
    )
    assert lua("return frame.ancs.perform_action(1, 'negative')") == (False, "unavailable")


def test_argument_errors(lua):
    assert err(lua, "frame.ancs.notification_callback(5)") == "expected function or nil"
    assert err(lua, "frame.ancs.perform_action(1, 'maybe')") == (
        'action must be "positive" or "negative"'
    )
    assert err(lua, "frame.ancs.get_notification_attributes(1, {})") == (
        "no attributes requested"
    )
    assert err(lua, "frame.ancs.get_notification_attributes(1, {title=0})") == (
        "no attributes requested"
    )
    assert err(lua, "frame.ancs.get_notification_attributes()") == (
        "bad argument #1 to 'get_notification_attributes' "
        "(number expected, got no value)"
    )
    assert err(lua, "frame.ancs.get_notification_attributes(1, 5)") == (
        "bad argument #2 to 'get_notification_attributes' "
        "(table expected, got number)"
    )


def test_availability_callback_fires_on_registration_and_change(emulator, lua):
    lua("SEEN = {} frame.ancs.availability_callback(function(a) SEEN[#SEEN + 1] = a end)")
    assert lua("return #SEEN") == 0  # delivered later, not during the call
    pump(lua)
    assert lua("return #SEEN, SEEN[1]") == (1, False)
    emulator.set_ancs_available(True)
    pump(lua)
    assert lua("return #SEEN, SEEN[2], frame.ancs.is_available()") == (2, True, True)
    assert lua("return frame.ancs.is_subscribed()") is False  # no notification callback


def test_notification_event_table(emulator, lua):
    lua(SETUP)
    emulator.set_ancs_available(True)
    uid = emulator.inject_ancs_notification(
        "Mum", "Call me", category="social", important=True,
        negative_action_label="Clear",
    )
    pump(lua)
    assert lua("return frame.ancs.is_subscribed()") is True
    assert lua(
        "local n = LOG[#LOG][2] return LOG[#LOG][1], n.event, n.uid, n.category, "
        "n.category_id, n.category_count, n.silent, n.important, n.pre_existing, "
        "n.positive_action, n.negative_action, n.dropped"
    ) == ("notif", "added", uid, "social", 4, 1, False, True, False, False, True, None)
    emulator.inject_ancs_notification(uid=uid, event="removed")
    pump(lua)
    assert lua("return LOG[#LOG][2].event, LOG[#LOG][2].uid") == ("removed", uid)


def test_subscribing_replays_what_the_phone_holds(emulator, lua):
    emulator.set_ancs_available(True)
    uid = emulator.inject_ancs_notification("Earlier", "Before the app started")
    lua("GOT = {} frame.ancs.notification_callback(function(n) GOT[#GOT + 1] = n end)")
    pump(lua)
    assert lua("return #GOT, GOT[1].uid, GOT[1].event, GOT[1].pre_existing") == (
        1, uid, "added", True,
    )


def test_get_notification_attributes(emulator, lua):
    lua(SETUP)
    emulator.set_ancs_available(True)
    uid = emulator.inject_ancs_notification(
        "A title", "x" * 300, app_identifier="com.example.app",
        date="20261202T101500",
    )
    assert lua(f"return frame.ancs.get_notification_attributes({uid})") is True
    pump(lua)
    # Default request: app identifier, title (64), message (256) and date
    assert lua(
        "local a = LOG[#LOG][2] return LOG[#LOG][1], a.uid, a.app_identifier, "
        "a.title, #a.message, a.date, a.subtitle, a.message_size, a.error"
    ) == ("attrs", uid, "com.example.app", "A title", 256, "20261202T101500",
          None, None, None)
    lua(f"frame.ancs.get_notification_attributes({uid}, "
        "{title=3, message=true, message_size=true, subtitle=true, date=false})")
    pump(lua)
    assert lua(
        "local a = LOG[#LOG][2] return a.title, #a.message, a.message_size, "
        "math.type(a.message_size), a.subtitle, a.date, a.app_identifier"
    ) == ("A t", 256, 300, "integer", None, None, None)
    # A uid the phone does not know
    lua("frame.ancs.get_notification_attributes(9999)")
    pump(lua)
    assert lua("local a = LOG[#LOG][2] return a.uid, a.error, a.title") == (
        9999, "invalid_parameter", None,
    )


def test_get_app_attributes(emulator, lua):
    lua(SETUP)
    emulator.set_ancs_available(True)
    emulator.set_ancs_app_name("com.apple.MobileSMS", "Messages")
    assert lua("return frame.ancs.get_app_attributes('com.apple.MobileSMS')") is True
    pump(lua)
    assert lua("local a = LOG[#LOG][2] return LOG[#LOG][1], a.app_identifier, a.display_name") == (
        "app", "com.apple.MobileSMS", "Messages",
    )
    assert lua("return frame.ancs.get_app_attributes('')") == (
        False, "invalid_app_identifier",
    )
    emulator.inject_ancs_error("app_attributes", "timeout")
    lua("frame.ancs.get_app_attributes('com.apple.MobileSMS')")
    pump(lua)
    assert lua("local a = LOG[#LOG][2] return a.app_identifier, a.error, a.display_name") == (
        "com.apple.MobileSMS", "timeout", None,
    )


def test_perform_action(emulator, lua):
    lua(SETUP)
    emulator.set_ancs_available(True)
    uid = emulator.inject_ancs_notification(
        "Call", category="incoming_call", positive_action_label="Answer",
    )
    assert lua(f"return frame.ancs.perform_action({uid}, 'positive')") is True
    pump(lua)
    assert lua("local a = LOG[#LOG][2] return LOG[#LOG][1], a.uid, a.action, a.error") == (
        "action", uid, "positive", None,
    )
    assert emulator.get_ancs_actions() == [(uid, "positive")]
    # The notification offers no negative action
    lua(f"frame.ancs.perform_action({uid}, 'negative')")
    pump(lua)
    assert lua("return LOG[#LOG][2].error") == "action_failed"
    assert emulator.get_ancs_actions() == [(uid, "positive")]


def test_queue_overflow_reports_dropped(emulator, lua):
    lua(SETUP)
    emulator.set_ancs_available(True)
    pump(lua)
    lua("LOG = {}")
    uids = [emulator.inject_ancs_notification(f"n{i}") for i in range(20)]
    pump(lua)
    # 16 are kept; the first delivered says how many older ones were lost
    assert lua("return #LOG, LOG[1][2].uid, LOG[1][2].dropped, LOG[2][2].dropped") == (
        16, uids[4], 4, None,
    )


def test_callback_error_does_not_stop_the_script(emulator, lua):
    lua("frame.ancs.notification_callback(function() error('boom') end)")
    emulator.set_ancs_available(True)
    emulator.inject_ancs_notification("x")
    pump(lua)
    assert lua("return 1 + 1") == 2


def test_vm_restart_unsubscribes_but_the_phone_stays(emulator, lua):
    lua(SETUP)
    emulator.set_ancs_available(True)
    uid = emulator.inject_ancs_notification("kept")
    emulator.connect()
    assert lua("return frame.ancs.is_available(), frame.ancs.is_subscribed()") == (
        True, False,
    )
    lua("GOT = {} frame.ancs.notification_callback(function(n) GOT[#GOT + 1] = n end)")
    pump(lua)
    assert lua("return #GOT, GOT[1].uid, GOT[1].pre_existing") == (1, uid, True)
