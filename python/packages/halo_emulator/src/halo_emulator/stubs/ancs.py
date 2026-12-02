"""frame.ancs.* stubs: iOS notifications (Apple Notification Center Service).

Mirrors Halo firmware lua_ancs.c. There is no phone: a test plays the
iPhone through HaloEmulator.set_ancs_available() and
inject_ancs_notification(). Events and results are queued as on firmware
(with its queue lengths) and delivered to the Lua callbacks on the Lua
thread, the next time the script yields in frame.sleep().
"""
from __future__ import annotations

import threading
from collections import deque
from typing import Any, Callable

from halo_emulator.stubs._lua import (
    check_integer,
    is_number,
    is_table,
    lua_typename,
    to_integer,
    truthy,
)
from halo_emulator.stubs.system import call_protected

EVENTS = ("added", "modified", "removed")
CATEGORIES = (
    "other", "incoming_call", "missed_call", "voicemail", "social",
    "schedule", "email", "news", "health_and_fitness",
    "business_and_finance", "location", "entertainment",
)
# Result strings of a request that failed on the phone or the link
ERRORS = (
    "unknown_command", "invalid_command", "invalid_parameter",
    "action_failed", "timeout", "disconnected", "too_large",
    "not_encrypted", "no_memory", "error",
)

_NOTIF_QUEUE_LEN = 16
_RESULT_QUEUE_LEN = 2
_ACTION_QUEUE_LEN = 4
_RESPONSE_BUF_SIZE = 1024
_APP_NAME_MAX = 128
_APP_ID_MAX = 160
_TITLE_MAX = 64
_MESSAGE_MAX = 256

# Option name, whether it takes a length, default length for `true`
_ATTRS = (
    ("app_identifier", False, 0),
    ("title", True, _TITLE_MAX),
    ("subtitle", True, _TITLE_MAX),
    ("message", True, _MESSAGE_MAX),
    ("message_size", False, 0),
    ("date", False, 0),
    ("positive_action_label", False, 0),
    ("negative_action_label", False, 0),
)
_DEFAULT_REQUEST = {
    "app_identifier": 0, "title": _TITLE_MAX, "message": _MESSAGE_MAX,
    "date": 0,
}


def _check_string(value: Any, arg: int, func: str) -> str:
    if isinstance(value, bytes):
        return value.decode("latin-1")
    if isinstance(value, str):
        return value
    if is_number(value):
        return str(value)
    got = "no value" if value is None else lua_typename(value)
    raise TypeError(
        f"bad argument #{arg} to '{func}' (string expected, got {got})"
    )


