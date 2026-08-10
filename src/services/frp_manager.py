#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""Secure lifecycle management for the FRP client used by the Qt GUI."""

from __future__ import annotations

import hashlib
import io
import ipaddress
import json
import os
import platform
import re
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


GITHUB_LATEST_RELEASE_API = "https://api.github.com/repos/fatedier/frp/releases/latest"
_RELEASE_PREFIX = "https://github.com/fatedier/frp/releases/download/"
_ALLOWED_DOWNLOAD_HOSTS = {
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
}
_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}\.?$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.?$"
)


class FrpError(RuntimeError):
    """A user-facing FRP setup error."""


def _validate_host(value: str, field_name: str) -> str:
    host = str(value or "").strip()
    if not host or len(host) > 253:
        raise ValueError(f"{field_name}不能为空或过长")
    if any(ord(ch) < 33 or ord(ch) == 127 for ch in host):
        raise ValueError(f"{field_name}包含非法字符")
    if "://" in host or any(ch in host for ch in "/\\?#@;'"):
        raise ValueError(f"{field_name}只填写域名或 IP，不要包含协议和路径")
    candidate = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    try:
        address = ipaddress.ip_address(candidate)
    except ValueError:
        if not _HOSTNAME_RE.fullmatch(candidate):
            raise ValueError(f"{field_name}不是有效的域名或 IP")
        return candidate.rstrip(".")
    if address.is_unspecified or address.is_multicast or address.is_link_local:
        raise ValueError(f"{field_name}不能使用未指定、组播或链路本地地址")
    return candidate


def _validate_token(value: str) -> str:
    token = str(value or "")
    if not token:
        raise ValueError("FRP 认证 Token 不能为空")
    if len(token) > 512 or any(ord(ch) < 32 or ord(ch) == 127 for ch in token):
        raise ValueError("FRP 认证 Token 包含非法字符或长度超过 512")
    return token


def _validate_port(value: int, field_name: str) -> int:
    try:
        port = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name}必须是数字") from exc
    if not 1 <= port <= 65535:
        raise ValueError(f"{field_name}必须在 1-65535 之间")
    return port


