#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""Small dependency-free HTTP job service for LingJing image-to-video calls."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from src.core.video_effect_engine import render_video


JOB_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
MAX_REQUEST_BYTES = 1024 * 1024
MAX_DOWNLOAD_BYTES = 128 * 1024 * 1024


@dataclass
class VideoJob:
    job_id: str
    fingerprint: str
    status: str = "QUEUED"
    stage: str = "QUEUED"
    progress: int = 0
    error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)

    def response(self) -> dict[str, Any]:
        return {
            "jobId": self.job_id,
            "status": self.status,
            "stage": self.stage,
            "progress": self.progress,
            "error": self.error,
            "metadata": self.metadata,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
        }


class VideoJobManager:
    def __init__(self, root: Path, max_workers: int = 2, ffmpeg_path: str = "ffmpeg",
                 event_callback: Callable[[dict[str, Any]], None] | None = None):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.ffmpeg_path = ffmpeg_path
        self.event_callback = event_callback
        self.jobs: dict[str, VideoJob] = {}
        self.lock = threading.RLock()
        self.executor = ThreadPoolExecutor(max_workers=max(1, max_workers), thread_name_prefix="video-job")
        self._load_states()

    def submit(self, payload: dict[str, Any]) -> VideoJob:
        job_id = str(payload.get("jobId") or "")
        if not JOB_ID_PATTERN.fullmatch(job_id):
            raise ValueError("jobId 无效")
        source_url = self._http_url(payload.get("sourceUrl"), "sourceUrl")
        output_url = self._http_url(payload.get("outputUrl"), "outputUrl")
        source_key = str(payload.get("sourceKey") or source_url)
        output_key = str(payload.get("outputKey") or output_url)
        render_config = payload.get("renderConfig")
        if not isinstance(render_config, dict):
            raise ValueError("renderConfig 必须是对象")
        canonical = json.dumps(
            {"jobId": job_id, "sourceKey": source_key, "outputKey": output_key, "renderConfig": render_config},
            sort_keys=True, ensure_ascii=False, separators=(",", ":"),
        ).encode("utf-8")
        fingerprint = hashlib.sha256(canonical).hexdigest()
        with self.lock:
            existing = self.jobs.get(job_id)
            if existing and existing.fingerprint != fingerprint:
                raise FileExistsError("同一 jobId 的请求参数不一致")
            if existing and existing.status in {"QUEUED", "RUNNING", "SUCCESS"}:
                return existing
            job = VideoJob(
                job_id=job_id,
                fingerprint=fingerprint,
                metadata={"videoEffect": str(render_config.get("videoEffect") or "SOUL_OUT")},
            )
            self.jobs[job_id] = job
            self._persist(job)
            self._emit(job)
            self.executor.submit(self._run, job, source_url, output_url, render_config)
            return job

    def get(self, job_id: str) -> VideoJob | None:
        with self.lock:
            return self.jobs.get(job_id)

    def cancel(self, job_id: str) -> VideoJob | None:
        with self.lock:
            job = self.jobs.get(job_id)
            if job and job.status in {"QUEUED", "RUNNING"}:
                job.cancel_event.set()
                self._update(job, "CANCEL_REQUESTED", job.progress)
            return job

    def _run(self, job: VideoJob, source_url: str, output_url: str,
             render_config: dict[str, Any]) -> None:
        job_root = self.root / job.job_id
        source_path = job_root / "source.bin"
        output_path = job_root / "output.mp4"
        try:
            job_root.mkdir(parents=True, exist_ok=True)
            self._update(job, "DOWNLOADING", 2, status="RUNNING")
            self._download(source_url, source_path, job)
            self._check_cancelled(job)
            self._update(job, "RENDERING", 15)
            metadata = render_video(
                source_path, output_path, render_config, self.ffmpeg_path,
                progress=lambda value: self._update(job, "RENDERING", 15 + int(value * 0.72)),
                cancelled=job.cancel_event.is_set,
            )
            self._check_cancelled(job)
            self._update(job, "UPLOADING", 90)
            self._upload(output_url, output_path, job)
            self._check_cancelled(job)
            with self.lock:
                job.metadata = metadata
            self._update(job, "COMPLETED", 100, status="SUCCESS")
        except InterruptedError:
            self._update(job, "CANCELLED", job.progress, status="CANCELLED", error="任务已取消")
        except Exception as exc:
            self._update(job, "FAILED", job.progress, status="FAILED", error=str(exc)[:1000])
        finally:
            for path in (source_path, output_path):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _download(self, url: str, target: Path, job: VideoJob) -> None:
        request = urllib.request.Request(url, headers={"User-Agent": "ImageVideoService/1.0"})
        with urllib.request.urlopen(request, timeout=120) as response, target.open("wb") as output:
            total = int(response.headers.get("Content-Length") or 0)
            if total > MAX_DOWNLOAD_BYTES:
                raise ValueError("源图片超过大小限制")
            copied = 0
            while True:
                self._check_cancelled(job)
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                copied += len(chunk)
                if copied > MAX_DOWNLOAD_BYTES:
                    raise ValueError("源图片超过大小限制")
                output.write(chunk)
                if total:
                    self._update(job, "DOWNLOADING", min(14, 2 + int(copied * 12 / total)))

    def _upload(self, url: str, source: Path, job: VideoJob) -> None:
        self._check_cancelled(job)
        data = source.read_bytes()
        request = urllib.request.Request(
            url, data=data, method="PUT",
            headers={"Content-Type": "video/mp4", "Content-Length": str(len(data))},
        )
        with urllib.request.urlopen(request, timeout=180) as response:
            if response.status < 200 or response.status >= 300:
                raise RuntimeError(f"视频上传失败: HTTP {response.status}")

    def _update(self, job: VideoJob, stage: str, progress: int, status: str | None = None,
                error: str | None = None) -> None:
        with self.lock:
            job.stage = stage
            job.progress = max(job.progress, min(100, int(progress)))
            if status:
                job.status = status
            if error is not None:
                job.error = error
            job.updated_at = time.time()
            self._persist(job)
            self._emit(job)

    def _persist(self, job: VideoJob) -> None:
        state_dir = self.root / job.job_id
        state_dir.mkdir(parents=True, exist_ok=True)
        state_path = state_dir / "state.json"
        temp_path = state_dir / "state.tmp"
        temp_path.write_text(
            json.dumps({**job.response(), "fingerprint": job.fingerprint}, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(temp_path, state_path)

    def _load_states(self) -> None:
        for state_path in self.root.glob("*/state.json"):
            try:
                state = json.loads(state_path.read_text(encoding="utf-8"))
                status = str(state.get("status") or "FAILED")
                if status in {"QUEUED", "RUNNING", "CANCEL_REQUESTED"}:
                    status = "FAILED"
                    state["error"] = "服务重启，等待 LingJing 重新提交"
                job = VideoJob(
                    job_id=str(state["jobId"]), fingerprint=str(state["fingerprint"]),
                    status=status, stage=str(state.get("stage") or status),
                    progress=int(state.get("progress") or 0), error=state.get("error"),
                    metadata=dict(state.get("metadata") or {}),
                    created_at=float(state.get("createdAt") or time.time()),
                    updated_at=float(state.get("updatedAt") or time.time()),
                )
                self.jobs[job.job_id] = job
                self._persist(job)
            except Exception:
                continue

    def shutdown(self, cancel_running: bool = True, wait: bool = False) -> None:
        with self.lock:
            if cancel_running:
                for job in self.jobs.values():
                    if job.status in {"QUEUED", "RUNNING", "CANCEL_REQUESTED"}:
                        job.cancel_event.set()
            try:
                self.executor.shutdown(wait=wait, cancel_futures=True)
            except TypeError:
                self.executor.shutdown(wait=wait)

    def _emit(self, job: VideoJob) -> None:
        if self.event_callback is None:
            return
        try:
            self.event_callback(job.response())
        except Exception:
            pass

    @staticmethod
    def _http_url(value: object, label: str) -> str:
        url = str(value or "")
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError(f"{label} 必须是 HTTP(S) URL")
        return url

    @staticmethod
    def _check_cancelled(job: VideoJob) -> None:
        if job.cancel_event.is_set():
            raise InterruptedError("任务已取消")


class VideoServiceHandler(BaseHTTPRequestHandler):
    server_version = "ImageVideoService/1.0"

    def do_GET(self) -> None:
        if self.path == "/health":
            self._json(HTTPStatus.OK, {"status": "ok"})
            return
        match = re.fullmatch(r"/api/v1/jobs/([A-Za-z0-9._-]+)", self.path)
        if match:
            if not self._authorized():
                return
            job = self.server.manager.get(match.group(1))  # type: ignore[attr-defined]
            self._json(HTTPStatus.OK if job else HTTPStatus.NOT_FOUND,
                       job.response() if job else {"error": "任务不存在"})
            return
        self._json(HTTPStatus.NOT_FOUND, {"error": "接口不存在"})

    def do_POST(self) -> None:
        if not self._authorized():
            return
        if self.path == "/api/v1/jobs":
            try:
                payload = self._body()
                job = self.server.manager.submit(payload)  # type: ignore[attr-defined]
                self._json(HTTPStatus.ACCEPTED, job.response())
            except FileExistsError as exc:
                self._json(HTTPStatus.CONFLICT, {"error": str(exc)})
            except (ValueError, json.JSONDecodeError) as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)[:500]})
            return
        match = re.fullmatch(r"/api/v1/jobs/([A-Za-z0-9._-]+)/cancel", self.path)
        if match:
            job = self.server.manager.cancel(match.group(1))  # type: ignore[attr-defined]
            self._json(HTTPStatus.OK if job else HTTPStatus.NOT_FOUND,
                       job.response() if job else {"error": "任务不存在"})
            return
        self._json(HTTPStatus.NOT_FOUND, {"error": "接口不存在"})

    def log_message(self, fmt: str, *args: object) -> None:
        print("[image-video-service] " + fmt % args)

    def _authorized(self) -> bool:
        token = self.server.service_token  # type: ignore[attr-defined]
        if not token:
            return True
        if self.headers.get("Authorization") == "Bearer " + token:
            return True
        self._json(HTTPStatus.UNAUTHORIZED, {"error": "鉴权失败"})
        return False

    def _body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_REQUEST_BYTES:
            raise ValueError("请求体大小无效")
        value = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return value

    def _json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class VideoHttpServer(ThreadingHTTPServer):
    def __init__(self, address: tuple[str, int], manager: VideoJobManager, service_token: str):
        super().__init__(address, VideoServiceHandler)
        self.manager = manager
        self.service_token = service_token


def run_server(host: str, port: int, root: Path, max_workers: int, ffmpeg_path: str,
               service_token: str) -> None:
    if host not in {"127.0.0.1", "localhost", "::1"} and not service_token:
        raise ValueError("监听非本机地址时必须配置 IMAGE_VIDEO_SERVICE_TOKEN")
    manager = VideoJobManager(root=root, max_workers=max_workers, ffmpeg_path=ffmpeg_path)
    server = VideoHttpServer((host, port), manager, service_token)
    print(f"图片转视频服务已启动: http://{host}:{port}")
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()
        manager.shutdown(cancel_running=True, wait=True)
