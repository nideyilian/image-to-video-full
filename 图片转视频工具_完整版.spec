# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata


PROJECT_DIR = Path.cwd()
FFMPEG_DIR = PROJECT_DIR.parent / "tools" / "ffmpeg"
FFMPEG_BIN_DIR = FFMPEG_DIR / "bin"

required_ffmpeg_files = (
    FFMPEG_BIN_DIR / "ffmpeg.exe",
    FFMPEG_BIN_DIR / "ffprobe.exe",
    FFMPEG_DIR / "LICENSE",
)
missing_ffmpeg_files = [str(path) for path in required_ffmpeg_files if not path.is_file()]
if missing_ffmpeg_files:
    raise FileNotFoundError("缺少 FFmpeg 打包文件: " + ", ".join(missing_ffmpeg_files))

datas = [
    ("config", "config"),
    ("src", "src"),
    (str(FFMPEG_DIR / "LICENSE"), "tools/ffmpeg"),
]
binaries = [
    (str(FFMPEG_BIN_DIR / "ffmpeg.exe"), "tools/ffmpeg/bin"),
    (str(FFMPEG_BIN_DIR / "ffprobe.exe"), "tools/ffmpeg/bin"),
]
hiddenimports = [
    "tkinter",
    "tkinter.ttk",
    "cv2",
    "numpy",
    "PIL",
    "PIL.Image",
    "PIL.ImageTk",
    "psutil",
    "tqdm",
    "moviepy",
    "imageio",
    "imageio_ffmpeg",
]

for package in ("moviepy", "imageio", "imageio_ffmpeg"):
    datas += collect_data_files(package)
    hiddenimports += collect_submodules(package)

for package in ("imageio", "imageio_ffmpeg", "moviepy"):
    datas += copy_metadata(package)

hiddenimports += collect_submodules("src")

a = Analysis(
    ["main_qt.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "matplotlib",
        "scipy",
        "pandas",
        "plugins.capcut",
        "src.plugins.capcut",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="图转视频极速版-完整版-v3.0.0",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    icon=["icon.ico"],
)
