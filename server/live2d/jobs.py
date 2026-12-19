"""从图片新建 Live2D 工程的任务：状态流转、制作服务的在线状态和文件。

流程是 列清单 → 用户改清单 → 拆层和补画 → 用户看图层 → 剪件、绑骨、做待机 → 工程。
给做好的角色加动作（kind 为 action）是 写分镜 → 用户改 → 画姿势图（需要时）→ 用户看 → 排动作 → 并进原来的工程。
列清单在后端做；拆层和制作由主机上的制作服务（tools/live2d_worker）用同一个账号的访问令牌来领，所以后端重启不影响它手上的活。
"""
import hashlib
import io
import re
import shutil
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Optional

import numpy as np
from PIL import Image, ImageOps
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from server.live2d.planner import ENGINES, EXTRAS, PlanError, describe, missing_text, normalize_action_plan, normalize_plan
from server.live2d.store import ROOT, ProjectError, decode_png
from server.models import Live2DJob
from utils.file_storage import get_file_storage

JOB_ID = re.compile(r"l2j_[0-9a-f]{24}")
FILE_PATH = re.compile(r"(layers|extras|checks)/[a-z0-9_-]{1,48}\.png")
MODES = ("mixed", *ENGINES)
AGENTS = ("astra", "agy")
MAX_CREDITS = 3000
EFFORTS = ("max", "xhigh", "high")  # Astra 的思考强度；没选时由制作服务决定，默认 max
AGY_MODELS = ("neon", "opus")  # 由 agy 制作时用哪个模型；没选时由制作服务决定，默认 neon
VIEWS = ("front", "side")  # front：正面或四分之三侧面；side：横版游戏用的正侧面（朝右），之后加走、跑、跳
MIN_EDGE, MAX_EDGE = 640, 1280
MAX_OPEN_JOBS = 12
# 制作服务每 25 秒左右来问一次有没有活，忙的时候每几秒报一次进度
PRESENCE_SECONDS = 75
LOST_SECONDS = 300
PLANNING_SECONDS = 1200
DONE_DAYS = 30  # 做完的任务留多久，图层和检查图还能回头看
STARTED = datetime.now()

_presence: dict[int, dict] = {}


# ------------------------------------------------------------------ 制作服务在不在线
def note_worker(user_id: int, worker: str, abilities: Optional[dict] = None) -> None:
    known = _presence.get(user_id, {})
    _presence[user_id] = {"worker": worker, "abilities": abilities if abilities is not None else known.get("abilities", {}), "seen": time.monotonic()}


def worker_state(user_id: int) -> dict:
    known = _presence.get(user_id)
    online = known is not None and time.monotonic() - known["seen"] < PRESENCE_SECONDS
    return {"online": online, "worker": known["worker"] if online else None, "abilities": known["abilities"] if online else {}}


# ------------------------------------------------------------------ 文件
def new_job_id() -> str:
    return f"l2j_{uuid.uuid4().hex[:24]}"


def job_dir(user_id: int, job_id: str) -> Path:
    if not JOB_ID.fullmatch(job_id):
        raise ProjectError("任务编号不对", status_code=404)
    return get_file_storage().upload_dir / ROOT / str(int(user_id)) / job_id


def job_url(user_id: int, job_id: str) -> str:
    return f"/uploads/{ROOT}/{int(user_id)}/{job_id}/"


def store_file(folder: Path, name: str, data: bytes, edge: int = 4096) -> str:
    """存一张图，文件名带内容编码，重画以后网址会变，浏览器不会看到旧图。"""
    if not FILE_PATH.fullmatch(name):
        raise ProjectError("文件名不对")
    data, _ = decode_png(data, name, edge)
    path = folder / f"{name[:-4]}-{hashlib.sha256(data).hexdigest()[:10]}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f".{uuid.uuid4().hex}.part")
    partial.write_bytes(data)
    partial.replace(path)
    return path.relative_to(folder).as_posix()


def content_box(data: bytes, margin: int = 6) -> list[int]:
    """有内容的范围 [左, 上, 宽, 高]，网页上按它裁缩略图。"""
    with Image.open(io.BytesIO(data)) as image:
        left, top, right, bottom = image.convert("RGBA").getchannel("A").point(lambda value: 255 if value > 8 else 0).getbbox() or (0, 0, *image.size)
        left, top = max(0, left - margin), max(0, top - margin)
        return [left, top, min(image.width, right + margin) - left, min(image.height, bottom + margin) - top]


