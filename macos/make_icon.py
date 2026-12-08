"""Draws the ClassVision app icon as a macOS .iconset folder: the dashboard's logo (a face in a
camera viewfinder) on a graphite rounded square.

    python make_icon.py build/AppIcon.iconset && iconutil -c icns build/AppIcon.iconset

Everything is drawn 4 times larger and scaled down, so all edges are smooth. The smallest sizes
get thicker lines so the mark still reads in Finder lists.
"""

import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

S = 1024  # the macOS icon grid: an 824 px rounded square centred on a 1024 px canvas
K = 4  # supersampling
HALF = 412  # half the rounded square's side
TOP, BOTTOM = (60, 64, 74), (22, 24, 29)  # background gradient
FRAME = (246, 247, 249)  # viewfinder corners
FACE = (48, 201, 122)  # eyes and smile, the green of a recognised face
LINE = 40  # line width
BOX, ARM, BEND = (292, 732), 116, 58  # viewfinder square, length of each corner, its rounding
EYES, EYE = ((438, 440), (586, 440)), 54  # eye centres and size
SMILE = (512, 487, 123, 37, 143)  # centre x, y, radius, from and to angle (degrees, clockwise from 3 o'clock)


def squircle(size: int, half: float, n: float = 5.0) -> Image.Image:
    """Mask of the macOS icon shape: a superellipse, a square with continuous rounded corners."""
    r = (np.abs(np.arange(size, dtype=np.float32) - (size - 1) / 2) / half) ** n
    return Image.fromarray(((r[None, :] + r[:, None]) <= 1.0).astype(np.uint8) * 255, "L")


def stroke(d: ImageDraw.ImageDraw, points: list[tuple[float, float]], width: float, color) -> None:
    """A line through `points` with round ends and joins, drawn as a dense run of discs."""
    r = width / 2
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        steps = max(1, int(np.hypot(x2 - x1, y2 - y1)))
        for t in np.linspace(0, 1, steps + 1):
            x, y = x1 + (x2 - x1) * t, y1 + (y2 - y1) * t
            d.ellipse((x - r, y - r, x + r, y + r), fill=color)


def arc(cx: float, cy: float, radius: float, start: float, end: float, n: int = 48) -> list[tuple[float, float]]:
    a = np.radians(np.linspace(start, end, n))
    return list(zip(cx + radius * np.cos(a), cy + radius * np.sin(a)))


def icon(weight: float = 1.0, shadow: bool = True) -> Image.Image:
    """The icon at 1024 px. weight > 1 thickens the lines; small sizes look cleaner without the shadow."""
    s, q = S * K, lambda v: v * K
    shape = squircle(s, q(HALF))
    out = Image.new("RGBA", (s, s), (0, 0, 0, 0))

    if shadow:  # soft shadow under the rounded square
        below = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        below.paste((0, 0, 0, 80), (0, q(12)), shape)
        out.alpha_composite(below.filter(ImageFilter.GaussianBlur(q(16))))

    t = np.linspace(0, 1, s, dtype=np.float32)[:, None]
    column = np.array(TOP, np.float32) * (1 - t) + np.array(BOTTOM, np.float32) * t
    background = Image.fromarray(column.astype(np.uint8)[:, None, :]).resize((s, s)).convert("RGBA")
    glow = np.clip(1 - t / 0.5, 0, 1) * 14  # a faint light on the upper half
    background.alpha_composite(Image.fromarray(np.dstack([np.full((s, 1), 255, np.uint8)] * 3 + [glow.astype(np.uint8)])).resize((s, s)))
    out.paste(background, (0, 0), shape)

    glyph = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(glyph)
    w = q(LINE * weight)
    lo, hi = BOX
    for sx, sy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):  # the four viewfinder corners
        x0, y0 = (lo if sx > 0 else hi), (lo if sy > 0 else hi)
        cx, cy = x0 + sx * BEND, y0 + sy * BEND
        start = {(1, 1): 180, (-1, 1): 270, (1, -1): 90, (-1, -1): 0}[(sx, sy)]
        bend = arc(cx, cy, BEND, start, start + 90)
        if (sx, sy) in ((-1, 1), (1, -1)):
            bend.reverse()  # every corner runs from its vertical arm to its horizontal arm
        path = [(x0, y0 + sy * ARM)] + bend + [(x0 + sx * ARM, y0)]
        stroke(d, [(q(x), q(y)) for x, y in path], w, FRAME)
    eye = q(EYE * (1 + (weight - 1) * 0.6)) / 2
    for x, y in EYES:
        d.ellipse((q(x) - eye, q(y) - eye, q(x) + eye, q(y) + eye), fill=FACE)
    cx, cy, radius, a, b = SMILE
    stroke(d, [(q(x), q(y)) for x, y in arc(cx, cy, radius, a, b)], w, FACE)

    lift = Image.new("RGBA", (s, s), (0, 0, 0, 0))  # the mark sits slightly above the surface
    lift.paste((0, 0, 0, 90), (0, q(6)), glyph.getchannel("A"))
    out.alpha_composite(lift.filter(ImageFilter.GaussianBlur(q(8))))
    out.alpha_composite(glyph)
    return out.resize((S, S), Image.BOX)


def main() -> None:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "AppIcon.iconset")
    out.mkdir(parents=True, exist_ok=True)
    started = time.time()
    masters = {}
    for weight in (1.0, 1.25, 1.6):
        masters[weight] = icon(weight, shadow=weight < 1.5)
        print(f"  drawn at line weight {weight} ({time.time() - started:.1f} s)", flush=True)
    for size in (16, 32, 128, 256, 512):  # the sizes macOS asks for, each also at 2x
        for scale, suffix in ((1, ""), (2, "@2x")):
            px = size * scale
            weight = 1.6 if px <= 32 else 1.25 if px <= 64 else 1.0
            masters[weight].resize((px, px), Image.LANCZOS).save(out / f"icon_{size}x{size}{suffix}.png")
    masters[1.0].save(out.parent / "icon_preview.png")
    print(f"icon written to {out} ({time.time() - started:.1f} s)")


if __name__ == "__main__":
    main()
