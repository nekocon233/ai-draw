"""Live2D Studio 接口：工程的导入、读取、保存、贴图上传。

一个工程只有它的主人能看到，别人的工程一律按不存在处理。贴图走 /uploads 静态文件，其余数据在这里读写。
"""
from contextlib import contextmanager
from typing import Any, List, Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session, load_only

from server.ai_draw_service import AIDrawService, get_ai_draw_service
from server.auth import get_current_user
from server.database import get_db
from server.live2d import export, jobs, store
from server.live2d.store import ProjectError
from server.models import ChatMessage, GeneratedImage, Live2DProject, Live2DViewSet, User
from utils.media_file_references import canonical_upload_url, user_owns_media_path

router = APIRouter(prefix="/live2d")

MAX_PROJECTS = 300
MAX_THUMBNAIL_EDGE = 640


class ViewSettings(BaseModel):
    default_view: Literal["front", "side"] = "front"
    height: Optional[int] = Field(default=None, ge=1, le=4096, strict=True)


class CombineRequest(ViewSettings):
    other_id: str = Field(pattern=r"^l2d_[0-9a-f]{24}$")
    name: str = Field(default="", max_length=80)
    revision: int = Field(ge=1)
    other_revision: int = Field(ge=1)


class SaveProjectRequest(BaseModel):
    view_settings: Optional[ViewSettings] = None
    revision: int = Field(ge=1)
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    document: Optional[dict[str, Any]] = None


class StartRenderRequest(BaseModel):
    format: Literal["mp4", "gif", "apng", "sheet"]
    frames: int = Field(ge=1, le=export.MAX_FRAMES)
    width: int
    height: int
    fps: float = Field(gt=0, le=60)
    background: Optional[str] = None
    rows: int = Field(default=1, ge=1)
    action: str = Field(default="", max_length=60)


class AttachRequest(BaseModel):
    url: str = Field(min_length=1, max_length=1000)


def _refuse(error: ProjectError) -> HTTPException:
    """问题清单放在 detail 里，一行一条，前端直接显示。"""
    return HTTPException(status_code=error.status_code, detail="\n".join([str(error), *error.problems]))


def _owned(db: Session, user_id: int, project_id: str, lock: bool = False) -> Live2DProject:
    query = db.query(Live2DProject).filter(Live2DProject.project_id == project_id, Live2DProject.user_id == user_id)
    project = (query.with_for_update() if lock else query).first()
    if project is None:
        raise HTTPException(status_code=404, detail="工程不存在")
    return project


def _view_set(db: Session, user_id: int, project_id: str, *, lock: bool = False) -> Optional[Live2DViewSet]:
    query = db.query(Live2DViewSet).filter(
        Live2DViewSet.user_id == user_id, or_(Live2DViewSet.front_id == project_id, Live2DViewSet.side_id == project_id),
    )
    return (query.with_for_update() if lock else query).first()


def _members(db: Session, user_id: int, project_id: str) -> tuple[dict[str, Live2DProject], Optional[Live2DViewSet]]:
    # 共享设置、复制和删除按相同顺序加锁。各自的动作任务仍然只需要当前朝向的行锁。
    pair = _view_set(db, user_id, project_id, lock=True)
    ids = [pair.front_id, pair.side_id] if pair else [project_id]
    projects = {key: _owned(db, user_id, key, lock=True) for key in sorted(ids)}
    return projects, pair


def _view(project: Live2DProject) -> str:
    return "side" if project.document["character"].get("facing") else "front"


def _summary(project: Live2DProject, pair: Optional[Live2DViewSet] = None, *, view: str = "") -> dict:
    base = store.project_url(project.user_id, project.project_id)
    return {
        "view": view or _view(project),
        "views": {"front": pair.front_id, "side": pair.side_id, "default_view": pair.default_view, "height": pair.height} if pair else None,
        "project_id": project.project_id,
        "name": project.name,
        "revision": project.revision,
        "part_count": project.part_count,
        "thumbnail": base + project.thumbnail if project.thumbnail else None,
        "source_image": base + project.source_file if project.source_file else None,
        "created_at": int(project.created_at.timestamp() * 1000),
        "updated_at": int(project.updated_at.timestamp() * 1000),
    }


def _origin(db: Session, project: Live2DProject) -> Optional[ChatMessage]:
    """新建时用的那一轮的回复；那一轮删了就是 None。"""
    if not project.source_message_id:
        return None
    return db.query(ChatMessage).filter(
        ChatMessage.message_id == project.source_message_id, ChatMessage.user_id == project.user_id, ChatMessage.type == "assistant",
    ).first()


