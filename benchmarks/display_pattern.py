"""Deterministic GTK workload in a private Wayland display for desktop comparisons.

Run only inside the isolated compositor started by display_session. A visible
sequence and its inverse give clients a way to reject partial or stale draws.
The keyboard test changes only the document caret area. The scrolling test
moves text, the split test scrolls independent panes and the video test changes
most of a photo-like synthetic pattern. A separate continuous rotation, zoom
and object animation forces genuine full-frame encoding. Never read any file from a user's screen.
"""
from __future__ import annotations

import os
import signal
import time
from pathlib import Path

from .display_scene import HEIGHT, WIDTH, make_surfaces, paint


def main() -> None:
    if os.environ.get("WAYLAND_DISPLAY") != "chimera-pair" or not os.environ.get("XDG_RUNTIME_DIR", "").startswith("/tmp/ch-pair-"):
        raise SystemExit("An isolated benchmark display is required")
    import cairo
    import gi
    try:
        gi.require_foreign("cairo")
    except ImportError:
        # Optional distro binding extracted into the private benchmark cache.
        cache = Path(__file__).parents[2]
        if cache.name != "chimera-display-bench" or cache.stat().st_uid != os.getuid():
            raise
        gi.__path__.append(str(cache / "cairo/lib/usr/lib/python3/dist-packages/gi"))
        gi.require_foreign("cairo")
    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    from gi.repository import Gdk, GLib, Gtk

    width, height = WIDTH, HEIGHT
    surfaces = make_surfaces()
    page = surfaces[0]
    # A stable source crop from text and antialiased edges. It excludes the
    # cursor, shell chrome and the marker, and is sent only after a trial.
    reference = cairo.ImageSurface(cairo.FORMAT_RGB24, 576, 138)
    sample = cairo.Context(reference)
    sample.set_source_surface(page, -20, -160)
    sample.paint()
    reference.write_to_png("reference.png")
    win = Gtk.Window()
    win.set_title("CHIMERA controlled display")
    win.set_default_size(width, height)
    win.set_decorated(False)
    box = Gtk.DrawingArea()
    box.set_can_focus(True)
    win.add(box)
    mode = 0
    sequence = 0
    started = 0.0
    painted = -1
    rate = int(os.environ.get("CHIMERA_MATRIX_HZ", "30"))
    seconds = int(os.environ.get("CHIMERA_MATRIX_SECONDS", "6"))

    def draw(_box, cr):
        nonlocal painted
        code = paint(cr, surfaces, mode, sequence)
        if painted != code:
            painted = code
            print("frame", mode, sequence, time.monotonic_ns(), flush=True)
        return False

    def tick(*_):
        nonlocal sequence
        if not mode:
            return False
        now = int((time.monotonic() - started) * rate)
        current = min(now, rate * seconds)
        if current != sequence:
            sequence = current
            box.queue_draw()
        return now < rate * seconds

    def key(_win, event):
        nonlocal sequence, started, mode
        value = Gdk.keyval_name(event.keyval).lower()
        if value in ("a", "s", "d", "v", "f", "r"):
            print("test-key", value, time.monotonic_ns(), flush=True)
        if value == "a" and mode == 0:
            sequence += 1
            box.queue_draw_area(20, 27, 488, 104)
        elif value in ("s", "d", "v", "f"):
            mode = {"s": 1, "d": 2, "v": 3, "f": 4}[value]
            sequence = 0
            started = time.monotonic()
            box.queue_draw()
            box.add_tick_callback(tick)
        elif value == "r":
            sequence = mode = 0
            box.queue_draw()
        return True

    def promote():
        win.fullscreen()
        win.present()
        box.grab_focus()
        box.queue_draw()
        return False

    def export_reference():
        # Triggered only by our supervisor after it stops the wire counters.
        # Re-render via Cairo so no capture API observes another window.
        target = cairo.ImageSurface(cairo.FORMAT_RGB24, width, height)
        draw(None, cairo.Context(target))
        target.write_to_png("end.tmp")
        Path("end.tmp").rename("end.png")
        return False

    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR1, export_reference)
    box.connect("draw", draw)
    if os.environ.get("CHIMERA_MATRIX_TOUCH") == "1":
        # Visible state changes only in response to an actual GTK event.
        # The marker on the captured image is the sole client-side clock end.
        box.add_events(
            Gdk.EventMask.BUTTON_RELEASE_MASK | Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.SCROLL_MASK | Gdk.EventMask.SMOOTH_SCROLL_MASK,
        )

        def touch(_box, event):
            nonlocal mode, sequence
            if sequence >= 512:
                return True
            if event.type == Gdk.EventType.SCROLL:
                if event.direction != Gdk.ScrollDirection.SMOOTH:
                    return True
                if abs(event.delta_y) < .00001 and abs(event.delta_x) < .00001:
                    return True
                kind = "scroll-down" if event.delta_y > 0 else "scroll-up"
                mode = 1
            elif event.type == Gdk.EventType.BUTTON_RELEASE:
                kind = "release-" + str(event.button)
            else:
                return True
            sequence += 1
            print("test-pointer", kind, sequence, round(event.x), round(event.y),
                  time.monotonic_ns(), flush=True)
            if mode:
                box.queue_draw()
            else:
                box.queue_draw_area(20, 27, 488, 104)
            return True

        box.connect("button-release-event", touch)
        box.connect("scroll-event", touch)
    else:
        win.connect("key-press-event", key)
    win.connect("focus-in-event", lambda *_: print("focus", time.monotonic_ns(), flush=True))
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    promote()
    GLib.timeout_add(800, promote)
    GLib.timeout_add_seconds(300, Gtk.main_quit)
    Path("pattern.pid").write_text(str(os.getpid()), encoding="ascii")
    Gtk.main()


if __name__ == "__main__":
    main()
