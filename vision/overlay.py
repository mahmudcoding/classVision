"""Drawing the live camera view: names on recognised students, "Unknown" on everyone else
(optionally pixelated instead: CLASSVISION_BLUR=1)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

GREEN = (34, 160, 99)
INK = (20, 22, 27)
WHITE = (255, 255, 255)
RED = (225, 54, 54)
ORANGE = (236, 120, 40)
GREY = (150, 155, 165)
BLUE = (47, 111, 228)  # saved automatically, not named yet

_FONTS = ["/System/Library/Fonts/Helvetica.ttc", "/System/Library/Fonts/Supplemental/Arial.ttf",
          "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]


def font(size: int, bold: bool = False):
    for path in _FONTS:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size, index=1 if bold and path.endswith(".ttc") else 0)
            except OSError:
                continue
    return ImageFont.load_default()


@dataclass
class Hud:
    title: str = "Camera preview"
    live_elapsed: str | None = None  # e.g. "03:12 / 05:00" while a lecture runs
    checking: bool = False  # flash "SEAT CHECK"
    faces: int = 0
    recognised: int = 0
    fps: float = 0.0
    message: str | None = None  # shown in the middle, e.g. when the camera is not available


def pixelate(img: np.ndarray, box: tuple[int, int, int, int], blocks: int = 7) -> None:
    x1, y1, x2, y2 = box
    roi = img[y1:y2, x1:x2]
    if roi.size == 0:
        return
    small = cv2.resize(roi, (blocks, max(1, round(blocks * roi.shape[0] / roi.shape[1]))), interpolation=cv2.INTER_AREA)
    img[y1:y2, x1:x2] = cv2.resize(small, (roi.shape[1], roi.shape[0]), interpolation=cv2.INTER_NEAREST)


class Overlay:
    def __init__(self, blur_unknown: bool = False):
        self.blur_unknown = blur_unknown
        self.f_label = font(22, bold=True)
        self.f_hud = font(20, bold=True)
        self.f_small = font(16)
        self.f_msg = font(26, bold=True)

    def draw(self, frame: np.ndarray, faces: list[tuple[np.ndarray, str | None]], hud: Hud,
             enrolling: np.ndarray | None = None) -> np.ndarray:
        """faces: (box in this frame's pixels, name or None for someone not recognised[, unnamed]).

        `enrolling` is the box of the person being enrolled right now.
        """
        img = frame.copy()
        h, w = img.shape[:2]
        for box, name, *_ in faces if self.blur_unknown else []:
            if name is None and not (enrolling is not None and np.array_equal(box, enrolling)):
                x1, y1, x2, y2 = box
                mx, my = (x2 - x1) * 0.15, (y2 - y1) * 0.15
                pixelate(img, (int(max(0, x1 - mx)), int(max(0, y1 - my)), int(min(w, x2 + mx)), int(min(h, y2 + my))))

        pil = Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
        d = ImageDraw.Draw(pil)
        placed: list[tuple[float, float, float, float]] = []
        for box, name, *extra in sorted(faces, key=lambda f: -(f[0][2] - f[0][0])):  # big (near) faces first
            x1, y1, x2, y2 = [float(v) for v in box]
            color = BLUE if extra and extra[0] else GREEN
            if enrolling is not None and np.array_equal(box, enrolling):
                name, color = "Hold still, look at the camera", ORANGE
            elif name is None:
                if self.blur_unknown:
                    d.rectangle([x1, y1, x2, y2], outline=GREY, width=1)
                    continue
                name, color = "Unknown", GREY
            d.rectangle([x1, y1, x2, y2], outline=color, width=2 if color == GREY else 3)
            tw = d.textlength(name, font=self.f_label)
            for ly in (y1 - 34, y2 + 4):  # above the face, else below
                rect = (x1, ly, x1 + tw + 16, ly + 30)
                if ly >= 46 and rect[3] <= h and not any(_overlap(rect, r) for r in placed):
                    placed.append(rect)
                    d.rounded_rectangle(rect, radius=6, fill=color)
                    d.text((x1 + 8, ly + 3), name, font=self.f_label, fill=WHITE)
                    break

        d.rectangle([0, 0, w, 44], fill=INK)
        d.text((14, 10), f"ClassVision  ·  {hud.title}", font=self.f_hud, fill=WHITE)
        right = w - 14
        clock = datetime.now().strftime("%H:%M:%S")
        cw = d.textlength(clock, font=self.f_hud)
        d.text((right - cw, 10), clock, font=self.f_hud, fill=WHITE)
        right -= cw + 16
        for text, color, show in ((f"LIVE  {hud.live_elapsed}", RED, hud.live_elapsed), ("SEAT CHECK", ORANGE, hud.checking)):
            if not show:
                continue
            tw = d.textlength(text, font=self.f_small)
            d.rounded_rectangle([right - tw - 20, 9, right, 35], radius=13, fill=color)
            d.text((right - tw - 10, 13), text, font=self.f_small, fill=WHITE)
            right -= tw + 30

        info = f"{hud.faces} face{'s' if hud.faces != 1 else ''}  ·  {hud.recognised} recognised  ·  {hud.fps:.0f} fps"
        tw = d.textlength(info, font=self.f_small)
        d.rectangle([0, h - 30, tw + 24, h], fill=INK)
        d.text((12, h - 25), info, font=self.f_small, fill=WHITE)
        if hud.message:
            mw = d.textlength(hud.message, font=self.f_msg)
            d.text(((w - mw) / 2, h / 2 - 16), hud.message, font=self.f_msg, fill=WHITE)
        return cv2.cvtColor(np.asarray(pil), cv2.COLOR_RGB2BGR)


def _overlap(a, b) -> bool:
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])
