"""配音后台任务与按项目锁的生命周期管理。

独立于 :mod:`app.producers.builtin.dubbing.service`：仅依赖存储层与日志通道，
负责同一项目的任务串行互斥、操作锁、取消检查点以及停机收尾。
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Callable
from typing import Any

from app.infra.loghub import CHANNEL
from app.producers.base import ProducerError
from app.producers.builtin.dubbing.helpers import _JobCancelled
from app.producers.builtin.dubbing.store import DubbingStore

__all__ = ["DubbingJobRunner"]


class DubbingJobRunner:
    """管理配音项目的操作锁、启停互斥锁、后台工作线程与优雅停机。"""

    def __init__(self, store: DubbingStore) -> None:
        self._store = store
        #: 贴齐与导出会写同一批产物：同一项目同一时刻只允许一个操作。
        #: 用可重入锁是因为导出内部还要再走一次贴齐。
        self.project_locks: dict[str, threading.RLock] = {}
        #: 启停任务检查与占位的按项目互斥锁：与操作锁分离，避免长操作阻塞新任务判重。
        self.spawn_locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()
        #: 运行中的后台任务线程：停机时逐一请求取消并等待收尾。
        self.active_jobs: dict[str, threading.Thread] = {}
        self._jobs_guard = threading.Lock()
        self.closed = threading.Event()

    def cancelled(self, job_id: str) -> bool:
        job = self._store.job(job_id)
        return bool(job and job["cancel_requested"])

    def cancel_check(self, job_id: str) -> Callable[[], None]:
        """给拼装算法的检查点：取消就走 ``_JobCancelled``，不会被当成失败。"""

        def check() -> None:
            if self.cancelled(job_id):
                raise _JobCancelled

        return check

    def stage(self, job_id: str, done: int, message: str) -> None:
        self._store.update_job(job_id, done=done, message=message)

    def project_lock(self, project_id: str) -> threading.RLock:
        with self._locks_guard:
            lock = self.project_locks.get(project_id)
            if lock is None:
                lock = threading.RLock()
                self.project_locks[project_id] = lock
            return lock

    def spawn_lock(self, project_id: str) -> threading.Lock:
        with self._locks_guard:
            lock = self.spawn_locks.get(project_id)
            if lock is None:
                lock = threading.Lock()
                self.spawn_locks[project_id] = lock
            return lock

    def discard_spawn_lock(self, project_id: str, lock: threading.Lock) -> None:
        with self._locks_guard:
            if self.spawn_locks.get(project_id) is lock:
                self.spawn_locks.pop(project_id, None)

    def drop_project_locks(self, project_id: str, lock: threading.Lock) -> None:
        """删除项目后回收其操作锁与启停锁，避免字典泄漏。"""
        with self._locks_guard:
            self.project_locks.pop(project_id, None)
            if self.spawn_locks.get(project_id) is lock:
                self.spawn_locks.pop(project_id, None)

    def lock_project(self, project_id: str) -> threading.RLock:
        """抢项目的操作位；忙就直说，不让第二个请求排到超时。"""
        lock = self.project_lock(project_id)
        if not lock.acquire(blocking=False):
            raise ProducerError("这个项目正在贴齐、导出或分轨，等它结束再试。")
        return lock

    def ensure_idle(self, project_id: str, *, allow_job_id: str = "") -> None:
        """拼装与导出会读整批段落：有任务在写同一批段时不能开始。

        ``allow_job_id`` 是当前执行线程自己的任务：导出任务内部要再走一遍贴齐，
        不能把它自己当成"另一个任务"挡掉。
        """
        job = self._store.latest_job(project_id)
        if job and job["state"] == "running" and job["id"] != allow_job_id:
            raise ProducerError(
                f"「{job['kind']}」任务还在跑，等它结束再操作这个项目。"
            )

    def spawn(
        self, project_id: str, kind: str, total: int, work: Callable[[str], str]
    ) -> dict[str, Any]:
        """起一个后台任务；同一项目同一时间只允许一个任务在跑。

        串行是刻意的：识别与合成共用一张显卡时，两个任务同时压模型只会都变慢；
        而且转录会整批替换段落，合成若同时在写这些段落，结果没有一致可言。
        """
        if self.closed.is_set():
            raise ProducerError("配音服务正在关闭，无法启动新任务。")
        lock = self.spawn_lock(project_id)
        with lock:
            if self.closed.is_set():
                if self._store.project(project_id) is None:
                    self.discard_spawn_lock(project_id, lock)
                raise ProducerError("配音服务正在关闭，无法启动新任务。")
            if self._store.project(project_id) is None:
                self.discard_spawn_lock(project_id, lock)
                raise ProducerError("找不到这个配音项目：它可能已被删除。")
            current = self._store.latest_job(project_id)
            if current and current["state"] == "running":
                raise ProducerError(
                    f"已经有一个「{current['kind']}」任务在跑，等它结束或先取消。"
                )
            job = self._store.start_job(project_id, kind, total)
            thread = threading.Thread(
                target=self.run_job,
                args=(job["id"], kind, work),
                name=f"dubbing-{job['id']}",
                daemon=True,
            )
            closed_after_create = False
            with self._jobs_guard:
                if self.closed.is_set():
                    closed_after_create = True
                else:
                    self.active_jobs[job["id"]] = thread
                    thread.start()
            if closed_after_create:
                self._store.update_job(job["id"], state="cancelled", message="服务关闭")
                raise ProducerError("配音服务正在关闭，无法启动新任务。")
        CHANNEL.info(
            f"任务开始：{kind} · {total} 段",
            source="dubbing",
            project=project_id,
            job=job["id"],
            kind=kind,
            total=total,
        )
        return job

    def shutdown(
        self,
        *,
        timeout: float = 3.0,
        on_clear: Callable[[], None] | None = None,
    ) -> None:
        """停机收尾：标记关闭、请求取消运行中的任务并等待工作线程退出。"""
        with self._jobs_guard:
            self.closed.set()
            active = list(self.active_jobs.items())
        for job_id, _thread in active:
            with contextlib.suppress(Exception):
                self._store.cancel_job(job_id)
        current_thread = threading.current_thread()
        deadline = time.monotonic() + max(0.0, timeout)
        for _job_id, thread in active:
            if thread is current_thread or not thread.is_alive():
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            with contextlib.suppress(RuntimeError):
                thread.join(timeout=remaining)
        if on_clear is not None:
            on_clear()
        with self._jobs_guard:
            still_alive = any(thread.is_alive() for thread in self.active_jobs.values())
        if not still_alive:
            with self._locks_guard:
                self.project_locks.clear()
                self.spawn_locks.clear()

    def run_job(self, job_id: str, kind: str, work: Callable[[str], str]) -> None:
        started = time.monotonic()
        try:
            try:
                message = work(job_id)
            except _JobCancelled:
                self._store.update_job(job_id, state="cancelled", message="已取消")
                CHANNEL.info(
                    f"任务取消：{kind} · {round(time.monotonic() - started, 1)}s",
                    source="dubbing",
                    job=job_id,
                    kind=kind,
                )
                return
            except Exception as exc:  # noqa: BLE001 - 任何失败都要落到任务上，不能让线程静默死掉
                self._store.update_job(job_id, state="failed", message=str(exc))
                CHANNEL.error(
                    f"配音任务失败（{kind}）：{exc}",
                    source="dubbing",
                    job=job_id,
                    kind=kind,
                    elapsed=round(time.monotonic() - started, 1),
                )
                return
            elapsed = time.monotonic() - started
            # 贴齐/导出在最后一个耗时阶段之后可能才收到取消：产物已经写完，
            # 不能把一份已经落盘的成片记成"已取消"。取消只在检查点生效。
            if self.cancelled(job_id) and kind not in {"assemble", "export"}:
                self._store.update_job(job_id, state="cancelled", message="已取消")
                CHANNEL.info(
                    f"任务取消：{kind} · {elapsed:.1f}s",
                    source="dubbing",
                    job=job_id,
                    kind=kind,
                    elapsed=round(elapsed, 1),
                )
                return
            self._store.update_job(job_id, state="done", message=message or "完成")
            CHANNEL.info(
                f"任务结束：{kind} · {message or '完成'} · {elapsed:.1f}s",
                source="dubbing",
                job=job_id,
                kind=kind,
                elapsed=round(elapsed, 1),
            )
        finally:
            with self._jobs_guard:
                self.active_jobs.pop(job_id, None)

    def wait_job(self, job_id: str, timeout: float = 30.0) -> dict[str, Any]:
        """给测试与脚本用：等一个任务落定。界面走轮询，不等。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            job = self._store.job(job_id)
            if job and job["state"] != "running":
                return job
            time.sleep(0.05)
        job = self._store.job(job_id)
        raise ProducerError(
            f"任务 {job_id} 在 {timeout:.0f} 秒内没有结束：{(job or {}).get('message', '')}"
        )
