"""风格迁移的排队：数据库里的 style_candidates 就是队列，后端进程里一个循环按顺序做。

- 同时最多 PARALLEL 个 GPT Image 请求，在有排队的用户之间轮流取，一个人的几百张不会堵住别人。
- 不占生成槽：GPT Image 是外部接口，不用 ComfyUI。聊天里的生图照常排自己的队，两边只共用 Codex 代理。
- 后端重启后，running 的改回 queued 接着做；做到一半的那次调用会重做。
- 出错：
  - 连不上：这张放回队列，不算失败；整个队列连续三次连不上就停下来，等 2、4、8、10 分钟。
    服务器出网断时 Codex 代理会秒失败，不能因此把整批标成失败。
  - 5xx 或返回的图坏了：同一张最多重试三次（30 秒、2 分钟、5 分钟后），再不行就标失败。
  - 429：整个队列停 5 分钟；密钥不对：停 10 分钟。这两种都不算这张的失败。
  - 其他 4xx（比如内容被拒）：这张直接标失败，写明原因。
- 进度推送：私有事件 style_job，在主循环里发出。
- 成品：模型的结果先切回原尺寸存成「模型原图」，再按原图重合成（server/style/compose.py）。
  工程的后处理设置或样例变了，另一个循环把已经转好的按新设置重新处理一遍，不再调模型；
  2026-12-17 以前转的没有单独的模型原图，就把当时的成品当模型原图用。
"""
from __future__ import annotations

import asyncio
import base64
import io
import logging
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

import numpy as np
from PIL import Image
from sqlalchemy import func, or_

from server.models import StyleCandidate, StyleProject, StyleTarget
from server.style import compose, imaging, store, views
from server.style import prompt as prompts

logger = logging.getLogger(__name__)

PARALLEL = 2
SERVER_RETRIES = (30, 120, 300)
OFFLINE_RETRY = 30
OUTAGE_STREAK = 3
OUTAGE_PAUSES = (120, 240, 480, 600)
RATE_PAUSE = 300
AUTH_PAUSE = 600
CALL_TIMEOUT = 300
DEFAULT_SECONDS = 45.0
TICK = 5.0
REFINE_TICK = 30.0
REFINE_BATCH = 8


class CallFailed(Exception):
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


@dataclass
class Job:
    candidate_id: str
    user_id: int
    project_id: str
    target_id: str
    folder: Path
    source: str
    keep_alpha: bool
    group_id: str
    examples: list[dict]
    notes: str
    scale: float
    pairs: tuple = ()  # 组里全部样例，学换色用
    post: compose.Settings = compose.Settings()


@dataclass
class Rework:
    """按现在的设置重新处理一张已经转好的候选。"""
    candidate_id: str
    user_id: int
    project_id: str
    target_id: str
    folder: Path
    source: str
    raw: str
    file: str
    thumbnail: Optional[str]
    metrics: dict
    scale: Optional[float]
    pairs: tuple
    settings: compose.Settings
    key: dict


@dataclass
class Prepared:
    prompt: str
    images: list[str]
    canvas: np.ndarray
    alpha: np.ndarray
    placement: imaging.Placement
    target: Image.Image
    inks: tuple
    request: dict


def gpt_generate(prompt: str, images: list[str]) -> str:
    """调一次 GPT Image，返回结果的 base64。SDK 不自己重试，重试由排队决定。"""
    from utils.config_loader import get_gpt_image_config
    from utils.image_mentions import resolve_image_mentions
    from utils.openai_image import OpenAIImageGenerator

    config = get_gpt_image_config()
    if not config.api_key:
        raise CallFailed("auth", "没有配置 GPT_IMAGE_API_KEY")
    client = OpenAIImageGenerator(api_key=config.api_key, base_url=config.base_url, model=config.model, timeout=CALL_TIMEOUT, max_retries=0)
    results = client.generate(resolve_image_mentions(prompt, images, "ordinal"), images)
    if not results:
        raise CallFailed("server", "GPT Image 没有返回图片")
    return results[0]


