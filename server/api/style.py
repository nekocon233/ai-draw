"""风格迁移接口（/api/style）：工程、参考组、目标、开始和停止转换。

要登录，只能动自己的工程。会推送事件的路由都是 async，让事件在主循环里发出；
图片处理放进线程，数据库行锁不跨 await。
"""
from __future__ import annotations

import asyncio
import copy
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Optional

import numpy as np
from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, UploadFile
from PIL import Image
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from server.ai_draw_service import AIDrawService, get_ai_draw_service
from server.auth import get_current_user
from server.database import get_db
from server.models import StyleCandidate, StyleProject, StyleTarget, User
from server.style import compose, imaging, runner, store, views
from server.style import prompt as prompts
from server.style.store import StyleError

router = APIRouter(prefix="/style")
REFERENCE_FORMATS = ("PNG", "JPEG", "WEBP")
MAX_GROUPS = 20
MAX_EXAMPLES = 12
DEFAULT_QUEUE = {"parallel": runner.PARALLEL, "seconds": runner.DEFAULT_SECONDS, "paused": False, "reason": "", "resume_in": 0}


# ------------------------------------------------------------------ 请求
class ProjectCreate(BaseModel):
    name: str = Field(default="", max_length=80)


class PostPatch(BaseModel):
    """成品怎么处理（server/style/compose.py）。改了以后，已经转好的会按新设置重新处理，不再调模型。"""
    mode: Optional[Literal["compose", "raw"]] = None
    colors: Optional[Literal["examples", "model", "original"]] = None
    texture: Optional[float] = Field(default=None, ge=0, le=1)
    restore: Optional[bool] = None


class SettingsPatch(BaseModel):
    count: Optional[int] = Field(default=None, ge=1, le=4)
    scale: Optional[float] = Field(default=None, ge=0.25, le=4)  # 传 null 表示改回自动
    post: Optional[PostPatch] = None  # 传 null 表示恢复默认


class ProjectPatch(BaseModel):
    name: Optional[str] = Field(default=None, max_length=80)
    settings: Optional[SettingsPatch] = None


class Align(BaseModel):
    s: float = Field(gt=0.1, lt=10)
    dx: float = Field(ge=-20000, le=20000)
    dy: float = Field(ge=-20000, le=20000)


class GroupPatch(BaseModel):
    name: Optional[str] = Field(default=None, max_length=40)
    notes: Optional[str] = Field(default=None, max_length=600)
    order: Optional[list[str]] = Field(default=None, max_length=MAX_EXAMPLES)
    enabled: Optional[dict[str, bool]] = None
    align: Optional[dict[str, Align]] = None


class TargetsPatch(BaseModel):
    target_ids: list[str] = Field(default_factory=list, max_length=store.MAX_TARGETS)
    group_id: Optional[str] = None
    picks: dict[str, Optional[str]] = Field(default_factory=dict)


class TargetIds(BaseModel):
    target_ids: list[str] = Field(min_length=1, max_length=store.MAX_TARGETS)


class ExampleRequest(BaseModel):
    group_id: Optional[str] = None


class RunRequest(BaseModel):
    target_ids: Optional[list[str]] = Field(default=None, max_length=store.MAX_TARGETS)
    count: int = Field(default=2, ge=1, le=4)


# ------------------------------------------------------------------ 公用
def _refuse(error: StyleError):
    raise HTTPException(status_code=error.status_code, detail=str(error)) from error


def _owned(db: Session, user_id: int, project_id: str, lock: bool = False) -> StyleProject:
    query = db.query(StyleProject).filter(StyleProject.project_id == project_id, StyleProject.user_id == user_id)
    # 加锁时重新读一遍：前面等图片处理的时候，别的请求可能已经改过参考组
    project = (query.with_for_update().populate_existing() if lock else query).first()
    if project is None:
        raise HTTPException(status_code=404, detail="工程不存在")
    return project


def _folder(project: StyleProject) -> Path:
    return store.project_dir(project.user_id, project.project_id)


