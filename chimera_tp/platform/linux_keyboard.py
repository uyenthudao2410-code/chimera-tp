"""Announce input devices on an existing Mutter RemoteDesktop session.

On a headless seat, wl_keyboard or wl_pointer can be missing until the first
actual input. GTK may then bind the device after the press was dispatched.
Prepare capabilities while the stream opens. This sends no keys, buttons or
motion, and all input still uses the authorized session's Notify* methods.
"""
from __future__ import annotations

import ctypes
import os
import threading

# org.gnome.Mutter.RemoteDesktop.SupportedDeviceTypes and libei use different
# bit assignments. One relative pointer also advertises buttons and scroll.
# No absolute regions or touchscreen devices are required for discovery.
MUTTER_KEYBOARD = 1
MUTTER_POINTER = 1 << 1
EI_POINTER = 1
EI_KEYBOARD = 1 << 2
EI_SCROLL = 1 << 4
EI_BUTTON = 1 << 5
EI_DISCONNECT = 2
EI_SEAT_ADDED = 3


def _bindings():
    lib = ctypes.CDLL("libei.so.1")
    ptr, number = ctypes.c_void_p, ctypes.c_int
    signatures = {
        "ei_new_sender": (ptr, ptr),
        "ei_configure_name": (None, ptr, ctypes.c_char_p),
        "ei_setup_backend_fd": (number, ptr, number),
        "ei_get_fd": (number, ptr),
        "ei_dispatch": (None, ptr),
        "ei_get_event": (ptr, ptr),
        "ei_event_get_type": (number, ptr),
        "ei_event_get_seat": (ptr, ptr),
        "ei_seat_has_capability": (ctypes.c_bool, ptr, number),
        "ei_seat_bind_capabilities": (None, ptr),  # variadic, NULL-terminated
        "ei_event_unref": (ptr, ptr),
        "ei_unref": (ptr, ptr),
    }
    for name, (result, *args) in signatures.items():
        function = getattr(lib, name)
        function.argtypes = args
        function.restype = result
    return lib


class KeyboardSeat:
    """Dispatch libei on the worker's existing GLib loop, without sending keys."""

    def __init__(self, lib, glib, *, pointer=False):
        self._pointer = pointer
        self._lib = lib
        self._glib = glib
        self._lock = threading.Lock()
        self._watch = None
        self._context = lib.ei_new_sender(None)
        if not self._context:
            raise OSError("libei sender unavailable")

    def connect(self, bus, path, gio):
        glib, lib = self._glib, self._lib
        lib.ei_configure_name(self._context, b"Chimera Remote Desktop")
        devices = MUTTER_KEYBOARD | (MUTTER_POINTER if self._pointer else 0)
        options = {"device-types": glib.Variant("u", devices)}
        response, descriptors = bus.call_with_unix_fd_list_sync(
            "org.gnome.Mutter.RemoteDesktop", path, "org.gnome.Mutter.RemoteDesktop.Session",
            "ConnectToEIS", glib.Variant("(a{sv})", (options,)), None,
            gio.DBusCallFlags.NONE, 300, None, None,
        )
        # Gio returns a duplicate. The libei backend takes ownership of it.
        fd = descriptors.get(response.unpack()[0])
        if fd < 0 or lib.ei_setup_backend_fd(self._context, fd) < 0:
            raise OSError("libei setup failed")
        poll_fd = lib.ei_get_fd(self._context)
        if poll_fd < 0:
            raise OSError("libei event source unavailable")
        mask = glib.IOCondition
        with self._lock:
            self._watch = glib.io_add_watch(
                poll_fd, glib.PRIORITY_DEFAULT, mask.IN | mask.HUP | mask.ERR | mask.NVAL,
                self._dispatch,
            )

    def _dispatch(self, source, condition):
        with self._lock:
            if not self._context:
                return False
            mask = self._glib.IOCondition
            if condition & (mask.HUP | mask.ERR | mask.NVAL):
                self._watch = None
                return False
            lib = self._lib
            lib.ei_dispatch(self._context)
            while event := lib.ei_get_event(self._context):
                try:
                    kind = lib.ei_event_get_type(event)
                    if kind == EI_DISCONNECT:
                        self._watch = None
                        return False
                    if kind == EI_SEAT_ADDED:
                        seat = lib.ei_event_get_seat(event)
                        if not seat:
                            continue
                        caps = []
                        if lib.ei_seat_has_capability(seat, EI_KEYBOARD):
                            caps.append(EI_KEYBOARD)
                        if self._pointer and lib.ei_seat_has_capability(seat, EI_POINTER):
                            caps.append(EI_POINTER)
                            caps.extend(cap for cap in (EI_SCROLL, EI_BUTTON)
                                        if lib.ei_seat_has_capability(seat, cap))
                        if caps:
                            lib.ei_seat_bind_capabilities(seat, *map(ctypes.c_int, caps), None)
                finally:
                    lib.ei_event_unref(event)
            return True

    def close(self):
        with self._lock:
            if self._watch:
                self._glib.source_remove(self._watch)
                self._watch = None
            if self._context:
                self._lib.ei_unref(self._context)
                self._context = None


def attach_keyboard(bus, path, gio, glib, *, pointer=False):
    """Best-effort acceleration for compositors exposing ConnectToEIS."""
    if not path or os.getenv("CHIMERA_EIS_KEYBOARD") == "0":
        return None
    seat = None
    try:
        seat = KeyboardSeat(
            _bindings(), glib, pointer=pointer and os.getenv("CHIMERA_EIS_POINTER") != "0",
        )
        seat.connect(bus, path, gio)
        return seat
    except (AttributeError, OSError, TypeError, ValueError, glib.Error):
        if seat is not None:
            seat.close()
        return None
