"""frame.ancs against Halo firmware lua_ancs.c. The test plays the phone."""
from __future__ import annotations

import re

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
    """Let a request's result come back; it is delivered as the sleep returns."""
    lua("frame.sleep(0.1)")


def err(lua, call: str) -> str:
    # A stub error carries the caller's position, as luaL_error gives it;
    # the tests compare the message
    e = lua(f"local ok, e = pcall(function() {call} end) assert(not ok) return e")
    return re.sub(r'^\[string "[^"]*"\]:\d+: ', "", e) if isinstance(e, str) else e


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
    # Delivered at the next Lua instruction after the call, not inside it
    assert lua(
        "local n SEEN = {} frame.ancs.availability_callback(function(a) "
        "n = #SEEN SEEN[#SEEN + 1] = a end) return n, #SEEN, SEEN[1]"
    ) == (0, 1, False)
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


# ------------------------------------------------------------ review cases

def test_events_survive_standby(emulator, lua):
    lua(SETUP)
    emulator.set_ancs_available(True)
    pump(lua)
    lua("LOG = {}")
    emulator.inject_ancs_notification("x")
    # Nothing runs while asleep; it is delivered once the script resumes
    lua("frame.standby(0.05)")
    assert lua("return #LOG, LOG[1][1]") == (1, "notif")


def test_modified_and_removed_keep_the_notifications_fields(emulator, lua):
    lua(SETUP)
    emulator.set_ancs_available(True)
    uid = emulator.inject_ancs_notification(
        "Mum", "hi", category="social", important=True, category_count=3
    )
    emulator.inject_ancs_notification(uid=uid, event="modified", message="hi again")
    pump(lua)
    assert lua(
        "local n = LOG[#LOG][2] return n.event, n.category, n.category_count, n.important"
    ) == ("modified", "social", 3, True)
    emulator.inject_ancs_notification(uid=uid, event="removed", category_count=0)
    pump(lua)
    assert lua("local n = LOG[#LOG][2] return n.event, n.category, n.category_count") == (
        "removed", "social", 0,
    )
    with pytest.raises(ValueError):
        emulator.inject_ancs_notification(uid=2**32 + 5)
    with pytest.raises(ValueError):
        emulator.inject_ancs_notification(event="removed")


def test_one_request_at_a_time(emulator, lua):
    lua(SETUP)
    emulator.set_ancs_available(True)
    uid = emulator.inject_ancs_notification("t", "m")
    pump(lua)
    assert lua(
        f"local a = frame.ancs.get_notification_attributes({uid}) "
        f"local b, why = frame.ancs.get_notification_attributes({uid}) "
        "local c, why2 = frame.ancs.get_app_attributes('com.example') "
        "return a, b, why, c, why2"
    ) == (True, False, "busy", False, "busy")
    pump(lua)  # the result is delivered: free again
    assert lua(f"return frame.ancs.get_notification_attributes({uid})") is True


def test_response_larger_than_the_buffer_is_too_large(emulator, lua):
    lua(SETUP)
    emulator.set_ancs_available(True)
    uid = emulator.inject_ancs_notification("t", "x" * 3000)
    lua(f"frame.ancs.get_notification_attributes({uid}, {{message=2000, title=true}})")
    pump(lua)
    assert lua("local a = LOG[#LOG][2] return a.uid, a.error, a.message") == (
        uid, "too_large", None,
    )
    # 1016 bytes is the most a lone attribute can carry
    lua(f"frame.ancs.get_notification_attributes({uid}, {{message=1016}})")
    pump(lua)
    assert lua("return #LOG[#LOG][2].message") == 1016
    # A numeric string is a length too
    lua(f"frame.ancs.get_notification_attributes({uid}, {{message='5'}})")
    pump(lua)
    assert lua("return #LOG[#LOG][2].message") == 5


def test_attribute_requests_need_a_subscription(emulator, lua):
    lua("GOT = {} frame.ancs.attributes_callback(function(a) GOT[#GOT + 1] = a end)")
    emulator.set_ancs_available(True)
    uid = emulator.inject_ancs_notification("t", "m")
    # No notification callback, so not subscribed: refused at once
    assert lua(f"return frame.ancs.get_notification_attributes({uid})") == (
        False, "not_subscribed",
    )
    assert lua("return frame.ancs.get_app_attributes('com.apple.MobileSMS')") == (
        False, "not_subscribed",
    )
    pump(lua)
    assert lua("return #GOT") == 0
    # An action needs no subscription
    assert lua(f"return frame.ancs.perform_action({uid}, 'negative')") is True
    pump(lua)
    # The refusal leaves no request in flight
    lua("frame.ancs.notification_callback(function() end)")
    assert lua(f"return frame.ancs.get_notification_attributes({uid})") is True
    assert lua(f"return frame.ancs.get_notification_attributes({uid})") == (
        False, "busy",
    )
    pump(lua)
    assert lua("return GOT[1].uid, GOT[1].error") == (uid, None)
    # Unsubscribing refuses requests again, also for a uid seen before
    lua("frame.ancs.notification_callback(nil)")
    assert lua(f"return frame.ancs.get_notification_attributes({uid})") == (
        False, "not_subscribed",
    )


def test_not_permitted_error(emulator, lua):
    # The phone refuses requests until its user allows notification sharing
    lua(SETUP)
    emulator.set_ancs_available(True)
    emulator.inject_ancs_error("app_attributes", "not_permitted")
    lua("frame.ancs.get_app_attributes('com.apple.MobileSMS')")
    pump(lua)
    assert lua("return LOG[#LOG][2].error") == "not_permitted"


def test_app_identifier_is_checked_before_availability(lua):
    assert lua("return frame.ancs.get_app_attributes('')") == (
        False, "invalid_app_identifier",
    )
    assert lua("return frame.ancs.get_app_attributes(string.rep('a', 161))") == (
        False, "invalid_app_identifier",
    )


def test_phone_connecting_after_subscription_and_going_away(emulator, lua):
    uid = emulator.inject_ancs_notification("held", "é€")
    lua(SETUP)
    emulator.set_ancs_available(True)
    pump(lua)
    assert lua("return LOG[#LOG][1], LOG[#LOG][2].uid, LOG[#LOG][2].pre_existing") == (
        "notif", uid, True,
    )
    lua(f"frame.ancs.get_notification_attributes({uid}, {{message=true, message_size=true}})")
    pump(lua)
    # UTF-8 from the phone arrives as its bytes
    assert lua("local a = LOG[#LOG][2] return #a.message, a.message_size") == (5, 5)
    lua("frame.ancs.notification_callback(nil)")
    assert lua("return frame.ancs.is_subscribed()") is False
    emulator.set_ancs_available(False)
    pump(lua)
    assert lua("return LOG[#LOG][1], LOG[#LOG][2], frame.ancs.is_available()") == (
        "avail", False, False,
    )
