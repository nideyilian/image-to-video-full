import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
import urllib.request


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication

from src.gui_qt.remote_service import RemoteServiceDock, RemoteVideoServiceController


class RemoteServiceGuiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_controller_serves_health_and_stops(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            controller = RemoteVideoServiceController()
            self.assertTrue(controller.start(
                "127.0.0.1", 0, "test-token", Path(temp_dir), max_workers=1
            ))
            port = controller.server.server_port
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=3) as response:
                self.assertEqual(200, response.status)
            controller.stop()
            self.assertFalse(controller.running)

    def test_dock_loads_remote_workstation_settings(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "img2video_remote_service.json").write_text(json.dumps({
                "host": "0.0.0.0",
                "port": 18990,
                "token": "saved-token",
                "maxWorkers": 3,
                "autoStart": False,
            }), encoding="utf-8")
            dock = RemoteServiceDock(root)
            self.assertEqual("0.0.0.0", dock.host_edit.text())
            self.assertEqual(18990, dock.port_spin.value())
            self.assertEqual("saved-token", dock.token_edit.text())
            self.assertEqual(3, dock.worker_spin.value())
            self.assertEqual("一键部署并联通", dock.connect_btn.text())
            self.assertFalse(dock.controller.running)
            dock._on_connection_ready("http://frp.example.com:18990")
            self.assertEqual("http://frp.example.com:18990", dock.lingjing_service_url())
            dock.shutdown()

    def test_lingjing_powershell_config_escapes_single_quotes(self):
        escaped = RemoteServiceDock._powershell_literal("safe'; Write-Host bad")
        self.assertEqual("'safe''; Write-Host bad'", escaped)


if __name__ == "__main__":
    unittest.main()
