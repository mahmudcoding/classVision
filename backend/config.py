"""Settings, overridable with environment variables."""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("CLASSVISION_DATA", ROOT / "data"))
DATABASE_URL = os.environ.get("CLASSVISION_DB", f"sqlite:///{DATA_DIR / 'classvision.db'}")
WEB_DIR = ROOT / "web"

DEFAULT_CAMERA = os.environ.get("CLASSVISION_CAMERA", "0")  # camera number, stream URL or video file
CAMERA_BRIDGE = os.environ.get("CLASSVISION_CAMERA_BRIDGE")  # set by ClassVision.app: its cameras, iPhone included
MATCH_THRESHOLD = float(os.environ.get("CLASSVISION_THRESHOLD", "0.40"))  # cosine similarity to accept a match
BLUR_UNKNOWN = os.environ.get("CLASSVISION_BLUR", "0") == "1"  # pixelate people who are not recognised
DET_SIZE = int(os.environ.get("CLASSVISION_DET_SIZE", "640"))  # detector input; 960 or 1280 finds smaller faces
HOST = os.environ.get("CLASSVISION_HOST", "127.0.0.1")
PORT = int(os.environ.get("CLASSVISION_PORT", "8000"))
