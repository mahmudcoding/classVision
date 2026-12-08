"""Draws the ClassVision app icon (a face inside green detection brackets) as a macOS .iconset folder.

    python make_icon.py build/AppIcon.iconset && iconutil -c icns build/AppIcon.iconset
"""

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

S = 1024
MARGIN, RADIUS = 100, 185  # the macOS icon grid: an 824 px rounded square on a 1024 px canvas
GREEN = (34, 160, 99, 255)
LIGHT = (233, 236, 241, 255)


def icon() -> Image.Image:
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    box = (MARGIN, MARGIN, S - MARGIN, S - MARGIN)

    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle((MARGIN, MARGIN + 14, S - MARGIN, S - MARGIN + 14), radius=RADIUS, fill=(0, 0, 0, 110))
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(20)))

    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle(box, radius=RADIUS, fill=255)

    layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    top, bottom = (56, 61, 73), (19, 21, 26)
    for y in range(S):
        t = y / (S - 1)
        d.line([(0, y), (S, y)], fill=tuple(round(a + (b - a) * t) for a, b in zip(top, bottom)) + (255,))
    cx = S // 2
    d.ellipse((cx - 118, 318, cx + 118, 572), fill=LIGHT)  # head
    d.ellipse((cx - 250, 640, cx + 250, 1060), fill=LIGHT)  # shoulders (cut off by the rounded square)
    x1, y1, x2, y2, arm, w = cx - 196, 262, cx + 196, 628, 96, 30  # detection brackets around the head
    for x, y, dx, dy in ((x1, y1, 1, 1), (x2, y1, -1, 1), (x1, y2, 1, -1), (x2, y2, -1, -1)):
        d.rectangle(sorted([x, x + dx * arm]) and (min(x, x + dx * arm), min(y, y + dy * w), max(x, x + dx * arm), max(y, y + dy * w)), fill=GREEN)
        d.rectangle((min(x, x + dx * w), min(y, y + dy * arm), max(x, x + dx * w), max(y, y + dy * arm)), fill=GREEN)
    d.ellipse((S - MARGIN - 150, MARGIN + 70, S - MARGIN - 70, MARGIN + 150), fill=GREEN)  # "live" dot

    img.paste(layer, (0, 0), mask)
    return img


def main() -> None:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "AppIcon.iconset")
    out.mkdir(parents=True, exist_ok=True)
    base = icon()
    for size in (16, 32, 128, 256, 512):
        base.resize((size, size), Image.LANCZOS).save(out / f"icon_{size}x{size}.png")
        base.resize((size * 2, size * 2), Image.LANCZOS).save(out / f"icon_{size}x{size}@2x.png")
    base.save(out.parent / "icon_preview.png")
    print(f"icon written to {out}")


if __name__ == "__main__":
    main()
