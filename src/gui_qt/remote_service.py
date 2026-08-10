#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""Qt integration for running and debugging the LingJing HTTP render service."""

from __future__ import annotations

import json
import os
import secrets
import socket
import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QTimer, Signal, Qt
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDockWidget,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.services.video_http_service import VideoHttpServer, VideoJobManager
from src.services.frp_manager import FrpManager
from src.gui_qt.connect_wizard import FrpConnectionDialog


class RemoteVideoServiceController(QObject):
    service_state_changed = Signal(bool, str)
    job_changed = Signal(dict)
    log_received = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.server: VideoHttpServer | None = None
        self.manager: VideoJobManager | None = None
        self.thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive() and self.server)

    def start(self, host: str, port: int, token: str, data_root: Path,
              max_workers: int = 2, ffmpeg_path: str = "ffmpeg") -> bool:
        if self.running:
            return True
        host = str(host or "").strip()
        token = str(token or "").strip()
        if host not in {"127.0.0.1", "localhost", "::1"} and not token:
            self.service_state_changed.emit(False, "远程监听必须配置 Token")
            return False
        try:
            manager = VideoJobManager(
                root=data_root,
                max_workers=max_workers,
                ffmpeg_path=ffmpeg_path,
                event_callback=self.job_changed.emit,
            )
            server = VideoHttpServer((host, int(port)), manager, token)
        except Exception as exc:
            self.service_state_changed.emit(False, f"启动失败: {exc}")
            self.log_received.emit(f"服务启动失败: {exc}")
            return False

        self.manager = manager
        self.server = server
        self.thread = threading.Thread(
            target=self._serve,
            name="lingjing-http-service",
            daemon=True,
        )
        self.thread.start()
        address = f"http://{host}:{port}"
        self.service_state_changed.emit(True, address)
        self.log_received.emit(f"服务已启动: {address}")
        for job in manager.jobs.values():
            self.job_changed.emit(job.response())
        return True

    def stop(self) -> None:
        server, manager, thread = self.server, self.manager, self.thread
        self.server = None
        self.manager = None
        self.thread = None
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception as exc:
                self.log_received.emit(f"服务停止异常: {exc}")
        if manager is not None:
            manager.shutdown(cancel_running=True, wait=False)
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        self.service_state_changed.emit(False, "服务已停止")
        self.log_received.emit("服务已停止")

    def _serve(self) -> None:
        try:
            assert self.server is not None
            self.server.serve_forever(poll_interval=0.3)
        except Exception as exc:
            self.log_received.emit(f"HTTP 监听异常: {exc}")
            self.service_state_changed.emit(False, f"监听异常: {exc}")