class AncsStub:
    def __init__(self) -> None:
        self._runtime: Any = None  # lupa runtime, set by build_lua_runtime
        # Asks the emulator to run drain() on the Lua thread
        self._signal: Callable[[], None] = lambda: None
        self._lock = threading.Lock()
        self._callbacks: dict[str, Callable | None] = dict.fromkeys(
            ("notification", "attributes", "app_attributes", "action",
             "availability")
        )
        # The "phone": survives a VM restart, like a connected iPhone
        self._available = False
        self._notifications: dict[int, dict[str, Any]] = {}
        self._app_names: dict[str, str] = {}
        self._next_uid = 1
        self._actions: list[tuple[int, str]] = []
        self._next_error: dict[str, str] = {}
        # Queues between the "BLE side" and the Lua thread
        self._notif_q: deque[dict[str, Any]] = deque()
        self._notif_dropped = 0
        self._attr_q: deque[dict[str, Any]] = deque(maxlen=_RESULT_QUEUE_LEN)
        self._app_q: deque[dict[str, Any]] = deque(maxlen=_RESULT_QUEUE_LEN)
        self._action_q: deque[dict[str, Any]] = deque(maxlen=_ACTION_QUEUE_LEN)
        self._availability_pending: bool | None = None

    def reset(self) -> None:
        """VM start: callbacks and queued events are dropped, which also
        unsubscribes from notifications."""
        with self._lock:
            for name in self._callbacks:
                self._callbacks[name] = None
            self._clear_queues()

    def _clear_queues(self) -> None:
        self._notif_q.clear()
        self._notif_dropped = 0
        self._attr_q.clear()
        self._app_q.clear()
        self._action_q.clear()
        self._availability_pending = None

    # ---- called from Python (test / host): the phone ----

    def set_available(self, available: bool) -> None:
        with self._lock:
            available = bool(available)
            if available == self._available:
                return
            self._available = available
            self._availability_pending = available
            if available and self._callbacks["notification"] is not None:
                self._replay()
        self._signal()

    def set_app_name(self, app_identifier: str, display_name: str | None) -> None:
        if display_name is None:
            self._app_names.pop(app_identifier, None)
        else:
            self._app_names[app_identifier] = display_name

    def fail_next(self, request: str, error: str) -> None:
        if request not in ("attributes", "app_attributes", "action"):
            raise ValueError(
                "request must be 'attributes', 'app_attributes' or 'action'"
            )
        if error not in ERRORS:
            raise ValueError(f"error must be one of {', '.join(ERRORS)}")
        self._next_error[request] = error

    def actions(self) -> list[tuple[int, str]]:
        return list(self._actions)

    def _replay(self) -> None:
        # iOS sends every notification it holds on subscription
        for n in self._notifications.values():
            self._queue_notification({**n, "event": "added", "pre_existing": True})

    def _queue_notification(self, n: dict[str, Any]) -> None:
        if len(self._notif_q) == _NOTIF_QUEUE_LEN:
            # Overflow: the oldest is dropped so the newest state wins
            self._notif_q.popleft()
            self._notif_dropped += 1
        self._notif_q.append(n)

    def notify(
        self, *, uid: int | None, event: str, category: Any,
        category_count: int, silent: bool, important: bool,
        pre_existing: bool, attrs: dict[str, Any],
    ) -> int:
        if event not in EVENTS:
            raise ValueError("event must be 'added', 'modified' or 'removed'")
        if isinstance(category, str):
            if category not in CATEGORIES:
                raise ValueError(f"unknown category {category!r}")
            category = CATEGORIES.index(category)
        with self._lock:
            if uid is None:
                if event != "added":
                    raise ValueError(f"a {event!r} event needs a uid")
                uid = self._next_uid
            self._next_uid = max(self._next_uid, uid + 1)
            if event == "removed":
                known = self._notifications.pop(uid, None) or {}
            else:
                known = self._notifications.setdefault(uid, {})
            if event != "removed" or not known:
                known.update(
                    uid=uid, category_id=int(category),
                    category_count=int(category_count), silent=bool(silent),
                    important=bool(important),
                )
            known.setdefault("attrs", {}).update(
                {k: v for k, v in attrs.items() if v is not None}
            )
            a = known["attrs"]
            known["positive_action"] = "positive_action_label" in a
            known["negative_action"] = "negative_action_label" in a
            subscribed = (
                self._available and self._callbacks["notification"] is not None
            )
            if subscribed:
                self._queue_notification(
                    {**known, "event": event, "pre_existing": bool(pre_existing)}
                )
        if subscribed:
            self._signal()
        return uid

    # ---- called on the Lua thread by the emulator's event loop ----

    def drain(self) -> None:
        """Deliver everything queued, in the firmware's order of priority."""
        while True:
            with self._lock:
                if self._availability_pending is not None:
                    kind, item = "availability", self._availability_pending
                    self._availability_pending = None
                elif self._notif_q:
                    kind, item = "notification", self._notif_q.popleft()
                    item = {**item, "dropped": self._notif_dropped}
                    self._notif_dropped = 0
                elif self._attr_q:
                    kind, item = "attributes", self._attr_q.popleft()
                elif self._app_q:
                    kind, item = "app_attributes", self._app_q.popleft()
                elif self._action_q:
                    kind, item = "action", self._action_q.popleft()
                else:
                    return
                callback = self._callbacks[kind]
            if callback is None:
                continue
            if kind == "availability":
                arg: Any = item
            elif kind == "notification":
                arg = self._notification_table(item)
            else:
                arg = self._table(item)
            call_protected("ANCS", callback, arg)

    def _table(self, fields: dict[str, Any]) -> Any:
        t = self._runtime.table()
        for key, value in fields.items():
            t[key] = value
        return t

    def _notification_table(self, n: dict[str, Any]) -> Any:
        cid = n["category_id"]
        fields = {
            "event": n["event"],
            "uid": n["uid"],
            "category": CATEGORIES[cid] if 0 <= cid < len(CATEGORIES) else "unknown",
            "category_id": cid,
            "category_count": n["category_count"],
            "silent": n["silent"],
            "important": n["important"],
            "pre_existing": n["pre_existing"],
            "positive_action": n["positive_action"],
            "negative_action": n["negative_action"],
        }
        if n["dropped"] > 0:
            fields["dropped"] = n["dropped"]
        return self._table(fields)

    # ---- called from Lua ----

    def _set_callback(self, name: str, func: Any) -> None:
        if func is not None and not callable(func):
            raise ValueError("expected function or nil")
        with self._lock:
            self._callbacks[name] = func

    def notification_callback(self, func: Any = None) -> None:
        """Registering subscribes (the phone replays what it holds, with
        pre_existing=true); nil unsubscribes."""
        was = self._callbacks["notification"] is not None
        self._set_callback("notification", func)
        if func is not None and not was and self._available:
            with self._lock:
                self._replay()
            self._signal()

    def attributes_callback(self, func: Any = None) -> None:
        self._set_callback("attributes", func)

    def app_attributes_callback(self, func: Any = None) -> None:
        self._set_callback("app_attributes", func)

    def action_callback(self, func: Any = None) -> None:
        self._set_callback("action", func)

    def availability_callback(self, func: Any = None) -> None:
        """Called once with the current availability right after it is
        registered, then on every change."""
        self._set_callback("availability", func)
        if func is not None:
            with self._lock:
                self._availability_pending = self._available
            self._signal()

    def is_available(self) -> bool:
        return self._available

    def is_subscribed(self) -> bool:
        return self._available and self._callbacks["notification"] is not None

    @staticmethod
    def _parse_request(opts: Any) -> dict[str, int]:
        request: dict[str, int] = {}
        for name, has_length, default in _ATTRS:
            value = opts[name]
            if value is None:
                continue
            limit = default
            if is_number(value):
                limit = max(0, min(to_integer(value), 0xFFFF))
            elif not truthy(value):
                continue
            if has_length and limit == 0:
                continue
            request[name] = limit if has_length else 0
        return request

    def get_notification_attributes(self, uid: Any = None, opts: Any = None) -> Any:
        uid = check_integer(uid, 1, "get_notification_attributes") & 0xFFFFFFFF
        if opts is None:
            request = dict(_DEFAULT_REQUEST)
        else:
            if not is_table(opts):
                raise TypeError(
                    "bad argument #2 to 'get_notification_attributes' "
                    f"(table expected, got {lua_typename(opts)})"
                )
            request = self._parse_request(opts)
            if not request:
                raise ValueError("no attributes requested")
        if not self._available:
            return False, "unavailable"
        result: dict[str, Any] = {"uid": uid}
        error = self._next_error.pop("attributes", None)
        n = self._notifications.get(uid)
        if error is None and n is None:
            error = "invalid_parameter"  # the phone does not know this uid
        if error is not None:
            result["error"] = error
        else:
            attrs = n["attrs"]
            room = _RESPONSE_BUF_SIZE
            for name, limit in request.items():
                if name == "message_size":
                    value: Any = str(len(str(attrs.get("message", "")).encode()))
                    if "message" not in attrs:
                        continue
                else:
                    value = attrs.get(name)
                if value is None or value == "":
                    continue  # not available on the phone
                data = str(value).encode("utf-8")
                if limit:
                    data = data[:limit]
                data = data[:room]
                room -= len(data)
                if not data:
                    continue
                result[name] = (
                    int(data) if name == "message_size"
                    else data.decode("latin-1")
                )
        with self._lock:
            self._attr_q.append(result)
        self._signal()
        return True

    def get_app_attributes(self, app_identifier: Any = None) -> Any:
        app_id = _check_string(app_identifier, 1, "get_app_attributes")
        if not self._available:
            return False, "unavailable"
        if not app_id or len(app_id) > _APP_ID_MAX:
            return False, "invalid_app_identifier"
        result: dict[str, Any] = {"app_identifier": app_id}
        error = self._next_error.pop("app_attributes", None)
        if error is not None:
            result["error"] = error
        elif app_id in self._app_names:
            name = self._app_names[app_id].encode("utf-8")[:_APP_NAME_MAX]
            if name:
                result["display_name"] = name.decode("latin-1")
        with self._lock:
            self._app_q.append(result)
        self._signal()
        return True

    def perform_action(self, uid: Any = None, action: Any = None) -> Any:
        uid = check_integer(uid, 1, "perform_action") & 0xFFFFFFFF
        action = _check_string(action, 2, "perform_action")
        if action not in ("positive", "negative"):
            raise ValueError('action must be "positive" or "negative"')
        if not self._available:
            return False, "unavailable"
        result: dict[str, Any] = {"uid": uid, "action": action}
        error = self._next_error.pop("action", None)
        n = self._notifications.get(uid)
        if error is None and n is None:
            error = "invalid_parameter"
        elif error is None and not n[f"{action}_action"]:
            error = "action_failed"
        if error is not None:
            result["error"] = error
        else:
            self._actions.append((uid, action))
        with self._lock:
            self._action_q.append(result)
        self._signal()
        return True