def plain_white(image: Image.Image) -> bool:
    """最外面一圈几乎都是白色，就当作白底。"""
    pixels = np.asarray(image.convert("RGB"))
    border = np.concatenate([pixels[:3].reshape(-1, 3), pixels[-3:].reshape(-1, 3), pixels[:, :3].reshape(-1, 3), pixels[:, -3:].reshape(-1, 3)])
    return float((border.min(axis=1) >= 236).mean()) >= .97


def prepare_source(data: bytes) -> tuple[bytes, bool]:
    """统一成白底 PNG，长边不超过 1280。返回（图片，是否还要抠背景）。"""
    try:
        with Image.open(io.BytesIO(data), formats=["PNG", "JPEG", "WEBP"]) as opened:
            image = ImageOps.exif_transpose(opened).convert("RGBA")
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
        raise ProjectError("这张图打不开，请换成 PNG、JPEG 或 WebP") from error
    if max(image.size) < MIN_EDGE or min(image.size) < 320:
        raise ProjectError(f"图片太小，长边至少要 {MIN_EDGE} 像素")
    if max(image.size) / min(image.size) > 3:
        raise ProjectError("图片太长或太宽，请先裁到只剩一个角色")
    if max(image.size) > MAX_EDGE:
        image.thumbnail((MAX_EDGE, MAX_EDGE), Image.Resampling.LANCZOS)
    base = Image.new("RGBA", image.size, (255, 255, 255, 255))
    base.alpha_composite(image)
    result = base.convert("RGB")
    output = io.BytesIO()
    result.save(output, format="PNG")
    return output.getvalue(), not plain_white(result)


def remove_files(user_id: int, job_id: str) -> None:
    shutil.rmtree(job_dir(user_id, job_id), ignore_errors=True)


# ------------------------------------------------------------------ 读写
def summary(job: Live2DJob) -> dict:
    """推送和列表用的小份数据。"""
    stamp = lambda value: int(value.timestamp() * 1000) if value else None
    base = job_url(job.user_id, job.job_id)
    return {
        "job_id": job.job_id, "kind": job.kind, "name": job.name, "status": job.status, "stage": job.stage, "project_id": job.project_id, "error": job.error,
        "progress": job.progress or {}, "stopping": bool(job.stop_requested), "source_image": base + job.source_file,
        "started_at": stamp(job.started_at), "created_at": stamp(job.created_at), "updated_at": stamp(job.updated_at),
        **({"part": (job.options or {}).get("part")} if job.kind == "redraw" else {}),
        **({"action": (job.report or {}).get("action")} if job.kind == "action" else {}),  # 做好以后加进工程的动作编号
    }


def detail(job: Live2DJob) -> dict:
    plan = {"poses": [], **job.plan} if job.plan else job.plan  # 以前列的清单没有动作姿势这一项
    return {**summary(job), "base_url": job_url(job.user_id, job.job_id), "plan": plan, "options": job.options or {}, "layers": job.layers, "report": job.report}


def clean_options(value: Optional[dict], previous: Optional[dict] = None) -> dict:
    """用户能改的选项：拆层方式、由谁制作、思考强度、agy 用哪个模型、余额上限、对动作的要求、正面还是侧面。"""
    value, options = value or {}, dict(previous or {})
    if value.get("mode") in MODES:
        options["mode"] = value["mode"]
    if value.get("agent") in AGENTS:
        options["agent"] = value["agent"]
    if value.get("effort") in EFFORTS:
        options["effort"] = value["effort"]
    if value.get("model") in AGY_MODELS:
        options["model"] = value["model"]
    if isinstance(value.get("credits"), int) and not isinstance(value.get("credits"), bool):
        options["credits"] = min(MAX_CREDITS, max(0, value["credits"]))
    if isinstance(value.get("wish"), str):
        options["wish"] = value["wish"].strip()[:600]
    if value.get("view") in VIEWS:
        options["view"] = value["view"]
    return {"mode": "mixed", "agent": "astra", "credits": 0, "wish": "", **options}


def edit(job: Live2DJob, *, name: Optional[str] = None, plan: Any = None, options: Optional[dict] = None) -> None:
    require_review(job)
    if name is not None and name.strip():
        job.name = name.strip()[:80]
    if plan is not None:
        try:
            fresh = normalize_action_plan(plan, draft=True) if job.kind == "action" else normalize_plan(plan, draft=True)
        except PlanError as error:
            raise ProjectError(str(error)) from error
        job.layers, job.plan = (job.layers if job.kind == "action" else follow_order(job.layers, job.plan, fresh)), fresh
    if options is not None:
        job.options = clean_options(options, job.options)


