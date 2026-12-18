"""Cairo source images shared by GTK and offline motion-quality checks.

This module has no access to a screen, input devices or network. Use the
same Cairo renderer and fonts on both sides. Verify reference hashes before
making cross-platform pixel comparisons.
"""
from __future__ import annotations

import math

WIDTH, HEIGHT = 1366, 768


def make_surfaces(*, text=True):
    """Prepare immutable source images once per guest or offline replay."""
    import cairo

    width, height = WIDTH, HEIGHT
    page = None
    if text:
        page = cairo.ImageSurface(cairo.FORMAT_RGB24, width, 4096)
        ctx = cairo.Context(page)
        ctx.set_source_rgb(.06, .09, .15)
        ctx.paint()
        ctx.select_font_face("DejaVu Sans Mono", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        ctx.set_font_size(15)
        for i in range(177):
            y = i * 23 + 17
            ctx.set_source_rgb(.46, .55, .7)
            ctx.move_to(12, y)
            ctx.show_text(f"{i:4}")
            ctx.set_source_rgb(.58, .87, 1)
            ctx.move_to(67, y)
            ctx.show_text(f"values[{i:03}] = process_window(stream, sequence={i * 439 % 197:3})")
            ctx.set_source_rgb(.75, .81, .86)
            ctx.move_to(686, y)
            ctx.show_text(f"def aggregate_{i:03}(batch, stride={i % 7 + 1}):   # verified samples")
            ctx.set_source_rgb(.11, .4, .36)
            ctx.rectangle(1160, y - 12, 15 + ((37 * i) % 174), 11)
            ctx.fill()
    video = cairo.ImageSurface(cairo.FORMAT_RGB24, width * 2, height)
    ctx = cairo.Context(video)
    gradient = cairo.LinearGradient(0, 0, 0, height)
    gradient.add_color_stop_rgb(0, .06, .17, .52)
    gradient.add_color_stop_rgb(1, .22, .62, .5)
    ctx.set_source(gradient)
    ctx.paint()
    for k in range(2):
        for i in range(76):
            x = i * 127 % width + k * width
            y = (i * 349) % height
            ctx.set_source_rgba(i % 9 / 8, .24 + i % 6 / 10, 1 - i % 6 / 8, .73)
            ctx.arc(x, y, 6 + (i * 61) % 75, 0, 2 * math.pi)
            ctx.fill()
    return page, video


def paint(cr, surfaces, mode, sequence):
    """Draw the entire update, including two complementary marker rows."""
    import cairo

    width, height = WIDTH, HEIGHT
    if type(mode) is not int or not 0 <= mode <= 4 or type(sequence) is not int or not 0 <= sequence < 1024:
        raise ValueError("invalid desktop marker")
    page, video = surfaces
    if mode < 3 and page is None:
        raise ValueError("missing text surface")
    if mode in (3, 4):
        if mode == 4:
            cr.save()
            cr.translate(width / 2, height / 2)
            cr.rotate(sequence * .014)
            factor = 1.15 + .19 * math.sin(sequence * .051)
            cr.scale(factor, factor)
            cr.set_source_surface(video, -width, -height / 2)
            cr.get_source().set_extend(cairo.EXTEND_REFLECT)
            cr.get_source().set_filter(cairo.FILTER_BILINEAR)
            cr.paint()
            cr.restore()
        else:
            cr.set_source_surface(video, -(sequence * 12 % width), 0)
            cr.paint()
        cr.set_source_rgba(.99, .95, .66, .92)
        cr.arc(width / 2 + math.cos(sequence * .084) * 238,
               height / 2 + math.sin(sequence * .066) * 220, 46, 0, 2 * math.pi)
        cr.fill()
    elif mode == 2:
        for side, offset in enumerate((sequence * 9 % 3000, 3000 - sequence * 13 % 3000)):
            cr.save()
            cr.rectangle(side * 683, 0, 683, height)
            cr.clip()
            cr.set_source_surface(page, 0, -offset)
            cr.paint()
            cr.restore()
    else:
        cr.set_source_surface(page, 0, -(sequence * 11 % 3090) if mode else 0)
        cr.paint()

    if mode == 0:
        cr.set_source_rgb(.04, .06, .1)
        cr.rectangle(12, 99, 490, 28)
        cr.fill()
        cr.set_source_rgb(.95, .9, .84)
        cr.select_font_face("DejaVu Sans Mono", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(17)
        cr.move_to(22, 118)
        cr.show_text("Input  " + "a" * (sequence % 37) + "|")
    # 16 two-tone squares, sampled at (40 + 16*i, 40) and (40 + 16*i, 56).
    # The four-bit preamble and inverse row reject paint tearing.
    code = (0xA << 12) | (mode << 10) | sequence
    for pos in range(16):
        for row in range(2):
            value = .97 if ((code >> pos) & 1) ^ row else .035
            cr.set_source_rgb(value, value, value)
            cr.rectangle(32 + pos * 16, 32 + row * 16, 16, 16)
            cr.fill()
    return code


def reference(surfaces, mode, sequence):
    """Render one packed Cairo RGB24 image without requiring GTK."""
    import cairo

    target = cairo.ImageSurface(cairo.FORMAT_RGB24, WIDTH, HEIGHT)
    paint(cairo.Context(target), surfaces, mode, sequence)
    target.flush()
    return target
