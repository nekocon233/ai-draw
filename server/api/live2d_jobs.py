"""从图片新建 Live2D 工程、重画单个部件、给做好的角色加动作的接口，以及给主机制作服务用的接口。

制作服务用同一个账号的访问令牌登录，只领得到这个账号的任务。会推送事件的路由都是 async，让事件在主循环里发出。
"""
import asyncio
import base64
import io
import json
from datetime import datetime
from typing import Any, List, Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Request, UploadFile
from PIL import Image
from pydantic import BaseModel, Field
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session, sessionmaker

from server.ai_draw_service import AIDrawService, get_ai_draw_service
from server.api.live2d import _owned as owned_project
from server.api.live2d import _refuse, _unique_name
from server.auth import get_current_user
from server.database import get_db
from server.live2d import additions, jobs, store
from server.live2d.planner import PlanError, action_rig, make_action_plan, make_plan
from server.live2d.store import ProjectError
from server.models import ChatMessage, Live2DJob, Live2DProject, User
from utils.file_storage import get_file_storage
from utils.llm import InvalidImageError, LLMServiceUnavailable
from utils.media_file_references import canonical_upload_url, user_owns_media_path
from utils.video_frames import BackgroundRemovalOptions, apply_background_removal

router = APIRouter(prefix="/live2d")
MAX_SOURCE_BYTES = 30 * 1024 * 1024
CLAIM_SECONDS = 25


class EditJobRequest(BaseModel):
    name: Optional[str] = Field(default=None, max_length=80)
    plan: Optional[dict[str, Any]] = None
    options: Optional[dict[str, Any]] = None


class StartJobRequest(EditJobRequest):
    stage: Literal["split", "build"]
    only: Optional[List[str]] = Field(default=None, max_length=60)
    notes: Optional[dict[str, str]] = None


class ReviseRequest(BaseModel):
    """让同一个对话接着改做好的角色。credits 是这次最多再花多少余额。"""
    prompt: str = Field(min_length=1, max_length=4000)
    name: str = Field(default="", max_length=80)
    credits: int = Field(default=0, ge=0, le=jobs.MAX_CREDITS)


class ReplanRequest(BaseModel):
    wish: str = Field(default="", max_length=600)


class ActionJobRequest(BaseModel):
    """给做好的角色加一个动作。wish 是想要什么动作，name 是动作名（不写由分镜定），options 是由谁做、思考强度、余额上限。"""
    wish: str = Field(min_length=1, max_length=600)
    name: str = Field(default="", max_length=40)
    options: Optional[dict[str, Any]] = None


class RedrawRequest(BaseModel):
    part: str = Field(min_length=1, max_length=40)
    note: str = Field(default="", max_length=300)
    mode: Literal["hidden", "whole"] = "hidden"


class ClaimRequest(BaseModel):
    worker: str = Field(min_length=1, max_length=80)
    accept: List[Literal["split", "build", "redraw"]] = Field(min_length=1, max_length=3)
    abilities: dict[str, Any] = Field(default_factory=dict)
    restarted: bool = False
    wait: float = Field(default=CLAIM_SECONDS, ge=0, le=CLAIM_SECONDS)


class ProgressRequest(BaseModel):
    worker: str = Field(min_length=1, max_length=80)
    text: str = Field(default="", max_length=300)
    percent: Optional[float] = Field(default=None, ge=0, le=100)
    notes: Optional[List[str]] = Field(default=None, max_length=40)
    usage: Optional[dict[str, Any]] = None
    layers: Optional[dict[str, Any]] = None
    options: Optional[dict[str, Any]] = None


class ReleaseRequest(BaseModel):
    """这一步做完（error 为空）、做不下去或应要求停下。"""
    layers: Optional[dict[str, Any]] = None
    error: Optional[str] = Field(default=None, max_length=1000)


def _owned(db: Session, user_id: int, job_id: str, lock: bool = False) -> Live2DJob:
    query = db.query(Live2DJob).filter(Live2DJob.job_id == job_id, Live2DJob.user_id == user_id)
    job = (query.with_for_update() if lock else query).first()
    if job is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return job


def _publish(service: AIDrawService, job: Live2DJob) -> dict:
    service.events.user(job.user_id, "live2d_job", jobs.summary(job))
    return jobs.detail(job)


def _release_lost(db: Session, service: AIDrawService, user_id: int, worker: Optional[str] = None) -> None:
    lost = jobs.release_lost(db, user_id, worker)
    if lost:
        db.commit()
        for job in lost:
            _publish(service, job)


