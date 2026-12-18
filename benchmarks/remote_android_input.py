"""Opt-in ADB driver for the local, disposable WebView test instrument only."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import re
import subprocess
import time

from .build_remote_android import ACTIVITY, APP_ID, GESTURE_APP


def emulator_serial(serial: str) -> str:
    """Reject empty selectors, physical USB IDs and LAN devices."""
    match = re.fullmatch(r"(?:emulator-|127\.0\.0\.1:)([1-9]\d{2,4})", serial)
    if not match or not 1024 <= int(match[1]) <= 65535:
        raise ValueError("pass an explicit local emulator serial")
    return serial


def physical(view, x, y):
    width, height = view["width"], view["height"]
    scale = view["dpr"]
    if not (0 < x < width and 0 < y < height and .5 <= scale <= 6
            and view["viewport"][2] == 1):
        raise ValueError("test point outside an unscaled WebView")
    return round(x * scale), round(y * scale)


class Emulator:
    """Only target a foreground, full-screen Lab activity. Never choose the default device."""

    def __init__(self, sdk: Path, serial: str, *, gestures=False):
        self.app = GESTURE_APP if gestures else APP_ID
        self.activity = GESTURE_APP + '/' + APP_ID + '.ChimeraTouchLab' if gestures else ACTIVITY
        self.serial = emulator_serial(serial)
        self.adb = sdk / "platform-tools" / ("adb.exe" if os.name == "nt" else "adb")
        self.started = False

    def command(self, *args, timeout=15):
        cmd = [str(self.adb), "-s", self.serial, *map(str, args)]
        proc = subprocess.run(cmd, timeout=timeout, capture_output=True)
        if proc.returncode:
            raise RuntimeError(f"ADB {args[0]} failed: {proc.stderr.decode('utf-8', 'replace')[:180]}")
        return proc.stdout.decode("utf-8", "replace").strip()

    def verify(self):
        if self.command("get-state") != "device":
            raise ValueError("emulator is not ready")
        if not self.command("shell", "pm", "path", self.app).startswith("package:"):
            raise ValueError("install the local instrument on a disposable emulator first")
        if self.command("shell", "getprop", "sys.boot_completed") != "1":
            raise RuntimeError("Android is not ready")
        version = self.command("shell", "getprop", "ro.build.version.release")
        return {"android": version, "wm_size": self.command("shell", "wm", "size"),
                "wm_density": self.command("shell", "wm", "density")}

    @contextmanager
    def forward_loopback(self, port_number):
        if type(port_number) is not int or not 1024 <= port_number <= 65535:
            raise ValueError("invalid test port")
        port = f"tcp:{port_number}"
        self.command("reverse", "--no-rebind", port, port)
        try:
            yield
        finally:
            self.command("reverse", "--remove", port)

    @contextmanager
    def connect(self, fixture, *, wide=False):
        with self.forward_loopback(fixture.port):
            try:
                self.rotate(fixture, wide=wide)
                fixture.connect()
                yield
            finally:
                if self.started:
                    self.command("shell", "am", "force-stop", self.app)
                    self.started = False

    def rotate(self, fixture, wide):
        result = self.command("shell", "am", "start", "-W", "-n", self.activity,
                              "--ei", "port", fixture.port, "--es", "ticket", fixture.ticket,
                              "--ez", "wide", str(bool(wide)).lower(), timeout=25)
        if "Error:" in result or "Exception" in result:
            raise RuntimeError("Android could not start the WebView instrument")
        self.started = True
        time.sleep(.6)

    def foreground(self):
        if not self.started:
            raise RuntimeError("no test activity")
        focus = self.command("shell", "dumpsys", "window", "windows")
        active = [s for s in focus.splitlines() if "mCurrentFocus=" in s]
        if not active:
            active = [s for s in self.command("shell", "dumpsys", "window").splitlines()
                      if "mCurrentFocus=" in s]
        if len(active) != 1 or self.app + "/" not in active[0]:
            raise RuntimeError("lab is not the sole foreground window, aborting input")

    def gesture(self, fixture, view, name):
        if self.app != GESTURE_APP or name not in (
            "SCROLL_TWO", "SCROLL_THREE", "CANCEL_TWO", "SPREAD", "PINCH", "DRAG"
        ):
            raise ValueError("unsupported fixture gesture")
        self.foreground()
        box = view["state"]
        x, y = physical(view, box["left"] + box["width"]/2, box["top"] + box["height"]/2)
        result = self.command("shell", "am", "start", "-W", "-n", self.activity,
                              "--ei", "port", fixture.port, "--es", "ticket", fixture.ticket,
                              "--es", "gesture", name, "--ei", "cx", x, "--ei", "cy", y, timeout=20)
        if "Error:" in result or "Exception" in result:
            raise RuntimeError("Android could not dispatch the fixed gesture")

    def tap(self, view, x, y):
        self.foreground()
        self.command("shell", "input", "touchscreen", "tap", *physical(view, x, y))

    def tap_control(self, view, name):
        box = view["controls"].get(name)
        if not box or not box[4]:
            raise ValueError("hidden or obstructed control " + name)
        x, y, w, h = box[:4]
        self.tap(view, x + w / 2, y + h / 2)

    def swipe(self, view, start, end, ms):
        if not 120 <= ms <= 1500:
            raise ValueError("gesture duration outside test range")
        self.foreground()
        self.command("shell", "input", "touchscreen", "swipe",
                     *physical(view, *start), *physical(view, *end), ms)