def _toml_string(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


@dataclass(frozen=True)
class FrpSettings:
    server_addr: str
    server_port: int
    auth_token: str
    remote_port: int
    public_host: str
    public_scheme: str = "http"
    public_port: int | None = None
    local_port: int = 18990
    tls_enabled: bool = True

    def validated(self) -> "FrpSettings":
        scheme = str(self.public_scheme or "http").strip().lower()
        if scheme not in {"http", "https"}:
            raise ValueError("公网访问协议只能是 HTTP 或 HTTPS")
        return FrpSettings(
            server_addr=_validate_host(self.server_addr, "frps 地址"),
            server_port=_validate_port(self.server_port, "frps 端口"),
            auth_token=_validate_token(self.auth_token),
            remote_port=_validate_port(self.remote_port, "公网映射端口"),
            public_host=_validate_host(self.public_host or self.server_addr, "公网访问地址"),
            public_scheme=scheme,
            public_port=_validate_port(self.public_port or self.remote_port, "公网入口端口"),
            local_port=_validate_port(self.local_port, "本地服务端口"),
            tls_enabled=bool(self.tls_enabled),
        )

    def public_url(self) -> str:
        value = self.validated()
        host = value.public_host
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return f"{value.public_scheme}://{host}:{value.public_port}"

    def to_toml(self) -> str:
        value = self.validated()
        tls = "true" if value.tls_enabled else "false"
        return (
            f'serverAddr = "{_toml_string(value.server_addr)}"\n'
            f"serverPort = {value.server_port}\n"
            'auth.method = "token"\n'
            f'auth.token = "{_toml_string(value.auth_token)}"\n'
            f"transport.tls.enable = {tls}\n\n"
            "[[proxies]]\n"
            'name = "lingjing-img2video"\n'
            'type = "tcp"\n'
            'localIP = "127.0.0.1"\n'
            f"localPort = {value.local_port}\n"
            f"remotePort = {value.remote_port}\n"
        )


@dataclass(frozen=True)
class FrpRelease:
    tag: str
    archive_name: str
    archive_url: str
    checksum_url: str


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlparse(newurl)
        if parsed.scheme != "https" or (parsed.hostname or "").lower() not in _ALLOWED_DOWNLOAD_HOSTS:
            raise FrpError("FRP 下载发生了不受信任的重定向")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class FrpManager:
    """Download, configure, launch and stop the official Windows frpc client."""

    def __init__(self, project_dir: Path):
        self.project_dir = Path(project_dir).resolve()
        self.tools_root = self.project_dir / "tools" / "frp"
        self.runtime_root = self.project_dir / "runtime" / "frp"
        self.current_file = self.tools_root / "current.json"
        self.config_file = self.runtime_root / "frpc.toml"
        self.process: subprocess.Popen[str] | None = None
        self._log_callback: Callable[[str], None] | None = None
        self._reader_thread: threading.Thread | None = None
        self._redactions: set[str] = set()
        self._opener = urllib.request.build_opener(_SafeRedirectHandler())

    @property
    def running(self) -> bool:
        return bool(self.process is not None and self.process.poll() is None)

    def installed_binary(self) -> Path | None:
        try:
            data = json.loads(self.current_file.read_text(encoding="utf-8"))
            tag = str(data.get("tag") or "")
            if not _VERSION_RE.fullmatch(tag):
                return None
            path = (self.tools_root / tag / "frpc.exe").resolve()
            if self.tools_root.resolve() not in path.parents or not path.is_file():
                return None
            return path
        except Exception:
            return None

    def ensure_installed(self, log: Callable[[str], None] | None = None) -> Path:
        current = self.installed_binary()
        try:
            release = self._fetch_latest_release()
        except Exception as exc:
            if current is not None:
                if log:
                    log(f"无法检查 FRP 更新，继续使用已安装版本: {exc}")
                return current
            raise FrpError(f"无法读取 FRP 官方发布信息: {exc}") from exc

        target = self.tools_root / release.tag / "frpc.exe"
        if target.is_file():
            self._write_current(release.tag)
            if log:
                log(f"FRP 客户端已就绪: {release.tag}")
            return target

        if log:
            log(f"正在从 fatedier/frp 官方 Release 下载 {release.tag}…")
        archive = self._download_bytes(release.archive_url, 80 * 1024 * 1024)
        checksums = self._download_bytes(release.checksum_url, 1024 * 1024).decode("utf-8", "strict")
        expected = self._parse_checksum(checksums, release.archive_name)
        actual = hashlib.sha256(archive).hexdigest()
        if actual.lower() != expected.lower():
            raise FrpError("FRP 安装包 SHA256 校验失败，已拒绝安装")

        executable = self._read_frpc_from_zip(archive)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile("wb", delete=False, dir=target.parent, suffix=".tmp") as handle:
                handle.write(executable)
                temp_path = Path(handle.name)
            os.replace(temp_path, target)
            self._write_current(release.tag)
        finally:
            if temp_path is not None and temp_path.exists():
                temp_path.unlink(missing_ok=True)
        if log:
            log(f"FRP 客户端安装完成并通过 SHA256 校验: {release.tag}")
        return target

    def write_config(self, settings: FrpSettings) -> Path:
        validated = settings.validated()
        content = validated.to_toml()
        self._redactions = {validated.auth_token}
        self.runtime_root.mkdir(parents=True, exist_ok=True)
        self._atomic_write_text(self.config_file, content)
        try:
            self.config_file.chmod(0o600)
        except OSError:
            pass
        return self.config_file

    def start(
        self,
        binary: Path,
        config_file: Path | None = None,
        log: Callable[[str], None] | None = None,
    ) -> None:
        binary = Path(binary).resolve()
        config = Path(config_file or self.config_file).resolve()
        if not binary.is_file() or binary.name.lower() != "frpc.exe":
            raise FrpError("frpc.exe 不存在")
        if not config.is_file() or self.runtime_root.resolve() not in config.parents:
            raise FrpError("FRP 运行配置不存在或路径不受信任")
        self.stop()
        self._log_callback = log
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self.process = subprocess.Popen(
                [str(binary), "-c", str(config)],
                cwd=str(self.runtime_root),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=False,
                creationflags=creationflags,
            )
        except Exception as exc:
            self.process = None
            if getattr(exc, "winerror", None) == 225:
                raise FrpError(
                    "Windows 安全中心阻止了 frpc（隧道工具可能被识别为风险软件）。"
                    "安装包已通过官方 SHA256 校验；请在 Windows 安全中心的保护历史记录中"
                    "仅允许本项目 tools/frp 下的 frpc.exe，程序不会自动关闭防护或添加全局排除项。"
                ) from exc
            raise FrpError(f"无法启动 frpc: {exc}") from exc
        self._reader_thread = threading.Thread(target=self._read_process_log, daemon=True)
        self._reader_thread.start()

    def stop(self) -> None:
        process = self.process
        self.process = None
        if process is None or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=2)

    def check_health(self, base_url: str, timeout: float = 3.0) -> bool:
        parsed = urllib.parse.urlparse(str(base_url or "").rstrip("/") + "/health")
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("健康检查地址无效")
        request = urllib.request.Request(parsed.geturl(), headers={"User-Agent": "LingJing-Img2Video/1.0"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return int(response.status) == 200

    def wait_for_health(
        self,
        base_url: str,
        attempts: int = 15,
        delay: float = 1.0,
        log: Callable[[str], None] | None = None,
    ) -> bool:
        last_error = ""
        for _ in range(max(1, attempts)):
            try:
                if self.check_health(base_url):
                    return True
            except Exception as exc:
                last_error = str(exc)
            time.sleep(max(0.0, delay))
        if log and last_error:
            log(f"健康检查暂未通过: {last_error}")
        return False

    def _fetch_latest_release(self) -> FrpRelease:
        payload = json.loads(self._download_bytes(GITHUB_LATEST_RELEASE_API, 2 * 1024 * 1024).decode("utf-8"))
        return self._select_release(payload)

    @staticmethod
    def _select_release(payload: dict[str, Any]) -> FrpRelease:
        tag = str(payload.get("tag_name") or "")
        if not _VERSION_RE.fullmatch(tag):
            raise FrpError("FRP Release 版本号格式异常")
        version = tag[1:] if tag.startswith("v") else tag
        machine = platform.machine().lower()
        arch = "arm64" if machine in {"arm64", "aarch64"} else "amd64"
        archive_name = f"frp_{version}_windows_{arch}.zip"
        archive_url = ""
        checksum_url = ""
        expected_prefix = _RELEASE_PREFIX + tag + "/"
        for asset in payload.get("assets") or []:
            name = str(asset.get("name") or "")
            url = str(asset.get("browser_download_url") or "")
            if not url.startswith(expected_prefix):
                continue
            if name == archive_name:
                archive_url = url
            elif name == "frp_sha256_checksums.txt":
                checksum_url = url
        if not archive_url or not checksum_url:
            raise FrpError(f"官方 Release 缺少 {archive_name} 或校验文件")
        return FrpRelease(tag, archive_name, archive_url, checksum_url)

    def _download_bytes(self, url: str, max_size: int) -> bytes:
        parsed = urllib.parse.urlparse(url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https":
            raise FrpError("FRP 下载仅允许 HTTPS")
        if url == GITHUB_LATEST_RELEASE_API:
            if host != "api.github.com":
                raise FrpError("FRP API 地址不受信任")
        elif host not in _ALLOWED_DOWNLOAD_HOSTS or not url.startswith(_RELEASE_PREFIX):
            raise FrpError("FRP 下载地址不属于 fatedier/frp 官方 Release")
        request = urllib.request.Request(url, headers={"User-Agent": "LingJing-Img2Video/1.0"})
        with self._opener.open(request, timeout=30) as response:
            declared = int(response.headers.get("Content-Length") or 0)
            if declared > max_size:
                raise FrpError("FRP 下载文件超过安全大小限制")
            data = response.read(max_size + 1)
        if len(data) > max_size:
            raise FrpError("FRP 下载文件超过安全大小限制")
        return data

    @staticmethod
    def _parse_checksum(content: str, archive_name: str) -> str:
        for line in content.splitlines():
            parts = line.strip().split()
            if len(parts) == 2 and parts[1].lstrip("*") == archive_name and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
                return parts[0]
        raise FrpError("官方校验文件中未找到安装包 SHA256")

    @staticmethod
    def _read_frpc_from_zip(archive: bytes) -> bytes:
        try:
            with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
                candidates = [
                    info for info in bundle.infolist()
                    if not info.is_dir() and Path(info.filename.replace("\\", "/")).name.lower() == "frpc.exe"
                ]
                if len(candidates) != 1:
                    raise FrpError("FRP 安装包内 frpc.exe 数量异常")
                info = candidates[0]
                if info.file_size <= 0 or info.file_size > 60 * 1024 * 1024:
                    raise FrpError("FRP 客户端文件大小异常")
                return bundle.read(info)
        except zipfile.BadZipFile as exc:
            raise FrpError("FRP 安装包不是有效 ZIP") from exc

    def _write_current(self, tag: str) -> None:
        self.tools_root.mkdir(parents=True, exist_ok=True)
        self._atomic_write_text(self.current_file, json.dumps({"tag": tag}, ensure_ascii=False, indent=2))

    @staticmethod
    def _atomic_write_text(path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False, dir=path.parent, suffix=".tmp") as handle:
                handle.write(content)
                temp_path = Path(handle.name)
            os.replace(temp_path, path)
        finally:
            if temp_path is not None and temp_path.exists():
                temp_path.unlink(missing_ok=True)

    def _read_process_log(self) -> None:
        process = self.process
        if process is None or process.stdout is None:
            return
        for line in process.stdout:
            message = line.rstrip()
            if message and self._log_callback:
                for secret in self._redactions:
                    if secret:
                        message = message.replace(secret, "***")
                self._log_callback(message)