# ------------------------------------------------------------------ 列清单
def _plan_now(folder, source: str, wish: str, cutout: bool, view: str = "front") -> tuple[dict, Optional[str]]:
    """在线程里跑：需要时先抠掉背景，再让大模型看图。返回（清单，新的原图文件）。"""
    path, replaced = folder / source, None
    if cutout:
        with Image.open(path) as opened:
            cut = apply_background_removal([opened.convert("RGBA")], BackgroundRemovalOptions(mode="birefnet"))[0]
        base = Image.new("RGBA", cut.size, (255, 255, 255, 255))
        base.alpha_composite(cut)
        output = io.BytesIO()
        base.convert("RGB").save(output, format="PNG")
        replaced = store.store_image(folder, "source", output.getvalue(), jobs.MAX_EDGE)
        path = folder / replaced
    plan = make_plan(f"data:image/png;base64,{base64.b64encode(path.read_bytes()).decode('ascii')}", wish, view=view)
    if cutout:
        plan["problems"].insert(0, "原图不是白底，已经自动抠掉背景，请看看边缘有没有缺口")
    return plan, replaced


def _plan_action_now(folder, source: str, wish: str, rig: str, side: bool = False) -> dict:
    """在线程里跑：看原图和角色现在的滑块，写新动作的分镜。side 为 True 时是横版游戏的侧面角色。"""
    image = f"data:image/png;base64,{base64.b64encode((folder / source).read_bytes()).decode('ascii')}"
    return make_action_plan(image, rig, wish, side=side)


async def _plan(sessions, service: AIDrawService, user_id: int, job_id: str) -> None:
    with sessions() as db:
        job = db.query(Live2DJob).filter(Live2DJob.job_id == job_id).first()
        if job is None:
            return
        source, options, kind, project_id = job.source_file, dict(job.options or {}), job.kind, job.project_id
        project = db.query(Live2DProject).filter(Live2DProject.project_id == project_id, Live2DProject.user_id == user_id).first() if kind == "action" else None
        rig = action_rig(project.document) if project else ""
        side = bool(project and (project.document.get("character") or {}).get("facing"))
    plan = replaced = error = None
    try:
        if kind == "action":
            if not rig:
                raise ProjectError("工程已经不在了")
            plan = await asyncio.to_thread(_plan_action_now, jobs.job_dir(user_id, job_id), source, options.get("wish", ""), rig, side)
        else:
            plan, replaced = await asyncio.to_thread(_plan_now, jobs.job_dir(user_id, job_id), source, options.get("wish", ""), bool(options.get("cutout")), options.get("view") or "front")
    except LLMServiceUnavailable:
        error = "看图服务暂时没有回应，请稍后重新列一次"
    except (PlanError, ProjectError, InvalidImageError) as problem:
        error = str(problem)
    except Exception as problem:  # 列清单失败不能让任务一直停在“正在列清单”
        print(f"[live2d] 列清单失败: {problem!r}")
        error = "分镜没有写出来，请重新写一次" if kind == "action" else "清单没有列出来，请重新列一次"
    with sessions() as db:
        job = db.query(Live2DJob).filter(Live2DJob.job_id == job_id, Live2DJob.status == "planning").with_for_update().first()
        if job is None:
            if db.query(Live2DJob.id).filter(Live2DJob.job_id == job_id).first() is None:
                jobs.remove_files(user_id, job_id)  # 列清单途中被用户删了，抠好背景的图可能是删完才写进去的
            return
        if plan is None:
            job.status, job.error = "failed", error
        else:
            job.plan, job.status, job.error = plan, "review", None
            if job.kind == "action":
                if not (job.options or {}).get("named") and plan["name"]:
                    job.name = plan["name"]
            elif job.name == "新角色" and plan["name"]:
                job.name = _unique_name(db, user_id, plan["name"])
            if replaced:
                job.source_file, job.options = replaced, {**options, "cutout": False}
        job.progress = None
        db.commit()
        _publish(service, job)


def _schedule_plan(background: BackgroundTasks, db: Session, service: AIDrawService, job: Live2DJob) -> None:
    background.add_task(_plan, sessionmaker(bind=db.get_bind(), expire_on_commit=False), service, job.user_id, job.job_id)


