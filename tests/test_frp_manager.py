import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import MagicMock, patch
import zipfile

import pytest


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.services.frp_manager import FrpError, FrpManager, FrpRelease, FrpSettings


def test_settings_validate_and_render_secure_toml():
    settings = FrpSettings(
        server_addr="frp.example.com",
        server_port=7000,
        auth_token='secret"value',
        remote_port=18990,
        public_host="video.example.com",
        local_port=18990,
        tls_enabled=True,
    )
    rendered = settings.to_toml()
    assert 'serverAddr = "frp.example.com"' in rendered
    assert 'auth.token = "secret\\"value"' in rendered
    assert "transport.tls.enable = true" in rendered
    assert "localPort = 18990" in rendered
    assert settings.public_url() == "http://video.example.com:18990"


def test_settings_support_https_reverse_proxy_entrypoint():
    settings = FrpSettings(
        server_addr="frp.example.com",
        server_port=7000,
        auth_token="secret",
        remote_port=18990,
        public_host="video.example.com",
        public_scheme="https",
        public_port=443,
    )
    assert settings.public_url() == "https://video.example.com:443"


@pytest.mark.parametrize("field,value", [
    ("server_addr", "https://evil.example/a"),
    ("server_addr", "host;calc.exe"),
    ("public_host", "example.com/path"),
    ("public_host", "169.254.169.254"),
    ("auth_token", "bad\ntoken"),
])
def test_settings_reject_command_and_config_injection(field, value):
    values = dict(
        server_addr="frp.example.com",
        server_port=7000,
        auth_token="secret",
        remote_port=18990,
        public_host="video.example.com",
    )
    values[field] = value
    with pytest.raises(ValueError):
        FrpSettings(**values).validated()


def test_select_release_only_accepts_official_assets():
    payload = {
        "tag_name": "v0.70.1",
        "assets": [
            {
                "name": "frp_0.70.1_windows_amd64.zip",
                "browser_download_url": "https://github.com/fatedier/frp/releases/download/v0.70.1/frp_0.70.1_windows_amd64.zip",
            },
            {
                "name": "frp_sha256_checksums.txt",
                "browser_download_url": "https://github.com/fatedier/frp/releases/download/v0.70.1/frp_sha256_checksums.txt",
            },
        ],
    }
    with patch("src.services.frp_manager.platform.machine", return_value="AMD64"):
        release = FrpManager._select_release(payload)
    assert release.tag == "v0.70.1"
    assert release.archive_name.endswith("windows_amd64.zip")


def test_install_checks_sha256_and_extracts_only_frpc():
    with tempfile.TemporaryDirectory() as temp_dir:
        manager = FrpManager(Path(temp_dir))
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as bundle:
            bundle.writestr("frp_0.70.1_windows_amd64/frpc.exe", b"safe-frpc")
            bundle.writestr("../../outside.exe", b"not-extracted")
        archive = buffer.getvalue()
        archive_name = "frp_0.70.1_windows_amd64.zip"
        release = FrpRelease(
            "v0.70.1",
            archive_name,
            "https://github.com/fatedier/frp/releases/download/v0.70.1/" + archive_name,
            "https://github.com/fatedier/frp/releases/download/v0.70.1/frp_sha256_checksums.txt",
        )
        manager._fetch_latest_release = MagicMock(return_value=release)
        manager._download_bytes = MagicMock(side_effect=[
            archive,
            f"{hashlib.sha256(archive).hexdigest()}  {archive_name}\n".encode(),
        ])

        binary = manager.ensure_installed()

        assert binary.read_bytes() == b"safe-frpc"
        assert not (Path(temp_dir).parent / "outside.exe").exists()
        assert json.loads(manager.current_file.read_text(encoding="utf-8"))["tag"] == "v0.70.1"


def test_install_refuses_checksum_mismatch():
    with tempfile.TemporaryDirectory() as temp_dir:
        manager = FrpManager(Path(temp_dir))
        archive_name = "frp_0.70.1_windows_amd64.zip"
        manager._fetch_latest_release = MagicMock(return_value=FrpRelease(
            "v0.70.1",
            archive_name,
            "https://github.com/fatedier/frp/releases/download/v0.70.1/" + archive_name,
            "https://github.com/fatedier/frp/releases/download/v0.70.1/frp_sha256_checksums.txt",
        ))
        manager._download_bytes = MagicMock(side_effect=[
            b"archive",
            ("0" * 64 + f"  {archive_name}\n").encode(),
        ])
        with pytest.raises(FrpError, match="SHA256"):
            manager.ensure_installed()


def test_start_uses_argument_array_and_no_shell():
    with tempfile.TemporaryDirectory() as temp_dir:
        manager = FrpManager(Path(temp_dir))
        binary = manager.tools_root / "v0.70.1" / "frpc.exe"
        binary.parent.mkdir(parents=True)
        binary.write_bytes(b"exe")
        manager.runtime_root.mkdir(parents=True)
        manager.config_file.write_text("serverPort = 7000", encoding="utf-8")
        process = MagicMock()
        process.poll.return_value = None
        process.stdout = []
        with patch("src.services.frp_manager.subprocess.Popen", return_value=process) as popen:
            manager.start(binary)
            args, kwargs = popen.call_args
            assert args[0] == [str(binary.resolve()), "-c", str(manager.config_file.resolve())]
            assert kwargs["shell"] is False
            manager.stop()
            process.terminate.assert_called_once()


def test_process_log_redacts_frp_token():
    with tempfile.TemporaryDirectory() as temp_dir:
        manager = FrpManager(Path(temp_dir))
        manager.write_config(FrpSettings(
            server_addr="frp.example.com",
            server_port=7000,
            auth_token="top-secret",
            remote_port=18990,
            public_host="video.example.com",
        ))
        messages = []
        process = MagicMock()
        process.stdout = ["authentication top-secret failed\n"]
        manager.process = process
        manager._log_callback = messages.append
        manager._read_process_log()
        assert messages == ["authentication *** failed"]


def test_start_explains_windows_security_block():
    with tempfile.TemporaryDirectory() as temp_dir:
        manager = FrpManager(Path(temp_dir))
        binary = manager.tools_root / "v0.70.1" / "frpc.exe"
        binary.parent.mkdir(parents=True)
        binary.write_bytes(b"exe")
        manager.runtime_root.mkdir(parents=True)
        manager.config_file.write_text("serverPort = 7000", encoding="utf-8")
        blocked = OSError("blocked")
        blocked.winerror = 225
        with patch("src.services.frp_manager.subprocess.Popen", side_effect=blocked):
            with pytest.raises(FrpError, match="Windows 安全中心"):
                manager.start(binary)
