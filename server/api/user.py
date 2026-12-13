"""
用户认证和配置管理 API
"""
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.orm import Session
from pydantic import BaseModel
from typing import Optional

from server.agent_bridge.gates import AGENT_WORKFLOWS
from server.database import get_db
from server.models import User, UserConfig, ChatMessage, ChatSession, GeneratedImage, ReferenceImage
from server.auth import (
    get_current_user,
    hash_password,
    authenticate_user,
    security,
)
from server.browser_sessions import start_browser_login, renew_browser_login, end_browser_login
from utils.file_storage import get_file_storage
from utils.media_file_references import (
    canonical_upload_url,
    delete_unreferenced_media,
    user_owns_media_path,
)

router = APIRouter()

# ============ Pydantic 模型 ============

class RegisterRequest(BaseModel):
    username: str
    password: str
    invite_code: str

class LoginRequest(BaseModel):
    username: str
    password: str

class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"

class UserConfigResponse(BaseModel):
    current_workflow: str
    prompt: Optional[str] = None
    lora_prompt: Optional[str] = None
    strength: Optional[float] = None
    count: int
    images_per_row: int
    current_session_id: Optional[str] = None
    ungrouped_collapsed: bool = False

class UpdateConfigRequest(BaseModel):
    current_workflow: Optional[str] = None
    prompt: Optional[str] = None
    lora_prompt: Optional[str] = None
    strength: Optional[float] = None
    count: Optional[int] = None
    images_per_row: Optional[int] = None
    current_session_id: Optional[str] = None
    ungrouped_collapsed: bool = False

# ============ 用户认证 API ============

@router.post("/auth/register", response_model=TokenResponse)
def register(request: RegisterRequest, http_request: Request, response: Response, db: Session = Depends(get_db)):
    """用户注册"""
    # 验证邀请码
    from utils.config_loader import get_config as _get_cfg
    _cfg = _get_cfg()
    _invite = _cfg.auth.invite_code
    if not _invite or request.invite_code != _invite:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="邀请码无效"
        )

    # 检查用户名是否已存在
    existing = db.query(User).filter(User.username == request.username).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="用户名已存在"
        )
    
    # 创建用户
    user = User(
        username=request.username,
        password_hash=hash_password(request.password)
    )
    db.add(user)
    db.flush()  # 获取 user.id
    
    # 创建默认配置（从 workflow_metadata 读取）
    from utils.config_loader import get_config
    cfg = get_config()
    workflow = cfg.workflow_defaults.current_workflow_type
    
    config = UserConfig(
        user_id=user.id,
        current_workflow=workflow,
        prompt=cfg.workflow_defaults.get_workflow_parameter_default(workflow, 'prompt'),
        lora_prompt=cfg.workflow_defaults.get_workflow_parameter_default(workflow, 'lora_prompt'),
        strength=cfg.workflow_defaults.get_workflow_parameter_default(workflow, 'strength'),
        count=cfg.workflow_defaults.get_workflow_parameter_default(workflow, 'count'),
        images_per_row=cfg.workflow_defaults.col_count
    )
    db.add(config)
    token = start_browser_login(db, user, http_request, response)
    print(f"[Auth] 新用户注册: {user.username}")
    return TokenResponse(access_token=token)

@router.post("/auth/login", response_model=TokenResponse)
def login(request: LoginRequest, http_request: Request, response: Response, db: Session = Depends(get_db)):
    """用户登录"""
    user = authenticate_user(db, request.username, request.password)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户名或密码错误",
            headers={"WWW-Authenticate": "Bearer"},
        )
    
    # 更新最后登录时间
    user.last_login = datetime.now()
    token = start_browser_login(db, user, http_request, response)
    print(f"[Auth] 用户登录: {user.username}")
    return TokenResponse(access_token=token)


@router.post("/auth/refresh", response_model=TokenResponse)
def refresh_login(
    request: Request,
    response: Response,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    db: Session = Depends(get_db),
):
    token = renew_browser_login(db, credentials.credentials if credentials else "", request, response)
    return TokenResponse(access_token=token)


@router.post("/auth/logout", status_code=204, response_class=Response)
def logout(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    db: Session = Depends(get_db),
):
    response = Response(status_code=204, headers={"Cache-Control": "no-store"})
    if credentials:
        end_browser_login(db, credentials.credentials, request, response)
    return response

# ============ 用户配置 API ============

