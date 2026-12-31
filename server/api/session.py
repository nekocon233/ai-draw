"""
聊天会话管理 API
"""
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session, load_only, selectinload
from sqlalchemy import func, or_
from pydantic import BaseModel, Field, StringConstraints
from typing import Annotated, List, Literal, Optional

from server.database import get_db
from server.models import ChatSession, ChatSessionGroup, ChatMessage, GeneratedImage, User, UserConfig
from server.auth import get_current_user
from server.schemas import MOTION_VIDEO_PATTERN, PromptPreset, MotionPromptSnapshot, DeleteMessageMediaRequest, DeleteMessageMediaResponse
from server.agent_bridge.gates import AGENT_GATE, AGENT_WORKFLOWS
from server.api.generation import get_generation_coordinator
from server.generation.coordinator import GenerationCoordinator
from server.session_inputs import restore_session_input, session_input_group, LEGACY_VIDEO_WORKFLOWS
from utils.motion_prompt import matching_motion_prompt
from utils.file_storage import get_file_storage
from utils.media_file_references import delete_unreferenced_media, input_draft_media_paths
from utils.session_title import get_session_title_generator

router = APIRouter(prefix="/chat")

# ============ Pydantic 模型 ============

class CreateSessionRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=50)
    title: Optional[str] = "新对话"
    group_id: Optional[int] = Field(default=None, gt=0)


GroupName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class CreateSessionGroupRequest(BaseModel):
    name: GroupName


class UpdateSessionGroupRequest(BaseModel):
    name: Optional[GroupName] = None
    is_pinned: Optional[bool] = None
    is_collapsed: Optional[bool] = None


class SessionGroupResponse(BaseModel):
    id: int
    name: str
    system_key: Optional[str] = None
    is_pinned: bool
    is_collapsed: bool
    created_at: int


class MoveSessionRequest(BaseModel):
    group_id: Optional[int] = Field(gt=0)

class UpdateSessionTitleRequest(BaseModel):
    title: str

class UpdateSessionPinnedRequest(BaseModel):
    is_pinned: bool

class UpdateMessageRequest(BaseModel):
    """更新用户消息内容请求（用于编辑后重新生成）"""
    content: Optional[str] = None
    reference_image: Optional[str] = None
    reference_image_2: Optional[str] = None
    reference_image_3: Optional[str] = None
    # 有序参考图槽位列表（含空位）；非 None 时优先于上面三个 legacy 字段
    reference_images: Optional[List[Optional[str]]] = Field(default=None, max_length=16)
    reference_image_end: Optional[str] = None
    motion_reference_images: Optional[List[str]] = Field(default=None, max_length=8)
    motion_reference_video: Optional[str] = Field(default=None, pattern=MOTION_VIDEO_PATTERN)
    motion_prompt: Optional[MotionPromptSnapshot] = None

class SessionResponse(BaseModel):
    id: str
    title: str
    is_pinned: bool
    group_id: Optional[int] = None
    created_at: int  # Unix 时间戳（毫秒）
    updated_at: int  # Unix 时间戳（毫秒）
    message_count: int
    config: Optional[dict] = None  # 会话配置

class InputDraft(BaseModel):
    """生图或生视频输入栏的一套内容；切到另一类生成方式时原样保留。"""
    prompt: str = ""
    reference_image: Optional[str] = None
    reference_image_2: Optional[str] = None
    reference_image_3: Optional[str] = None
    # 有序参考图槽位列表（含空位）；非 None 时优先于上面三个 legacy 字段
    reference_images: Optional[List[Optional[str]]] = Field(default=None, max_length=16)
    reference_image_end: Optional[str] = None
    motion_reference_images: List[str] = Field(default_factory=list, max_length=8)
    motion_reference_video: Optional[str] = Field(default=None, pattern=MOTION_VIDEO_PATTERN)
    motion_prompt: Optional[MotionPromptSnapshot] = None
    # 当前生成方式放不下的图片，切回能放下的方式时恢复
    parked_images: List[str] = Field(default_factory=list, max_length=16)
    parked_end_image: Optional[str] = None


