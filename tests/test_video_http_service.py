import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import tempfile
import threading
import time
import urllib.request

import cv2
import numpy as np


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from services.video_http_service import VideoHttpServer, VideoJobManager


class AssetHandler(BaseHTTPRequestHandler):
    source = b""
    uploaded = b""

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.source)))
        self.end_headers()
        self.wfile.write(self.source)

    def do_PUT(self):
        type(self).uploaded = self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *_args):
        pass


def test_http_job_downloads_renders_uploads_and_reports_success():
    ok, encoded = cv2.imencode(".png", np.full((90, 160, 3), (50, 180, 240), dtype=np.uint8))
    assert ok
    AssetHandler.source = encoded.tobytes()
    AssetHandler.uploaded = b""
    asset_server = ThreadingHTTPServer(("127.0.0.1", 0), AssetHandler)
    asset_thread = threading.Thread(target=asset_server.serve_forever, daemon=True)
    asset_thread.start()

    with tempfile.TemporaryDirectory() as temp_dir:
        manager = VideoJobManager(Path(temp_dir), max_workers=1)
        service_server = VideoHttpServer(("127.0.0.1", 0), manager, "test-token")
        service_thread = threading.Thread(target=service_server.serve_forever, daemon=True)
        service_thread.start()
        try:
            asset_base = f"http://127.0.0.1:{asset_server.server_port}"
            service_base = f"http://127.0.0.1:{service_server.server_port}"
            payload = {
                "jobId": "test-job-1",
                "sourceKey": "tests/source.png",
                "outputKey": "tests/output.mp4",
                "sourceUrl": asset_base + "/source",
                "outputUrl": asset_base + "/output",
                "renderConfig": {
                    "durationSeconds": 1,
                    "resolution": "160x90",
                    "fps": 24,
                    "quality": "DRAFT",
                    "videoEffect": "SOUL_OUT",
                    "cameraMotion": "STATIC",
                    "codecProfile": "HIGH",
                    "introFadeMs": 0,
                    "outroFadeMs": 0,
                },
            }
            request = urllib.request.Request(
                service_base + "/api/v1/jobs",
                data=json.dumps(payload).encode("utf-8"), method="POST",
                headers={"Content-Type": "application/json", "Authorization": "Bearer test-token"},
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                assert response.status == 202

            deadline = time.time() + 20
            state = None
            while time.time() < deadline:
                status_request = urllib.request.Request(
                    service_base + "/api/v1/jobs/test-job-1",
                    headers={"Authorization": "Bearer test-token"},
                )
                with urllib.request.urlopen(status_request, timeout=5) as response:
                    state = json.loads(response.read().decode("utf-8"))
                if state["status"] in {"SUCCESS", "FAILED"}:
                    break
                time.sleep(0.1)

            assert state is not None
            assert state["status"] == "SUCCESS", state
            assert state["progress"] == 100
            assert state["metadata"]["videoEffect"] == "SOUL_OUT"
            assert AssetHandler.uploaded.startswith(b"\x00\x00\x00")
            assert b"ftyp" in AssetHandler.uploaded[:32]
        finally:
            service_server.shutdown()
            service_server.server_close()
            manager.executor.shutdown(wait=True)
    asset_server.shutdown()
    asset_server.server_close()