@router.get("/config/user", response_model=UserConfigResponse)
def get_user_config(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """获取用户配置"""
    config = db.query(UserConfig).filter(UserConfig.user_id == current_user.id).first()
    if not config:
        # 创建默认配置（从 workflow_metadata 读取）
        from utils.config_loader import get_config
        cfg = get_config()
        workflow = cfg.workflow_defaults.current_workflow_type
        
        config = UserConfig(
            user_id=current_user.id,
            current_workflow=workflow,
            prompt=None,
            lora_prompt=cfg.workflow_defaults.get_workflow_parameter_default(workflow, 'lora_prompt'),
            strength=cfg.workflow_defaults.get_workflow_parameter_default(workflow, 'strength'),
            count=cfg.workflow_defaults.get_workflow_parameter_default(workflow, 'count'),
            images_per_row=cfg.workflow_defaults.col_count
        )
        db.add(config)
        db.commit()
        db.refresh(config)
    
    return UserConfigResponse(
        current_workflow=config.current_workflow,
        prompt=config.prompt,
        lora_prompt=config.lora_prompt,
        strength=config.strength,
        count=config.count,
        images_per_row=config.images_per_row,
        current_session_id=config.current_session_id,
        ungrouped_collapsed=config.ungrouped_collapsed,
    )

@router.post("/config/user")
def update_user_config(
    request: UpdateConfigRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """更新用户配置"""
    config = db.query(UserConfig).filter(UserConfig.user_id == current_user.id).first()
    if not config:
        config = UserConfig(user_id=current_user.id)
        db.add(config)
    
    # 更新配置字段
    update_data = request.dict(exclude_unset=True)
    for key, value in update_data.items():
        setattr(config, key, value)
    
    config.updated_at = datetime.now()
    db.commit()
    
    return {"success": True, "message": "配置更新成功"}

@router.delete("/config/user")
def reset_user_config(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """重置用户配置为默认值"""
    config = db.query(UserConfig).filter(UserConfig.user_id == current_user.id).first()
    if config:
        # 从 workflow_metadata 读取默认值
        from utils.config_loader import get_config
        cfg = get_config()
        workflow = cfg.workflow_defaults.current_workflow_type
        
        config.current_workflow = workflow
        config.prompt = None
        config.lora_prompt = cfg.workflow_defaults.get_workflow_parameter_default(workflow, 'lora_prompt')
        config.strength = cfg.workflow_defaults.get_workflow_parameter_default(workflow, 'strength')
        config.count = cfg.workflow_defaults.get_workflow_parameter_default(workflow, 'count')
        config.images_per_row = cfg.workflow_defaults.col_count
        config.updated_at = datetime.now()
        db.commit()
    
    return {"success": True, "message": "配置已重置"}

# ============ 聊天历史 API ============

@router.get("/chat/history")
def get_chat_history(
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    session_id: Optional[str] = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """获取聊天历史（支持按会话过滤）"""
    query = db.query(ChatMessage).filter(ChatMessage.user_id == current_user.id)
    
    # 如果指定了会话ID，只返回该会话的消息
    if session_id:
        query = query.filter(ChatMessage.session_id == session_id)
    
    messages = query.order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc()).offset(offset).limit(limit + 1).all()
    has_more = len(messages) > limit
    messages = messages[:limit]
    
    result = []
    for msg in reversed(messages):
        msg_dict = {
            "id": msg.message_id,
            "type": msg.type,
            "content": msg.content,
            "timestamp": int(msg.created_at.timestamp() * 1000),
        }
        
        if msg.type == "user" and msg.workflow:
            params = {
                "workflow": msg.workflow,
                "count": msg.count,
                "loraPrompt": msg.lora_prompt
            }
            if msg.strength is not None:
                params["strength"] = msg.strength
            reference_images = msg.reference_images
            if reference_images is None:
                reference_images = [msg.reference_image, msg.reference_image_2, msg.reference_image_3]
            reference_images = list(reference_images)
            while reference_images and not reference_images[-1]:
                reference_images.pop()
            if reference_images:
                params["referenceImages"] = reference_images
            if msg.reference_image:
                params["referenceImage"] = msg.reference_image
            if msg.reference_image_2:
                params["referenceImage2"] = msg.reference_image_2
            if msg.reference_image_3:
                params["referenceImage3"] = msg.reference_image_3
            if msg.reference_image_end:
                params["referenceImageEnd"] = msg.reference_image_end
            if msg.prompt_end:
                params["promptEnd"] = msg.prompt_end
            if msg.frame_rate is not None:
                params["frameRate"] = msg.frame_rate
            if msg.start_frame_count is not None:
                params["startFrameCount"] = msg.start_frame_count
            if msg.end_frame_count is not None:
                params["endFrameCount"] = msg.end_frame_count
            if msg.frame_count is not None:
                params["frameCount"] = msg.frame_count
            if msg.workflow_options:
                params["workflowOptions"] = msg.workflow_options
            if msg.motion_reference_images is not None:
                params["motionReferenceImages"] = msg.motion_reference_images
            if msg.motion_reference_video:
                params["motionReferenceVideo"] = msg.motion_reference_video
            if msg.motion_prompt is not None:
                params["motionPrompt"] = msg.motion_prompt
            if msg.prompt_preset:
                params["promptPreset"] = msg.prompt_preset
            for key, value in (("width", msg.width), ("height", msg.height), ("useOriginalSize", msg.use_original_size)):
                if value is not None:
                    params[key] = value
            msg_dict["params"] = params
        elif msg.type == "assistant":
            # 加载关联的图片
            images = db.query(GeneratedImage)\
                .filter(GeneratedImage.message_id == msg.message_id)\
                .order_by(GeneratedImage.image_index)\
                .all()
            # 转换为 URL（如果是文件路径）或直接返回 base64
            file_storage = get_file_storage()
            def _to_url(path: str) -> str:
                if path.startswith('data:image'):
                    return path  # base64 直接返回
                if path.startswith('/'):
                    return path  # 已是绝对 URL，直接返回（如视频路径 /uploads/video/...）
                return file_storage.get_file_url(path)  # 相对路径加前缀
            msg_dict["images"] = [_to_url(img.file_path) for img in images]
            msg_dict["seeds"] = [img.seed for img in images]
            if msg.workflow in AGENT_WORKFLOWS:
                # Agent bubbles: a gate's question, or the text of posted assets, shown on the agent's side.
                msg_dict["params"] = {"workflow": msg.workflow, "workflowOptions": msg.workflow_options or {}}

        result.append(msg_dict)
    
    return {"messages": result, "has_more": has_more}

@router.delete("/chat/history")
def clear_chat_history(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """清空聊天历史"""
    messages = db.query(ChatMessage).filter(ChatMessage.user_id == current_user.id).all()
    file_paths = [image.file_path for message in messages for image in message.images]
    for message in messages:
        file_paths.extend(message.motion_reference_images or [])
        file_paths.extend(filter(None, message.reference_images or []))
        file_paths.extend(filter(None, (
            message.reference_image,
            message.reference_image_2,
            message.reference_image_3,
            message.reference_image_end,
            message.motion_reference_video,
        )))
    db.query(ChatMessage).filter(ChatMessage.user_id == current_user.id).delete()
    db.commit()
    delete_unreferenced_media(db, file_paths)
    return {"success": True, "message": "聊天历史已清空"}

# ============ 参考图 API ============

@router.post("/reference-image")
def save_reference_image(
    data: dict,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """保存参考图"""
    # 先清除旧的当前参考图标记
    db.query(ReferenceImage).filter(
        ReferenceImage.user_id == current_user.id,
        ReferenceImage.is_current == True
    ).update({"is_current": False})
    
    # 保存新的参考图到文件系统
    file_storage = get_file_storage()
    try:
        relative_path = file_storage.save_reference_image(
            base64_data=data["image"],
            user_id=current_user.id,
            filename=data.get("filename", "reference.png")
        )
        file_path = relative_path
    except Exception as e:
        print(f"[保存参考图] 失败: {e}")
        # 失败时依然使用 base64
        file_path = data["image"]
    
    ref_img = ReferenceImage(
        user_id=current_user.id,
        filename=data.get("filename", "reference.png"),
        file_path=file_path,
        is_current=True
    )
    db.add(ref_img)
    db.commit()
    return {"success": True}

@router.get("/reference-image")
def get_reference_image(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """获取当前参考图"""
    ref_img = db.query(ReferenceImage).filter(
        ReferenceImage.user_id == current_user.id,
        ReferenceImage.is_current == True
    ).first()
    
    if ref_img:
        # 转换为 URL（如果是文件路径）
        file_storage = get_file_storage()
        image_url = (
            file_storage.get_file_url(ref_img.file_path)
            if not ref_img.file_path.startswith('data:image')
            else ref_img.file_path
        )
        return {"image": image_url}
    return {"image": None}

@router.delete("/reference-image")
def clear_reference_image(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """清除当前参考图"""
    db.query(ReferenceImage).filter(
        ReferenceImage.user_id == current_user.id,
        ReferenceImage.is_current == True
    ).update({"is_current": False})
    db.commit()
    return {"success": True}

def _message_seeds(message: dict) -> Optional[list]:
    """Seeds sent alongside images, in the same order; None when the client sent none."""
    from comfyui.structures.seed import MAX_SEED
    seeds = message.get("seeds")
    if not isinstance(seeds, list):
        return None
    return [
        value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_SEED else None
        for value in seeds
    ]


@router.post("/chat/save")
def save_chat_message(
    message: dict,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """保存单条聊天消息。"""
    # 兼容两种字段名：id 或 message_id
    msg_id = message.get("message_id") or message.get("id")
    session_id = message.get("session_id")

    if not isinstance(msg_id, str) or not msg_id or len(msg_id) > 50:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="消息ID无效")
    
    if not session_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="缺少会话ID"
        )

    session = db.query(ChatSession).filter(
        ChatSession.session_id == session_id,
        ChatSession.user_id == current_user.id,
    ).first()
    if not session:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会话不存在")

    if message.get("type") == "assistant":
        if not msg_id.endswith('-reply'):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="助手消息 ID 格式无效")
        source_message = db.query(ChatMessage.id).filter(
            ChatMessage.user_id == current_user.id,
            ChatMessage.session_id == session_id,
            ChatMessage.message_id == msg_id.removesuffix('-reply'),
            ChatMessage.type == 'user',
        ).first()
        if not source_message:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="找不到对应的用户消息")
        for image in message.get("images", []):
            if isinstance(image, str):
                canonical_path = canonical_upload_url(image)
                if canonical_path and not user_owns_media_path(db, current_user.id, canonical_path):
                    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="媒体文件不属于当前用户")
                if not canonical_path and image.startswith(('/', 'uploads/')):
                    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="媒体文件路径无效")
    
    try:
        # 检查消息是否已存在
        existing = db.query(ChatMessage).filter(
            ChatMessage.user_id == current_user.id,
            ChatMessage.session_id == session_id,
            ChatMessage.message_id == msg_id
        ).first()
        
        if existing:
            # 如果是 assistant 消息且有新图片，更新图片
            if message["type"] == "assistant" and "images" in message:
                file_storage = get_file_storage()
                seeds = _message_seeds(message)
                incoming_images = [
                    (img, seeds[index] if seeds is not None and index < len(seeds) else None)
                    for index, img in enumerate(message["images"]) if isinstance(img, str) and img
                ]
                existing_images = {image.image_index: image for image in existing.images}
                old_paths = []
                new_paths = []
                for idx, (img_data, seed) in enumerate(incoming_images):
                    try:
                        canonical_path = canonical_upload_url(img_data)
                        if canonical_path:
                            file_path = canonical_path
                        else:
                            file_path = file_storage.save_generated_image(
                                base64_data=img_data,
                                user_id=current_user.id,
                                message_id=msg_id,
                                index=idx,
                            )
                        new_paths.append(file_path)
                        existing_img = existing_images.pop(idx, None)
                        if existing_img:
                            if existing_img.file_path != file_path:
                                old_paths.append(existing_img.file_path)
                                existing_img.file_path = file_path
                                if seeds is None:
                                    # A different image now sits at this index; its seed is unknown.
                                    existing_img.seed = None
                            if seeds is not None:
                                existing_img.seed = seed
                        else:
                            db.add(GeneratedImage(
                                message_id=msg_id,
                                file_path=file_path,
                                image_index=idx,
                                seed=seed,
                            ))
                    except Exception as e:
                        print(f"保存图片失败: {e}")
                        continue

                for stale_image in existing_images.values():
                    old_paths.append(stale_image.file_path)
                    db.delete(stale_image)
                db.commit()
                delete_unreferenced_media(db, set(old_paths) - set(new_paths))
            return {"success": True, "message": "消息已存在，已更新图片"}
        
        motion_images = message.get("motion_reference_images")
        motion_video = message.get("motion_reference_video")
        from server.schemas import MotionPromptSnapshot
        from utils.motion_prompt import matching_motion_prompt
        try:
            snapshot = MotionPromptSnapshot.model_validate(message['motion_prompt']).model_dump() if message.get('motion_prompt') else None
        except ValueError as error:
            raise HTTPException(status_code=422, detail="动作提示词快照无效") from error
        if motion_video is not None:
            from server.api.generation import _validate_motion_video_ownership
            _validate_motion_video_ownership(motion_video, current_user.id)
        # The subject is slot 1 of the ordered list; clients that predate it send only the legacy field.
        listed_images = message.get("reference_images")
        subject = (listed_images[0] if listed_images else None) if isinstance(listed_images, list) else message.get('reference_image')
        snapshot = matching_motion_prompt(
            snapshot, subject, motion_images, message.get('content'), message.get('prompt_preset'), video=motion_video,
        )
        if motion_images is not None:
            from server.api.generation import _validate_reference_ownership
            if not isinstance(motion_images, list) or len(motion_images) > 8 or any(not isinstance(image, str) or not image.strip() for image in motion_images):
                raise HTTPException(status_code=422, detail="动作参考图必须是最多 8 张图片的有序列表")
            for image in motion_images:
                _validate_reference_ownership(image, current_user.id, db, '动作参考图')
        reference_images = message.get("reference_images")
        if reference_images is not None:
            from server.api.generation import _validate_reference_ownership
            if (
                not isinstance(reference_images, list) or len(reference_images) > 16
                or any(image is not None and (not isinstance(image, str) or not image.strip()) for image in reference_images)
            ):
                raise HTTPException(status_code=422, detail="参考图必须是最多 16 个槽位的有序列表")
            for image in reference_images:
                _validate_reference_ownership(image, current_user.id, db, '参考图')
            # 双写：legacy 三列保留前 3 槽，便于回滚与旧读取路径
            slots = list(reference_images[:3]) + [None] * (3 - len(reference_images))
        else:
            slots = [message.get("reference_image"), message.get("reference_image_2"), message.get("reference_image_3")]
        chat_msg = ChatMessage(
            session_id=session_id,
            user_id=current_user.id,
            message_id=msg_id,
            type=message["type"],
            content=message.get("content", ""),
            workflow=message.get("workflow"),
            strength=message.get("strength"),
            count=message.get("count"),
            lora_prompt=message.get("lora_prompt"),
            reference_image=slots[0],
            reference_image_2=slots[1],
            reference_image_3=slots[2],
            reference_images=reference_images,
            reference_image_end=message.get("reference_image_end"),
            motion_reference_images=motion_images,
            motion_reference_video=motion_video,
            motion_prompt=snapshot,
            prompt_end=message.get("prompt_end"),
            frame_rate=message.get("frame_rate"),
            start_frame_count=message.get("start_frame_count"),
            end_frame_count=message.get("end_frame_count"),
            frame_count=message.get("frame_count"),
            workflow_options=message.get("workflow_options"),
            prompt_preset=message.get("prompt_preset"),
            width=message.get("width"),
            height=message.get("height"),
            use_original_size=message.get("use_original_size"),
        )
        db.add(chat_msg)
        
        # 如果是 assistant 消息，保存图片
        if message["type"] == "assistant" and "images" in message:
            file_storage = get_file_storage()
            seeds = _message_seeds(message)
            for idx, img_data in enumerate(message["images"]):
                if isinstance(img_data, str):  # base64 图片数据或文件路径
                    try:
                        # 如果已是文件路径（视频等以 / 开头），直接存储，不走 base64 解码
                        canonical_path = canonical_upload_url(img_data)
                        if canonical_path:
                            file_path = canonical_path
                        else:
                            # 保存到文件系统
                            file_path = file_storage.save_generated_image(
                                base64_data=img_data,
                                user_id=current_user.id,
                                message_id=msg_id,
                                index=idx
                            )
                        gen_img = GeneratedImage(
                            message_id=msg_id,
                            image_index=idx,
                            file_path=file_path,
                            seed=seeds[idx] if seeds is not None and idx < len(seeds) else None,
                        )
                        db.add(gen_img)
                    except Exception as e:
                        print(f"[保存图片] 保存失败: {e}")
                        raise ValueError(f"保存图片失败: {e}") from e
        
        db.commit()
        return {"success": True}
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        print(f"[保存消息] 错误: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"保存消息失败: {str(e)}"
        )