# ------------------------------------------------------------------ 用户
@router.get("/jobs")
async def list_jobs(
    project_id: str = "", current_user: User = Depends(get_current_user), db: Session = Depends(get_db), service: AIDrawService = Depends(get_ai_draw_service),
) -> dict:
    """还没做完的新建任务，redraws 是所有工程里正在画的重画和正在做的加动作。

    写了 project_id 时 jobs 换成这个工程里还没处理的重画，made_by 是做出它的那个任务，actions 是给它加动作的任务（最近的在前）。

    enabled 表示这个账号能用自动制作：有自己的制作服务在线，或者以前用过。别的账号看不到相关按钮。
    """
    _release_lost(db, service, current_user.id)
    jobs.sweep(db, current_user.id)
    db.commit()
    mine = db.query(Live2DJob).filter(Live2DJob.user_id == current_user.id)
    wanted = [Live2DJob.kind == "redraw", Live2DJob.project_id == project_id] if project_id else [Live2DJob.kind == "create", Live2DJob.status != "done"]
    found = mine.filter(*wanted).order_by(Live2DJob.updated_at.desc()).all()
    # 所有工程里正在做的重画和加动作，做完了好提醒
    active = mine.filter(or_(and_(Live2DJob.kind == "redraw", Live2DJob.status.in_(["queued", "running"])), and_(Live2DJob.kind == "action", Live2DJob.status.in_(["planning", "queued", "running"])))).all()
    state = jobs.worker_state(current_user.id)
    maker = mine.filter(Live2DJob.kind == "create", Live2DJob.project_id == project_id).first() if project_id else None
    acting = mine.filter(Live2DJob.kind == "action", Live2DJob.project_id == project_id).order_by(Live2DJob.updated_at.desc()).limit(30).all() if project_id else []
    return {
        "jobs": [jobs.summary(job) for job in found], "worker": state, "enabled": state["online"] or db.query(mine.exists()).scalar(), "made_by": maker.job_id if maker else None,
        "redraws": [jobs.summary(job) for job in active], "actions": [jobs.summary(job) for job in acting],
    }


@router.post("/jobs")
async def create_job(
    background: BackgroundTasks,
    file: Optional[UploadFile] = File(default=None),
    url: str = Form(default="", max_length=1000),
    message_id: str = Form(default="", max_length=50),
    wish: str = Form(default="", max_length=600),
    view: Literal["front", "side"] = Form(default="front"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    service: AIDrawService = Depends(get_ai_draw_service),
) -> dict:
    """用一张聊天结果（url）或上传的图开始新建，马上去列清单。view 为 side 时是横版游戏用的正侧面角色（朝右）。"""
    if db.query(Live2DJob.id).filter(Live2DJob.user_id == current_user.id, Live2DJob.kind == "create", Live2DJob.status != "done").count() >= jobs.MAX_OPEN_JOBS:
        raise HTTPException(status_code=409, detail=f"最多同时留 {jobs.MAX_OPEN_JOBS} 个没做完的任务，请先删除不用的")
    if file is not None:
        data = await file.read(MAX_SOURCE_BYTES + 1)
    else:
        path = canonical_upload_url(url)
        if not path or not user_owns_media_path(db, current_user.id, path):
            raise HTTPException(status_code=403, detail="只能用自己的图片")
        target = get_file_storage().upload_dir / path.removeprefix("/uploads/")
        if not target.is_file():
            raise HTTPException(status_code=404, detail="图片文件已经不在了")
        data = await asyncio.to_thread(target.read_bytes)
    if len(data) > MAX_SOURCE_BYTES:
        raise HTTPException(status_code=413, detail="图片不能超过 30MB")
    job_id = jobs.new_job_id()
    folder = jobs.job_dir(current_user.id, job_id)
    try:
        source, cutout = await asyncio.to_thread(jobs.prepare_source, data)
        source_file = store.store_image(folder, "source", source, jobs.MAX_EDGE)
    except ProjectError as error:
        jobs.remove_files(current_user.id, job_id)
        raise _refuse(error) from error
    reply = db.query(ChatMessage).filter(ChatMessage.message_id == message_id, ChatMessage.user_id == current_user.id).first() if message_id else None
    job = Live2DJob(
        job_id=job_id, user_id=current_user.id, name="新角色", status="planning", stage="plan", source_file=source_file,
        options={**jobs.clean_options({"wish": wish, "view": view}), "cutout": cutout}, progress={"text": "正在看图列清单"},
        source_session_id=reply.session_id if reply else None, source_message_id=reply.message_id if reply else None,
    )
    db.add(job)
    db.commit()
    _schedule_plan(background, db, service, job)
    return _publish(service, job)


@router.get("/jobs/{job_id}")
async def get_job(job_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db), service: AIDrawService = Depends(get_ai_draw_service)) -> dict:
    _release_lost(db, service, current_user.id)
    return {**jobs.detail(_owned(db, current_user.id, job_id)), "worker": jobs.worker_state(current_user.id)}


