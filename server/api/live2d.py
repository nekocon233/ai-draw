"""Live2D Studio 接口：工程的导入、读取、保存、贴图上传。

一个工程只有它的主人能看到，别人的工程一律按不存在处理。贴图走 /uploads 静态文件，其余数据在这里读写。
"""
from typing import Any, List, Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session, load_only

from server.ai_draw_service import AIDrawService, get_ai_draw_service
from server.auth import get_current_user
from server.database import get_db
from server.live2d import export, jobs, store
from server.live2d.store import ProjectError
from server.models import ChatMessage, GeneratedImage, Live2DProject, User
from utils.media_file_references import canonical_upload_url, user_owns_media_path

router = APIRouter(prefix="/live2d")

MAX_PROJECTS = 300
MAX_THUMBNAIL_EDGE = 640


class SaveProjectRequest(BaseModel):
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


def _summary(project: Live2DProject) -> dict:
    base = store.project_url(project.user_id, project.project_id)
    return {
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
    return {**_summary(project), "base_url": store.project_url(project.user_id, project.project_id), "document": project.document, "origin": origin}


def _unique_name(db: Session, user_id: int, name: str) -> str:
    """同名时在后面加数字。"""
    name = name.strip()[:72] or "未命名角色"
    taken = {row[0] for row in db.query(Live2DProject.name).filter(Live2DProject.user_id == user_id)}
    if name not in taken:
        return name
    return next(f"{name} {index}" for index in range(2, len(taken) + 3) if f"{name} {index}" not in taken)


def _require_room(db: Session, user_id: int) -> None:
    if db.query(func.count(Live2DProject.id)).filter(Live2DProject.user_id == user_id).scalar() >= MAX_PROJECTS:
        raise HTTPException(status_code=409, detail=f"最多保存 {MAX_PROJECTS} 个工程，请先删除不用的")


@router.get("/projects")
def list_projects(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    columns = (Live2DProject.project_id, Live2DProject.user_id, Live2DProject.name, Live2DProject.revision, Live2DProject.part_count,
               Live2DProject.thumbnail, Live2DProject.source_file, Live2DProject.created_at, Live2DProject.updated_at)
    projects = db.query(Live2DProject).options(load_only(*columns)).filter(
        Live2DProject.user_id == current_user.id,
    ).order_by(Live2DProject.updated_at.desc(), Live2DProject.id.desc()).all()
    return {"projects": [_summary(project) for project in projects]}


@router.post("/projects/import")
def import_project(
    file: UploadFile = File(...),
    name: str = Form(default="", max_length=80),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """导入工程包（ZIP）。"""
    _require_room(db, current_user.id)
    data = file.file.read(store.MAX_BUNDLE_BYTES + 1)
    if len(data) > store.MAX_BUNDLE_BYTES:
        raise HTTPException(status_code=413, detail=f"工程包不能超过 {store.MAX_BUNDLE_BYTES // 1024 // 1024}MB")
    project_id = store.new_project_id()
    folder = store.project_dir(current_user.id, project_id)
    try:
        bundle = store.read_bundle(data)
        document, source_file = store.unpack(folder, bundle)
        project = Live2DProject(
            project_id=project_id, user_id=current_user.id, part_count=len(document["character"]["parts"]),
            name=_unique_name(db, current_user.id, name or str(document["character"].get("name") or "")),
            document=document, original=document, source_file=source_file,
        )
        db.add(project)
        db.commit()
    except ProjectError as error:
        store.remove_project(folder)
        raise _refuse(error) from error
    except Exception:
        store.remove_project(folder)
        raise
    return _detail(db, project)


@router.get("/projects/{project_id}")
def get_project(project_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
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
    project = _owned(db, current_user.id, project_id, lock=True)
    if project.revision != request.revision:
        raise HTTPException(status_code=409, detail="这个工程在别的窗口改过，请先载入最新版本")
    folder, previous = store.project_dir(current_user.id, project_id), project.document
    if request.document is not None:
        try:
            document = store.check_document(request.document)
            store.require_textures(folder, document)
        except ProjectError as error:
            raise _refuse(error) from error
        project.document = document
        project.part_count = len(document["character"]["parts"])
    if request.name is not None and request.name.strip():
        project.name = request.name.strip()
    project.revision += 1
    db.commit()
    store.sweep_textures(folder, project.document, project.original, previous=previous)
    return _summary(project)


@router.post("/projects/{project_id}/duplicate")
def duplicate_project(project_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    project = _owned(db, current_user.id, project_id)
    _require_room(db, current_user.id)
    copy_id = store.new_project_id()
    folder = store.project_dir(current_user.id, copy_id)
    try:
        store.copy_files(store.project_dir(current_user.id, project_id), folder)
        copy = Live2DProject(
            project_id=copy_id, user_id=current_user.id, name=_unique_name(db, current_user.id, f"{project.name} 副本"),
            part_count=project.part_count, document=project.document, original=project.original, source_file=project.source_file,
            thumbnail=project.thumbnail, source_session_id=project.source_session_id, source_message_id=project.source_message_id,
        )
        db.add(copy)
        db.commit()
    except Exception:
        store.remove_project(folder)
        raise
    return _summary(copy)


@router.delete("/projects/{project_id}")
def delete_project(project_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    project = _owned(db, current_user.id, project_id, lock=True)
    db.delete(project)
    jobs.forget_project(db, current_user.id, project_id)
    db.commit()
    store.remove_project(store.project_dir(current_user.id, project_id))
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