def _queue() -> dict:
    current = runner.current()
    return current.info() if current else dict(DEFAULT_QUEUE)


def _ahead(db: Session, user_id: int) -> int:
    return db.query(StyleCandidate.id).filter(StyleCandidate.status.in_(("queued", "running")), StyleCandidate.user_id != user_id).count()


def _detail(db: Session, project: StyleProject) -> dict:
    return views.project_detail(db, project, {**_queue(), "ahead": _ahead(db, project.user_id)})


def _publish(service: AIDrawService, db: Session, project: StyleProject, target_ids=()) -> None:
    payload = views.event(db, project.user_id, project.project_id, target_ids, _queue())
    if payload:
        service.events.user(project.user_id, "style_job", payload)


def _refresh() -> None:
    """后处理设置或样例变了：已经转好的按新的重新处理（在排队的后台循环里做，不调模型）。"""
    current = runner.current()
    if current:
        current.refresh()


def _unique_name(db: Session, user_id: int, wanted: str) -> str:
    wanted = (wanted or "").strip()[:72] or "风格迁移"
    taken = {name for (name,) in db.query(StyleProject.name).filter(StyleProject.user_id == user_id).all()}
    if wanted not in taken:
        return wanted
    number = 2
    while f"{wanted} {number}" in taken:
        number += 1
    return f"{wanted} {number}"


def _touch(project: StyleProject) -> None:
    project.revision = (project.revision or 1) + 1
    project.updated_at = datetime.now()


def _find_group(groups: list, group_id: Optional[str]) -> dict:
    group = views.find_group(groups, group_id)
    if group is None:
        raise HTTPException(status_code=404, detail="参考组不存在")
    return group


async def _read(upload: UploadFile, where: str) -> bytes:
    data = await upload.read(store.MAX_ZIP_BYTES + 1)
    if len(data) > store.MAX_ZIP_BYTES:
        raise HTTPException(status_code=413, detail=f"{where}太大")
    return data


# ------------------------------------------------------------------ 图片处理（在线程里跑）
def _store_example(folder: Path, old: Image.Image, raw: Image.Image, aligned: Image.Image, align: dict, source: str) -> dict:
    example_id = store.new_id("ste")
    old_file = store.save(folder, "refs", f"{example_id}_old", imaging.png_bytes(old))
    return {
        "id": example_id,
        "old": old_file,
        "raw": store.save(folder, "refs", f"{example_id}_raw", imaging.png_bytes(raw)),
        "new": store.save(folder, "refs", f"{example_id}_new", imaging.png_bytes(aligned)),
        "lines": store.save(folder, "refs", f"{example_id}_lines", imaging.png_bytes(imaging.line_overlay(old))),
        "size": list(old.size),
        "align": align,
        "enabled": source == "target" or align["iou"] >= imaging.DESIGN_CHANGED_IOU,
        "line_width": imaging.line_width(old),
        "ink_old": imaging.ink_lab(old),
        "ink_new": imaging.ink_lab(aligned),
        "source": source,
    }


def _make_examples(folder: Path, old_data: bytes, new_data: bytes) -> list[dict]:
    old = store.open_image(old_data, "旧图", REFERENCE_FORMATS)
    new = store.open_image(new_data, "新图", REFERENCE_FORMATS)
    try:
        pairs = imaging.pair_pieces(imaging.split_objects(old), imaging.split_objects(new))
    except ValueError as error:
        raise StyleError(str(error)) from error
    if not pairs:
        raise StyleError("旧图和新图里的东西对不上")
    examples = []
    for old_piece, new_piece in pairs:
        try:
            aligned, align = imaging.align_pair(old_piece.image, new_piece.image)
        except ValueError as error:
            raise StyleError(f"新旧两张对不上：{error}") from error
        examples.append(_store_example(folder, old_piece.image, new_piece.image, aligned, align, "upload"))
    return examples


