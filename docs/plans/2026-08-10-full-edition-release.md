# Full Edition Release Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 发布保留远程服务、FRP 与 HTTP 任务能力，但完全不包含剪映素材库的独立完整版项目。

**Architecture:** 以已验证的 `local_release` 为干净基线，新建 `full_release`；只恢复远程服务所需的 GUI、FRP、HTTP 服务和独立服务入口。主窗口仅增加远程 Dock，不复制任何 CapCut 插件、回调或运行脚本。

**Tech Stack:** Python 3.13、PySide6、PyInstaller、pytest、Git、GitHub Releases。

---

### Task 1: 创建独立完整版工作副本

**Files:**
- Create: `full_release/`
- Copy from: `local_release/`

**Step 1:** 复制已清理的本地版源码，排除 `.git`、`build`、`dist`、缓存与运行输出。

**Step 2:** 初始化独立 Git 仓库，确保工作副本不继承本地版远端历史。

### Task 2: 恢复远程功能

**Files:**
- Create: `full_release/src/gui_qt/remote_service.py`
- Create: `full_release/src/gui_qt/connect_wizard.py`
- Create: `full_release/src/services/frp_manager.py`
- Create: `full_release/src/services/video_http_service.py`
- Create: `full_release/service_main.py`
- Modify: `full_release/src/gui_qt/main_window.py`

**Step 1:** 先添加边界测试，要求远程模块存在、剪映目录与入口不存在。

**Step 2:** 复制远程模块，并在主窗口增加远程任务按钮、Dock、状态和关闭清理逻辑。

**Step 3:** 运行远程 GUI、FRP 和 HTTP 服务测试。

### Task 3: 配置完整版打包

**Files:**
- Create: `full_release/图片转视频工具_完整版.spec`
- Modify: `full_release/README.md`
- Modify: `full_release/VERSION`

**Step 1:** 打包内置 FFmpeg/FFprobe，名称设为 `图转视频极速版-完整版-v3.0.0.exe`。

**Step 2:** 对源码和 PyInstaller 归档递归检查，拒绝 `capcut`、`剪映`、`run_capcut_workflow.py`。

### Task 4: 验证成品

**Files:**
- Create: `full_release/dist/图转视频极速版-完整版-v3.0.0.exe`

**Step 1:** 运行完整 pytest 测试。

**Step 2:** 验证主界面启动、远程 Dock 存在、Worker 正常、FFmpeg/FFprobe 内置。

**Step 3:** 生成 SHA256。

### Task 5: 发布 GitHub

**Files:**
- Publish repository: `nideyilian/image-to-video-full`
- Publish release tag: `v3.0.0-full.1`

**Step 1:** 提交干净源码并创建 GitHub 仓库。

**Step 2:** 推送 `main` 分支与标签。

**Step 3:** 创建 Release，上传完整版 EXE，并核对公开下载链接。