class SessionConfigRequest(BaseModel):
    """更新会话配置请求"""
    workflow: Optional[str] = None
    prompt: Optional[str] = None
    lora_prompt: Optional[str] = None
    strength: Optional[float] = None
    count: Optional[int] = None
    images_per_row: Optional[int] = None
    reference_image: Optional[str] = None
    reference_image_2: Optional[str] = None
    reference_image_3: Optional[str] = None
    # 有序参考图槽位列表（含空位）；非 None 时优先于上面三个 legacy 字段
    reference_images: Optional[List[Optional[str]]] = Field(default=None, max_length=16)
    reference_image_end: Optional[str] = None
    workflow_options: Optional[dict] = None
    width: Optional[int] = None
    height: Optional[int] = None
    use_original_size: Optional[bool] = None
    prompt_preset: Optional[PromptPreset] = None
    prompt_preset_choices: Optional[dict[str, Optional[PromptPreset]]] = Field(default=None, max_length=32)
    motion_reference_images: Optional[List[str]] = Field(default=None, max_length=8)
    motion_reference_video: Optional[str] = Field(default=None, pattern=MOTION_VIDEO_PATTERN)
    motion_prompt: Optional[MotionPromptSnapshot] = None
    # image / video 两类生成方式各自的输入栏；当前使用的那一类同时写在上面的字段里
    input_drafts: Optional[dict[Literal["image", "video"], InputDraft]] = None

# ============ 会话管理 API ============


def _stored_media_paths(messages) -> list[str]:
    paths = [image.file_path for message in messages for image in list(message.images)]
    for message in messages:
        paths.extend(message.motion_reference_images or [])
        paths.extend(filter(None, message.reference_images or []))
        paths.extend(filter(None, (
            message.reference_image,
            message.reference_image_2,
            message.reference_image_3,
            message.reference_image_end,
            message.motion_reference_video,
        )))
    return paths


def _summary_text(message: ChatMessage) -> str:
    """A selected preset is part of the request, even when the description is empty."""
    preset_title = (message.prompt_preset or {}).get('title') if message.type == 'user' else None
    parts = (f"预设「{preset_title}」" if preset_title else '', (message.content or '').strip())
    return ' '.join(part for part in parts if part)


def _media_url(path: str) -> str:
    if path.startswith(('data:', '/')):
        return path
    return get_file_storage().get_file_url(path)


def _sorted_media(message: ChatMessage) -> list:
    return sorted(message.images, key=lambda item: (item.image_index is None, item.image_index or 0))


def _media_urls(message: ChatMessage) -> list[str]:
    return [_media_url(image.file_path) for image in _sorted_media(message)]


def _serialize_message(message: ChatMessage) -> dict:
    payload = {
        'id': message.message_id,
        'type': message.type,
        'content': message.content,
        'timestamp': int(message.created_at.timestamp() * 1000),
    }
    if message.type == 'user' and message.workflow:
        reference_images = message.reference_images
        if reference_images is None:
            reference_images = [message.reference_image, message.reference_image_2, message.reference_image_3]
        reference_images = list(reference_images)
        while reference_images and not reference_images[-1]:
            reference_images.pop()
        params = {
            'workflow': message.workflow,
            'count': message.count,
            'loraPrompt': message.lora_prompt,
        }
        if reference_images:
            params['referenceImages'] = reference_images
        optional_params = {
            'strength': message.strength,
            'width': message.width,
            'height': message.height,
            'useOriginalSize': message.use_original_size,
            'referenceImage': message.reference_image,
            'referenceImage2': message.reference_image_2,
            'referenceImage3': message.reference_image_3,
            'referenceImageEnd': message.reference_image_end,
            'promptEnd': message.prompt_end,
            'frameRate': message.frame_rate,
            'startFrameCount': message.start_frame_count,
            'endFrameCount': message.end_frame_count,
            'frameCount': message.frame_count,
            'workflowOptions': message.workflow_options,
            'promptPreset': message.prompt_preset,
            'motionReferenceImages': message.motion_reference_images,
            'motionReferenceVideo': message.motion_reference_video,
            'motionPrompt': message.motion_prompt,
        }
        params.update({key: value for key, value in optional_params.items() if value is not None})
        payload['params'] = params
    elif message.type == 'assistant':
        media = _sorted_media(message)
        payload['images'] = [_media_url(image.file_path) for image in media]
        # Parallel to images: the seed each result used, null for edits and seedless workflows.
        payload['seeds'] = [image.seed for image in media]
        if message.workflow in AGENT_WORKFLOWS:
            # Agent bubbles: a gate's question, or the text of posted assets, shown on the agent's side.
            payload['params'] = {'workflow': message.workflow, 'workflowOptions': message.workflow_options or {}}
    return payload

def _owned_group(db: Session, group_id: int, user_id: int, *, lock: bool = False) -> ChatSessionGroup:
    query = db.query(ChatSessionGroup).filter(
        ChatSessionGroup.id == group_id, ChatSessionGroup.user_id == user_id
    )
    if lock:
        query = query.with_for_update()
    group = query.first()
    if group is None:
        raise HTTPException(status_code=404, detail="分组不存在")
    return group


def _serialize_group(group: ChatSessionGroup) -> SessionGroupResponse:
    return SessionGroupResponse(
        id=group.id, name=group.name, system_key=group.system_key, is_pinned=group.is_pinned,
        is_collapsed=group.is_collapsed, created_at=int(group.created_at.timestamp() * 1000),
    )