def _realign(folder: Path, example: dict, align: dict) -> dict:
    with Image.open(folder / example["old"]) as opened:
        old = opened.convert("RGBA")
    with Image.open(folder / example["raw"]) as opened:
        raw = opened.convert("RGBA")
    aligned, measured = imaging.align_pair(old, raw, align)
    # 只返回改了的几项，别的（比如这次一起改的「启用」）不能被旧值盖掉
    return {"new": store.save(folder, "refs", f"{example['id']}_new", imaging.png_bytes(aligned)),
            "align": measured, "ink_new": imaging.ink_lab(aligned)}


def _process_target(folder: Path, name: str, data: bytes) -> dict:
    image = store.open_image(data, name, ("PNG",))
    target_id = store.new_id("stt")
    return {
        "target_id": target_id,
        "name": name,
        "source_file": store.save(folder, "targets", target_id, imaging.png_bytes(image)),
        "thumbnail": store.save(folder, "targets", f"{target_id}_t", imaging.png_bytes(imaging.thumbnail(image))),
        "lines_file": store.save(folder, "targets", f"{target_id}_lines", imaging.png_bytes(imaging.line_overlay(image))),
        "width": image.width,
        "height": image.height,
        "has_alpha": imaging.has_alpha(image),
    }


def _process_targets(folder: Path, entries: list[tuple[str, bytes]]) -> tuple[list[dict], list[dict]]:
    added, skipped = [], []
    for name, data in entries:
        try:
            added.append(_process_target(folder, name, data))
        except StyleError as error:
            skipped.append({"name": name, "reason": str(error)})
    return added, skipped


def _manual(folder: Path, target: StyleTarget, data: bytes) -> str:
    image = store.open_image(data, "手修版", ("PNG",))
    if image.size != (target.width, target.height):
        raise StyleError(f"手修版要和原图一样大（{target.width}×{target.height}），传的是 {image.width}×{image.height}")
    if not target.has_alpha:
        image = image.convert("RGB")
    return store.save(folder, "manual", target.target_id, imaging.png_bytes(image))


def _example_from_target(folder: Path, source: str, result: str) -> dict:
    with Image.open(folder / source) as opened:
        old = opened.convert("RGBA")
    with Image.open(folder / result) as opened:
        new = opened.convert("RGBA")
    old_mask, new_mask = imaging.content_mask(old, 127), imaging.content_mask(new, 127)
    iou = float(np.logical_and(old_mask, new_mask).sum() / max(np.logical_or(old_mask, new_mask).sum(), 1))
    return _store_example(folder, old, new, new, {"s": 1.0, "dx": 0.0, "dy": 0.0, "iou": round(iou, 4)}, "target")


def _example_files(example: dict) -> list[str]:
    return [example.get(key) for key in ("old", "raw", "new", "lines") if example.get(key)]


