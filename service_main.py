#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""Standalone HTTP service entry point used by LingJing."""

from __future__ import annotations

import os
import sys
from pathlib import Path


PROJECT_DIR = Path(__file__).resolve().parent
SRC_DIR = PROJECT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from services.video_http_service import run_server


def main() -> None:
    run_server(
        host=os.getenv("IMAGE_VIDEO_SERVICE_HOST", "127.0.0.1"),
        port=int(os.getenv("IMAGE_VIDEO_SERVICE_PORT", "18990")),
        root=Path(os.getenv("IMAGE_VIDEO_SERVICE_DATA", str(PROJECT_DIR / "service_data"))),
        max_workers=int(os.getenv("IMAGE_VIDEO_SERVICE_WORKERS", "2")),
        ffmpeg_path=os.getenv("IMAGE_VIDEO_SERVICE_FFMPEG", "ffmpeg"),
        service_token=os.getenv("IMAGE_VIDEO_SERVICE_TOKEN", ""),
    )


if __name__ == "__main__":
    main()