@router.get("/session-groups", response_model=List[SessionGroupResponse])
def get_session_groups(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    groups = db.query(ChatSessionGroup).filter(ChatSessionGroup.user_id == current_user.id).order_by(
        ChatSessionGroup.is_pinned.desc(), ChatSessionGroup.created_at, ChatSessionGroup.id
    ).all()
    return [_serialize_group(group) for group in groups]


@router.post("/session-groups", response_model=SessionGroupResponse)
def create_session_group(
    request: CreateSessionGroupRequest,
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    group = ChatSessionGroup(user_id=current_user.id, name=request.name)
    db.add(group)
    db.commit()
    db.refresh(group)
    return _serialize_group(group)


@router.patch("/session-groups/{group_id}", response_model=SessionGroupResponse)
def update_session_group(
    group_id: int, request: UpdateSessionGroupRequest,
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    group = _owned_group(db, group_id, current_user.id, lock=True)
    updates = request.model_dump(exclude_unset=True, exclude_none=True)
    if group.system_key is not None and "name" in updates and updates["name"] != group.name:
        raise HTTPException(status_code=400, detail="系统分组不支持重命名")
    for key, value in updates.items():
        setattr(group, key, value)
    db.commit()
    db.refresh(group)
    return _serialize_group(group)


@router.delete("/session-groups/{group_id}")
def delete_session_group(
    group_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    group = _owned_group(db, group_id, current_user.id, lock=True)
    if group.system_key is not None:
        raise HTTPException(status_code=400, detail="系统分组不支持删除")
    # 保留活动时间、置顶、输入配置及所有消息/素材；不经过会话的级联删除路径。
    db.query(ChatSession).filter(ChatSession.group_id == group.id).update(
        {ChatSession.group_id: None, ChatSession.updated_at: ChatSession.updated_at}, synchronize_session="fetch"
    )
    db.delete(group)
    db.commit()
    return {"deleted": True}


@router.patch("/sessions/{session_id}/group")
def move_session(
    session_id: str, request: MoveSessionRequest,
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    # 与删除分组使用同样的锁顺序，避免创建/移动与删除交错产生悬空归属。
    if request.group_id is not None:
        group = _owned_group(db, request.group_id, current_user.id, lock=True)
    session = db.query(ChatSession).filter(
        ChatSession.session_id == session_id, ChatSession.user_id == current_user.id
    ).with_for_update().first()
    if session is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    db.query(ChatSession).filter(ChatSession.id == session.id).update(
        {ChatSession.group_id: request.group_id, ChatSession.updated_at: ChatSession.updated_at},
        synchronize_session="fetch",
    )
    if request.group_id is not None:
        group.is_collapsed = False
    else:
        db.query(UserConfig).filter(UserConfig.user_id == current_user.id).update({"ungrouped_collapsed": False})
    db.commit()
    return {"group_id": request.group_id}


@router.get("/sessions", response_model=List[SessionResponse])
def get_sessions(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """获取用户的所有会话列表"""
    sessions = db.query(ChatSession).filter(
        ChatSession.user_id == current_user.id
    ).order_by(ChatSession.is_pinned.desc(), ChatSession.updated_at.desc()).all()
    
    result = []
    for session in sessions:
        # 统计该会话的消息数量
        message_count = db.query(func.count(ChatMessage.id)).filter(
            ChatMessage.session_id == session.session_id
        ).scalar() or 0
        
        result.append(SessionResponse(
            id=session.session_id,
            title=session.title,
            is_pinned=session.is_pinned,
            group_id=session.group_id,
            created_at=int(session.created_at.timestamp() * 1000),
            updated_at=int(session.updated_at.timestamp() * 1000),
            message_count=message_count
        ))
    
    return result

@router.post("/sessions")
def create_session(
    request: CreateSessionRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """创建新会话"""
    # 检查会话ID是否已存在
    existing = db.query(ChatSession).filter(
        ChatSession.session_id == request.session_id
    ).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="会话ID已存在"
        )

    if request.group_id is not None:
        group = _owned_group(db, request.group_id, current_user.id, lock=True)
        group.is_collapsed = False
    else:
        db.query(UserConfig).filter(UserConfig.user_id == current_user.id).update({"ungrouped_collapsed": False})
    
    # 创建会话（从 workflow_metadata 读取默认配置）
    from utils.config_loader import get_config
    cfg = get_config()
    workflow = cfg.workflow_defaults.current_workflow_type
    
    session = ChatSession(
        session_id=request.session_id,
        user_id=current_user.id,
        title=request.title or "新对话",
        group_id=request.group_id,
        config_workflow=workflow,
        config_prompt=None,
        config_lora_prompt=cfg.workflow_defaults.get_workflow_parameter_default(workflow, 'lora_prompt'),
        config_strength=cfg.workflow_defaults.get_workflow_parameter_default(workflow, 'strength'),
        config_count=cfg.workflow_defaults.get_workflow_parameter_default(workflow, 'count'),
        config_images_per_row=cfg.workflow_defaults.col_count
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    
    print(f"[Session] 用户 {current_user.username} 创建会话: {request.session_id}")
    return {
        "session_id": session.session_id,
        "title": session.title,
        "is_pinned": session.is_pinned,
        "group_id": session.group_id,
        "created_at": int(session.created_at.timestamp() * 1000),
        "updated_at": int(session.updated_at.timestamp() * 1000)
    }

@router.delete("/sessions/{session_id}")
def delete_session(
    session_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """删除会话及其所有消息"""
    # 查找会话
    session = db.query(ChatSession).filter(
        ChatSession.session_id == session_id,
        ChatSession.user_id == current_user.id
    ).first()
    
    if not session:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="会话不存在"
        )
    
    # 删除会话（级联删除所有消息和图片）
    file_paths = _stored_media_paths(session.messages)
    file_paths.extend(session.config_motion_reference_images or [])
    file_paths.extend(input_draft_media_paths(session.config_input_drafts))
    file_paths.extend(filter(None, session.config_reference_images or []))
    file_paths.extend(filter(None, (
        session.config_reference_image,
        session.config_reference_image_2,
        session.config_reference_image_3,
        session.config_reference_image_end,
        session.config_motion_reference_video,
    )))
    db.delete(session)
    db.commit()
    delete_unreferenced_media(db, file_paths)
    
    print(f"[Session] 用户 {current_user.username} 删除会话: {session_id}")
    return {"message": "会话删除成功"}

@router.put("/sessions/{session_id}")
def update_session_title(
    session_id: str,
    request: UpdateSessionTitleRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """更新会话标题"""
    # 查找会话
    session = db.query(ChatSession).filter(
        ChatSession.session_id == session_id,
        ChatSession.user_id == current_user.id
    ).first()
    
    if not session:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="会话不存在"
        )
    
    # 更新标题
    session.title = request.title
    session.updated_at = datetime.now()
    db.commit()
    
    print(f"[Session] 用户 {current_user.username} 更新会话标题: {session_id} -> {request.title}")
    return {"message": "会话标题更新成功"}

@router.patch("/sessions/{session_id}/pin")
def update_session_pin(
    session_id: str,
    request: UpdateSessionPinnedRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """置顶或取消置顶会话。"""
    session = db.query(ChatSession).filter(
        ChatSession.session_id == session_id,
        ChatSession.user_id == current_user.id
    ).first()
    if not session:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="会话不存在"
        )

    db.query(ChatSession).filter(ChatSession.id == session.id).update(
        {ChatSession.is_pinned: request.is_pinned, ChatSession.updated_at: ChatSession.updated_at},
        synchronize_session="fetch",
    )
    db.commit()
    return {"is_pinned": session.is_pinned}

@router.post("/sessions/{session_id}/summarize-title")
def summarize_session_title(
    session_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """根据会话中的用户消息生成并保存简短标题。"""
    session = db.query(ChatSession).filter(
        ChatSession.session_id == session_id,
        ChatSession.user_id == current_user.id
    ).first()
    if not session:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="会话不存在"
        )

    messages = db.query(ChatMessage).filter(
        ChatMessage.session_id == session_id,
        ChatMessage.user_id == current_user.id,
        ChatMessage.content.isnot(None)
    ).order_by(ChatMessage.created_at.asc()).all()
    content = "\n".join(
        f"{'用户' if message.type == 'user' else '助手'}：{text}"
        for message in messages
        if (text := _summary_text(message))
    )
    if not content:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="会话中没有可总结的内容"
        )

    title = get_session_title_generator().generate(content)
    session.title = title
    db.commit()
    return {"title": title}

@router.put("/sessions/{session_id}/config")
def update_session_config(
    session_id: str,
    request: SessionConfigRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """更新会话配置"""
    # 查找会话
    session = db.query(ChatSession).filter(
        ChatSession.session_id == session_id,
        ChatSession.user_id == current_user.id
    ).first()
    
    if not session:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="会话不存在"
        )
    
    # 更新配置字段（使用 model_dump 检查字段是否显式设置）
    update_data = request.model_dump(exclude_unset=True)
    stale_reference_paths = []
    if 'motion_reference_images' in update_data:
        from server.api.generation import _validate_reference_ownership
        images = update_data['motion_reference_images'] or []
        for image in images:
            _validate_reference_ownership(image, current_user.id, db, '动作参考图')
        stale_reference_paths.extend(set(session.config_motion_reference_images or []) - set(images))
        session.config_motion_reference_images = images
    if 'motion_reference_video' in update_data:
        from server.api.generation import _validate_motion_video_ownership
        video = update_data['motion_reference_video']
        _validate_motion_video_ownership(video, current_user.id)
        if session.config_motion_reference_video and session.config_motion_reference_video != video:
            stale_reference_paths.append(session.config_motion_reference_video)
        session.config_motion_reference_video = video
    reference_fields = {
        'reference_image': 'config_reference_image',
        'reference_image_2': 'config_reference_image_2',
        'reference_image_3': 'config_reference_image_3',
        'reference_image_end': 'config_reference_image_end',
    }
    for request_field, model_field in reference_fields.items():
        if request_field in update_data:
            old_value = getattr(session, model_field)
            if old_value and old_value != update_data[request_field]:
                stale_reference_paths.append(old_value)
    if 'reference_images' in update_data:
        from server.api.generation import _validate_reference_ownership
        images = update_data['reference_images']
        images = list(images) if images is not None else None
        for image in images or []:
            _validate_reference_ownership(image, current_user.id, db, '参考图')
        stale_reference_paths.extend(
            {path for path in (session.config_reference_images or []) if path}
            - {path for path in (images or []) if path}
        )
        session.config_reference_images = images
        # 双写 legacy 三列（前 3 槽），保持旧读取路径与回收扫描可用
        slots = list((images or [])[:3])
        slots += [None] * (3 - len(slots))
        for model_field, value in zip(
            ('config_reference_image', 'config_reference_image_2', 'config_reference_image_3'), slots,
        ):
            old_value = getattr(session, model_field)
            if old_value and old_value != value:
                stale_reference_paths.append(old_value)
            setattr(session, model_field, value)
    if 'input_drafts' in update_data:
        from server.api.generation import _validate_reference_ownership
        drafts = update_data['input_drafts'] or None
        draft_paths = input_draft_media_paths(drafts)
        for image in draft_paths:
            _validate_reference_ownership(image, current_user.id, db, '输入栏图片')
        from server.api.generation import _validate_motion_video_ownership
        for draft in (drafts or {}).values():
            _validate_motion_video_ownership(draft.get('motion_reference_video'), current_user.id, '输入栏动作视频')
        # Images moved between the live fields and a draft stay referenced; cleanup rechecks after commit.
        stale_reference_paths.extend(set(input_draft_media_paths(session.config_input_drafts)) - set(draft_paths))
        session.config_input_drafts = drafts

    if 'workflow' in update_data:
        session.config_workflow = update_data['workflow']
    if 'prompt' in update_data:
        session.config_prompt = update_data['prompt']
    if 'lora_prompt' in update_data:
        session.config_lora_prompt = update_data['lora_prompt']
    if 'strength' in update_data:
        session.config_strength = update_data['strength']
    if 'count' in update_data:
        session.config_count = update_data['count']
    if 'images_per_row' in update_data:
        session.config_images_per_row = update_data['images_per_row']
    if 'reference_image' in update_data:
        session.config_reference_image = update_data['reference_image']
    if 'reference_image_2' in update_data:
        session.config_reference_image_2 = update_data['reference_image_2']
    if 'reference_image_3' in update_data:
        session.config_reference_image_3 = update_data['reference_image_3']
    if 'reference_images' not in update_data and any(
        field in update_data for field in ('reference_image', 'reference_image_2', 'reference_image_3')
    ):
        # 旧客户端只写 legacy 字段时重建列表列，避免新列长期滞后
        session.config_reference_images = [
            session.config_reference_image, session.config_reference_image_2, session.config_reference_image_3,
        ]
    if 'reference_image_end' in update_data:
        session.config_reference_image_end = update_data['reference_image_end']
    if 'workflow_options' in update_data:
        session.config_workflow_options = update_data['workflow_options']
    if 'prompt_preset' in update_data:
        session.config_prompt_preset = update_data['prompt_preset']
    if 'prompt_preset_choices' in update_data:
        session.config_prompt_preset_choices = update_data['prompt_preset_choices']
    if 'prompt_preset' in update_data and session.config_workflow and (
        session.config_prompt_preset is not None or 'prompt_preset_choices' not in update_data
        or session.config_workflow in (session.config_prompt_preset_choices or {})
    ):
        session.config_prompt_preset_choices = {
            **(session.config_prompt_preset_choices or {}),
            session.config_workflow: session.config_prompt_preset,
        }
    if 'motion_prompt' in update_data:
        session.config_motion_prompt = update_data['motion_prompt']
    session.config_motion_prompt = matching_motion_prompt(
        session.config_motion_prompt, session.config_reference_image, session.config_motion_reference_images,
        session.config_prompt, session.config_prompt_preset, video=session.config_motion_reference_video,
    )
    for field in ('width', 'height', 'use_original_size'):
        if field in update_data:
            setattr(session, 'config_' + field, update_data[field])
    
    session.updated_at = datetime.now()
    db.commit()
    delete_unreferenced_media(db, stale_reference_paths)
    
    print(f"[Session] 用户 {current_user.username} 更新会话配置: {session_id}")
    return {"message": "会话配置更新成功"}

@router.get("/sessions/{session_id}/config")
def get_session_config(
    session_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """获取会话配置"""
    # 查找会话
    session = db.query(ChatSession).filter(
        ChatSession.session_id == session_id,
        ChatSession.user_id == current_user.id
    ).first()
    
    if not session:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="会话不存在"
        )
    
    config = {
        "workflow": session.config_workflow,
        "prompt": session.config_prompt,
        "lora_prompt": session.config_lora_prompt,
        "strength": session.config_strength,
        "count": session.config_count,
        "images_per_row": session.config_images_per_row,
        "reference_image": session.config_reference_image,
        "reference_image_2": session.config_reference_image_2,
        "reference_image_3": session.config_reference_image_3,
        # 列表列为 NULL 的历史会话回退到 legacy 三列
        "reference_images": session.config_reference_images,
        "prompt_end": session.config_prompt_end,
        "reference_image_end": session.config_reference_image_end,
        "is_loop": session.config_is_loop,
        "start_frame_count": session.config_start_frame_count,
        "end_frame_count": session.config_end_frame_count,
        "frame_rate": session.config_frame_rate,
        "frame_count": session.config_frame_count,
        "workflow_options": session.config_workflow_options,
        "width": session.config_width,
        "height": session.config_height,
        "use_original_size": session.config_use_original_size,
        "prompt_preset": session.config_prompt_preset,
        "prompt_preset_choices": session.config_prompt_preset_choices,
        "motion_reference_images": session.config_motion_reference_images,
        "motion_reference_video": session.config_motion_reference_video,
        "motion_prompt": session.config_motion_prompt,
        "input_drafts": session.config_input_drafts,
    }
    latest = None
    metadata = {}
    if session.config_prompt is None:
        from utils.config_loader import get_config
        metadata = get_config().workflow_defaults.workflow_metadata
        query = db.query(ChatMessage).filter(
            ChatMessage.session_id == session_id,
            ChatMessage.user_id == current_user.id,
            ChatMessage.type == 'user',
            # Rounds the agent wrote (gate questions and answers, posted assets) are not the user's prompts.
            or_(ChatMessage.workflow.is_(None), ~ChatMessage.workflow.in_(AGENT_WORKFLOWS)),
        )
        # Do not fill an empty image composer from the video side of a mixed session.
        if session.config_workflow:
            video_workflows = LEGACY_VIDEO_WORKFLOWS | {key for key, value in metadata.items() if value.get('output_type') == 'video'}
            if session_input_group(session.config_workflow, metadata) == 'video':
                query = query.filter(ChatMessage.workflow.in_(video_workflows))
            else:
                # Retired image methods still have useful prompts and references.
                query = query.filter(or_(ChatMessage.workflow.is_(None), ~ChatMessage.workflow.in_(video_workflows)))
        source = query.order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc()).first()
        if source:
            fields = (
                'workflow', 'lora_prompt', 'strength', 'count', 'width', 'height', 'use_original_size',
                'reference_image', 'reference_image_2', 'reference_image_3', 'reference_image_end',
                'workflow_options', 'prompt_preset', 'motion_reference_images', 'motion_reference_video', 'motion_prompt',
            )
            latest = {name: getattr(source, name) for name in fields}
            latest['prompt'] = source.content or ''
            latest['reference_images'] = source.reference_images if source.reference_images is not None else [source.reference_image, source.reference_image_2, source.reference_image_3]
    return restore_session_input(config, metadata, latest)


@router.get("/sessions/{session_id}/rounds/{assistant_message_id}")
def get_message_round(
    session_id: str,
    assistant_message_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return one user message and its paired assistant response."""
    if len(assistant_message_id) > 50 or not assistant_message_id.endswith('-reply'):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="助手消息 ID 格式无效")
    source_message_id = assistant_message_id.removesuffix('-reply')
    messages = db.query(ChatMessage).filter(
        ChatMessage.session_id == session_id,
        ChatMessage.user_id == current_user.id,
        ChatMessage.message_id.in_((source_message_id, assistant_message_id)),
    ).order_by(ChatMessage.created_at.asc()).all()
    if not any(message.message_id == source_message_id and message.type == 'user' for message in messages):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="消息轮次不存在")
    return {'messages': [_serialize_message(message) for message in messages]}


OUTLINE_TEXT_LIMIT = 160
OUTLINE_MEDIA_LIMIT = 4


@router.get("/sessions/{session_id}/outline")
def get_session_outline(
    session_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """整个会话的轮次摘要，供结果区导航条预览和定位尚未加载的旧轮次。"""
    session = db.query(ChatSession.id).filter(
        ChatSession.session_id == session_id,
        ChatSession.user_id == current_user.id,
    ).first()
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会话不存在")

    # 历史参考图列可能存着 base64，摘要只取需要的列
    messages = db.query(ChatMessage).options(
        load_only(
            ChatMessage.message_id, ChatMessage.type, ChatMessage.content, ChatMessage.workflow,
            ChatMessage.prompt_preset, ChatMessage.created_at,
        ),
        selectinload(ChatMessage.images),
    ).filter(
        ChatMessage.session_id == session_id,
        ChatMessage.user_id == current_user.id,
    ).order_by(ChatMessage.created_at.asc(), ChatMessage.id.asc()).all()

    replies = {message.message_id: message for message in messages if message.type == 'assistant'}
    rounds = []
    for message in messages:
        if message.type != 'user':
            continue
        reply = replies.get(f'{message.message_id}-reply')
        media = [url for url in _media_urls(reply) if not url.startswith('data:')] if reply else []
        preset = message.prompt_preset if isinstance(message.prompt_preset, dict) else {}
        content = message.content or ''
        if message.workflow == AGENT_GATE and not content and reply is not None:
            content = reply.content or ''  # a gate's question: the agent's words are in the reply
        rounds.append({
            'id': message.message_id,
            'timestamp': int(message.created_at.timestamp() * 1000),
            'content': content[:OUTLINE_TEXT_LIMIT],
            'preset_title': preset.get('title'),
            'workflow': message.workflow,
            'media': media[:OUTLINE_MEDIA_LIMIT],
            'media_count': len(media),
        })
    return {'rounds': rounds}


@router.patch("/messages/{message_id}")
def update_message_content(
    message_id: str,
    request: UpdateMessageRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """更新用户消息内容；旧结果在新生成成功前继续保留。"""
    # 查找用户消息
    user_msg = db.query(ChatMessage).filter(
        ChatMessage.message_id == message_id,
        ChatMessage.user_id == current_user.id,
        ChatMessage.type == 'user'
    ).first()

    if not user_msg:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="消息不存在"
        )

    # 更新可编辑字段
    update_data = request.model_dump(exclude_unset=True)
    stale_reference_paths = []
    if 'motion_reference_images' in update_data:
        from server.api.generation import _validate_reference_ownership
        images = update_data['motion_reference_images'] or []
        for image in images:
            _validate_reference_ownership(image, current_user.id, db, '动作参考图')
        stale_reference_paths.extend(set(user_msg.motion_reference_images or []) - set(images))
        user_msg.motion_reference_images = images
    if 'motion_reference_video' in update_data:
        from server.api.generation import _validate_motion_video_ownership
        video = update_data['motion_reference_video']
        _validate_motion_video_ownership(video, current_user.id)
        if user_msg.motion_reference_video and user_msg.motion_reference_video != video:
            stale_reference_paths.append(user_msg.motion_reference_video)
        user_msg.motion_reference_video = video
    for field in ('reference_image', 'reference_image_2', 'reference_image_3', 'reference_image_end'):
        if field in update_data:
            old_value = getattr(user_msg, field)
            if old_value and old_value != update_data[field]:
                stale_reference_paths.append(old_value)
    if 'reference_images' in update_data:
        from server.api.generation import _validate_reference_ownership
        images = update_data['reference_images']
        images = list(images) if images is not None else None
        for image in images or []:
            _validate_reference_ownership(image, current_user.id, db, '参考图')
        stale_reference_paths.extend(
            {path for path in (user_msg.reference_images or []) if path}
            - {path for path in (images or []) if path}
        )
        user_msg.reference_images = images
        # 双写 legacy 三列（前 3 槽），保持旧读取路径与回收扫描可用
        slots = list((images or [])[:3])
        slots += [None] * (3 - len(slots))
        for field, value in zip(('reference_image', 'reference_image_2', 'reference_image_3'), slots):
            old_value = getattr(user_msg, field)
            if old_value and old_value != value:
                stale_reference_paths.append(old_value)
            setattr(user_msg, field, value)
    if 'content' in update_data:
        user_msg.content = update_data['content']
    if 'reference_image' in update_data:
        user_msg.reference_image = update_data['reference_image']
    if 'reference_image_2' in update_data:
        user_msg.reference_image_2 = update_data['reference_image_2']
    if 'reference_image_3' in update_data:
        user_msg.reference_image_3 = update_data['reference_image_3']
    if 'reference_images' not in update_data and any(
        field in update_data for field in ('reference_image', 'reference_image_2', 'reference_image_3')
    ):
        # 旧客户端只写 legacy 字段时重建列表列，避免新列长期滞后
        user_msg.reference_images = [
            user_msg.reference_image, user_msg.reference_image_2, user_msg.reference_image_3,
        ]
    if 'reference_image_end' in update_data:
        user_msg.reference_image_end = update_data['reference_image_end']
    if 'motion_prompt' in update_data:
        user_msg.motion_prompt = update_data['motion_prompt']
    user_msg.motion_prompt = matching_motion_prompt(
        user_msg.motion_prompt, user_msg.reference_image, user_msg.motion_reference_images,
        user_msg.content, user_msg.prompt_preset, video=user_msg.motion_reference_video,
    )

    db.commit()
    delete_unreferenced_media(db, stale_reference_paths)
    print(f"[Session] 用户 {current_user.username} 编辑消息内容: {message_id}")
    return {"updated": True}


@router.delete("/sessions/{session_id}/messages/{message_id}/media", response_model=DeleteMessageMediaResponse)
def delete_message_media(
    session_id: str,
    message_id: str,
    request: DeleteMessageMediaRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    coordinator: GenerationCoordinator = Depends(get_generation_coordinator),
):
    """Delete selected results while keeping the round and every unselected result."""
    session = db.query(ChatSession).filter(
        ChatSession.session_id == session_id, ChatSession.user_id == current_user.id,
    ).with_for_update().first()
    if not session:
        raise HTTPException(status_code=404, detail="会话不存在")
    message = db.query(ChatMessage).filter(
        ChatMessage.session_id == session_id, ChatMessage.user_id == current_user.id,
        ChatMessage.message_id == message_id, ChatMessage.type == 'assistant',
    ).with_for_update().first()
    if not message:
        raise HTTPException(status_code=404, detail="消息不存在")
    if coordinator.tasks.has_active_message(current_user.id, message_id):
        raise HTTPException(status_code=409, detail="本轮正在生成或保存，请完成后再删除图片")

    selected = set(request.images)
    removed_paths = []
    remaining = []
    for image in _sorted_media(message):
        if _media_url(image.file_path) in selected:
            removed_paths.append(image.file_path)
            db.delete(image)
        else:
            remaining.append(image)
    # Leave original indexes intact: order stays stable and no unique-index swaps are needed.
    result = {"images": [_media_url(image.file_path) for image in remaining], "seeds": [image.seed for image in remaining]}
    if removed_paths:
        session.updated_at = datetime.now()
    db.commit()
    # Never delete arbitrary request paths, or a file still used by another round/draft/reference.
    delete_unreferenced_media(db, removed_paths)
    return result


@router.delete("/sessions/{session_id}/messages/{message_id}")
def delete_message_round(
    session_id: str,
    message_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """删除一轮对话（用户消息 + 紧随其后的 AI 回复）"""
    # 验证会话属于当前用户
    session = db.query(ChatSession).filter(
        ChatSession.session_id == session_id,
        ChatSession.user_id == current_user.id
    ).first()

    if not session:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="会话不存在"
        )

    # 查找指定的用户消息
    user_msg = db.query(ChatMessage).filter(
        ChatMessage.message_id == message_id,
        ChatMessage.session_id == session_id,
        ChatMessage.user_id == current_user.id,
        ChatMessage.type == 'user'
    ).first()

    if not user_msg:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="消息不存在"
        )

    # 助手消息 ID 与用户消息 ID 精确配对，避免误删下一轮的回复。
    assistant_msg = db.query(ChatMessage).filter(
        ChatMessage.session_id == session_id,
        ChatMessage.user_id == current_user.id,
        ChatMessage.message_id == f'{message_id}-reply',
        ChatMessage.type == 'assistant',
    ).first()

    # 收集需要删除的磁盘文件
    messages_to_delete = [user_msg]
    if assistant_msg:
        messages_to_delete.append(assistant_msg)

    file_paths = _stored_media_paths(messages_to_delete)

    # 删除消息（ORM cascade 会自动删除关联的 GeneratedImage）
    for msg in messages_to_delete:
        db.delete(msg)
    db.commit()
    delete_unreferenced_media(db, file_paths)

    print(f"[Session] 用户 {current_user.username} 删除消息轮次: {message_id}")
    return {"deleted": True}
