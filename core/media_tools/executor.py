"""本机媒体任务按 lane 执行，已完成的产物在保留期内可用原句柄跨重启读取。"""

from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import shutil
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from mmap import ACCESS_READ, mmap
from pathlib import Path

from core.media_assets.media_bytes import max_media_bytes
from core.model_providers.boundary import (
    ArtifactDescriptor,
    GenerationObservation,
    GenerationPhase,
    ModelProviderError,
)

from .ffmpeg import MediaToolCancelled
from .timeline import Progress

Job = Callable[[Path, threading.Event, Progress], Path]

DEFAULT_LANES: Mapping[str, int] = {"heavy": 1, "light": 1}
_RETENTION_SECONDS = 24 * 3600
_TASK_ID = re.compile(r"[0-9a-f]{32}")
_COMPLETION_NAME = "completed.json"
_TERMINAL = frozenset(
    {GenerationPhase.SUCCEEDED, GenerationPhase.FAILED, GenerationPhase.CANCELLED}
)


@dataclass(slots=True)
class _Task:
    task_id: str
    directory: Path
    job: Job
    media_type: str
    failure_code: str
    duration_probe: Callable[[Path], float] | None
    cancel: threading.Event = field(default_factory=threading.Event)
    phase: GenerationPhase = GenerationPhase.QUEUED
    progress: float = 0.0
    message: str = "排队中。"
    artifact: ArtifactDescriptor | None = None
    output: Path | None = None
    error_code: str | None = None
    finished_at: float | None = None


@dataclass(frozen=True, slots=True)
class _Completed:
    output: Path
    artifact: ArtifactDescriptor
    finished_at: float


def _save_completion(directory: Path, output: Path, artifact: ArtifactDescriptor) -> None:
    checkpoint = directory / _COMPLETION_NAME
    temporary = directory / f".{uuid.uuid4().hex}.tmp"
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(
                {
                    **asdict(artifact),
                    "output": output.resolve(strict=True)
                    .relative_to(directory.resolve(strict=True))
                    .as_posix(),
                },
                stream,
            )
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, checkpoint)
    finally:
        temporary.unlink(missing_ok=True)


