"""Opt-in checks for the offline fixed-string IME on the disposable Android emulator."""

from __future__ import annotations

from contextlib import contextmanager
import math
import re
import time

from .build_remote_android import TEST_IME


@contextmanager
def test_keyboard(device):
    """Use the installed fixture only while the Lab activity is running."""
    device.foreground()

    def current():
        return device.command("shell", "settings", "get", "secure", "default_input_method")

    def methods(*flags):
        return device.command("shell", "ime", "list", "-s", *flags).splitlines()

    before = current()
    enabled = methods()
    # Only pass a validated identifier to Android's shell for restoration.
    if (not re.fullmatch(r"[a-zA-Z0-9_.]+/[a-zA-Z0-9_.]+", before) or before not in enabled
            or TEST_IME in enabled or TEST_IME not in methods("-a")):
        raise ValueError("need the disabled offline keyboard and an active default IME")
    try:
        device.command("shell", "ime", "enable", TEST_IME)
        device.command("shell", "ime", "set", TEST_IME)
        if current() != TEST_IME:
            raise RuntimeError("test IME was not selected")
        yield
    finally:
        try:
            device.command("shell", "ime", "set", before)
        finally:
            device.command("shell", "ime", "disable", TEST_IME)
        if current() != before or set(methods()) != set(enabled):
            raise RuntimeError("failed to restore emulator input methods")


def keyboard_bounds(view, typing):
    """Reject hidden input fields and incorrect visual-viewport sizing."""
    before, after = view["state"], typing["state"]
    screen_width, screen_height = view["width"], view["height"]
    limit = typing["viewport"][1]
    if (not typing["keyboardFocus"] or typing["width"] != screen_width
            or typing["viewport"][2] != 1 or typing["dpr"] != view["dpr"]
            or not 100 <= limit <= screen_height - 100
            or abs(typing["height"] - limit) > 1):
        raise ValueError("keyboard must resize the Android test WebView")
    for name in ("tvKeyInp", "btnTvDrawerClose"):
        target = typing["controls"].get(name)
        if not target or not target[4]:
            raise ValueError("unreachable typing control")
        x, y, w, h = target[:4]
        if not (0 <= x < x+w <= screen_width+1 and 0 <= y < y+h <= limit+1
                and min(w, h) >= 30):
            raise ValueError("keyboard obstructs typing controls")
    if not (0 <= after["top"] <= after["top"] + after["height"]
            <= typing["controls"]["tvKeyInp"][1] + 1
            and 0 <= after["cursor"][0] <= after["width"]
            and 0 <= after["cursor"][1] <= after["height"]):
        raise ValueError("typing target under drawer")

    def image_width(state):
        return min(state["width"], state["height"] * 1366 / 768) * state["scale"]

    if image_width(after) < image_width(before) - 2:
        raise ValueError("text shrank while opening the keyboard")
    return {"height_css": round(screen_height - limit, 2),
            "image_before_css": round(image_width(before), 2),
            "image_during_css": round(image_width(after), 2),
            "zoom": after["scale"]}


def keyboard_action(row, index):
    expected = (None, None, "commit", "suffix", "backspace")[index]
    if row["key_actions"] != ([expected] if expected else []):
        raise ValueError("partial, missing or duplicate mobile text")
    response = row["response"]
    ime_events = [r for r in response if r[1].startswith("composition") or r[1] == "input"]
    names = [r[1] for r in ime_events]
    # WebView 110 on Android 15 emits isTrusted=false for compositionend
    # after a trusted composing input. Require the trusted editor change,
    # and permit only that exact terminal event in the commit sequence.
    if names.count("input") != 1 or any(
            r[2] is not True and not (
                index == 2 and r is ime_events[-1] and r[1] == "compositionend"
                and names == ["compositionupdate", "input", "compositionend"]
                and ime_events[1][3] is True
            ) for r in ime_events):
        raise ValueError("expected trusted Android input")
    required = ("compositionstart", "compositionupdate", "compositionend", "input", "input")[index]
    if required not in names:
        raise ValueError("missing IME event " + required)
    sent = [r[0] for r in response if r[1] == "keyboard"]
    received = [r for r in response if r[1] == "receive"]
    drawn = [r for r in response if r[1] == "ack"]
    if not len(sent) == len(received) == len(drawn) == int(expected is not None):
        raise ValueError("each committed edit needs its own echo")
    if not expected:
        return {"action": "composing", "events": names}
    first = next(r[0] for r in ime_events if r[1] == required)
    if not (0 <= first <= sent[0] <= received[0][0] <= drawn[0][0]
            and received[0][2] == drawn[0][2] == row["frame"] and math.isfinite(drawn[0][0])):
        raise ValueError("mobile keyboard echo out of order")
    return {"action": expected, "events": names,
            "event_trust": [r[2] for r in ime_events],
            "edit_to_ack_ms": round(drawn[0][0] - first, 3)}


def tap_test_key(device, original, typing, index):
    """Aim at the middle of one of the five equal-width offline test keys."""
    device.foreground()
    if (device.command("shell", "settings", "get", "secure", "default_input_method") != TEST_IME
            or index not in range(5)):
        raise RuntimeError("wrong input method or test key")
    # Check the OS keyboard surface independently. A shrunken web page
    # alone does not prove that a keyboard is there to receive the tap.
    window = device.command("shell", "dumpsys", "window")
    rect = re.search(r"type=ime frame=\[0,(\d+)\]\[(\d+),(\d+)\] visible=true", window)
    if not rect:
        raise RuntimeError("cannot identify visible IME insets")
    top, width, height = map(int, rect.groups())
    if any(abs(css * original["dpr"] - physical) > 4 for css, physical in (
            (typing["height"], top), (original["width"], width), (original["height"], height))):
        raise ValueError("keyboard inset differs from the WebView")
    device.tap(original, original["width"] * (index + .5)/5,
               (original["height"] + typing["height"])/2)


def check_typing(device, view, typing, sample):
    result = keyboard_bounds(view, typing)
    actions = []
    for index in range(5):
        tap_test_key(device, view, typing, index)
        time.sleep(.25)
        row = sample("ime", key_index=index)
        if not row["keyboardFocus"]:
            raise ValueError("keyboard lost focus")
        actions.append(keyboard_action(row, index))
    result["actions"] = actions
    return result