@router.put("/jobs/{job_id}")
async def edit_job(job_id: str, request: EditJobRequest, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    job = _owned(db, current_user.id, job_id, lock=True)
    try:
        jobs.edit(job, name=request.name, plan=request.plan, options=request.options)
    except ProjectError as error:
        raise _refuse(error) from error
    db.commit()
    return jobs.detail(job)


@router.post("/jobs/{job_id}/plan")
async def replan(
    job_id: str, request: ReplanRequest, background: BackgroundTasks,
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db), service: AIDrawService = Depends(get_ai_draw_service),
) -> dict:
    """重新列清单，可以带上对动作的要求。"""
    job = _owned(db, current_user.id, job_id, lock=True)
    try:
        jobs.require_review(job)
        if job.kind not in ("create", "action"):
            raise ProjectError("这个任务没有清单")
    except ProjectError as error:
        raise _refuse(error) from error
    job.status, job.stage, job.error, job.progress = "planning", "plan", None, {"text": "正在写分镜" if job.kind == "action" else "正在看图列清单"}
    job.options = jobs.clean_options({"wish": request.wish}, job.options)
    db.commit()
    _schedule_plan(background, db, service, job)
    return _publish(service, job)


@router.post("/jobs/{job_id}/start")
async def start_job(
    job_id: str, request: StartJobRequest,
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db), service: AIDrawService = Depends(get_ai_draw_service),
) -> dict:
    """开始拆层或制作，顺便保存清单和选项的改动。"""
    if not jobs.worker_state(current_user.id)["online"]:
        raise HTTPException(status_code=503, detail="制作服务没有在线，请稍后再试")
    job = _owned(db, current_user.id, job_id, lock=True)
    try:
        jobs.edit(job, name=request.name, plan=request.plan, options=request.options)
        jobs.finish_revise(job)  # 照常开始的制作不接着上一次的对话改
        jobs.queue(job, request.stage, only=request.only, notes=request.notes)
    except ProjectError as error:
        raise _refuse(error) from error
    db.commit()
    _wake(current_user.id)
    return _publish(service, job)


@router.post("/jobs/{job_id}/revise")
async def revise_job(
    job_id: str, request: ReviseRequest,
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db), service: AIDrawService = Depends(get_ai_draw_service),
) -> dict:
    """让做过这个角色的对话接着改，交付时另存成新工程。"""
    if not jobs.worker_state(current_user.id)["online"]:
        raise HTTPException(status_code=503, detail="制作服务没有在线，请稍后再试")
    job = _owned(db, current_user.id, job_id, lock=True)
    try:
        jobs.revise(job, request.prompt, name=request.name, credits=request.credits)
    except ProjectError as error:
        raise _refuse(error) from error
    db.commit()
    _wake(current_user.id)
    return _publish(service, job)


@router.post("/jobs/{job_id}/stop")
async def stop_job(job_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db), service: AIDrawService = Depends(get_ai_draw_service)) -> dict:
    job = _owned(db, current_user.id, job_id, lock=True)
    try:
        jobs.stop(job)
    except ProjectError as error:
        raise _refuse(error) from error
    db.commit()
    return _publish(service, job)


