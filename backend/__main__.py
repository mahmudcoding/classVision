"""Start ClassVision:  uv run python -m backend   then open http://127.0.0.1:8000"""

import os
import signal
import threading
import time

import uvicorn

from vision.camera import request_camera_access

from . import config
from .api import create_app
from .service import log


def exit_with_app(app_pid: int) -> None:
    """Started by ClassVision.app: stop when the app is gone, even if it crashed or was force-quit."""

    def watch():
        while os.getppid() == app_pid:
            time.sleep(1)
        log("ClassVision.app is gone; stopping the server")
        os.kill(os.getpid(), signal.SIGTERM)  # clean shutdown first
        time.sleep(5)
        os._exit(0)

    threading.Thread(target=watch, daemon=True, name="app-watch").start()


def main() -> None:
    if os.environ.get("CLASSVISION_APP_PID", "").isdigit():
        exit_with_app(int(os.environ["CLASSVISION_APP_PID"]))
    app = create_app()
    request_camera_access(app.state.live.source, log)
    log(f"ClassVision running on http://{config.HOST}:{config.PORT}  (camera: {app.state.live.source}; Ctrl+C to stop)")
    # live-view streams never end on their own: give them 2 s on shutdown, then close them
    uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="warning", timeout_graceful_shutdown=2)


if __name__ == "__main__":
    main()
