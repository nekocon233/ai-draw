"""Own generation slot lifecycle (single-slot default or multi-card concurrent pool)."""
from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Callable, Literal, Optional

from .contracts import TaskContext

Phase = Literal["reserved", "running", "persisting", "completed", "error", "cancelled"]


class TaskBusyError(RuntimeError):
    pass


class TaskOwnershipError(RuntimeError):
    pass


class TaskConflictError(RuntimeError):
    pass


@dataclass
class GenerationTask:
    context: TaskContext
    phase: Phase = "reserved"
    cancel_requested: bool = False
    runner: Optional[asyncio.Task] = None
    artifacts: list[str] = field(default_factory=list)
    # Parallel to artifacts: the seed each result used, None when the workflow has no seed.
    seeds: list[Optional[int]] = field(default_factory=list)
    # Indexed artifact table used to keep multi-card parallel outputs ordered by logical index.
    artifact_slots: dict[int, tuple[str, Optional[int]]] = field(default_factory=dict)
    progress: str = "正在生成..."
    finished: asyncio.Event = field(default_factory=asyncio.Event)

    def record_artifact(self, index: int, url: str, seed: Optional[int] = None) -> None:
        self.artifact_slots[index] = (url, seed)
        ordered = [self.artifact_slots[i] for i in sorted(self.artifact_slots)]
        self.artifacts = [item[0] for item in ordered]
        self.seeds = [item[1] for item in ordered]


def _default_pool_key(workflow: str) -> str:
    return "default"


def _default_capacity(pool_key: str, workflow: str) -> int:
    return 1


