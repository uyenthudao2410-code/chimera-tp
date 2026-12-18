"""Mutter seat discovery is permission scoped and emits no synthetic input."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock, call

from chimera_tp.platform import linux_keyboard as keyboard


def setup_eis(monkeypatch):
    lib = Mock()
    lib.ei_new_sender.return_value = 123
    lib.ei_setup_backend_fd.return_value = 0
    lib.ei_get_fd.return_value = 6
    lib.ei_event_get_seat.return_value = 42
    lib.ei_seat_has_capability.return_value = True
    monkeypatch.setattr(keyboard, "_bindings", lambda: lib)
    monkeypatch.delenv("CHIMERA_EIS_KEYBOARD", raising=False)
    glib = SimpleNamespace(
        Variant=lambda sig, arg: (sig, arg), Error=RuntimeError,
        IOCondition=SimpleNamespace(IN=1, HUP=2, ERR=4, NVAL=8),
        PRIORITY_DEFAULT=0, io_add_watch=Mock(return_value=987), source_remove=Mock(),
    )
    gio = SimpleNamespace(DBusCallFlags=SimpleNamespace(NONE=0))
    bus = Mock()
    descriptors = Mock()
    descriptors.get.return_value = 55
    bus.call_with_unix_fd_list_sync.return_value = (SimpleNamespace(unpack=lambda: [0]), descriptors)
    return bus, gio, glib, lib


def test_seat_uses_only_keyboard_and_never_emulates_events(monkeypatch):
    bus, gio, glib, lib = setup_eis(monkeypatch)
    seat = keyboard.attach_keyboard(bus, "/private/test", gio, glib)
    assert seat
    args = bus.call_with_unix_fd_list_sync.call_args.args
    assert args[1] == "/private/test" and args[3] == "ConnectToEIS"
    assert args[4] == ("(a{sv})", ({"device-types": ("u", 1)},))
    assert args[7] <= 300
    lib.ei_setup_backend_fd.assert_called_once_with(123, 55)
    lib.ei_get_event.side_effect = [15, 16, 17, None]
    lib.ei_event_get_type.side_effect = [1, keyboard.EI_SEAT_ADDED, 5]
    assert seat._dispatch(None, 1)
    assert lib.ei_event_unref.call_args_list == [call(15), call(16), call(17)]
    lib.ei_seat_has_capability.assert_called_once_with(42, 4)
    bound = lib.ei_seat_bind_capabilities.call_args.args
    assert bound[0] == 42 and bound[1].value == 4 and bound[2] is None
    assert not any("emulat" in str(c) or "keyboard_key" in str(c) for c in lib.mock_calls)
    seat.close()
    seat.close()
    assert seat._dispatch(None, 1) is False
    lib.ei_unref.assert_called_once_with(123)
    glib.source_remove.assert_called_once_with(987)


def test_absent_keyboard_or_disconnect_keeps_ordinary_input(monkeypatch):
    bus, gio, glib, lib = setup_eis(monkeypatch)
    lib.ei_seat_has_capability.return_value = False
    seat = keyboard.attach_keyboard(bus, "/private/test", gio, glib)
    lib.ei_get_event.side_effect = [19, 20]
    lib.ei_event_get_type.side_effect = [keyboard.EI_SEAT_ADDED, keyboard.EI_DISCONNECT]
    assert seat._dispatch(None, 1) is False
    lib.ei_seat_bind_capabilities.assert_not_called()
    seat.close()
    glib.source_remove.assert_not_called()
    lib.ei_unref.assert_called_once_with(123)


def test_mutter_without_eis_falls_back_and_can_disable(monkeypatch):
    bus, gio, glib, lib = setup_eis(monkeypatch)
    bus.call_with_unix_fd_list_sync.side_effect = RuntimeError("unknown method")
    assert keyboard.attach_keyboard(bus, "/guest", gio, glib) is None
    lib.ei_unref.assert_called_once_with(123)
    glib.io_add_watch.assert_not_called()
    monkeypatch.setenv("CHIMERA_EIS_KEYBOARD", "0")
    assert keyboard.attach_keyboard(bus, "/guest", gio, glib) is None
    lib.ei_new_sender.assert_called_once()


def test_interactive_seat_announces_only_supported_devices_without_moving(monkeypatch):
    bus, gio, glib, lib = setup_eis(monkeypatch)
    monkeypatch.delenv("CHIMERA_EIS_POINTER", raising=False)
    seat = keyboard.attach_keyboard(bus, "/private/test", gio, glib, pointer=True)
    assert seat
    assert bus.call_with_unix_fd_list_sync.call_args.args[4] == (
        "(a{sv})", ({"device-types": ("u", 3)},),
    )
    lib.ei_get_event.side_effect = [15, None]
    lib.ei_event_get_type.return_value = keyboard.EI_SEAT_ADDED
    assert seat._dispatch(None, 1)
    bound = lib.ei_seat_bind_capabilities.call_args.args
    assert bound[0] == 42 and bound[-1] is None
    assert {c.value for c in bound[1:-1]} == {4, 1, 16, 32}
    assert not any(
        token in str(event)
        for event in lib.mock_calls for token in ("emulat", "pointer_motion", "button_button", "keyboard_key")
    )
    seat.close()


def test_absent_pointer_or_opt_out_keeps_keyboard(monkeypatch):
    for opt_out in (False, True):
        bus, gio, glib, lib = setup_eis(monkeypatch)
        monkeypatch.setenv("CHIMERA_EIS_POINTER", "0" if opt_out else "1")
        lib.ei_seat_has_capability.side_effect = lambda _, token: token != 1
        seat = keyboard.attach_keyboard(bus, "/private/test", gio, glib, pointer=True)
        types = bus.call_with_unix_fd_list_sync.call_args.args[4][1][0]["device-types"]
        assert types == ("u", 1 if opt_out else 3)
        lib.ei_get_event.side_effect = [15, None]
        lib.ei_event_get_type.return_value = keyboard.EI_SEAT_ADDED
        assert seat._dispatch(None, 1)
        bound = lib.ei_seat_bind_capabilities.call_args.args
        assert len(bound) == 3 and bound[1].value == 4
        seat.close()
