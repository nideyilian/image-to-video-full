import os
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_remote_modules_are_published_without_capcut_library():
    required = (
        ROOT / "src" / "gui_qt" / "remote_service.py",
        ROOT / "src" / "gui_qt" / "connect_wizard.py",
        ROOT / "src" / "services" / "frp_manager.py",
        ROOT / "src" / "services" / "video_http_service.py",
        ROOT / "service_main.py",
    )
    excluded = (
        ROOT / "src" / "plugins" / "capcut",
        ROOT / "run_capcut_workflow.py",
    )
    assert not [path for path in required if not path.is_file()]
    assert not [path for path in excluded if path.exists()]


def test_sources_have_no_capcut_imports_or_callbacks():
    forbidden = (
        "plugins.capcut",
        "src.plugins.capcut",
        "CapCutEffectConfig",
        "_on_capcut_",
    )
    source_files = [ROOT / "main_qt.py", ROOT / "service_main.py", *sorted((ROOT / "src").rglob("*.py"))]
    matches = []
    for source_file in source_files:
        text = source_file.read_text(encoding="utf-8")
        for value in forbidden:
            if value in text:
                matches.append(f"{source_file.relative_to(ROOT)}: {value}")
    assert matches == []


def test_qt_window_starts_as_full_edition():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from src.gui_qt.main_window import QtMainWindow

    app = QApplication.instance() or QApplication([])
    window = QtMainWindow()
    try:
        assert window.windowTitle() == "图转视频极速版 - 完整版"
        assert hasattr(window, "remote_service_dock")
        assert hasattr(window, "remote_service_btn")
        assert not window.remote_service_dock.controller.running
    finally:
        window.close()
        app.processEvents()
