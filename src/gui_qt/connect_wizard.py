#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""Qt dialog for one-click LAN or FRP connection to LingJing."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Callable

from PySide6.QtCore import Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from src.services.frp_manager import FrpManager, FrpSettings


class FrpConnectionDialog(QDialog):
    connection_ready = Signal(str)
    operation_finished = Signal(bool, str, str)
    log_received = Signal(str)

    def __init__(
        self,
        project_dir: Path,
        manager: FrpManager,
        ensure_local_service: Callable[[], bool],
        local_service_url: Callable[[], str],
        local_service_port: Callable[[], int],
        parent=None,
    ):
        super().__init__(parent)
        self.project_dir = Path(project_dir).resolve()
        self.config_path = self.project_dir / "img2video_frp_connection.json"
        self.manager = manager
        self.ensure_local_service = ensure_local_service
        self.local_service_url = local_service_url
        self.local_service_port = local_service_port
        self._operation_running = False
        self.setWindowTitle("一键部署并联通 LingJing")
        self.setFont(QFont("Microsoft YaHei", 9))
        self.setMinimumWidth(580)
        self._build_ui()
        self._load_settings()
        self.operation_finished.connect(self._on_operation_finished)
        self.log_received.connect(self._append_log)

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        title = QLabel("图片转视频工作站 → LingJing")
        title.setStyleSheet("font-size: 16px; font-weight: 600;")
        layout.addWidget(title)

        description = QLabel(
            "两台电脑在同一网络时选择局域网直连；跨网络时选择 FRP。"
            "FRP 模式只需要填写已有 frps 的连接信息，客户端会自动下载、校验并启动。"
        )
        description.setWordWrap(True)
        description.setObjectName("SecondaryText")
        layout.addWidget(description)

        mode_form = QFormLayout()
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("局域网直连（同一网络）", "lan")
        self.mode_combo.addItem("FRP 公网穿透（不同网络）", "frp")
        self.mode_combo.currentIndexChanged.connect(self._sync_mode_ui)
        mode_form.addRow("连接方式", self.mode_combo)
        layout.addLayout(mode_form)

        self.frp_group = QGroupBox("已有 frps 服务端信息")
        form = QFormLayout(self.frp_group)
        self.server_addr_edit = QLineEdit()
        self.server_addr_edit.setPlaceholderText("例如 frp.example.com 或公网 IP")
        form.addRow("frps 地址", self.server_addr_edit)
        self.server_port_spin = QSpinBox()
        self.server_port_spin.setRange(1, 65535)
        self.server_port_spin.setValue(7000)
        form.addRow("frps 端口", self.server_port_spin)
        self.auth_token_edit = QLineEdit()
        self.auth_token_edit.setEchoMode(QLineEdit.Password)
        self.auth_token_edit.setPlaceholderText("与 frps 的 auth.token 一致")
        form.addRow("FRP 认证 Token", self.auth_token_edit)
        token_options = QHBoxLayout()
        self.show_token_check = QCheckBox("显示 Token")
        self.show_token_check.toggled.connect(
            lambda checked: self.auth_token_edit.setEchoMode(QLineEdit.Normal if checked else QLineEdit.Password)
        )
        token_options.addWidget(self.show_token_check)
        self.remember_token_check = QCheckBox("记住 Token（仅保存在本机）")
        token_options.addWidget(self.remember_token_check)
        form.addRow("", token_options)
        self.remote_port_spin = QSpinBox()
        self.remote_port_spin.setRange(1, 65535)
        self.remote_port_spin.setValue(18990)
        form.addRow("公网映射端口", self.remote_port_spin)
        self.public_host_edit = QLineEdit()
        self.public_host_edit.setPlaceholderText("通常与 frps 地址相同")
        form.addRow("公网访问地址", self.public_host_edit)
        self.public_scheme_combo = QComboBox()
        self.public_scheme_combo.addItem("HTTP（仅可信网络/临时调试）", "http")
        self.public_scheme_combo.addItem("HTTPS（推荐，需 Nginx/Caddy）", "https")
        self.public_scheme_combo.currentIndexChanged.connect(self._sync_public_scheme)
        form.addRow("公网访问协议", self.public_scheme_combo)
        self.public_port_spin = QSpinBox()
        self.public_port_spin.setRange(1, 65535)
        self.public_port_spin.setValue(18990)
        form.addRow("公网入口端口", self.public_port_spin)
        self.public_security_hint = QLabel(
            "HTTP 会明文传输服务 Token；生产环境请在 frps 前配置 HTTPS 反向代理。"
        )
        self.public_security_hint.setWordWrap(True)
        self.public_security_hint.setStyleSheet("color: #b45309;")
        form.addRow("", self.public_security_hint)
        self.tls_check = QCheckBox("启用 frpc ↔ frps TLS 加密")
        self.tls_check.setChecked(True)
        form.addRow("", self.tls_check)
        layout.addWidget(self.frp_group)

        self.status_label = QLabel("等待开始")
        self.status_label.setObjectName("SecondaryText")
        layout.addWidget(self.status_label)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        layout.addWidget(self.progress)
        self.log_edit = QPlainTextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setMaximumBlockCount(200)
        self.log_edit.setMinimumHeight(110)
        layout.addWidget(self.log_edit)

        actions = QHBoxLayout()
        self.stop_btn = QPushButton("停止 FRP 隧道")
        self.stop_btn.clicked.connect(self._stop_tunnel)
        actions.addWidget(self.stop_btn)
        actions.addStretch(1)
        self.close_btn = QPushButton("关闭")
        self.close_btn.clicked.connect(self.close)
        actions.addWidget(self.close_btn)
        self.connect_btn = QPushButton("一键部署并联通")
        self.connect_btn.setObjectName("PrimaryButton")
        self.connect_btn.clicked.connect(self._start_connection)
        actions.addWidget(self.connect_btn)
        layout.addLayout(actions)
        self._sync_mode_ui()

    def _sync_mode_ui(self) -> None:
        is_frp = self.mode_combo.currentData() == "frp"
        self.frp_group.setVisible(is_frp)
        self.stop_btn.setVisible(is_frp)

    def _sync_public_scheme(self) -> None:
        is_https = self.public_scheme_combo.currentData() == "https"
        if is_https and self.public_port_spin.value() == self.remote_port_spin.value():
            self.public_port_spin.setValue(443)
        elif not is_https and self.public_port_spin.value() == 443:
            self.public_port_spin.setValue(self.remote_port_spin.value())
        self.public_security_hint.setVisible(not is_https)

    def _start_connection(self) -> None:
        if self._operation_running:
            return
        if not self.ensure_local_service():
            self.status_label.setText("本地图片转视频服务启动失败")
            return
        mode = str(self.mode_combo.currentData() or "lan")
        settings = None
        if mode == "frp":
            try:
                settings = self._settings_from_ui().validated()
            except ValueError as exc:
                self.status_label.setText(str(exc))
                return
        self._save_settings()
        self._operation_running = True
        self.connect_btn.setEnabled(False)
        self.progress.setRange(0, 0)
        self.status_label.setText("正在验证局域网服务…" if mode == "lan" else "正在部署 FRP 客户端并建立隧道…")
        threading.Thread(
            target=self._connect_in_background,
            args=(mode, settings),
            name="lingjing-one-click-connect",
            daemon=True,
        ).start()

    def _connect_in_background(self, mode: str, settings: FrpSettings | None) -> None:
        try:
            if mode == "lan":
                url = self.local_service_url()
                if not self.manager.wait_for_health(url, attempts=6, delay=0.3, log=self.log_received.emit):
                    raise RuntimeError("局域网服务健康检查失败，请检查本机防火墙是否放行该端口")
                message = "局域网直连已就绪"
            else:
                assert settings is not None
                binary = self.manager.ensure_installed(log=self.log_received.emit)
                config = self.manager.write_config(settings)
                self.manager.start(binary, config, log=self.log_received.emit)
                url = settings.public_url()
                self.log_received.emit(f"FRP 隧道已启动，正在验证公网地址: {url}")
                if not self.manager.wait_for_health(url, attempts=15, delay=1.0, log=self.log_received.emit):
                    self.manager.stop()
                    raise RuntimeError("公网健康检查未通过，请核对 frps Token、端口和服务器防火墙")
                message = "FRP 公网隧道已联通"
            self.operation_finished.emit(True, url, message)
        except Exception as exc:
            self.operation_finished.emit(False, "", str(exc))

    def _on_operation_finished(self, success: bool, url: str, message: str) -> None:
        self._operation_running = False
        self.connect_btn.setEnabled(True)
        self.progress.setRange(0, 1)
        self.progress.setValue(1 if success else 0)
        self.status_label.setText(message)
        self._append_log(message)
        if success:
            self.connection_ready.emit(url)

    def _stop_tunnel(self) -> None:
        self.manager.stop()
        self.status_label.setText("FRP 隧道已停止")
        self._append_log("FRP 隧道已停止")

    def _settings_from_ui(self) -> FrpSettings:
        return FrpSettings(
            server_addr=self.server_addr_edit.text().strip(),
            server_port=self.server_port_spin.value(),
            auth_token=self.auth_token_edit.text(),
            remote_port=self.remote_port_spin.value(),
            public_host=self.public_host_edit.text().strip() or self.server_addr_edit.text().strip(),
            public_scheme=str(self.public_scheme_combo.currentData() or "http"),
            public_port=self.public_port_spin.value(),
            local_port=self.local_service_port(),
            tls_enabled=self.tls_check.isChecked(),
        )

    def _save_settings(self) -> None:
        payload = {
            "mode": str(self.mode_combo.currentData() or "lan"),
            "serverAddr": self.server_addr_edit.text().strip(),
            "serverPort": self.server_port_spin.value(),
            "remotePort": self.remote_port_spin.value(),
            "publicHost": self.public_host_edit.text().strip(),
            "publicScheme": str(self.public_scheme_combo.currentData() or "http"),
            "publicPort": self.public_port_spin.value(),
            "tlsEnabled": self.tls_check.isChecked(),
            "rememberToken": self.remember_token_check.isChecked(),
            "authToken": self.auth_token_edit.text() if self.remember_token_check.isChecked() else "",
        }
        try:
            self.config_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            self.config_path.chmod(0o600)
        except Exception as exc:
            self._append_log(f"FRP 参数保存失败: {exc}")

    def _load_settings(self) -> None:
        value = {}
        try:
            if self.config_path.is_file():
                loaded = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    value = loaded
        except Exception:
            value = {}
        mode_index = self.mode_combo.findData(str(value.get("mode") or "lan"))
        self.mode_combo.setCurrentIndex(max(0, mode_index))
        self.server_addr_edit.setText(str(value.get("serverAddr") or ""))
        self.server_port_spin.setValue(int(value.get("serverPort") or 7000))
        self.remote_port_spin.setValue(int(value.get("remotePort") or 18990))
        self.public_host_edit.setText(str(value.get("publicHost") or ""))
        scheme_index = self.public_scheme_combo.findData(str(value.get("publicScheme") or "http"))
        self.public_scheme_combo.setCurrentIndex(max(0, scheme_index))
        self.public_port_spin.setValue(int(value.get("publicPort") or value.get("remotePort") or 18990))
        self.tls_check.setChecked(bool(value.get("tlsEnabled", True)))
        remember = bool(value.get("rememberToken", False))
        self.remember_token_check.setChecked(remember)
        self.auth_token_edit.setText(str(value.get("authToken") or "") if remember else "")
        self._sync_mode_ui()
        self._sync_public_scheme()

    def _append_log(self, message: str) -> None:
        self.log_edit.appendPlainText(str(message))