def classify(error: BaseException) -> tuple[str, str]:
    """把调用时的异常分成 offline / rate / auth / server / refused / error。"""
    if isinstance(error, CallFailed):
        return error.kind, str(error)
    try:
        import openai
    except ImportError:  # pragma: no cover
        openai = None
    if openai is not None:
        if isinstance(error, openai.RateLimitError):
            return "rate", "GPT Image 限流了"
        if isinstance(error, openai.AuthenticationError):
            return "auth", "GPT Image 的密钥不对"
        if isinstance(error, openai.APIConnectionError):  # 包括 APITimeoutError
            return "offline", "连不上 GPT Image"
        if isinstance(error, openai.APIStatusError):
            status = getattr(error, "status_code", 0) or 0
            if status >= 500:
                return "server", f"GPT Image 出错（{status}）"
            detail = str(getattr(error, "message", "") or error)[:200]
            return "refused", f"GPT Image 拒绝了这张：{detail}"
    if isinstance(error, (asyncio.TimeoutError, TimeoutError)):
        return "server", "GPT Image 超时没有返回"
    if isinstance(error, ConnectionError):
        return "offline", "连不上 GPT Image"
    return "server", f"处理结果时出错：{str(error)[:200] or type(error).__name__}"


def _open(folder: Path, relative: str) -> Image.Image:
    with Image.open(folder / relative) as image:
        return image.convert("RGBA")


def prepare(job: Job) -> Prepared:
    """摆好目标和样例的画布，写好提示词。在线程里跑。"""
    target = _open(job.folder, job.source)
    scale = imaging.fit_scale(target.size, job.scale)
    canvas, alpha, placement = imaging.place(target, scale)
    images = [imaging.png_base64(canvas)]
    for example in job.examples:
        old, new = imaging.example_canvases(_open(job.folder, example["old"]), _open(job.folder, example["new"]), scale)
        images += [imaging.png_base64(old), imaging.png_base64(new)]
    old_inks = [example["ink_old"] for example in job.examples if example.get("ink_old")]
    new_inks = [example["ink_new"] for example in job.examples if example.get("ink_new")]
    inks = (
        np.mean(old_inks, axis=0).tolist() if old_inks else None,
        np.mean(new_inks, axis=0).tolist() if new_inks else None,
    )
    request = {
        "scale": scale, "group_id": job.group_id, "examples": [example["id"] for example in job.examples],
        "prompt_version": prompts.VERSION, "notes": bool(job.notes),
    }
    return Prepared(prompts.build(len(job.examples), job.notes), images, np.array(canvas), alpha, placement, target, inks, request)


def finish(job: Job, prepared: Prepared, output: str) -> dict:
    """切回原尺寸存成模型原图，按原图重合成，算指标、存文件。在线程里跑。"""
    encoded = output.split(",", 1)[1] if output.startswith("data:") else output
    try:
        with Image.open(io.BytesIO(base64.b64decode(encoded))) as opened:
            result = opened.convert("RGBA")
    except Exception as error:
        raise CallFailed("server", "GPT Image 返回的图片打不开") from error
    canvas, metrics = imaging.settle(prepared.canvas, imaging.output_canvas(result), prepared.alpha if job.keep_alpha else None,
                                     prepared.placement.scale, prepared.inks)
    raw = imaging.crop_region(canvas, prepared.placement, prepared.target.size)
    raw_file = store.save(job.folder, "cands", f"{job.candidate_id}_raw", imaging.png_bytes(raw))
    image, info = compose.compose(prepared.target, raw, compose.palette_for(job.folder, job.pairs), job.post)
    file = store.save(job.folder, "cands", job.candidate_id, imaging.png_bytes(image))
    thumb = store.save(job.folder, "cands", f"{job.candidate_id}_t", imaging.png_bytes(imaging.thumbnail(image)))
    request = {**prepared.request, "raw": raw_file, "post": compose.wanted(job.post, job.pairs), "post_info": info}
    return {"file": file, "thumbnail": thumb, "raw": raw_file, "metrics": metrics,
            "flags": compose.problems(metrics, info, prepared.placement.scale, job.post), "request": request}