def follow_order(layers: Optional[dict], before: Optional[dict], after: dict) -> Optional[dict]:
    """清单里改了某张的前后次序，已经画好的图层跟着改。没改过的保留检查时自动调整的结果。"""
    old = {item["id"]: item["z"] for item in (before or {}).get("images", [])}
    changed = {item["id"]: item["z"] for item in after["images"] if item["id"] in old and item["z"] != old[item["id"]]}
    if not layers or not changed:
        return layers
    moved = [{**{key: value for key, value in layer.items() if key != "note"}, "z": changed[layer["item"]]} if layer.get("item") in changed else layer for layer in layers["layers"]]
    return {**layers, "layers": sorted(moved, key=lambda layer: layer.get("z") or 0)}


def require_review(job: Live2DJob) -> None:
    """在用户手里时才能改。做好的也能改了图层再做一版，原来的工程不动。"""
    if job.status not in ("review", "failed", "done"):
        raise ProjectError("任务正在进行，先停下来再改", status_code=409)


def rest_stage(job: Live2DJob) -> str:
    """停下来以后回到哪一步给用户看。加动作的任务画过姿势图或表情图就是 split。"""
    if job.kind == "redraw":
        return "redraw"
    drawn = (job.layers or {}).get("extras" if job.kind == "action" else "layers")
    return "split" if drawn and any(item.get("file") for item in drawn) else "plan"


def drawn_extras(job: Live2DJob) -> set[str]:
    return {item["id"] for item in (job.layers or {}).get("extras") or [] if item.get("file")}


def queue(job: Live2DJob, stage: str, *, only: Optional[Iterable[str]] = None, notes: Optional[dict] = None) -> None:
    """交给制作服务。only 是这次要重画的几张，不写就画还缺的。"""
    require_review(job)
    if job.kind in ("create", "action"):
        if not job.plan:
            raise ProjectError("还没有清单" if job.kind == "create" else "还没有分镜")
        problem = missing_text(job.plan)
        if problem:
            raise ProjectError(problem)
        job.plan = normalize_action_plan(job.plan) if job.kind == "action" else normalize_plan(job.plan)
        if job.kind == "create" and stage == "build" and rest_stage(job) != "split":
            raise ProjectError("先拆好图层再制作")
        if job.kind == "action" and stage == "build":
            waiting = [item for key in EXTRAS for item in job.plan[key] if item["use"] and item["id"] not in drawn_extras(job)]
            if waiting:
                raise ProjectError(f"先画好{describe(waiting)}，或者在分镜里不用它们")
        ids = {item["id"] for key in ("images", *EXTRAS) for item in job.plan[key]}
        chosen = [item for item in dict.fromkeys(only or []) if item in ids]
        if only is not None and not chosen:
            raise ProjectError("清单里没有要重画的图")
        job.options = {**clean_options(None, job.options), "only": chosen or None, "notes": {key: str(text).strip()[:300] for key, text in (notes or {}).items() if key in ids and str(text).strip()}}
        if stage == "build":
            job.layers = {**(job.layers or {}), "preview": None}
    job.status, job.stage, job.error, job.stop_requested = "queued", stage, None, False
    job.progress = {"text": "等制作服务接手"}
    job.started_at = job.heartbeat_at = None


def revise(job: Live2DJob, prompt: str, *, name: str = "", credits: int = 0) -> None:
    """让做过这个角色的同一个对话接着改，交付时另存成新工程，原来的工程不动。

    要说的话、净用时和已花的余额放进 options["revise"]，制作服务据此接上原来的对话（只认第一次，重启后不会再说一遍）。
    credits 是这次最多再花多少余额。清单和图层改过就接不上，由制作服务报错，不会从头重做。
    """
    text = prompt.strip()
    if job.kind != "create" or job.status != "done" or not job.project_id:
        raise ProjectError("只有做好的角色才能接着改", status_code=409)
    if (job.options or {}).get("agent") == "agy":
        raise ProjectError("agy 做的角色暂时不能接着改")
    if not text:
        raise ProjectError("请写下要改什么")
    report = job.report or {}
    spent = float(report.get("credits") or 0)
    request = {"id": uuid.uuid4().hex[:12], "prompt": text[:4000], "minutes": float(report.get("minutes") or 0), "stalled": float(report.get("stalled") or 0), "credits": spent}
    if name.strip():
        job.name = name.strip()[:80]
    job.options = {**clean_options(None, job.options), "credits": min(MAX_CREDITS, round(spent + max(0, credits))), "revise": request}
    queue(job, "build")


def finish_revise(job: Live2DJob) -> None:
    """接着改结束（交了、停了或失败），去掉这次的请求，下次开始制作时不再接着改。"""
    if (job.options or {}).get("revise"):
        job.options = {key: value for key, value in job.options.items() if key != "revise"}