@router.post("/jobs/{job_id}/layers/{item_id}")
async def upload_layer(
    job_id: str, item_id: str, file: UploadFile = File(...),
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db), service: AIDrawService = Depends(get_ai_draw_service),
) -> dict:
    """换上自己画的一层：和原图一样大的透明 PNG。"""
    user_id, data = current_user.id, await file.read(store.MAX_IMAGE_BYTES + 1)
    folder = jobs.job_dir(user_id, job_id)

    def target_of(job: Live2DJob) -> dict:
        jobs.require_review(job)
        target = next((layer for layer in (job.layers or {}).get("layers") or [] if layer.get("name") == item_id), None)
        if target is None:
            raise ProjectError("没有这一层", status_code=404)
        return target

    def keep(source_file: str, label: str) -> dict:
        with Image.open(folder / source_file) as source:
            size = source.size
        picture, found = store.decode_png(data, label, 4096)
        if found != size:
            raise ProjectError(f"大小要和原图一样：原图 {size[0]}×{size[1]}，这张 {found[0]}×{found[1]}")
        return {"file": jobs.store_file(folder, f"layers/{item_id}.png", picture), "box": jobs.content_box(picture), "size": list(size)}

    try:
        job = _owned(db, user_id, job_id)
        source_file, label = job.source_file, target_of(job)["label"]
        db.rollback()
        saved = await asyncio.to_thread(keep, source_file, label)
        job = _owned(db, user_id, job_id, lock=True)
        target = target_of(job)
    except ProjectError as error:
        raise _refuse(error) from error
    fresh = {**target, **saved, "engine": "manual", "check": {"ok": True}}
    job.layers = {**job.layers, "layers": [fresh if layer is target else layer for layer in job.layers["layers"]]}
    db.commit()
    return _publish(service, job)


@router.delete("/jobs/{job_id}")
async def delete_job(job_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    """连文件一起删。正在做的时候要先停下来。"""
    job = _owned(db, current_user.id, job_id, lock=True)
    if job.status == "running":
        raise HTTPException(status_code=409, detail="任务正在进行，先停下来再删")
    db.delete(job)
    db.commit()
    jobs.remove_files(current_user.id, job_id)
    return {"success": True}


@router.post("/projects/{project_id}/actions")
async def create_action_job(
    project_id: str, request: ActionJobRequest, background: BackgroundTasks,
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db), service: AIDrawService = Depends(get_ai_draw_service),
) -> dict:
    """给这个工程的角色加一个动作：先看原图写分镜，用户看过再画姿势图、排动作，做好以后并进这个工程。"""
    project = owned_project(db, current_user.id, project_id)
    if not project.source_file:
        raise HTTPException(status_code=422, detail="这个工程没有原图，不能让 AI 加动作")
    if db.query(Live2DJob.id).filter(Live2DJob.user_id == current_user.id, Live2DJob.kind == "action", Live2DJob.status != "done").count() >= jobs.MAX_OPEN_JOBS:
        raise HTTPException(status_code=409, detail=f"最多同时留 {jobs.MAX_OPEN_JOBS} 个没做完的加动作任务，请先删除不用的")
    source = store.project_dir(current_user.id, project_id) / project.source_file
    db.rollback()
    job_id = jobs.new_job_id()
    try:
        source_file = await asyncio.to_thread(lambda: store.store_image(jobs.job_dir(current_user.id, job_id), "source", source.read_bytes(), 8192))
    except (OSError, ProjectError) as error:
        jobs.remove_files(current_user.id, job_id)
        raise HTTPException(status_code=422, detail="工程的原图读不出来") from error
    name = request.name.strip()[:40]
    job = Live2DJob(
        job_id=job_id, user_id=current_user.id, kind="action", name=name or "新动作", status="planning", stage="plan", project_id=project_id, source_file=source_file,
        options={**jobs.clean_options({**(request.options or {}), "wish": request.wish}), "named": bool(name)}, progress={"text": "正在写分镜"},
    )
    db.add(job)
    db.commit()
    _schedule_plan(background, db, service, job)
    return _publish(service, job)


@router.post("/projects/{project_id}/redraw")
async def redraw_part(
    project_id: str, request: RedrawRequest,
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db), service: AIDrawService = Depends(get_ai_draw_service),
) -> dict:
    """用 Nano Banana 重画工程里的一件。hidden 只补被挡住的地方，whole 整件换掉。结果先给用户看，不直接改工程。"""
    project = owned_project(db, current_user.id, project_id)
    part = next((item for item in project.document["character"]["parts"] if item["id"] == request.part), None)
    if part is None:
        raise HTTPException(status_code=404, detail="没有这个部件，请先等工程保存完")
    if not project.source_file:
        raise HTTPException(status_code=422, detail="这个工程没有原图，不能重画")
    if not jobs.worker_state(current_user.id)["online"]:
        raise HTTPException(status_code=503, detail="制作服务没有在线，请稍后再试")
    group = next((item["label"] for item in project.document["character"].get("groups") or [] if part["id"] in item["parts"]), "")
    job_id = jobs.new_job_id()
    folder = jobs.job_dir(current_user.id, job_id)
    source_file = store.store_image(folder, "source", (store.project_dir(current_user.id, project_id) / project.source_file).read_bytes(), 8192)
    job = Live2DJob(
        job_id=job_id, user_id=current_user.id, kind="redraw", name=f"重画{part['label']}"[:80], status="review", stage="redraw", project_id=project_id, source_file=source_file,
        options={"part": part["id"], "label": part["label"], "group": group, "note": request.note.strip(), "mode": request.mode},
    )
    jobs.queue(job, "redraw")
    db.add(job)
    db.commit()
    _wake(current_user.id)
    return _publish(service, job)