# ------------------------------------------------------------------ 工程
@router.get("/projects")
def list_projects(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    projects = db.query(StyleProject).filter(StyleProject.user_id == current_user.id).order_by(StyleProject.updated_at.desc()).all()
    return {"projects": [views.project_summary(db, project) for project in projects], "queue": _queue()}


@router.post("/projects")
def create_project(body: ProjectCreate, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    project = StyleProject(
        project_id=store.new_id("stp"), user_id=current_user.id, name=_unique_name(db, current_user.id, body.name),
        settings={"count": 2, "scale": None}, groups=[],
    )
    db.add(project)
    db.commit()
    return _detail(db, project)


@router.get("/projects/{project_id}")
def get_project(project_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _detail(db, _owned(db, current_user.id, project_id))


@router.patch("/projects/{project_id}")
async def update_project(project_id: str, body: ProjectPatch, current_user: User = Depends(get_current_user),
                         db: Session = Depends(get_db), service: AIDrawService = Depends(get_ai_draw_service)):
    project = _owned(db, current_user.id, project_id, lock=True)
    if body.name is not None and body.name.strip() and body.name.strip() != project.name:
        project.name = _unique_name(db, current_user.id, body.name)
    if body.settings is not None:
        settings = dict(project.settings or {})
        for key in body.settings.model_fields_set:
            if key != "post":
                settings[key] = getattr(body.settings, key)
            elif body.settings.post is None:
                settings.pop("post", None)
            else:
                settings["post"] = {**(settings.get("post") or {}), **body.settings.post.model_dump(exclude_none=True)}
        project.settings = settings
    _touch(project)
    db.commit()
    if body.settings is not None and "post" in body.settings.model_fields_set:
        _refresh()
    _publish(service, db, project)
    return _detail(db, project)


@router.delete("/projects/{project_id}")
async def delete_project(project_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    project = _owned(db, current_user.id, project_id, lock=True)
    db.query(StyleCandidate).filter(StyleCandidate.project_id == project_id).delete(synchronize_session=False)
    db.query(StyleTarget).filter(StyleTarget.project_id == project_id).delete(synchronize_session=False)
    db.delete(project)
    db.commit()
    store.delete_project_files(current_user.id, project_id)
    return {"ok": True}


# ------------------------------------------------------------------ 参考组
def _add_examples(db: Session, user_id: int, project_id: str, examples: list[dict], group_id: Optional[str], name: str) -> StyleProject:
    """把做好的样例放进参考组：group_id 为空时新建一组。没有参考组的目标都归到第一组。"""
    project = _owned(db, user_id, project_id, lock=True)
    groups = copy.deepcopy(project.groups or [])
    if group_id is None:
        if len(groups) >= MAX_GROUPS:
            raise StyleError(f"参考组最多 {MAX_GROUPS} 个")
        group = {"id": store.new_id("stg"), "name": (name or "").strip()[:40] or f"参考组 {len(groups) + 1}", "notes": "", "examples": []}
        groups.append(group)
    else:
        group = _find_group(groups, group_id)
    if len(group["examples"]) + len(examples) > MAX_EXAMPLES:
        raise StyleError(f"一个参考组最多 {MAX_EXAMPLES} 对样例")
    group["examples"].extend(examples)
    project.groups = groups
    db.query(StyleTarget).filter(StyleTarget.project_id == project_id, StyleTarget.group_id.is_(None)).update(
        {StyleTarget.group_id: groups[0]["id"]}, synchronize_session=False)
    _touch(project)
    db.commit()
    return project


@router.post("/projects/{project_id}/groups")
async def create_group(project_id: str, old: UploadFile = File(...), new: UploadFile = File(...), name: str = Form(default=""),
                       current_user: User = Depends(get_current_user), db: Session = Depends(get_db),
                       service: AIDrawService = Depends(get_ai_draw_service)):
    return await _upload_examples(project_id, None, old, new, name, current_user, db, service)


@router.post("/projects/{project_id}/groups/{group_id}/examples")
async def add_examples(project_id: str, group_id: str, old: UploadFile = File(...), new: UploadFile = File(...),
                       current_user: User = Depends(get_current_user), db: Session = Depends(get_db),
                       service: AIDrawService = Depends(get_ai_draw_service)):
    return await _upload_examples(project_id, group_id, old, new, "", current_user, db, service)


async def _upload_examples(project_id, group_id, old, new, name, current_user, db, service):
    project = _owned(db, current_user.id, project_id)
    if group_id is not None:
        _find_group(project.groups or [], group_id)
    folder = _folder(project)
    old_data, new_data = await _read(old, "旧图"), await _read(new, "新图")
    try:
        examples = await asyncio.to_thread(_make_examples, folder, old_data, new_data)
        project = _add_examples(db, current_user.id, project_id, examples, group_id, name)
    except StyleError as error:
        db.rollback()
        _refuse(error)
    _refresh()
    _publish(service, db, project)
    return _detail(db, project)


@router.patch("/projects/{project_id}/groups/{group_id}")
async def update_group(project_id: str, group_id: str, body: GroupPatch, current_user: User = Depends(get_current_user),
                       db: Session = Depends(get_db), service: AIDrawService = Depends(get_ai_draw_service)):
    project = _owned(db, current_user.id, project_id)
    group = _find_group(project.groups or [], group_id)
    folder = _folder(project)
    realigned = {}
    for example_id, align in (body.align or {}).items():
        example = next((item for item in group["examples"] if item["id"] == example_id), None)
        if example is None:
            raise HTTPException(status_code=404, detail="样例不存在")
        realigned[example_id] = await asyncio.to_thread(_realign, folder, example, align.model_dump())
    project = _owned(db, current_user.id, project_id, lock=True)
    groups = copy.deepcopy(project.groups or [])
    group = _find_group(groups, group_id)
    stale = []
    if body.name is not None and body.name.strip():
        group["name"] = body.name.strip()[:40]
    if body.notes is not None:
        group["notes"] = prompts.clean_notes(body.notes)
    for example in group["examples"]:
        if example["id"] in realigned:
            if realigned[example["id"]]["new"] != example["new"]:
                stale.append(example["new"])
            example.update(realigned[example["id"]])
        if example["id"] in (body.enabled or {}):
            example["enabled"] = bool(body.enabled[example["id"]])
    if body.order is not None:
        rank = {example_id: index for index, example_id in enumerate(body.order)}
        group["examples"].sort(key=lambda example: rank.get(example["id"], len(rank)))
    project.groups = groups
    _touch(project)
    db.commit()
    store.remove(folder, stale)
    if realigned:
        _refresh()
    _publish(service, db, project)
    return _detail(db, project)


@router.delete("/projects/{project_id}/groups/{group_id}")
async def delete_group(project_id: str, group_id: str, current_user: User = Depends(get_current_user),
                       db: Session = Depends(get_db), service: AIDrawService = Depends(get_ai_draw_service)):
    project = _owned(db, current_user.id, project_id, lock=True)
    groups = copy.deepcopy(project.groups or [])
    group = _find_group(groups, group_id)
    groups.remove(group)
    fallback = groups[0]["id"] if groups else None
    db.query(StyleTarget).filter(StyleTarget.project_id == project_id, StyleTarget.group_id == group_id).update(
        {StyleTarget.group_id: fallback}, synchronize_session=False)
    project.groups = groups
    _touch(project)
    db.commit()
    store.remove(_folder(project), [path for example in group["examples"] for path in _example_files(example)])
    _refresh()
    _publish(service, db, project)
    return _detail(db, project)


@router.delete("/projects/{project_id}/groups/{group_id}/examples/{example_id}")
async def delete_example(project_id: str, group_id: str, example_id: str, current_user: User = Depends(get_current_user),
                         db: Session = Depends(get_db), service: AIDrawService = Depends(get_ai_draw_service)):
    project = _owned(db, current_user.id, project_id, lock=True)
    groups = copy.deepcopy(project.groups or [])
    group = _find_group(groups, group_id)
    example = next((item for item in group["examples"] if item["id"] == example_id), None)
    if example is None:
        raise HTTPException(status_code=404, detail="样例不存在")
    group["examples"].remove(example)
    project.groups = groups
    _touch(project)
    db.commit()
    store.remove(_folder(project), _example_files(example))
    _refresh()
    _publish(service, db, project)
    return _detail(db, project)


@router.get("/projects/{project_id}/groups/{group_id}/palette")
def group_palette(project_id: str, group_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """这一组样例里学到的换色和描线色，给设置面板看。读图在线程池里做，结果有缓存。"""
    project = _owned(db, current_user.id, project_id)
    group = _find_group(project.groups or [], group_id)
    palette = compose.palette_for(_folder(project), compose.example_pairs(group))
    ink = lambda lab: compose.hex_color(compose.to_rgb(np.asarray(lab, np.float32)[None, None])[0, 0]) if lab is not None else None
    return {"group_id": group_id, "changes": palette.changes(), "ink": ink(palette.ink), "ink_old": ink(palette.ink_old)}


@router.post("/projects/{project_id}/groups/{group_id}/describe")
async def describe_group(project_id: str, group_id: str, current_user: User = Depends(get_current_user),
                         db: Session = Depends(get_db), service: AIDrawService = Depends(get_ai_draw_service)):
    from utils.llm import LLMServiceUnavailable

    project = _owned(db, current_user.id, project_id)
    group = _find_group(project.groups or [], group_id)
    example = (views.usable_examples(group) or group["examples"] or [None])[0]
    if example is None:
        raise HTTPException(status_code=422, detail="这一组还没有样例")
    folder = _folder(project)
    try:
        notes = await asyncio.to_thread(prompts.describe, (folder / example["old"]).read_bytes(), (folder / example["new"]).read_bytes())
    except LLMServiceUnavailable as error:
        raise HTTPException(status_code=503, detail="看图服务暂时没有回应，请稍后再试") from error
    except ValueError as error:
        raise HTTPException(status_code=502, detail="没有写出说明，请再试一次") from error
    project = _owned(db, current_user.id, project_id, lock=True)
    groups = copy.deepcopy(project.groups or [])
    _find_group(groups, group_id)["notes"] = notes
    project.groups = groups
    _touch(project)
    db.commit()
    _publish(service, db, project)
    return _detail(db, project)


# ------------------------------------------------------------------ 目标
@router.post("/projects/{project_id}/targets")
async def upload_targets(project_id: str, files: list[UploadFile] = File(...), paths: list[str] = Form(default=[]),
                         group_id: Optional[str] = Form(default=None), current_user: User = Depends(get_current_user),
                         db: Session = Depends(get_db), service: AIDrawService = Depends(get_ai_draw_service)):
    project = _owned(db, current_user.id, project_id)
    if group_id:
        _find_group(project.groups or [], group_id)
    entries: list[tuple[str, bytes]] = []
    skipped: list[dict] = []
    for index, upload in enumerate(files):
        name = paths[index] if index < len(paths) and paths[index] else (upload.filename or "")
        data = await _read(upload, name or "文件")
        try:
            entries.extend(store.unzip_pngs(data) if name.lower().endswith(".zip") else [(store.safe_name(name), data)])
        except StyleError as error:
            skipped.append({"name": name, "reason": str(error)})
    existing = {name for (name,) in db.query(StyleTarget.name).filter(StyleTarget.project_id == project_id).all()}
    fresh, seen = [], set(existing)
    for name, data in entries:
        if name in seen:
            skipped.append({"name": name, "reason": "同名文件已经在工程里"})
            continue
        seen.add(name)
        fresh.append((name, data))
    room = store.MAX_TARGETS - len(existing)
    if len(fresh) > room:
        skipped.extend({"name": name, "reason": f"一个工程最多 {store.MAX_TARGETS} 张"} for name, _ in fresh[room:])
        fresh = fresh[:max(room, 0)]
    added, broken = await asyncio.to_thread(_process_targets, _folder(project), fresh)
    skipped.extend(broken)
    project = _owned(db, current_user.id, project_id, lock=True)
    group = group_id or ((project.groups or [{}])[0].get("id") if project.groups else None)
    position = db.query(func.max(StyleTarget.position)).filter(StyleTarget.project_id == project_id).scalar() or 0
    for offset, item in enumerate(added, start=1):
        db.add(StyleTarget(project_id=project_id, user_id=current_user.id, group_id=group, position=position + offset, **item))
    project.updated_at = datetime.now()
    try:
        db.commit()
    except IntegrityError as error:
        db.rollback()
        store.remove(_folder(project), [item[key] for item in added for key in ("source_file", "thumbnail", "lines_file")])
        raise HTTPException(status_code=409, detail="同名文件正在上传，请稍后刷新再试") from error
    _publish(service, db, project)
    detail = _detail(db, project)
    return {**detail, "added": [item["target_id"] for item in added], "skipped": skipped}


@router.patch("/projects/{project_id}/targets")
async def update_targets(project_id: str, body: TargetsPatch, current_user: User = Depends(get_current_user),
                         db: Session = Depends(get_db), service: AIDrawService = Depends(get_ai_draw_service)):
    project = _owned(db, current_user.id, project_id)
    touched = set()
    if body.group_id is not None:
        _find_group(project.groups or [], body.group_id)
        changed = db.query(StyleTarget).filter(StyleTarget.project_id == project_id, StyleTarget.target_id.in_(body.target_ids)).all()
        for target in changed:
            target.group_id = body.group_id
            touched.add(target.target_id)
    for target_id, candidate_id in body.picks.items():
        target = db.query(StyleTarget).filter(StyleTarget.project_id == project_id, StyleTarget.target_id == target_id).first()
        if target is None:
            raise HTTPException(status_code=404, detail="目标不存在")
        if candidate_id is not None and not db.query(StyleCandidate.id).filter(
                StyleCandidate.target_id == target_id, StyleCandidate.candidate_id == candidate_id, StyleCandidate.status == "done").first():
            raise HTTPException(status_code=422, detail="只能选转好的候选")
        target.picked_id = candidate_id
        touched.add(target_id)
    db.commit()
    _publish(service, db, project, touched)
    return _detail(db, project)


@router.delete("/projects/{project_id}/targets")
async def delete_targets(project_id: str, body: TargetIds = Body(...), current_user: User = Depends(get_current_user),
                         db: Session = Depends(get_db), service: AIDrawService = Depends(get_ai_draw_service)):
    project = _owned(db, current_user.id, project_id)
    targets = db.query(StyleTarget).filter(StyleTarget.project_id == project_id, StyleTarget.target_id.in_(body.target_ids)).all()
    ids = [target.target_id for target in targets]
    candidates = db.query(StyleCandidate).filter(StyleCandidate.target_id.in_(ids)).all() if ids else []
    files = [path for target in targets for path in (target.source_file, target.thumbnail, target.lines_file, target.manual_file)]
    files += [path for candidate in candidates for path in (candidate.file, candidate.thumbnail, (candidate.request or {}).get("raw"))]
    if ids:
        db.query(StyleCandidate).filter(StyleCandidate.target_id.in_(ids)).delete(synchronize_session=False)
        db.query(StyleTarget).filter(StyleTarget.target_id.in_(ids)).delete(synchronize_session=False)
    db.commit()
    used = {path for example in (item for group in project.groups or [] for item in group["examples"]) for path in _example_files(example)}
    store.remove(_folder(project), [path for path in files if path not in used])
    _publish(service, db, project)
    return _detail(db, project)


@router.post("/projects/{project_id}/targets/{target_id}/manual")
async def upload_manual(project_id: str, target_id: str, file: UploadFile = File(...), current_user: User = Depends(get_current_user),
                        db: Session = Depends(get_db), service: AIDrawService = Depends(get_ai_draw_service)):
    project = _owned(db, current_user.id, project_id)
    target = db.query(StyleTarget).filter(StyleTarget.project_id == project_id, StyleTarget.target_id == target_id).first()
    if target is None:
        raise HTTPException(status_code=404, detail="目标不存在")
    data = await _read(file, "手修版")
    try:
        path = await asyncio.to_thread(_manual, _folder(project), target, data)
    except StyleError as error:
        _refuse(error)
    previous, target.manual_file = target.manual_file, path
    db.commit()
    if previous and previous != path:
        store.remove(_folder(project), [previous])
    _publish(service, db, project, [target_id])
    return _detail(db, project)


@router.delete("/projects/{project_id}/targets/{target_id}/manual")
async def delete_manual(project_id: str, target_id: str, current_user: User = Depends(get_current_user),
                        db: Session = Depends(get_db), service: AIDrawService = Depends(get_ai_draw_service)):
    project = _owned(db, current_user.id, project_id)
    target = db.query(StyleTarget).filter(StyleTarget.project_id == project_id, StyleTarget.target_id == target_id).first()
    if target is None:
        raise HTTPException(status_code=404, detail="目标不存在")
    previous, target.manual_file = target.manual_file, None
    db.commit()
    store.remove(_folder(project), [previous])
    _publish(service, db, project, [target_id])
    return _detail(db, project)


@router.post("/projects/{project_id}/targets/{target_id}/example")
async def target_to_example(project_id: str, target_id: str, body: ExampleRequest = Body(default=ExampleRequest()),
                            current_user: User = Depends(get_current_user), db: Session = Depends(get_db),
                            service: AIDrawService = Depends(get_ai_draw_service)):
    """把原图和用户认可的结果（手修版 > 人工选的 > 自动挑的）当成一对样例，放进参考组。"""
    project = _owned(db, current_user.id, project_id)
    target = db.query(StyleTarget).filter(StyleTarget.project_id == project_id, StyleTarget.target_id == target_id).first()
    if target is None:
        raise HTTPException(status_code=404, detail="目标不存在")
    group_id = body.group_id or target.group_id
    _find_group(project.groups or [], group_id)
    view = views.target_payload(db, project, target_id)
    chosen = view["picked_id"] or view["auto_id"]
    result = target.manual_file or next((item["file"] for item in view["candidates"] if item["candidate_id"] == chosen), None)
    if not result:
        raise HTTPException(status_code=422, detail="这张还没有能用的结果")
    try:
        example = await asyncio.to_thread(_example_from_target, _folder(project), target.source_file, result)
        project = _add_examples(db, current_user.id, project_id, [example], group_id, "")
    except StyleError as error:
        db.rollback()
        _refuse(error)
    _refresh()
    _publish(service, db, project)
    return _detail(db, project)


# ------------------------------------------------------------------ 转换
@router.post("/projects/{project_id}/run")
async def run(project_id: str, body: RunRequest, current_user: User = Depends(get_current_user), db: Session = Depends(get_db),
              service: AIDrawService = Depends(get_ai_draw_service)):
    """target_ids 为空：转所有还没转过（也没在排队、也没传手修版）的；给了 target_ids：这些每张再出 count 张。"""
    project = _owned(db, current_user.id, project_id)
    query = db.query(StyleTarget).filter(StyleTarget.project_id == project_id)
    if body.target_ids is None:
        busy = {target_id for (target_id,) in db.query(StyleCandidate.target_id).filter(
            StyleCandidate.project_id == project_id, StyleCandidate.status.in_(("queued", "running", "done"))).distinct().all()}
        targets = [target for target in query.order_by(StyleTarget.position, StyleTarget.id).all()
                   if target.target_id not in busy and not target.manual_file]
    else:
        targets = query.filter(StyleTarget.target_id.in_(body.target_ids)).order_by(StyleTarget.position, StyleTarget.id).all()
    if not targets:
        raise HTTPException(status_code=422, detail="没有要转的图")
    unready = [target.name for target in targets if not views.usable_examples(views.find_group(project.groups, target.group_id))]
    if unready:
        listed = "、".join(unready[:5]) + (f" 等 {len(unready)} 张" if len(unready) > 5 else "")
        raise HTTPException(status_code=422, detail=f"{listed}的参考组里还没有可用的样例")
    for target in targets:
        for _ in range(body.count):
            db.add(StyleCandidate(candidate_id=store.new_id("stc"), target_id=target.target_id, project_id=project_id,
                                  user_id=current_user.id, status="queued"))
    db.commit()
    current = runner.current()
    if current:
        current.wake()
    _publish(service, db, project, [target.target_id for target in targets])
    return {**_detail(db, project), "queued": len(targets) * body.count}


@router.post("/projects/{project_id}/stop")
async def stop(project_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db),
               service: AIDrawService = Depends(get_ai_draw_service)):
    """排队的都撤掉；正在转的那几张做完，结果照样保留。"""
    project = _owned(db, current_user.id, project_id)
    changed = [target for (target,) in db.query(StyleCandidate.target_id).filter(
        StyleCandidate.project_id == project_id, StyleCandidate.status == "queued").distinct().all()]
    db.query(StyleCandidate).filter(StyleCandidate.project_id == project_id, StyleCandidate.status == "queued").update(
        {StyleCandidate.status: "cancelled", StyleCandidate.finished_at: datetime.now()}, synchronize_session=False)
    db.commit()
    _publish(service, db, project, changed)
    return _detail(db, project)


@router.get("/queue")
def queue(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    return {**_queue(), "ahead": _ahead(db, current_user.id)}