class RemoteServiceDock(QDockWidget):
    def __init__(self, project_dir: Path, parent=None):
        super().__init__("LingJing 远程任务", parent)
        self.project_dir = project_dir.resolve()
        self.config_path = self.project_dir / "img2video_remote_service.json"
        self.controller = RemoteVideoServiceController(self)
        self.frp_manager = FrpManager(self.project_dir)
        self.active_service_url: str | None = None
        self.connect_dialog: FrpConnectionDialog | None = None
        self.rows_by_job_id: dict[str, int] = {}
        self.last_job_state: dict[str, tuple[str, str]] = {}
        self.setObjectName("LingJingRemoteServiceDock")
        self.setAllowedAreas(Qt.BottomDockWidgetArea | Qt.RightDockWidgetArea | Qt.LeftDockWidgetArea)
        self.setMinimumWidth(640)
        self._build_ui()
        self._load_config()
        self.controller.service_state_changed.connect(self._on_service_state)
        self.controller.job_changed.connect(self._on_job_changed)
        self.controller.log_received.connect(self._append_log)
        if self.auto_start_check.isChecked():
            QTimer.singleShot(0, self.start_service)

    def _build_ui(self) -> None:
        root = QWidget()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        controls = QFrame()
        controls.setObjectName("Card")
        control_layout = QHBoxLayout(controls)
        control_layout.setContentsMargins(8, 6, 8, 6)
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        self.host_edit = QLineEdit("0.0.0.0")
        self.host_edit.setToolTip("0.0.0.0 表示允许局域网内的 LingJing 电脑访问")
        form.addRow("监听地址", self.host_edit)
        self.port_spin = QSpinBox()
        self.port_spin.setRange(1024, 65535)
        self.port_spin.setValue(18990)
        form.addRow("端口", self.port_spin)
        control_layout.addLayout(form)

        token_layout = QVBoxLayout()
        self.token_edit = QLineEdit()
        self.token_edit.setEchoMode(QLineEdit.Password)
        self.token_edit.setPlaceholderText("远程访问 Token")
        token_layout.addWidget(self.token_edit)
        token_actions = QHBoxLayout()
        self.show_token_check = QCheckBox("显示 Token")
        self.show_token_check.toggled.connect(
            lambda checked: self.token_edit.setEchoMode(QLineEdit.Normal if checked else QLineEdit.Password)
        )
        token_actions.addWidget(self.show_token_check)
        copy_btn = QPushButton("复制 Token")
        copy_btn.clicked.connect(self._copy_token)
        token_actions.addWidget(copy_btn)
        token_layout.addLayout(token_actions)
        control_layout.addLayout(token_layout, 1)

        worker_layout = QFormLayout()
        self.worker_spin = QSpinBox()
        self.worker_spin.setRange(1, 20)
        self.worker_spin.setValue(2)
        worker_layout.addRow("并行任务", self.worker_spin)
        self.auto_start_check = QCheckBox("启动 GUI 时自动开启")
        self.auto_start_check.setChecked(True)
        worker_layout.addRow("", self.auto_start_check)
        control_layout.addLayout(worker_layout)

        button_layout = QVBoxLayout()
        self.connect_btn = QPushButton("一键部署并联通")
        self.connect_btn.setObjectName("PrimaryButton")
        self.connect_btn.clicked.connect(self._open_connect_wizard)
        button_layout.addWidget(self.connect_btn)
        self.toggle_btn = QPushButton("启动服务")
        self.toggle_btn.clicked.connect(self.toggle_service)
        button_layout.addWidget(self.toggle_btn)
        copy_url_btn = QPushButton("复制服务地址")
        copy_url_btn.clicked.connect(self._copy_service_url)
        button_layout.addWidget(copy_url_btn)
        copy_config_btn = QPushButton("复制 LingJing 配置")
        copy_config_btn.clicked.connect(self._copy_lingjing_config)
        button_layout.addWidget(copy_config_btn)
        control_layout.addLayout(button_layout)
        layout.addWidget(controls)

        self.state_label = QLabel("服务未启动")
        self.state_label.setObjectName("SecondaryText")
        self.endpoint_label = QLabel("局域网地址将在启动后显示")
        self.endpoint_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.state_label)
        layout.addWidget(self.endpoint_label)

        self.jobs_table = QTableWidget(0, 6)
        self.jobs_table.setHorizontalHeaderLabels(["任务 ID", "状态", "阶段", "进度", "特效", "错误"])
        self.jobs_table.verticalHeader().setVisible(False)
        self.jobs_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.jobs_table.setSelectionBehavior(QTableWidget.SelectRows)
        header = self.jobs_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.Stretch)
        layout.addWidget(self.jobs_table, 1)

        self.log_edit = QPlainTextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setMaximumBlockCount(500)
        self.log_edit.setMinimumHeight(90)
        layout.addWidget(self.log_edit)
        self.setWidget(root)

    def toggle_service(self) -> None:
        if self.controller.running:
            self.stop_service()
        else:
            self.start_service()

    def start_service(self) -> bool:
        if not self.token_edit.text().strip():
            self.token_edit.setText(secrets.token_urlsafe(32))
        self._save_config()
        return self.controller.start(
            host=self.host_edit.text().strip() or "0.0.0.0",
            port=self.port_spin.value(),
            token=self.token_edit.text().strip(),
            data_root=self.project_dir / "service_data",
            max_workers=self.worker_spin.value(),
            ffmpeg_path=os.getenv("IMAGE_VIDEO_SERVICE_FFMPEG", "ffmpeg"),
        )

    def stop_service(self) -> None:
        self.frp_manager.stop()
        self.active_service_url = None
        self.controller.stop()

    def shutdown(self) -> None:
        self._save_config()
        self.frp_manager.stop()
        self.controller.stop()

    def _on_service_state(self, running: bool, message: str) -> None:
        self.toggle_btn.setText("停止服务" if running else "启动服务")
        self.host_edit.setEnabled(not running)
        self.port_spin.setEnabled(not running)
        self.worker_spin.setEnabled(not running)
        self.token_edit.setEnabled(not running)
        self.state_label.setText(("运行中: " if running else "已停止: ") + message)
        if running:
            self.endpoint_label.setText("LingJing 服务地址: " + self.lingjing_service_url())
        else:
            self.active_service_url = None

    def _on_job_changed(self, job: dict[str, Any]) -> None:
        job_id = str(job.get("jobId") or "")
        if not job_id:
            return
        row = self.rows_by_job_id.get(job_id)
        if row is None:
            row = self.jobs_table.rowCount()
            self.jobs_table.insertRow(row)
            self.rows_by_job_id[job_id] = row
        metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
        error = str(job.get("error") or "")
        values = [
            job_id,
            str(job.get("status") or ""),
            str(job.get("stage") or ""),
            f"{int(job.get('progress') or 0)}%",
            str(metadata.get("videoEffect") or "SOUL_OUT"),
            error,
        ]
        for column, value in enumerate(values):
            self.jobs_table.setItem(row, column, QTableWidgetItem(value))
        self.jobs_table.scrollToItem(self.jobs_table.item(row, 0))
        current_state = (values[1], values[2])
        if self.last_job_state.get(job_id) != current_state:
            self.last_job_state[job_id] = current_state
            self._append_log(f"{job_id}: {values[1]} / {values[2]} / {values[3]}")
        if error:
            self._append_log(f"{job_id}: {error}")

    def service_url(self) -> str:
        host = self.host_edit.text().strip() or "0.0.0.0"
        display_host = self._lan_ip() if host in {"0.0.0.0", "::"} else host
        return f"http://{display_host}:{self.port_spin.value()}"

    def lingjing_service_url(self) -> str:
        return self.active_service_url or self.service_url()

    def _open_connect_wizard(self) -> None:
        if self.connect_dialog is None:
            self.connect_dialog = FrpConnectionDialog(
                project_dir=self.project_dir,
                manager=self.frp_manager,
                ensure_local_service=self._ensure_service_running,
                local_service_url=self.service_url,
                local_service_port=self.port_spin.value,
                parent=self,
            )
            self.connect_dialog.connection_ready.connect(self._on_connection_ready)
            self.connect_dialog.log_received.connect(self._append_log)
        self.connect_dialog.show()
        self.connect_dialog.raise_()
        self.connect_dialog.activateWindow()

    def _ensure_service_running(self) -> bool:
        if not self.controller.running:
            self.start_service()
        return self.controller.running

    def _on_connection_ready(self, url: str) -> None:
        self.active_service_url = str(url).rstrip("/")
        self.endpoint_label.setText("已联通 LingJing: " + self.active_service_url)
        self._append_log(f"一键联通成功: {self.active_service_url}")

    def _copy_service_url(self) -> None:
        QApplication.clipboard().setText(self.lingjing_service_url())
        self._append_log("已复制 LingJing 服务地址")

    def _copy_lingjing_config(self) -> None:
        value = (
            "$env:IMAGE_VIDEO_SERVICE_URL=" + self._powershell_literal(self.lingjing_service_url()) + "\n"
            "$env:IMAGE_VIDEO_SERVICE_TOKEN=" + self._powershell_literal(self.token_edit.text().strip())
        )
        QApplication.clipboard().setText(value)
        self._append_log("已复制 LingJing 环境配置")

    def _copy_token(self) -> None:
        QApplication.clipboard().setText(self.token_edit.text().strip())
        self._append_log("已复制服务 Token")

    @staticmethod
    def _powershell_literal(value: str) -> str:
        return "'" + str(value).replace("'", "''") + "'"

    def _append_log(self, message: str) -> None:
        self.log_edit.appendPlainText(str(message))

    def _save_config(self) -> None:
        payload = {
            "host": self.host_edit.text().strip() or "0.0.0.0",
            "port": self.port_spin.value(),
            "token": self.token_edit.text().strip(),
            "maxWorkers": self.worker_spin.value(),
            "autoStart": self.auto_start_check.isChecked(),
        }
        try:
            self.config_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            self._append_log(f"服务配置保存失败: {exc}")

    def _load_config(self) -> None:
        value: dict[str, Any] = {}
        try:
            if self.config_path.is_file():
                loaded = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    value = loaded
        except Exception:
            value = {}
        self.host_edit.setText(str(value.get("host") or "0.0.0.0"))
        self.port_spin.setValue(int(value.get("port") or 18990))
        self.token_edit.setText(str(value.get("token") or secrets.token_urlsafe(32)))
        self.worker_spin.setValue(int(value.get("maxWorkers") or 2))
        self.auto_start_check.setChecked(bool(value.get("autoStart", True)))
        self._save_config()

    @staticmethod
    def _lan_ip() -> str:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("8.8.8.8", 80))
            return str(sock.getsockname()[0])
        except Exception:
            try:
                return socket.gethostbyname(socket.gethostname())
            except Exception:
                return "127.0.0.1"
        finally:
            sock.close()