# ------------------------------------------------------------------ 制作服务
_waiting: dict[int, asyncio.Event] = {}


def _wake(user_id: int) -> None:
    """有新活了，让正在等的制作服务马上来领。"""
    event = _waiting.get(user_id)
    if event is not None:
        event.set()


def _claimed(job: Live2DJob) -> dict:
    return {**jobs.detail(job), "source_session_id": job.source_session_id}


@router.post("/worker/claim")
async def claim_job(
    request: ClaimRequest, http: Request, current_user: User = Depends(get_current_user), db: Session = Depends(get_db), service: AIDrawService = Depends(get_ai_draw_service),
) -> dict:
    """领一个任务；没有就等一会儿再回答，等的时候有新任务会立刻返回。

    制作服务可能在等的时候重启了，所以领之前先看对面还在不在，免得任务交给一个没人听的连接。
    """
    user_id = current_user.id
    jobs.note_worker(user_id, request.worker, request.abilities)
    _release_lost(db, service, user_id, request.worker if request.restarted else None)
    deadline = asyncio.get_running_loop().time() + request.wait
    while True:
        event = _waiting.setdefault(user_id, asyncio.Event())
        event.clear()
        if await http.is_disconnected():
            return {"job": None}
        job = jobs.claim(db, user_id, request.worker, request.accept)
        if job is not None:
            db.commit()
            _publish(service, job)
            return {"job": _claimed(job)}
        db.rollback()  # 等待期间不占着数据库连接
        left = deadline - asyncio.get_running_loop().time()
        if left <= 0:
            return {"job": None}
        try:
            await asyncio.wait_for(event.wait(), left)
        except asyncio.TimeoutError:
            pass
        jobs.note_worker(user_id, request.worker)


def _running(db: Session, user_id: int, job_id: str, worker: Optional[str] = None, lock: bool = True) -> Live2DJob:
    """这些路由都在主循环里跑。锁住任务行以后不能再 await：报进度的请求会在主循环上等这把锁，两边就互相等死了。"""
    job = _owned(db, user_id, job_id, lock=lock)
    if job.status != "running" or (worker is not None and job.worker != worker):
        raise HTTPException(status_code=409, detail="这个任务已经不归你做了")
    return job


@router.post("/worker/jobs/{job_id}/progress")
async def report_progress(
    job_id: str, request: ProgressRequest, current_user: User = Depends(get_current_user), db: Session = Depends(get_db), service: AIDrawService = Depends(get_ai_draw_service),
) -> dict:
    """报进度，也是心跳。返回 stop 为 true 时要停下来。"""
    jobs.note_worker(current_user.id, request.worker)
    job = _running(db, current_user.id, job_id, request.worker)
    job.heartbeat_at = datetime.now()
    progress = {**(job.progress or {}), **{key: value for key, value in (("text", request.text), ("percent", request.percent), ("notes", request.notes), ("usage", request.usage)) if value not in (None, "")}}
    job.progress = progress
    if request.layers is not None:
        job.layers = jobs.merge_layers(job.layers, request.layers)
    if request.options:
        job.options = {**(job.options or {}), **{key: value for key, value in request.options.items() if key == "chat_session"}}
    db.commit()
    _publish(service, job)
    return {"stop": bool(job.stop_requested)}


@router.post("/worker/jobs/{job_id}/files")
async def upload_job_file(
    job_id: str, path: str = Form(max_length=80), file: UploadFile = File(...), current_user: User = Depends(get_current_user), db: Session = Depends(get_db),
) -> dict:
    user_id = current_user.id
    _running(db, user_id, job_id, lock=False)
    db.rollback()
    data = await file.read(store.MAX_IMAGE_BYTES + 1)
    try:
        return {"file": await asyncio.to_thread(jobs.store_file, jobs.job_dir(user_id, job_id), path, data)}
    except ProjectError as error:
        raise _refuse(error) from error