def _detail(db: Session, project: Live2DProject) -> dict:
    reply = _origin(db, project)
    origin = {"session_id": reply.session_id, "message_id": reply.message_id} if reply else None
    return {**_summary(project, _view_set(db, project.user_id, project.project_id)), "base_url": store.project_url(project.user_id, project.project_id), "document": project.document, "origin": origin}


def _unique_name(db: Session, user_id: int, name: str) -> str:
    """同名时在后面加数字。"""
    name = name.strip()[:72] or "未命名角色"
    taken = {row[0] for row in db.query(Live2DProject.name).filter(Live2DProject.user_id == user_id)}
    if name not in taken:
        return name
    return next(f"{name} {index}" for index in range(2, len(taken) + 3) if f"{name} {index}" not in taken)


def _require_room(db: Session, user_id: int) -> None:
    count = db.query(func.count(Live2DProject.id)).filter(Live2DProject.user_id == user_id).scalar()
    pairs = db.query(func.count(Live2DViewSet.front_id)).filter(Live2DViewSet.user_id == user_id).scalar()
    if count - pairs >= MAX_PROJECTS:
        raise HTTPException(status_code=409, detail=f"最多保存 {MAX_PROJECTS} 个工程，请先删除不用的")


@router.get("/projects")
def list_projects(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    columns = (Live2DProject.project_id, Live2DProject.user_id, Live2DProject.name, Live2DProject.revision, Live2DProject.part_count,
               Live2DProject.thumbnail, Live2DProject.source_file, Live2DProject.created_at, Live2DProject.updated_at)
    rows = db.query(Live2DProject, Live2DProject.document["character"]["facing"].as_string()).options(load_only(*columns)).filter(
        Live2DProject.user_id == current_user.id,
    ).order_by(Live2DProject.updated_at.desc(), Live2DProject.id.desc()).all()
    pairs = db.query(Live2DViewSet).filter_by(user_id=current_user.id).all()
    by_front = {p.front_id: p for p in pairs}
    children = {p.side_id for p in pairs}
    by_id = {p.project_id: p for p, _ in rows}
    cards = []
    for project, facing in rows:
        if project.project_id in children:
            continue
        pair = by_front.get(project.project_id)
        card = _summary(project, pair, view="side" if facing else "front")
        if pair and pair.side_id in by_id:
            side = by_id[pair.side_id]
            other = _summary(side, pair, view="side")
            card["side_thumbnail"] = other["thumbnail"] or other["source_image"]
            card["part_count"] += side.part_count
            card["updated_at"] = int(max(project.updated_at, side.updated_at).timestamp() * 1000)
        cards.append(card)
    return {"projects": sorted(cards, key=lambda card: -card["updated_at"])}


@contextmanager
def _new_projects(db: Session, user_id: int):
    """登记这次新建的目录，导入、复制或提交任一步失败只清理这些目录。"""
    _require_room(db, user_id)
    folders = []

    def allocate():
        key = store.new_project_id()
        folder = store.project_dir(user_id, key)
        folders.append(folder)
        return key, folder

    try:
        yield allocate
        db.commit()
    except Exception as error:
        db.rollback()
        for folder in folders:
            store.remove_project(folder)
        if isinstance(error, ProjectError):
            raise _refuse(error) from error
        raise


def _join(db: Session, front: Live2DProject, side: Live2DProject, default_view: str, height: Optional[int]) -> Live2DViewSet:
    db.flush()
    pair = Live2DViewSet(user_id=front.user_id, front_id=front.project_id, side_id=side.project_id, default_view=default_view, height=height)
    db.add(pair)
    return pair


@router.post("/projects/import")
def import_project(
    file: UploadFile = File(...),
    name: str = Form(default="", max_length=80),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """导入旧版单朝向或正侧面合用的 ZIP 工程包。"""
    data = file.file.read(store.MAX_BUNDLE_BYTES + 1)
    if len(data) > store.MAX_BUNDLE_BYTES:
        raise HTTPException(status_code=413, detail=f"工程包不能超过 {store.MAX_BUNDLE_BYTES // 1024 // 1024}MB")
    with _new_projects(db, current_user.id) as allocate:
        bundle = store.read_bundle(data)
        title = _unique_name(db, current_user.id, name or str(bundle.character.get("name") or ""))

        def unpack(item: store.Bundle) -> Live2DProject:
            key, folder = allocate()
            document, source_file = store.unpack(folder, item)
            project = Live2DProject(project_id=key, user_id=current_user.id, part_count=len(document["character"]["parts"]),
                                    name=title, document=document, original=document, source_file=source_file)
            db.add(project)
            return project

        project = unpack(bundle)
        if bundle.side:
            _join(db, project, unpack(bundle.side), bundle.default_view, bundle.height)
    return _detail(db, project)


def _copy(db: Session, source: Live2DProject, name: str, allocate, *, snapshot: bool = False) -> Live2DProject:
    key, folder = allocate()
    store.copy_files(store.project_dir(source.user_id, source.project_id), folder)
    store.require_textures(folder, source.document)
    project = Live2DProject(
        project_id=key, user_id=source.user_id, name=name, part_count=source.part_count, document=source.document,
        original=source.document if snapshot else source.original, source_file=source.source_file, thumbnail=source.thumbnail,
        source_session_id=source.source_session_id, source_message_id=source.source_message_id,
    )
    db.add(project)
    return project


@router.post("/projects/{project_id}/combine")
def combine_views(project_id: str, request: CombineRequest, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    """从两个已保存的朝向另建一个工程。复制当前版本和素材，不修改或依赖原工程。"""
    if project_id == request.other_id:
        raise HTTPException(status_code=422, detail="请选择两个不同的工程")
    sources = {key: _owned(db, current_user.id, key, lock=True) for key in sorted([project_id, request.other_id])}
    if sources[project_id].revision != request.revision or sources[request.other_id].revision != request.other_revision:
        raise HTTPException(status_code=409, detail="原工程已更新，请重新打开后再组合")
    views = {_view(p): p for p in sources.values()}
    if len(views) != 2:
        raise HTTPException(status_code=422, detail="需要一个正面工程和一个侧面工程")
    with _new_projects(db, current_user.id) as allocate:
        name = _unique_name(db, current_user.id, request.name.strip() or f"{views['front'].name} · 多朝向")
        front = _copy(db, views["front"], name, allocate, snapshot=True)
        side = _copy(db, views["side"], name, allocate, snapshot=True)
        _join(db, front, side, request.default_view, request.height)
    return _detail(db, front)


@router.get("/projects/{project_id}")
def get_project(project_id: str, view: Optional[Literal["front", "side"]] = None,
                current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    if view:
        pair = _view_set(db, current_user.id, project_id)
        if pair:
            project_id = pair.side_id if view == "side" else pair.front_id
    return _detail(db, _owned(db, current_user.id, project_id))


@router.get("/projects/{project_id}/original")
def get_original(project_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    """导入时的样子，给“恢复原样”用。"""
    return {"document": _owned(db, current_user.id, project_id).original}


@router.put("/projects/{project_id}")
def save_project(
    project_id: str,
    request: SaveProjectRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    members, pair = _members(db, current_user.id, project_id)
    project = members[project_id]
    if request.view_settings and not pair:
        raise HTTPException(status_code=422, detail="这个工程只有一个朝向")
    if project.revision != request.revision:
        raise HTTPException(status_code=409, detail="这个工程在别的窗口改过，请先载入最新版本")
    folder, previous = store.project_dir(current_user.id, project_id), project.document
    if request.document is not None:
        try:
            document = store.check_document(request.document)
            store.require_textures(folder, document)
        except ProjectError as error:
            raise _refuse(error) from error
        if pair and bool(document["character"].get("facing")) != (project_id == pair.side_id):
            raise HTTPException(status_code=422, detail="不能把正面和侧面的骨架互相覆盖")
        project.document = document
        project.part_count = len(document["character"]["parts"])
    rename = request.name.strip() if request.name else ""
    if pair and request.view_settings:
        pair.default_view, pair.height = request.view_settings.default_view, request.view_settings.height
    for member in members.values():
        if rename:
            member.name = rename
        if member is project or rename or request.view_settings:
            member.revision += 1
    db.commit()
    store.sweep_textures(folder, project.document, project.original, previous=previous)
    return _summary(project, pair)


@router.post("/projects/{project_id}/duplicate")
def duplicate_project(project_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    members, pair = _members(db, current_user.id, project_id)
    with _new_projects(db, current_user.id) as allocate:
        name = _unique_name(db, current_user.id, f"{members[project_id].name} 副本")
        main = _copy(db, members[pair.front_id if pair else project_id], name, allocate)
        copy_pair = _join(db, main, _copy(db, members[pair.side_id], name, allocate), pair.default_view, pair.height) if pair else None
    return _summary(main, copy_pair)


@router.delete("/projects/{project_id}")
def delete_project(project_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    members, pair = _members(db, current_user.id, project_id)
    if pair:
        if project_id != pair.front_id:
            raise HTTPException(status_code=409, detail="多朝向工程请从工程列表整体删除")
        db.delete(pair)
        db.flush()
    for key, project in members.items():
        jobs.forget_project(db, current_user.id, key)
        db.delete(project)
    db.commit()
    for key in members:
        store.remove_project(store.project_dir(current_user.id, key))
    return {"success": True}


@router.post("/projects/{project_id}/textures")
def upload_texture(
    project_id: str,
    file: UploadFile = File(...),
    part: str = Form(default="part", max_length=60),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """传一张部件贴图。只存文件，部件的 texture 字段随下一次保存一起更新。"""
    _owned(db, current_user.id, project_id)
    try:
        path, size = store.store_texture(store.project_dir(current_user.id, project_id), part, file.file.read(store.MAX_IMAGE_BYTES + 1))
    except ProjectError as error:
        raise _refuse(error) from error
    return {"texture": path, "width": size[0], "height": size[1]}


@router.post("/projects/{project_id}/thumbnail")
def upload_thumbnail(
    project_id: str,
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """编辑器画好的缩略图。不算修改，所以不动版本号和更新时间。"""
    project = _owned(db, current_user.id, project_id)
    folder = store.project_dir(current_user.id, project_id)
    try:
        name = store.store_image(folder, "thumbnail", file.file.read(store.MAX_IMAGE_BYTES + 1), MAX_THUMBNAIL_EDGE)
    except ProjectError as error:
        raise _refuse(error) from error
    previous = project.thumbnail
    db.query(Live2DProject).filter(Live2DProject.id == project.id).update(
        {Live2DProject.thumbnail: name, Live2DProject.updated_at: Live2DProject.updated_at}, synchronize_session=False,
    )
    db.commit()
    if previous and previous != name:
        (folder / previous).unlink(missing_ok=True)
    return {"thumbnail": store.project_url(current_user.id, project_id) + name}


@router.post("/projects/{project_id}/renders")
def start_render(
    project_id: str,
    request: StartRenderRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """开始一次导出，浏览器随后把画好的帧分批传上来。"""
    _owned(db, current_user.id, project_id)
    try:
        render_id = export.start_render(
            store.project_dir(current_user.id, project_id), format=request.format, frames=request.frames, width=request.width, height=request.height,
            fps=request.fps, background=request.background, rows=request.rows, meta={"action": request.action},
        )
    except ProjectError as error:
        raise _refuse(error) from error
    return {"render_id": render_id}


@router.post("/projects/{project_id}/renders/{render_id}/frames")
def add_frames(
    project_id: str,
    render_id: str,
    start: int = Form(ge=0),
    files: List[UploadFile] = File(...),
    current_user: User = Depends(get_current_user),
) -> dict:
    """从第 start 帧开始的一批 PNG。工程目录由用户编号决定，所以只能写进自己的工程。"""
    try:
        folder = store.project_dir(current_user.id, project_id)
        for offset, file in enumerate(files):
            export.add_frame(folder, render_id, start + offset, file.file.read(store.MAX_IMAGE_BYTES + 1))
    except ProjectError as error:
        raise _refuse(error) from error
    return {"received": len(files)}


@router.post("/projects/{project_id}/renders/{render_id}/finish")
def finish_render(
    project_id: str,
    render_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    user_id, name = current_user.id, _owned(db, current_user.id, project_id).name
    db.rollback()  # 合成要几十秒，期间不占着数据库连接。这之后不能再读 current_user，它会重新去查
    try:
        return export.finish_render(store.project_dir(user_id, project_id), render_id, user_id, name)
    except ProjectError as error:
        raise _refuse(error) from error


@router.delete("/projects/{project_id}/renders/{render_id}")
def cancel_render(project_id: str, render_id: str, current_user: User = Depends(get_current_user)) -> dict:
    try:
        export.cancel_render(store.project_dir(current_user.id, project_id), render_id)
    except ProjectError as error:
        raise _refuse(error) from error
    return {"success": True}


@router.post("/projects/{project_id}/attach")
async def attach_result(
    project_id: str,
    request: AttachRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    service: AIDrawService = Depends(get_ai_draw_service),
) -> dict:
    """把导出的成品放进新建时用的那一轮聊天，排在原有结果后面。"""
    project = _owned(db, current_user.id, project_id)
    reply = _origin(db, project)
    if reply is None:
        raise HTTPException(status_code=404, detail="来源那一轮聊天已经不在了")
    url = canonical_upload_url(request.url)
    if not url or not user_owns_media_path(db, current_user.id, url):
        raise HTTPException(status_code=403, detail="只能放自己的文件")
    taken = db.query(GeneratedImage).filter(GeneratedImage.message_id == reply.message_id).with_for_update().all()
    if not any(image.file_path == url for image in taken):
        db.add(GeneratedImage(message_id=reply.message_id, file_path=url, image_index=max((image.image_index for image in taken), default=-1) + 1))
        db.commit()
    # 打开着的聊天页据此重新拉取最新消息
    service.events.user(current_user.id, "agent_session", {"reason": "round_posted", "session_id": reply.session_id, "message_id": reply.message_id, "reply_id": reply.message_id})
    return {"session_id": reply.session_id, "message_id": reply.message_id}
