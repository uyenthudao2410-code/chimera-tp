"""Measure actual GtkScrolledWindow displacement in a private Wayland guest.

The marker names a rendered adjustment reading, not an input step. GTK chooses
the scroll distance and timing. This is separate from the fixed-step latency
fixture in display_pattern, whose marker encodes the input sequence.
"""
from __future__ import annotations

import os
from pathlib import Path
import signal
import time

from .display_scene import HEIGHT, WIDTH


def marker(cr, serial):
    code = 0xA000 | serial
    for i in range(16):
        high = bool((code >> i) & 1)
        for row in (0, 1):
            color = float(high != bool(row))
            cr.set_source_rgb(color, color, color)
            cr.rectangle(32 + 16 * i, 32 + 16 * row, 16, 16)
            cr.fill()


def main():
    if (os.environ.get("WAYLAND_DISPLAY") != "chimera-pair"
            or not os.environ.get("XDG_RUNTIME_DIR", "").startswith("/tmp/ch-pair-")
            or os.environ.get("CHIMERA_MATRIX_TOUCH") != "1"):
        raise SystemExit("The scroll fixture requires an isolated touch display")
    import cairo
    import gi

    try:
        gi.require_foreign("cairo")
    except ImportError:
        cache = Path(__file__).parents[2]
        if cache.name != "chimera-display-bench" or cache.stat().st_uid != os.getuid():
            raise
        gi.__path__.append(str(cache / "cairo/lib/usr/lib/python3/dist-packages/gi"))
        gi.require_foreign("cairo")
    modern = os.environ.get("CHIMERA_MATRIX_GTK", "3") == "4"
    version = "4.0" if modern else "3.0"
    gi.require_version("Gtk", version)
    gi.require_version("Gdk", version)
    from gi.repository import Gdk, GLib, Gtk

    window = Gtk.Window()
    window.set_title("CHIMERA scroll distance")
    window.set_decorated(False)
    window.set_default_size(WIDTH, HEIGHT)
    pane = Gtk.ScrolledWindow()
    pane.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    pane.set_kinetic_scrolling(True)
    # Keep a stable gutter so a scrollbar fade cannot be mistaken for motion.
    pane.set_overlay_scrolling(False)
    content = Gtk.DrawingArea()
    content.set_size_request(1100, 32768)
    view = Gtk.Overlay()
    if modern:
        pane.set_child(content)
        view.set_child(pane)
    else:
        pane.add(content)
        view.add(pane)
    counter = Gtk.DrawingArea()
    counter.set_size_request(300, 78)
    counter.set_halign(Gtk.Align.START)
    counter.set_valign(Gtk.Align.START)
    view.add_overlay(counter)
    if modern:
        counter.set_can_target(False)
        window.set_child(view)
    else:
        view.set_overlay_pass_through(counter, True)
        window.add(view)
    position = pane.get_vadjustment()
    serial = 0
    last = None
    tracing = 0

    def trace(name, *data):
        nonlocal tracing
        if tracing >= 2048:
            return
        tracing += 1
        print("test-travel", name, time.monotonic_ns(), *data, flush=True)

    def draw_content(_widget, cr, *_size):
        _, low, _, high = cr.clip_extents()
        cr.set_source_rgb(.975, .975, .98)
        cr.paint()
        cr.select_font_face("Monospace")
        cr.set_font_size(16)
        for y in range(int(low) // 32 * 32, min(32768, int(high) + 32), 32):
            cr.set_source_rgb(.83, .86, .91)
            cr.rectangle(0, y + 31, WIDTH, 1)
            cr.fill()
            cr.set_source_rgb(.08, .14, .25)
            cr.move_to(24, y + 22)
            cr.show_text(f"{y:05d}   Sample line {y // 32:04d}    Drag, reverse and hold")
        return False

    def draw_counter(_widget, cr, *_size):
        nonlocal last, serial
        offset = round(position.get_value(), 4)
        if offset != last:
            if last is not None:
                serial += 1
            if serial > 4095:
                raise OverflowError("too many scroll samples")
            last = offset
            trace("paint", serial, offset, position.get_page_size(), position.get_upper())
            print("frame", 0, serial, time.monotonic_ns(), flush=True)
        marker(cr, serial)
        return False

    def changed(adjustment):
        trace("adjust", round(adjustment.get_value(), 4))
        counter.queue_draw()

    def record_event(e):
        # Use GdkEvent accessors for the union passed by the global event hook.
        if e.type == Gdk.EventType.SCROLL:
            smooth, dx, dy = e.get_scroll_deltas()
            if smooth:
                trace("axis", round(dx, 5), round(dy, 5), int(e.is_scroll_stop_event()))
            else:
                trace("step", int(e.get_scroll_direction()[-1]))
        elif e.type in (Gdk.EventType.BUTTON_PRESS, Gdk.EventType.BUTTON_RELEASE):
            x, y = e.get_coords()[-2:]
            trace("button", int(e.type), e.get_button()[-1], round(x), round(y))
        elif e.type in (Gdk.EventType.TOUCH_BEGIN, Gdk.EventType.TOUCH_UPDATE,
                        Gdk.EventType.TOUCH_END, Gdk.EventType.TOUCH_CANCEL):
            x, y = e.get_coords()[-2:]
            trace("finger", int(e.type), round(x, 2), round(y, 2))

    def export_reference():
        # Only render the fixture's own widgets, without a screenshot API.
        target = cairo.ImageSurface(cairo.FORMAT_RGB24, WIDTH, HEIGHT)
        window.draw(cairo.Context(target))
        target.write_to_png("end.tmp")
        Path("end.tmp").rename("end.png")
        return False

    def promote():
        window.fullscreen()
        window.present()
        return False

    position.connect("value-changed", changed)
    trace("gtk", Gtk.get_major_version(), Gtk.get_minor_version(), Gtk.get_micro_version())
    # An event filter at GTK's entry sees the original touch stream even
    # when a kinetic gesture captures the contacts before widget bubbling.
    def observe(e, *_args):
        try:
            record_event(e)
        except (AttributeError, IndexError, TypeError, ValueError):
            trace("invalid")
        finally:
            Gtk.main_do_event(e)

    def observe_modern(controller, _raw):
        # GtkEventControllerLegacy's signal uses a pointer parameter. Retrieve
        # the typed GdkEvent during emission instead of trusting that pointer
        # to be converted to a Python Gdk.ScrollEvent by the signal marshaller.
        try:
            event = controller.get_current_event()
            kind = event.get_event_type()
            if kind == Gdk.EventType.SCROLL:
                dx, dy = event.get_deltas()
                trace("axis", round(dx, 5), round(dy, 5), int(event.is_stop()), int(event.get_unit()))
            elif kind in (Gdk.EventType.BUTTON_PRESS, Gdk.EventType.BUTTON_RELEASE):
                trace("button", int(kind), event.get_button())
            elif kind in (Gdk.EventType.TOUCH_BEGIN, Gdk.EventType.TOUCH_UPDATE,
                          Gdk.EventType.TOUCH_END, Gdk.EventType.TOUCH_CANCEL):
                trace("finger", int(kind))
        except (AttributeError, TypeError, ValueError) as exc:
            trace("invalid", int(isinstance(exc, TypeError)), int(isinstance(exc, AttributeError)))
        return False

    def activated(widget, *_args):
        if widget.is_active():
            print("focus", time.monotonic_ns(), flush=True)

    if modern:
        loop = GLib.MainLoop()
        controller = Gtk.EventControllerLegacy.new()
        controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        controller.connect("event", observe_modern)
        window.add_controller(controller)
        content.set_draw_func(draw_content)
        counter.set_draw_func(draw_counter)
        window.connect("notify::is-active", activated)
        window.connect("close-request", lambda *_: loop.quit())
        run, quit_widget = loop.run, loop.quit
    else:
        content.connect("draw", draw_content)
        counter.connect("draw", draw_counter)
        Gdk.event_handler_set(observe, None)
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR1, export_reference)
        window.connect("focus-in-event", lambda *_: print("focus", time.monotonic_ns(), flush=True))
        window.connect("destroy", Gtk.main_quit)
        window.show_all()
        run, quit_widget = Gtk.main, Gtk.main_quit

    promote()
    GLib.timeout_add(800, promote)
    GLib.timeout_add_seconds(125, quit_widget)
    Path("pattern.pid").write_text(str(os.getpid()), encoding="ascii")
    run()


if __name__ == "__main__":
    main()