def stop(job: Live2DJob) -> None:
    if job.status == "queued":
        settle(job, "已停止")
        finish_revise(job)
    elif job.status == "running":
        job.stop_requested = True
    else:
        raise ProjectError("任务没有在进行", status_code=409)


def settle(job: Live2DJob, error: Optional[str] = None) -> None:
    """这一步结束或中断，回到用户手里。"""
    job.status, job.stage = "review", rest_stage(job)
    if job.kind == "redraw" and not job.layers:
        job.status = "failed"
    job.error, job.stop_requested, job.worker, job.heartbeat_at = error, False, None, None


def claim(db: Session, user_id: int, worker: str, accept: Iterable[str]) -> Optional[Live2DJob]:
    """最早排队的一个任务。锁住那一行，两个制作服务不会领到同一个。"""
    job = db.query(Live2DJob).filter(
        Live2DJob.user_id == user_id, Live2DJob.status == "queued", Live2DJob.stage.in_(list(accept)),
    ).order_by(Live2DJob.updated_at, Live2DJob.id).with_for_update(skip_locked=True).first()
    if job is None:
        return None
    job.status, job.worker, job.heartbeat_at, job.started_at = "running", worker, datetime.now(), datetime.now()
    job.progress = {"text": "制作服务已接手"}
    return job


def release_lost(db: Session, user_id: int, worker: Optional[str] = None) -> list[Live2DJob]:
    """制作服务断线太久的任务还给用户。worker 写了名字时，表示它刚重启，手上的活回到队列，它会接着做。"""
    now, lost = datetime.now(), []
    # 后端自己停着的那段时间收不到心跳，从启动的时候重新算
    silent = lambda job: now - max(job.heartbeat_at or now, STARTED) > timedelta(seconds=LOST_SECONDS)
    for job in db.query(Live2DJob).filter(Live2DJob.user_id == user_id, Live2DJob.status.in_(["running", "planning"])):
        if job.status == "planning":
            # 列清单就在后端里跑，后端重启过就一定断了
            if (job.updated_at or now) < max(now - timedelta(seconds=PLANNING_SECONDS), STARTED):
                job.status, job.error = "failed", "列清单时中断了，请重新列一次"
                lost.append(job)
        elif worker is not None and job.worker == worker and not job.stop_requested:
            job.status, job.worker, job.progress = "queued", None, {**(job.progress or {}), "text": "制作服务重启过，正在接着做"}
            lost.append(job)
        elif (worker is not None and job.worker == worker) or silent(job):
            settle(job, "已停止" if job.stop_requested else "制作服务断开了，这一步没有做完，可以重新开始")
            lost.append(job)
    return lost


def merge_layers(current: Optional[dict], update: dict) -> dict:
    """把新画好的图并进来：同一张图的旧图层换掉，其余不动。"""
    result = {"layers": [], "extras": [], **(current or {})}
    for key, same in (("layers", "item"), ("extras", "id")):
        fresh = [item for item in update.get(key) or [] if isinstance(item, dict)]
        if update.get(f"replace_{key}"):
            result[key] = fresh
        elif fresh:
            renewed = {item.get(same) for item in fresh}
            result[key] = [item for item in result[key] if item.get(same) not in renewed] + fresh
    result["layers"] = sorted(result["layers"], key=lambda item: item.get("z") or 0)
    for key in ("score", "missing", "preview"):
        if key in update:
            result[key] = update[key]
    return result


def sweep(db: Session, user_id: int) -> None:
    """删掉很久以前做完的任务、一直没处理的重画，和它们的图层。工程是另外存的，不受影响。"""
    settled = or_(Live2DJob.status == "done", and_(Live2DJob.kind == "redraw", Live2DJob.status.in_(["review", "failed"])))
    discard(db, db.query(Live2DJob).filter(Live2DJob.user_id == user_id, settled, Live2DJob.updated_at < datetime.now() - timedelta(days=DONE_DAYS)))


def discard(db: Session, found: Iterable[Live2DJob]) -> None:
    for job in found:
        db.delete(job)
        remove_files(job.user_id, job.job_id)


def forget_project(db: Session, user_id: int, project_id: str) -> None:
    """工程删掉时，它的重画和加动作的任务也一起删。正在做的那个，制作服务下次报进度就知道了。"""
    discard(db, db.query(Live2DJob).filter(Live2DJob.user_id == user_id, Live2DJob.project_id == project_id, Live2DJob.kind.in_(["redraw", "action"])))