def _read_completion(directory: Path, deadline: float) -> _Completed | None:
    checkpoint = directory / _COMPLETION_NAME
    try:
        if checkpoint.is_symlink() or not checkpoint.is_file():
            return None
        finished_at = checkpoint.stat().st_mtime
        if finished_at <= deadline:
            return None
        payload = json.loads(checkpoint.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return None
        relative_path = payload.pop("output")
        if not isinstance(relative_path, str) or Path(relative_path).is_absolute():
            return None
        output = (directory / relative_path).resolve(strict=True)
        output.relative_to(directory.resolve(strict=True))
        artifact = ArtifactDescriptor(**payload)
        if (
            artifact.artifact_id != directory.name
            or not output.is_file()
            or output.stat().st_size != artifact.byte_count
        ):
            return None
        return _Completed(output, artifact, finished_at)
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        return None


class LocalMediaExecutor:
    def __init__(
        self,
        root: Path,
        *,
        lanes: Mapping[str, int] = DEFAULT_LANES,
        retention_seconds: float = _RETENTION_SECONDS,
    ) -> None:
        self._root = Path(root)
        self._root.mkdir(parents=True, exist_ok=True)
        self._retention_seconds = retention_seconds
        self._lock = threading.Lock()
        self._tasks: dict[str, _Task] = {}
        self._restored: dict[str, _Completed] = {}
        deadline = time.time() - retention_seconds
        for directory in self._root.iterdir():
            if (
                not _TASK_ID.fullmatch(directory.name)
                or directory.is_symlink()
                or not directory.is_dir()
            ):
                continue
            completed = _read_completion(directory, deadline)
            if completed is None:
                shutil.rmtree(directory, ignore_errors=True)
            else:
                self._restored[directory.name] = completed
        self._queues: dict[str, queue.Queue[_Task | None]] = {}
        self._threads: list[threading.Thread] = []
        for lane, workers in lanes.items():
            if workers < 1:
                raise ValueError("lane 并发数必须至少为 1。")
            self._queues[lane] = queue.Queue()
            for index in range(workers):
                thread = threading.Thread(
                    target=self._work,
                    args=(self._queues[lane],),
                    name=f"media-tools-{lane}-{index}",
                    daemon=True,
                )
                thread.start()
                self._threads.append(thread)

    def submit(
        self,
        lane: str,
        job: Job,
        *,
        media_type: str,
        failure_code: str,
        duration_probe: Callable[[Path], float] | None = None,
    ) -> str:
        if lane not in self._queues:
            raise ValueError(f"未知 lane：{lane}")
        self._expire()
        task_id = uuid.uuid4().hex
        directory = self._root / task_id
        directory.mkdir()
        task = _Task(task_id, directory, job, media_type, failure_code, duration_probe)
        with self._lock:
            self._tasks[task_id] = task
        self._queues[lane].put(task)
        return task_id

    def observe(self, task_id: str) -> GenerationObservation:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                completed = self._restored.get(task_id)
                if completed is not None:
                    return GenerationObservation(
                        GenerationPhase.SUCCEEDED, 1.0, "已完成。", completed.artifact
                    )
                return GenerationObservation(
                    GenerationPhase.FAILED,
                    0.0,
                    "本机媒体任务已不存在（Core 重启或产物已过期），请重新生成。",
                    error_code="local_task_lost",
                    retryable=True,
                )
            return GenerationObservation(
                task.phase,
                task.progress,
                task.message,
                task.artifact,
                task.error_code,
                False,
            )

    def cancel(self, task_id: str) -> GenerationObservation:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is not None and task.phase not in _TERMINAL:
                task.cancel.set()
                if task.phase is GenerationPhase.QUEUED:
                    self._finish(task, GenerationPhase.CANCELLED, "已取消。")
        return self.observe(task_id)

    def _artifact_file(self, task_id: str, artifact_id: str) -> Path:
        with self._lock:
            task = self._tasks.get(task_id) or self._restored.get(task_id)
            output = None if task is None or artifact_id != task_id else task.output
        if output is None or not output.is_file():
            raise ModelProviderError("artifact_unavailable", "本机媒体产物不可用。")
        return output

    def read_artifact(self, task_id: str, artifact_id: str) -> bytes:
        return self._artifact_file(task_id, artifact_id).read_bytes()

    def map_artifact(self, task_id: str, artifact_id: str) -> mmap:
        output = self._artifact_file(task_id, artifact_id)
        with output.open("rb") as file:
            size = os.fstat(file.fileno()).st_size
            if not 0 < size <= max_media_bytes("video/mp4"):
                raise ValueError("本机 MP4 产物大小超限。")
            return mmap(file.fileno(), length=0, access=ACCESS_READ)

    def close(self) -> None:
        with self._lock:
            for task in self._tasks.values():
                task.cancel.set()
        for lane_queue in self._queues.values():
            for _ in range(len(self._threads)):
                lane_queue.put(None)

    # ------------------------------------------------------------ 内部

    def _work(self, lane_queue: queue.Queue[_Task | None]) -> None:
        while True:
            task = lane_queue.get()
            if task is None:
                return
            with self._lock:
                if task.phase is not GenerationPhase.QUEUED:
                    continue
                task.phase = GenerationPhase.RUNNING
                task.message = "处理中。"

            def progress(value: float, message: str, task: _Task = task) -> None:
                with self._lock:
                    if task.phase is GenerationPhase.RUNNING:
                        task.progress = max(task.progress, min(1.0, max(0.0, value)))
                        task.message = message

            try:
                output = task.job(task.directory, task.cancel, progress)
                if task.cancel.is_set():
                    raise MediaToolCancelled
                artifact = self._describe(task, output)
                with self._lock:
                    if task.cancel.is_set():
                        raise MediaToolCancelled
                    _save_completion(task.directory, output, artifact)
                    task.output = output
                    task.artifact = artifact
                    task.progress = 1.0
                    self._finish(task, GenerationPhase.SUCCEEDED, "已完成。")
            except MediaToolCancelled:
                with self._lock:
                    self._finish(task, GenerationPhase.CANCELLED, "已取消。")
            except Exception as exc:
                with self._lock:
                    if task.cancel.is_set():
                        self._finish(task, GenerationPhase.CANCELLED, "已取消。")
                    else:
                        detail = f"{type(exc).__name__}: {exc}"[-1_500:]
                        task.error_code = task.failure_code
                        self._finish(task, GenerationPhase.FAILED, detail)

    def _describe(self, task: _Task, output: Path) -> ArtifactDescriptor:
        output = output.resolve(strict=True)
        output.relative_to(task.directory.resolve(strict=True))
        with output.open("rb") as content:
            size = os.fstat(content.fileno()).st_size
            if not 0 < size <= max_media_bytes(task.media_type):
                raise RuntimeError("媒体工具产物为空或超过项目资产上限。")
            digest = hashlib.file_digest(content, "sha256").hexdigest()
        return ArtifactDescriptor(
            task.task_id,
            task.media_type,
            size,
            digest,
            None if task.duration_probe is None else task.duration_probe(output),
        )

    def _finish(self, task: _Task, phase: GenerationPhase, message: str) -> None:
        task.phase = phase
        task.message = message
        task.finished_at = time.monotonic()

    def _expire(self) -> None:
        deadline = time.monotonic() - self._retention_seconds
        restored_deadline = time.time() - self._retention_seconds
        with self._lock:
            expired = [
                task
                for task in self._tasks.values()
                if task.finished_at is not None and task.finished_at < deadline
            ]
            for task in expired:
                del self._tasks[task.task_id]
            expired_restored = [
                task_id
                for task_id, task in self._restored.items()
                if task.finished_at <= restored_deadline
            ]
            for task_id in expired_restored:
                del self._restored[task_id]
        for task in expired:
            shutil.rmtree(task.directory, ignore_errors=True)
        for task_id in expired_restored:
            shutil.rmtree(self._root / task_id, ignore_errors=True)