def rework(job: Rework) -> dict:
    """按现在的设置重新处理一张已经转好的候选（不调模型）。在线程里跑。"""
    image, info = compose.compose(_open(job.folder, job.source), _open(job.folder, job.raw),
                                  compose.palette_for(job.folder, job.pairs), job.settings)
    file = store.save(job.folder, "cands", job.candidate_id, imaging.png_bytes(image))
    thumb = store.save(job.folder, "cands", f"{job.candidate_id}_t", imaging.png_bytes(imaging.thumbnail(image)))
    return {"file": file, "thumbnail": thumb, "info": info, "flags": compose.problems(job.metrics, info, job.scale, job.settings)}


class Runner:
    def __init__(self, sessions, publish: Callable[[int, dict], None], generate: Callable[[str, list[str]], str] = gpt_generate,
                 parallel: int = PARALLEL):
        self.sessions = sessions
        self.publish = publish
        self.generate = generate
        self.parallel = parallel
        self.average = DEFAULT_SECONDS
        self.paused_until = 0.0
        self.pause_reason = ""
        self._streak = 0
        self._outages = 0
        self._active: dict[str, tuple[int, asyncio.Task]] = {}
        self._served: dict[int, int] = {}  # 用户上次轮到是第几次取活，轮流用
        self._turn = 0
        self._wake: Optional[asyncio.Event] = None
        self._refresh: Optional[asyncio.Event] = None
        self._task: Optional[asyncio.Task] = None
        self._refiner: Optional[asyncio.Task] = None

    # -------------------------------------------------------------- 外面用的
    def info(self) -> dict:
        remaining = max(0.0, self.paused_until - time.monotonic())
        return {
            "parallel": self.parallel,
            "seconds": round(self.average, 1),
            "paused": remaining > 0,
            "reason": self.pause_reason if remaining > 0 else "",
            "resume_in": round(remaining),
        }

    def ahead(self, user_id: int) -> int:
        """别人排在前面的数量，估时间用。"""
        with self.sessions() as db:
            return db.query(StyleCandidate.id).filter(StyleCandidate.status.in_(("queued", "running")), StyleCandidate.user_id != user_id).count()

    async def start(self) -> None:
        self._wake = asyncio.Event()
        self._refresh = asyncio.Event()
        released = self.recover()
        if released:
            logger.info("[style] 后端重启，%s 张放回队列", released)
        self._task = asyncio.create_task(self._loop(), name="style-runner")
        self._refiner = asyncio.create_task(self._refine_loop(), name="style-refiner")

    async def stop(self) -> None:
        tasks = [task for task in (self._task, self._refiner, *(task for _, task in self._active.values())) if task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._task = self._refiner = None

    def wake(self) -> None:
        for event in (self._wake, self._refresh):
            if event is not None:
                event.set()

    def refresh(self) -> None:
        """后处理设置或样例改了：让重新处理的循环马上看一遍。"""
        if self._refresh is not None:
            self._refresh.set()

    def recover(self) -> int:
        with self.sessions() as db:
            released = db.query(StyleCandidate).filter(StyleCandidate.status == "running").update(
                {StyleCandidate.status: "queued", StyleCandidate.started_at: None}, synchronize_session=False)
            db.commit()
        return released

    # -------------------------------------------------------------- 循环
    async def _loop(self) -> None:
        while True:
            try:
                await self.fill()
            except asyncio.CancelledError:
                raise
            except Exception:  # 一次取活出错不能让队列停掉
                logger.exception("[style] 取下一张时出错")
            remaining = self.paused_until - time.monotonic()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=min(TICK, remaining) if remaining > 0 else TICK)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    async def fill(self) -> None:
        """空出来的位置都派上活。测试里直接调它。"""
        if time.monotonic() < self.paused_until:
            return
        while len(self._active) < self.parallel:
            found, job = self._claim()
            if not found:
                return
            if job is None:
                continue
            task = asyncio.create_task(self._run(job), name=f"style-{job.candidate_id}")
            self._active[job.candidate_id] = (job.user_id, task)
            task.add_done_callback(lambda _task, key=job.candidate_id: self._done(key))

    def _done(self, candidate_id: str) -> None:
        self._active.pop(candidate_id, None)
        self.wake()

    async def drain(self) -> None:
        """等手上的活都做完（测试用）。"""
        while self._active:
            await asyncio.gather(*(task for _, task in list(self._active.values())), return_exceptions=True)
            await asyncio.sleep(0)

    def _claim(self) -> tuple[bool, Optional[Job]]:
        """取下一张：手上在转的最少、上次轮到得最早的那个人，取他最早排的那张。返回（取到没有，任务）。"""
        now = datetime.now()
        with self.sessions() as db:
            heads = (
                db.query(StyleCandidate.user_id, func.min(StyleCandidate.id))
                .filter(StyleCandidate.status == "queued", or_(StyleCandidate.retry_at.is_(None), StyleCandidate.retry_at <= now))
                .group_by(StyleCandidate.user_id).all()
            )
            if not heads:
                return False, None
            busy = Counter(user for user, _ in self._active.values())
            chosen, first = min(heads, key=lambda row: (busy[row[0]], self._served.get(row[0], -1), row[1]))
            self._turn += 1
            self._served[chosen] = self._turn
            candidate = db.query(StyleCandidate).filter(StyleCandidate.id == first, StyleCandidate.status == "queued").first()
            if candidate is None:
                return True, None
            target = db.query(StyleTarget).filter(StyleTarget.target_id == candidate.target_id).first()
            project = db.query(StyleProject).filter(StyleProject.project_id == candidate.project_id).first()
            job, problem = None, None
            if target is None or project is None:
                problem = "目标已经删掉"
            else:
                group = views.find_group(project.groups, target.group_id)
                examples = views.usable_examples(group)
                if not examples:
                    problem = "参考组里没有可用的样例"
                else:
                    job = Job(
                        candidate_id=candidate.candidate_id, user_id=candidate.user_id, project_id=candidate.project_id,
                        target_id=candidate.target_id, folder=store.project_dir(candidate.user_id, candidate.project_id),
                        source=target.source_file, keep_alpha=bool(target.has_alpha), group_id=group["id"],
                        examples=[dict(example) for example in examples], notes=group.get("notes") or "",
                        scale=views.group_scale(project, group), pairs=compose.example_pairs(group),
                        post=compose.Settings.read(project.settings),
                    )
            if problem:
                candidate.status, candidate.error, candidate.finished_at = "failed", problem, now
            else:
                candidate.status, candidate.started_at, candidate.error = "running", now, None
            db.commit()
            user_id, project_id, target_id = candidate.user_id, candidate.project_id, candidate.target_id
        self.announce(user_id, project_id, [target_id])
        return True, job

    async def _run(self, job: Job) -> None:
        started = time.monotonic()
        try:
            prepared = await asyncio.to_thread(prepare, job)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.exception("[style] 准备 %s 时出错", job.candidate_id)
            self._fail(job, f"准备输入时出错：{str(error)[:200]}")
            return
        try:
            output = await asyncio.wait_for(asyncio.to_thread(self.generate, prepared.prompt, prepared.images), CALL_TIMEOUT + 30)
            result = await asyncio.to_thread(finish, job, prepared, output)
        except asyncio.CancelledError:
            raise  # 后端在关：这张留在 running，下次启动时放回队列
        except Exception as error:
            self._handle(job, error)
            return
        self.average = 0.8 * self.average + 0.2 * (time.monotonic() - started)
        self._streak = self._outages = 0
        self._complete(job, result)

    # -------------------------------------------------------------- 结果
    def _pause(self, seconds: float, reason: str) -> None:
        self.paused_until = max(self.paused_until, time.monotonic() + seconds)
        self.pause_reason = reason
        logger.warning("[style] 队列暂停 %s 秒：%s", seconds, reason)

    def _handle(self, job: Job, error: BaseException) -> None:
        kind, message = classify(error)
        logger.warning("[style] %s 失败（%s）：%s", job.candidate_id, kind, message)
        if kind == "offline":
            self._streak += 1
            if self._streak >= OUTAGE_STREAK:
                pause = OUTAGE_PAUSES[min(self._outages, len(OUTAGE_PAUSES) - 1)]
                self._outages += 1
                self._streak = 0
                self._pause(pause, f"连不上 GPT Image（可能是服务器断网了），{round(pause / 60)} 分钟后再试")
            self._requeue(job, OFFLINE_RETRY, message, count=False)
        elif kind == "rate":
            self._pause(RATE_PAUSE, "GPT Image 限流了，5 分钟后接着转")
            self._requeue(job, 0, message, count=False)
        elif kind == "auth":
            self._pause(AUTH_PAUSE, f"{message}，请联系管理员")
            self._requeue(job, 0, message, count=False)
        elif kind == "server":
            self._requeue(job, None, message, count=True)
        else:
            self._fail(job, message)

    def _requeue(self, job: Job, delay: Optional[float], message: str, count: bool) -> None:
        now = datetime.now()
        with self.sessions() as db:
            candidate = db.query(StyleCandidate).filter(StyleCandidate.candidate_id == job.candidate_id, StyleCandidate.status == "running").first()
            if candidate is None:
                return
            attempts = (candidate.attempts or 0) + (1 if count else 0)
            if delay is None and attempts > len(SERVER_RETRIES):
                candidate.status, candidate.error, candidate.finished_at, candidate.attempts = "failed", message, now, attempts
            else:
                wait = SERVER_RETRIES[attempts - 1] if delay is None else delay
                candidate.status, candidate.started_at, candidate.attempts = "queued", None, attempts
                candidate.retry_at = now + timedelta(seconds=wait) if wait else None
                candidate.error = f"{message}，稍后重试"
            db.commit()
        self.announce(job.user_id, job.project_id, [job.target_id])

    def _fail(self, job: Job, message: str) -> None:
        with self.sessions() as db:
            candidate = db.query(StyleCandidate).filter(StyleCandidate.candidate_id == job.candidate_id, StyleCandidate.status == "running").first()
            if candidate is not None:
                candidate.status, candidate.error, candidate.finished_at = "failed", message, datetime.now()
                db.commit()
        self.announce(job.user_id, job.project_id, [job.target_id])

    def _complete(self, job: Job, result: dict) -> None:
        with self.sessions() as db:
            candidate = db.query(StyleCandidate).filter(StyleCandidate.candidate_id == job.candidate_id).first()
            kept = candidate is not None and candidate.status == "running"
            if kept:
                candidate.status, candidate.finished_at, candidate.error, candidate.retry_at = "done", datetime.now(), None, None
                candidate.file, candidate.thumbnail = result["file"], result["thumbnail"]
                candidate.metrics, candidate.flags, candidate.request = result["metrics"], result["flags"], result["request"]
                db.commit()
            gone = db.query(StyleProject.id).filter(StyleProject.project_id == job.project_id).first() is None
        if not kept:  # 转的时候被停下、删掉了
            store.remove(job.folder, [result["file"], result["thumbnail"], result.get("raw")])
            if gone:
                store.delete_project_files(job.user_id, job.project_id)
            return
        self.announce(job.user_id, job.project_id, [job.target_id])

    # -------------------------------------------------------------- 按新设置重新处理
    async def _refine_loop(self) -> None:
        while True:
            try:
                worked = await self.refine()
            except asyncio.CancelledError:
                raise
            except Exception:  # 一次出错不能让它停掉
                logger.exception("[style] 重新处理时出错")
                worked = 0
            if worked:
                await asyncio.sleep(0)
                continue
            try:
                await asyncio.wait_for(self._refresh.wait(), timeout=REFINE_TICK)
            except asyncio.TimeoutError:
                pass
            self._refresh.clear()

    async def refine(self, limit: int = REFINE_BATCH) -> int:
        """挑几张设置没跟上的重新处理。返回处理了几张；0 表示都是最新的。"""
        jobs = self._stale(limit)
        for job in jobs:
            try:
                result = await asyncio.to_thread(rework, job)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                logger.exception("[style] 重新处理 %s 失败", job.candidate_id)
                self._mark_rework(job, None, str(error)[:200] or type(error).__name__)
                continue
            self._mark_rework(job, result, None)
        return len(jobs)

    async def refine_all(self) -> None:
        """一直做到没有要重新处理的（测试用）。"""
        while await self.refine():
            pass

    def _stale(self, limit: int) -> list[Rework]:
        with self.sessions() as db:
            return [
                Rework(
                    candidate_id=candidate.candidate_id, user_id=candidate.user_id, project_id=candidate.project_id,
                    target_id=candidate.target_id, folder=store.project_dir(candidate.user_id, candidate.project_id),
                    source=target.source_file, raw=(candidate.request or {}).get("raw") or candidate.file, file=candidate.file,
                    thumbnail=candidate.thumbnail, metrics=candidate.metrics or {}, scale=(candidate.request or {}).get("scale"),
                    pairs=pairs, settings=settings, key=key,
                )
                for candidate, target, settings, pairs, key in views.stale_candidates(db, limit=limit)
            ]

    def _mark_rework(self, job: Rework, result: Optional[dict], error: Optional[str]) -> None:
        """存下重新处理的结果；出错时只记下来（不再反复试），原来的成品照留。"""
        with self.sessions() as db:
            candidate = db.query(StyleCandidate).filter(StyleCandidate.candidate_id == job.candidate_id, StyleCandidate.status == "done").first()
            fresh = candidate is not None and candidate.file == job.file
            current = {candidate.file, candidate.thumbnail, (candidate.request or {}).get("raw")} if candidate is not None else set()
            if fresh:
                request = dict(candidate.request or {})
                request["raw"] = job.raw
                if result is None:
                    request["post"] = {**job.key, "error": error}
                else:
                    request["post"], request["post_info"] = job.key, result["info"]
                    candidate.file, candidate.thumbnail, candidate.flags = result["file"], result["thumbnail"], result["flags"]
                candidate.request = request
                db.commit()
        if result is None:
            return
        if fresh:  # 换下来的旧成品删掉；旧版没有单独的模型原图，旧成品留着当模型原图
            keep = {job.raw, result["file"], result["thumbnail"]}
            store.remove(job.folder, [path for path in (job.file, job.thumbnail) if path and path not in keep])
            self.announce(job.user_id, job.project_id, [job.target_id])
        else:  # 处理的时候被删了或者换过了
            store.remove(job.folder, [path for path in (result["file"], result["thumbnail"]) if path not in current])

    def announce(self, user_id: int, project_id: str, target_ids: list[str]) -> None:
        try:
            with self.sessions() as db:
                payload = views.event(db, user_id, project_id, target_ids, self.info())
            if payload:
                self.publish(user_id, payload)
        except Exception:  # 推送失败不影响转换
            logger.exception("[style] 推送进度失败")


_runner: Optional[Runner] = None


def current() -> Optional[Runner]:
    return _runner


def install(runner: Optional[Runner]) -> None:
    global _runner
    _runner = runner