class TaskManager:
    """All slot transitions are synchronous and run on the FastAPI event loop.

    With default arguments (`capacity_provider=None`), behaves as a strict single-slot manager
    (100% compatible with legacy single-GPU setups and tests). With a dynamic `capacity_provider`
    and `pool_classifier`, allows concurrent tasks across GPU nodes / cloud pools while keeping
    per-session and per-message mutual exclusion.
    """

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.time,
        retention: float = 1800,
        limit: int = 256,
        history_retention: float = 24 * 3600,
        history_limit: int = 512,
        pool_classifier: Optional[Callable[[str], str]] = None,
        capacity_provider: Optional[Callable[[str, str], int]] = None,
    ):
        self._active_tasks: OrderedDict[str, GenerationTask] = OrderedDict()
        self._recent: dict[int, dict] = {}
        # Finished tasks by (owner, task_id), so a client can follow its own task after newer ones ran.
        self._history: OrderedDict[tuple[int, str], dict] = OrderedDict()
        self._clock = clock
        self._retention = retention
        self._limit = limit
        self._history_retention = history_retention
        self._history_limit = history_limit
        self._pool_classifier = pool_classifier or _default_pool_key
        self._capacity_provider = capacity_provider or _default_capacity

    @property
    def active(self) -> Optional[GenerationTask]:
        """First active task (backwards-compatible accessor when single-slot or checking non-empty)."""
        if not self._active_tasks:
            return None
        return next(iter(self._active_tasks.values()))

    @property
    def active_tasks(self) -> list[GenerationTask]:
        return list(self._active_tasks.values())

    def active_for_user(self, user_id: int) -> list[GenerationTask]:
        return [task for task in self._active_tasks.values() if task.context.user_id == user_id]

    def has_active_message(self, user_id: int, message_id: str) -> bool:
        return any(
            task.context.user_id == user_id and task.context.message_id == message_id
            for task in self._active_tasks.values()
        )

    def pool_occupancy(self, workflow: str = "qwen_image_21_t2i") -> tuple[int, int]:
        """Return (active_in_pool, pool_capacity) for the given workflow."""
        pool_key = self._pool_classifier(workflow)
        capacity = max(1, int(self._capacity_provider(pool_key, workflow)))
        active_in_pool = sum(
            1 for task in self._active_tasks.values()
            if self._pool_classifier(task.context.workflow) == pool_key
        )
        return active_in_pool, capacity

    def reserve(self, context: TaskContext) -> GenerationTask:
        if context.task_id in self._active_tasks:
            raise TaskBusyError("相同任务 ID 正在运行")
        if context.session_id:
            for existing in self._active_tasks.values():
                if existing.context.user_id == context.user_id and existing.context.session_id == context.session_id:
                    raise TaskBusyError("当前会话已有生成任务正在运行，请等待完成或切换其他会话")
        if context.message_id:
            for existing in self._active_tasks.values():
                if existing.context.user_id == context.user_id and existing.context.message_id == context.message_id:
                    raise TaskBusyError("本轮正在生成中")

        active_in_pool, capacity = self.pool_occupancy(context.workflow)
        if active_in_pool >= capacity:
            if capacity > 1:
                raise TaskBusyError(f"当前所有 GPU 节点均繁忙（{active_in_pool}/{capacity}），请稍后重试")
            raise TaskBusyError("已有生成任务正在运行")

        task = GenerationTask(context)
        self._active_tasks[context.task_id] = task
        self._prune()
        return task

    def start(self, task: GenerationTask) -> None:
        self._require_active(task)
        if task.phase != "reserved":
            raise TaskConflictError("生成任务已经启动")
        task.runner = asyncio.current_task()
        task.phase = "running"
        self.check_cancelled(task)

    def check_cancelled(self, task: GenerationTask) -> None:
        self._require_active(task)
        if task.cancel_requested:
            raise asyncio.CancelledError

    def begin_persistence(self, task: GenerationTask, *, retain_cancelled: bool = False) -> None:
        if retain_cancelled:
            self._require_active(task)
        else:
            self.check_cancelled(task)
        task.phase = "persisting"

    def request_cancel(self, user_id: int, task_id: Optional[str] = None) -> tuple[Optional[GenerationTask], bool]:
        if not self._active_tasks:
            return None, False

        if task_id:
            task = self._active_tasks.get(task_id)
            if task is None:
                if self.active_for_user(user_id):
                    raise TaskConflictError("生成任务已变更，请刷新任务状态")
                # If another user owns the only active task(s), keep the existing ownership error.
                raise TaskOwnershipError("不能停止其他用户的生成任务")
            if task.context.user_id != user_id:
                raise TaskOwnershipError("不能停止其他用户的生成任务")
        else:
            own = self.active_for_user(user_id)
            if not own:
                raise TaskOwnershipError("不能停止其他用户的生成任务")
            if len(own) > 1:
                raise TaskConflictError("当前有多个生成任务正在运行，请指定要停止的 task_id")
            task = own[0]

        if task.phase == "persisting":
            raise TaskConflictError("生成结果正在保存，无法停止")
        first_request = not task.cancel_requested
        task.cancel_requested = True
        return task, first_request

    def finish(self, task: GenerationTask, phase: Phase, *, error: Optional[str] = None) -> None:
        self._require_active(task)
        if phase not in ("completed", "error", "cancelled"):
            raise ValueError("Expected a terminal task phase")
        task.phase = phase
        snapshot = self._snapshot(task)
        snapshot.update(error=error, finished_at=self._clock())
        self._recent.pop(task.context.user_id, None)
        self._recent[task.context.user_id] = snapshot
        key = (task.context.user_id, task.context.task_id)
        self._history.pop(key, None)
        self._history[key] = deepcopy(snapshot)
        self._active_tasks.pop(task.context.task_id, None)
        task.runner = None
        task.finished.set()
        self._prune()

    def last_task(self, user_id: int) -> Optional[dict]:
        own = self.active_for_user(user_id)
        if own:
            return self._snapshot(own[-1])
        self._prune()
        return deepcopy(self._recent.get(user_id))

    def active_snapshots(self, user_id: int) -> list[dict]:
        return [self._snapshot(task) for task in self.active_for_user(user_id)]

    def task(self, user_id: int, task_id: str) -> Optional[dict]:
        """One task's snapshot, visible only to its owner, while active or retained in history."""
        active = self._active_tasks.get(task_id)
        if active is not None and active.context.user_id == user_id:
            return self._snapshot(active)
        self._prune()
        return deepcopy(self._history.get((user_id, task_id)))

    def _snapshot(self, task: GenerationTask) -> dict:
        context = task.context
        return {
            "task_id": context.task_id,
            "user_id": context.user_id,
            "session_id": context.session_id,
            "message_id": context.message_id,
            "workflow": context.workflow,
            # Keep the existing reconnect contract; phase distinguishes cancellation.
            "status": "completed" if task.phase == "completed" else (
                "error" if task.phase in ("error", "cancelled") else "running"
            ),
            "phase": task.phase,
            "progress": task.progress,
            "images": list(task.artifacts) if task.phase in ("completed", "cancelled") else [],
            "seeds": list(task.seeds) if task.phase in ("completed", "cancelled") else [],
            "artifact_count": len(task.artifacts),
            "error": None,
            "finished_at": None,
        }

    def _require_active(self, task: GenerationTask) -> None:
        if self._active_tasks.get(task.context.task_id) is not task:
            raise TaskConflictError("生成任务已经结束或已被替换")

    def _prune(self) -> None:
        now = self._clock()
        expired = [user for user, item in self._recent.items() if now - item["finished_at"] >= self._retention]
        for user in expired:
            del self._recent[user]
        while len(self._recent) > self._limit:
            del self._recent[next(iter(self._recent))]
        while self._history and (
            len(self._history) > self._history_limit
            or now - next(iter(self._history.values()))["finished_at"] >= self._history_retention
        ):
            self._history.popitem(last=False)
