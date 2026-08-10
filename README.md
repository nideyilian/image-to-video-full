# 图转视频极速版（完整版）

这是图片转视频工具的独立完整版，保留本地图片转视频能力以及 LingJing 远程任务、HTTP 渲染服务和 FRP 连接功能。

当前版本：`3.0.0-full.1`（2026-08-10）

## 版本边界

本仓库不包含：

- 剪映素材库、剪映素材扫描与导入模块

完整版包含 LingJing 远程任务面板、HTTP 远程渲染服务，以及局域网/FRP 连接向导。仓库不提交 FFmpeg 可执行文件；GitHub Release 中的 Windows EXE 已内置 FFmpeg 和 FFprobe。

## 主要功能

- 批量将图片生成视频
- 多标签任务与批量队列
- 多种转场和画面动态效果
- BGM、图片水印和视频水印
- 实时预览、配置保存与性能统计
- LingJing 远程任务与 HTTP 渲染服务
- 局域网直连及 FRP 公网穿透向导
- Windows 桌面界面（PySide6）

## 环境要求

- Windows 10/11
- Python 3.10 或更高版本
- FFmpeg（建议添加到系统 `PATH`）

确认 FFmpeg 可用：

```powershell
ffmpeg -version
```

## 安装与运行

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
python main_qt.py
```

## 测试

```powershell
pip install -r requirements-test.txt
python -m pytest -q
```

## 打包 Windows 可执行文件

先安装 PyInstaller：

```powershell
pip install pyinstaller
pyinstaller --clean --noconfirm 图片转视频工具_完整版.spec
```

打包前需在项目上级目录准备 `tools/ffmpeg/bin/ffmpeg.exe`、`ffprobe.exe` 和 FFmpeg `LICENSE`。生成结果位于 `dist/`。

## 许可证

[MIT License](LICENSE)
