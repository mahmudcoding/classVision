"""Face models: SCRFD-10G (detector) and ArcFace ResNet-50 (recogniser) from InsightFace's buffalo_l pack.

    uv run python -m vision.models      # download once (~280 MB), keeps only the two files we use

The InsightFace models are licensed for non-commercial research use, which covers this project.
"""

from __future__ import annotations

import sys
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODELS_DIR = ROOT / "models"
PACK_URL = "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip"
DETECTOR = MODELS_DIR / "det_10g.onnx"
RECOGNISER = MODELS_DIR / "w600k_r50.onnx"


def _download(url: str, dest: Path) -> None:
    part = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "classvision-model-download"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(part, "wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        done, started, last_print = 0, time.time(), 0.0
        while chunk := resp.read(1 << 20):
            out.write(chunk)
            done += len(chunk)
            now = time.time()
            if now - last_print >= 2 or (total and done == total):
                last_print = now
                rate = done / max(now - started, 1e-6)
                eta = f", {(total - done) / rate:.0f} s left" if total and rate else ""
                pct = f"{done / total:6.1%} " if total else ""
                print(f"  {pct}{done / 1e6:6.1f} / {total / 1e6:.0f} MB at {rate / 1e6:.1f} MB/s{eta}", flush=True)
    part.rename(dest)


def ensure_models() -> tuple[Path, Path]:
    """Paths of the detector and recogniser, downloading them first if needed."""
    if DETECTOR.exists() and RECOGNISER.exists():
        return DETECTOR, RECOGNISER
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    pack = MODELS_DIR / "buffalo_l.zip"
    if not pack.exists():
        print(f"Downloading face models from {PACK_URL}", flush=True)
        _download(PACK_URL, pack)
    with zipfile.ZipFile(pack) as zf:
        for target in (DETECTOR, RECOGNISER):
            member = next(n for n in zf.namelist() if n.endswith(target.name))
            target.write_bytes(zf.read(member))
            print(f"  extracted {target.name} ({target.stat().st_size / 1e6:.0f} MB)", flush=True)
    pack.unlink()
    return DETECTOR, RECOGNISER


if __name__ == "__main__":
    det, rec = ensure_models()
    print(f"Models ready: {det.name}, {rec.name} in {MODELS_DIR}")
    sys.exit(0)
