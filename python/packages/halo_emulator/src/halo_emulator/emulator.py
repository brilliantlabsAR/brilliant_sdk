"""HaloEmulator — main public class."""
from __future__ import annotations

import shutil
import tempfile
import threading
from pathlib import Path
from typing import Callable

from PIL import Image

from halo_emulator.display import DisplayBuffer
from halo_emulator.event_queue import Event, EventQueue
from halo_emulator.stubs.bluetooth import BluetoothStub
from halo_emulator.stubs.ancs import AncsStub
from halo_emulator.stubs.button import ButtonStub
from halo_emulator.stubs.compression import CompressionStub
from halo_emulator.stubs.file_stubs import FileStub
from halo_emulator.stubs.imu import TAP_KINDS, ImuStub
from halo_emulator.stubs.camera import CameraStub
from halo_emulator.stubs.microphone import MicrophoneStub
from halo_emulator.stubs.sound import SoundStub
from halo_emulator.stubs.speaker import SpeakerStub
from halo_emulator.stubs.system import (
    EmulatorRestartException,
    EmulatorStopException,
    SystemStub,
)
from halo_emulator.stubs.time_stubs import TimeStub


class HaloEmulator:
    """
    Halo device emulator.

    Runs a user Lua 5.4 script in an embedded VM (via lupa) with all
    ``frame.*`` API calls stubbed out. Python can inject events and
    inspect outputs for testing or interactive development.

    Example::

        emu = HaloEmulator(sandbox_dir='./my_app')
        emu.load_directory('./my_app')
        emu.start('main.lua')
        emu.inject_button_single()
        img = emu.get_framebuffer()
        emu.stop()
    """

    def __init__(
        self,
        sandbox_dir: str | Path | None = None,
        *,
        print_handler: Callable[[str], None] | None = print,
    ) -> None:
        """
        Parameters
        ----------
        sandbox_dir:
            Directory used as the Lua filesystem root. If *None* a temporary
            directory is created automatically.
        print_handler:
            Called with each Lua ``print()`` output line. Defaults to
            ``print``. Pass ``None`` to suppress output.
        """
        if sandbox_dir is None:
            self._sandbox_dir = Path(tempfile.mkdtemp(prefix="halo_emu_"))
            self._owns_sandbox = True
        else:
            self._sandbox_dir = Path(sandbox_dir).resolve()
            self._sandbox_dir.mkdir(parents=True, exist_ok=True)
            self._owns_sandbox = False

        self._print_handler = print_handler

        # Internal state
        self._stop_event = threading.Event()
        self._event_queue = EventQueue()
        self._display = DisplayBuffer()
        self._bluetooth = BluetoothStub()
        self._button = ButtonStub()
        self._ancs = AncsStub()
        self._ancs._signal = lambda: self._event_queue.put(Event(type="ancs"))
        self._imu = ImuStub(runtime=None)  # runtime set in lua_runtime.py
        self._time = TimeStub(runtime=None)
        self._file = FileStub(self._sandbox_dir)
        self._compression = CompressionStub()
        self._speaker = SpeakerStub()
        self._microphone = MicrophoneStub()
        self._camera = CameraStub()
        self._sound = SoundStub(self._stop_event)
        self._system = SystemStub(
            event_queue=self._event_queue,
            dispatch_fn=self._dispatch_event,
            stop_event=self._stop_event,
        )

        self._lua = None
        self._lua_thread: threading.Thread | None = None
        self._lua_error: Exception | None = None
        self._running = False
        self._recorder = None  # VideoRecorder | None

    # ------------------------------------------------------------------ lifecycle

    def load_file(self, lua_file: str | Path) -> None:
        """Copy a single Lua file into the sandbox directory."""
        src = Path(lua_file)
        shutil.copy2(src, self._sandbox_dir / src.name)

    def load_directory(self, lua_dir: str | Path) -> None:
        """Copy all ``.lua`` files from *lua_dir* into the sandbox directory."""
        for f in Path(lua_dir).glob("*.lua"):
            dst = self._sandbox_dir / f.name
            if f.resolve() != dst.resolve():
                shutil.copy2(f, dst)

    def _build_runtime(self) -> None:
        from halo_emulator.lua_runtime import build_lua_runtime
        # A VM start drops every callback registered by the previous VM
        for stub in (self._button, self._imu, self._bluetooth,
                     self._compression, self._microphone, self._camera,
                     self._ancs, self._system, self._speaker):
            stub.reset()
        # Bluetooth data, button presses and taps that arrived for the
        # previous VM are flushed, as on firmware (and so is a stop() meant
        # for a script that had already ended)
        for event in self._event_queue.drain():
            if event.type == "ancs":
                self._event_queue.put(event)
        self._system._interrupt = None
        self._lua = build_lua_runtime(
            display=self._display,
            bluetooth=self._bluetooth,
            button=self._button,
            imu=self._imu,
            system=self._system,
            time_stub=self._time,
            file_stub=self._file,
            compression=self._compression,
            speaker=self._speaker,
            microphone=self._microphone,
            sound=self._sound,
            camera=self._camera,
            ancs=self._ancs,
            sandbox_dir=self._sandbox_dir,
        )
        if self._print_handler is not None:
            self._install_lua_print()

    def _install_lua_print(self) -> None:
        # Match Lua's print(): tostring each argument and tab-join, so the
        # handler always receives a str even for tables, numbers, or
        # Python exception objects caught by a Lua pcall.
        lua_tostring = self._lua.globals().tostring

        def _lua_print(*args):
            handler = self._print_handler
            if handler is not None:
                handler("\t".join(str(lua_tostring(a)) for a in args))

        self._lua.globals().print = _lua_print

    def connect(self) -> None:
        """
        Initialize the Lua runtime without starting a script thread.

        Use this for REPL-style operation where Lua snippets are executed
        directly via :meth:`execute_lua`. Safe to call multiple times.
        """
        self._stop_event.clear()
        self._lua_error = None
        self._build_runtime()

    def execute_lua(self, code: str) -> object:
        """
        Execute a Lua snippet directly in the current runtime.

        Only safe when no main-loop thread is running (i.e. after
        :meth:`connect` but before :meth:`start`, or after :meth:`stop`).
        """
        if self._lua is None:
            raise RuntimeError("Lua runtime not initialized — call connect() first.")
        if self._running:
            raise RuntimeError("Cannot execute_lua() while a script thread is running.")
        if self._stop_event.is_set() or self._system._interrupt is not None:
            # The script was stopped; the runtime is still there to inspect
            self._stop_event.clear()
            for event in self._event_queue.drain():
                if event.type != "stop":
                    self._event_queue.put(event)
            self._system._interrupt = None
            self._system._draining = False
            self._system._arm_hook()
        return self._lua.execute(code)

    def start(self, script_name: str = "main.lua") -> None:
        """
        Build the Lua runtime and run *script_name* in a background thread.

        Returns immediately; use :meth:`wait` to block until the script exits.
        """
        self._stop_event.clear()
        self._lua_error = None
        self._build_runtime()

        self._running = True
        self._lua_thread = threading.Thread(
            target=self._run_lua,
            args=(script_name,),
            daemon=True,
            name="halo-lua-vm",
        )
        self._lua_thread.start()

    def _has_callbacks(self) -> bool:
        """Whether the script left anything registered that an event could
        still call."""
        return any((
            self._button._single_cb, self._button._double_cb,
            self._button._long_cb, self._imu._tap_cb,
            self._bluetooth._receive_cb, self._microphone._aad_cb,
            any(self._ancs._callbacks.values()),
        ))

    def _idle(self) -> None:
        """After the script's main chunk returns the firmware keeps the VM
        and goes on delivering events to the callbacks it registered. With
        none registered nothing can run again, and the thread ends."""
        while self._has_callbacks():
            self._system.dispatch_pending()
            if self._stop_event.wait(0.001):
                raise EmulatorStopException("Emulator stopped")

    def _run_lua(self, script_name: str) -> None:
        try:
            while True:
                try:
                    script_path = self._sandbox_dir / script_name
                    code = script_path.read_text(encoding="utf-8")
                    self._lua.execute(code)
                    # A restart or stop the script caught with pcall on
                    # its way out still happens
                    self._system.check_stop()
                    self._idle()
                    break
                except EmulatorRestartException:
                    # frame.light_sleep() woke: the firmware restarts the Lua
                    # VM and runs the script from the top. A fresh runtime
                    # drops Lua-side state and callbacks, as on hardware.
                    self._build_runtime()
        except EmulatorStopException:
            pass  # clean stop
        except Exception as exc:
            self._lua_error = exc
            if self._print_handler is not None:
                self._print_handler(f"[halo-emulator] Lua error: {exc}")
        finally:
            self._running = False

    def stop(self) -> None:
        """Signal the Lua VM to stop and wait up to 2 s for the thread."""
        self._stop_event.set()
        self._event_queue.put(Event(type="stop"))
        if self._lua_thread is not None:
            self._lua_thread.join(timeout=2.0)

    def wait(self, timeout: float | None = None) -> None:
        """Block until the Lua script exits (or raises its exception).

        A script that leaves callbacks registered does not exit until
        :meth:`stop`; with *timeout* this then returns after the timeout
        with the script still running (check :meth:`is_running`)."""
        if self._lua_thread is not None:
            self._lua_thread.join(timeout=timeout)
        if self._lua_error is not None:
            raise self._lua_error

    def is_running(self) -> bool:
        return self._running

    def get_error(self) -> Exception | None:
        return self._lua_error

    # ------------------------------------------------------------------ event dispatch (Lua thread)

    def _dispatch_event(self, event: Event) -> None:
        if event.type == "ble":
            self._bluetooth.dispatch(event.data)
        elif event.type == "button_single":
            self._button.fire_single()
        elif event.type == "button_double":
            self._button.fire_double()
        elif event.type == "button_long":
            self._button.fire_long()
        elif event.type == "ancs":
            self._ancs.drain()
        elif event.type == "imu_tap":
            self._imu.fire_tap(event.data or "single")

    # ------------------------------------------------------------------ injection API

    def inject_bluetooth_data(self, data: bytes) -> None:
        """Simulate data arriving from the host — triggers the Lua receive_callback."""
        self._event_queue.put(Event(type="ble", data=bytes(data)))

    def inject_button_single(self) -> None:
        self._event_queue.put(Event(type="button_single"))

    def inject_button_double(self) -> None:
        self._event_queue.put(Event(type="button_double"))

    def inject_button_long(self) -> None:
        self._event_queue.put(Event(type="button_long"))

    def inject_imu_tap(self, kind: str = "single") -> None:
        """Fire a tap gesture: kind is 'single', 'double' or 'triple'."""
        if kind not in TAP_KINDS:
            raise ValueError(f"kind must be one of {TAP_KINDS}")
        self._event_queue.put(Event(type="imu_tap", data=kind))

    def set_ancs_available(self, available: bool = True) -> None:
        """Play an iPhone connecting (or going away): frame.ancs.is_available()
        follows, and the availability callback fires on a change."""
        self._ancs.set_available(available)

    def inject_ancs_notification(
        self,
        title: str | None = None,
        message: str | None = None,
        *,
        uid: int | None = None,
        event: str = "added",
        category: str | int | None = None,
        app_identifier: str | None = None,
        subtitle: str | None = None,
        date: str | None = None,
        positive_action_label: str | None = None,
        negative_action_label: str | None = None,
        category_count: int | None = None,
        silent: bool | None = None,
        important: bool | None = None,
        pre_existing: bool = False,
    ) -> int:
        """Play the phone posting, changing (``event="modified"``) or
        clearing (``event="removed"``) a notification, and return its uid.

        The Lua notification callback gets the event if the script is
        subscribed; the phone keeps the notification either way, so a
        later subscription replays it with ``pre_existing=true``. For a
        ``"modified"`` or ``"removed"`` event, anything not given keeps
        the notification's current value. The
        action labels decide whether frame.ancs.perform_action() can
        succeed. ``date`` is ``yyyyMMdd'T'HHmmSS``."""
        return self._ancs.notify(
            uid=uid, event=event, category=category,
            category_count=category_count, silent=silent,
            important=important, pre_existing=pre_existing,
            attrs={
                "title": title, "message": message,
                "app_identifier": app_identifier, "subtitle": subtitle,
                "date": date,
                "positive_action_label": positive_action_label,
                "negative_action_label": negative_action_label,
            },
        )

    def set_ancs_app_name(self, app_identifier: str, display_name: str | None) -> None:
        """The display name frame.ancs.get_app_attributes() reports for an
        app (``None`` forgets it)."""
        self._ancs.set_app_name(app_identifier, display_name)

    def inject_ancs_error(self, request: str, error: str = "timeout") -> None:
        """Make the next ``"attributes"``, ``"app_attributes"`` or
        ``"action"`` request deliver ``error`` to its callback."""
        self._ancs.fail_next(request, error)

    def get_ancs_actions(self) -> list[tuple[int, str]]:
        """The (uid, action) pairs the script performed successfully."""
        return self._ancs.actions()

    def inject_microphone_data(self, data: bytes) -> None:
        """Queue capture bytes for the Lua script's frame.microphone.read()."""
        self._microphone.inject_data(bytes(data))

    # ------------------------------------------------------------------ configuration API

    def set_camera_image(self, image: object = None) -> None:
        """Set the picture frame.camera.capture() takes: a PIL image, a
        path, or encoded image bytes. It is scaled to 640x480. ``None``
        restores the built-in test card."""
        self._camera.set_image(image)

    def inject_camera_capture_error(
        self, stage: str = "dequeue", err: int = -11
    ) -> None:
        """Make the next frame.camera.capture() fail: image_ready() then
        raises ``Capture error occurred (<stage>, err <err>)`` once.

        The default is a frame that never arrived. Firmware reports the
        stages ``"stream-start"`` and ``"dequeue"`` this way."""
        self._camera.fail_next_capture(stage, err)

    def set_bluetooth_connected(self, connected: bool = True) -> None:
        """Set what frame.bluetooth.is_connected() reports. While
        disconnected, frame.bluetooth.send() raises "not connected"."""
        self._bluetooth._connected = bool(connected)

    def set_le_audio_active(
        self, *, speaker: bool | None = None, mic: bool | None = None
    ) -> None:
        """Play a phone streaming LE Audio to the speaker and/or from the
        microphone. An active direction is reported by
        frame.bluetooth.le_audio() and frame.microphone.status(), and
        frame.speaker.start{} / frame.microphone.start{} fail as they do on
        the device. None leaves a direction as it is."""
        if speaker is not None:
            self._bluetooth._le_speaker_active = bool(speaker)
        if mic is not None:
            self._bluetooth._le_mic_active = bool(mic)
            if mic and self._microphone._streaming:
                self._microphone.stop()
                self._microphone._taken_over = True

    def set_battery_level(self, level: int) -> None:
        self._system._battery_level = int(level)

    def set_battery_charging(self, charging: bool) -> None:
        self._system._battery_charging = bool(charging)

    def set_wakeup_source(self, source: str) -> None:
        """Set what frame.wakeup_source() reports."""
        self._system._wakeup_src = str(source)

    def set_imu_direction(self, pitch: float, roll: float, heading: float) -> None:
        self._imu.set_direction(pitch, roll, heading)

    def set_imu_raw(
        self,
        compass: tuple[float, float, float],
        accel: tuple[float, float, float],
    ) -> None:
        self._imu.set_raw(compass, accel)

    # ------------------------------------------------------------------ observation API

    def get_framebuffer(self) -> Image.Image:
        """Return a 256×256 PIL RGBA Image of the current display contents."""
        return self._display.get_image()

    def get_bluetooth_sent(self) -> list[bytes]:
        """Return all byte payloads the Lua script sent via ``frame.bluetooth.send()``."""
        return self._bluetooth.get_sent()

    def clear_bluetooth_sent(self) -> None:
        self._bluetooth.clear_sent()

    # ------------------------------------------------------------------ recording

    def start_recording(self, fps: float = 30.0) -> None:
        """Start capturing display frames for video output.

        Call :meth:`stop_recording` with an output path to save the result.
        Supported formats: ``.gif`` (Pillow) and ``.mp4`` / ``.webm`` / ``.avi``
        (requires ``pip install 'imageio[ffmpeg]'``).
        """
        from halo_emulator.recorder import VideoRecorder
        self._recorder = VideoRecorder(self, fps=fps)
        self._recorder.start()

    def stop_recording(self, output_path: str | Path) -> None:
        """Stop frame capture and write the video to *output_path*."""
        if self._recorder is None:
            return
        self._recorder.stop(output_path)
        self._recorder = None

    # ------------------------------------------------------------------ cleanup

    def __enter__(self) -> "HaloEmulator":
        return self

    def __exit__(self, *_: object) -> None:
        if self._running:
            self.stop()
        if self._owns_sandbox:
            shutil.rmtree(self._sandbox_dir, ignore_errors=True)
