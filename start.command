#!/bin/zsh
# Double-click to start ClassVision. The first time, macOS asks whether Terminal may use the camera: click Allow.
cd "$(dirname "$0")"
( for i in {1..120}; do curl -sf http://127.0.0.1:8000/api/health >/dev/null && open "http://127.0.0.1:8000" && break; sleep 1; done ) &
if command -v uv >/dev/null; then exec uv run python -m backend; else exec .venv/bin/python -m backend; fi