@router.post("/worker/jobs/{job_id}/release")
async def release_job(
    job_id: str, request: ReleaseRequest, current_user: User = Depends(get_current_user), db: Session = Depends(get_db), service: AIDrawService = Depends(get_ai_draw_service),
) -> dict:
    """这一步结束，交回给用户看。"""
    job = _running(db, current_user.id, job_id)
    if request.layers is not None:
        job.layers = jobs.merge_layers(job.layers, request.layers)
    jobs.settle(job, request.error)
    job.options = {**(job.options or {}), "only": None, "notes": {}}
    jobs.finish_revise(job)
    job.progress = None
    db.commit()
    _publish(service, job)
    return {"success": True}


@router.post("/worker/jobs/{job_id}/project")
async def deliver_project(
    job_id: str, file: UploadFile = File(...), report: str = Form(default="{}", max_length=100_000),
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db), service: AIDrawService = Depends(get_ai_draw_service),
) -> dict:
    """交工程包，任务完成。"""
    user_id = current_user.id
    _running(db, user_id, job_id, lock=False)
    db.rollback()
    data = await file.read(store.MAX_BUNDLE_BYTES + 1)
    project_id = store.new_project_id()
    folder = store.project_dir(user_id, project_id)
    try:
        if len(data) > store.MAX_BUNDLE_BYTES:
            raise ProjectError("工程包太大", status_code=413)
        bundle = await asyncio.to_thread(store.read_bundle, data)
        document, source_file = await asyncio.to_thread(store.unpack, folder, bundle)
        facts = json.loads(report)
        job = _running(db, user_id, job_id)  # 存文件的时候任务可能被删掉或停下了
        project = Live2DProject(
            project_id=project_id, user_id=user_id, name=_unique_name(db, user_id, job.name), part_count=len(document["character"]["parts"]),
            document=document, original=document, source_file=source_file, source_session_id=job.source_session_id, source_message_id=job.source_message_id,
        )
        job.status, job.project_id, job.report, job.progress, job.error = "done", project_id, facts if isinstance(facts, dict) else {}, None, None
        jobs.finish_revise(job)
        db.add(project)
        db.commit()
    except (ProjectError, ValueError) as error:
        store.remove_project(folder)
        raise _refuse(error if isinstance(error, ProjectError) else ProjectError("检查结果格式不对")) from error
    except Exception:
        store.remove_project(folder)
        raise
    _publish(service, job)
    return {"project_id": project_id}


@router.post("/worker/jobs/{job_id}/action")
async def deliver_action(
    job_id: str, file: UploadFile = File(...), report: str = Form(default="{}", max_length=100_000),
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db), service: AIDrawService = Depends(get_ai_draw_service),
) -> dict:
    """交新动作：并进工程现在的样子，存成新的一版，任务完成。

    贴图先写进工程目录，然后才锁任务和工程这两行；锁住以后不再 await，并进去、检查、存盘一气呵成。
    """
    user_id = current_user.id
    job = _running(db, user_id, job_id, lock=False)
    project_id = job.project_id
    if job.kind != "action" or not project_id:
        raise HTTPException(status_code=409, detail="这个任务不是加动作")
    db.rollback()
    data = await file.read(store.MAX_BUNDLE_BYTES + 1)
    folder = store.project_dir(user_id, project_id)
    try:
        if len(data) > store.MAX_BUNDLE_BYTES:
            raise ProjectError("动作包太大", status_code=413)
        package = await asyncio.to_thread(additions.read_package, data)
        stored = await asyncio.to_thread(additions.store_textures, folder, package)
        facts = json.loads(report)
        job = _running(db, user_id, job_id)
        project = owned_project(db, user_id, project_id, lock=True)
        merged, action_id = additions.merge(project.document, package, stored)
        document = store.check_document(merged)
        store.require_textures(folder, document)
        before = project.revision
        project.document, project.part_count, project.revision = document, len(document["character"]["parts"]), before + 1
        job.status, job.report, job.progress, job.error = "done", {**(facts if isinstance(facts, dict) else {}), "action": action_id, "revision": [before, before + 1]}, None, None
        db.commit()
    except (ProjectError, ValueError) as error:
        db.rollback()
        raise _refuse(error if isinstance(error, ProjectError) else ProjectError("检查结果格式不对")) from error
    _publish(service, job)
    return {"action": action_id, "revision": before + 1}
