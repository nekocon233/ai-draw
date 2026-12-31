"""
数据库 ORM 模型
"""
from sqlalchemy import BigInteger, Column, Integer, String, Float, Text, DateTime, ForeignKey, Boolean, JSON, UniqueConstraint, false
from sqlalchemy.orm import relationship
from datetime import datetime
from server.database import Base

class User(Base):
    """用户表"""
    __tablename__ = "users"
    
    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(50), unique=True, nullable=False, index=True)
    password_hash = Column(String(255), nullable=False)
    email = Column(String(100))
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.now)
    last_login = Column(DateTime)
    
    # 关系
    config = relationship("UserConfig", back_populates="user", uselist=False, cascade="all, delete-orphan")
    sessions = relationship("ChatSession", back_populates="user", cascade="all, delete-orphan")
    session_groups = relationship("ChatSessionGroup", cascade="all, delete-orphan", passive_deletes=True)
    messages = relationship("ChatMessage", back_populates="user", cascade="all, delete-orphan")
    reference_images = relationship("ReferenceImage", back_populates="user", cascade="all, delete-orphan")

class BrowserSession(Base):
    """One renewable login in a browser."""
    __tablename__ = "browser_sessions"

    id = Column(String(32), primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    renewal_hash = Column(String(64), nullable=False)
    expires_at = Column(DateTime, nullable=False)
    revoked_at = Column(DateTime, nullable=True)


class UserConfig(Base):
    """用户配置表"""
    __tablename__ = "user_configs"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False)
    
    # 工作流配置（默认值在创建时从配置读取）
    current_workflow = Column(String(20), nullable=True)
    prompt = Column(Text, nullable=True)
    lora_prompt = Column(String(255), nullable=True)
    strength = Column(Float, nullable=True, default=1)
    count = Column(Integer, nullable=True, default=1)
    images_per_row = Column(Integer, default=4)
    current_session_id = Column(String(100), nullable=True)  # 当前选中的会话ID
    ungrouped_collapsed = Column(Boolean, nullable=False, default=False, server_default=false())
    
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)
    
    # 关系
    user = relationship("User", back_populates="config")

class ReferenceImage(Base):
    """参考图片表"""
    __tablename__ = "reference_images"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    filename = Column(String(255))
    file_path = Column(Text, nullable=False)  # 存储相对文件路径（登录用户）或 base64（游客模式）
    uploaded_at = Column(DateTime, default=datetime.now)
    is_current = Column(Boolean, default=False)  # 是否为当前参考图
    
    # 关系
    user = relationship("User", back_populates="reference_images")

AGENT_GROUP_KEY = "agent"
AGENT_GROUP_NAME = "Agent"


class ChatSessionGroup(Base):
    """用户自己的单层项目分组；系统内置分组通过 system_key 标识，删除分组只解除会话归属。"""
    __tablename__ = "chat_session_groups"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(100), nullable=False)
    system_key = Column(String(32), nullable=True)
    is_pinned = Column(Boolean, nullable=False, default=False, server_default=false())
    is_collapsed = Column(Boolean, nullable=False, default=False, server_default=false())
    created_at = Column(DateTime, nullable=False, default=datetime.now)


class ChatSession(Base):
    """聊天会话表"""
    __tablename__ = "chat_sessions"
    
    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(String(50), unique=True, nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    title = Column(String(255), default="新对话")
    is_pinned = Column(Boolean, nullable=False, default=False, index=True)
    group_id = Column(Integer, ForeignKey("chat_session_groups.id", ondelete="SET NULL"), nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.now, index=True)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, index=True)
    
    # 会话配置（独立于用户全局配置，默认值在创建时从配置读取）
    config_workflow = Column(String(20), nullable=True)
    config_prompt = Column(Text, nullable=True)
    config_lora_prompt = Column(String(255), nullable=True)
    config_strength = Column(Float, nullable=True)
    config_count = Column(Integer, nullable=True)
    config_width = Column(Integer, nullable=True)
    config_height = Column(Integer, nullable=True)
    config_use_original_size = Column(Boolean, nullable=True)
    config_images_per_row = Column(Integer, default=4)
    config_reference_image = Column(Text, nullable=True)  # base64 编码的参考图
    config_reference_image_2 = Column(Text, nullable=True)  # 第 2 张参考图
    config_reference_image_3 = Column(Text, nullable=True)  # 第 3 张参考图
    config_reference_images = Column(JSON, nullable=True)   # 有序参考图槽位（含空位）；为 NULL 时回退上面三列
    config_prompt_end = Column(Text, nullable=True)          # 历史视频字段（只读）：结束帧提示词
    config_reference_image_end = Column(Text, nullable=True)  # 视频尾帧图片
    config_is_loop = Column(Boolean, default=False, nullable=True)          # 历史视频字段（只读）：循环
    config_start_frame_count = Column(Integer, nullable=True)               # 历史视频字段（只读）：起始帧长度
    config_end_frame_count = Column(Integer, nullable=True)                 # 历史视频字段（只读）：结束帧长度
    config_frame_rate = Column(Float, nullable=True)                        # 历史视频字段（只读）：帧率
    config_frame_count = Column(Integer, nullable=True)                     # 历史视频字段（只读）：总帧数
    config_workflow_options = Column(JSON, nullable=True)                   # 元数据驱动的工作流参数
    config_prompt_preset = Column(JSON, nullable=True)                      # 输入框上方所选预设的快照
    config_prompt_preset_choices = Column(JSON, nullable=True)              # 工作流 -> 快照；null 表示手动取消
    config_motion_reference_images = Column(JSON, nullable=True)           # 有序动作参考图
    config_motion_reference_video = Column(Text, nullable=True)            # 动作视频地址，与动作参考图二选一
    config_motion_prompt = Column(JSON, nullable=True)                     # 看图分析快照，原描述独立保留
    config_input_drafts = Column(JSON, nullable=True)                      # 生图 / 生视频各自的输入栏内容

    # 关系
    user = relationship("User", back_populates="sessions")
    messages = relationship("ChatMessage", back_populates="session", cascade="all, delete-orphan")

class ChatMessage(Base):
    """聊天消息表"""
    __tablename__ = "chat_messages"
    
    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(String(50), ForeignKey("chat_sessions.session_id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    message_id = Column(String(50), unique=True, nullable=False, index=True)
    type = Column(String(10), nullable=False)  # 'user' or 'assistant'
    content = Column(Text)
    
    # 生成参数（仅 user 类型消息有值）
    workflow = Column(String(20))
    strength = Column(Float)
    count = Column(Integer)
    lora_prompt = Column(String(255))
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)
    use_original_size = Column(Boolean, nullable=True)
    reference_image = Column(Text, nullable=True)
    reference_image_2 = Column(Text, nullable=True)  # 第 2 张参考图
    reference_image_3 = Column(Text, nullable=True)  # 第 3 张参考图
    reference_images = Column(JSON, nullable=True)   # 有序参考图槽位（含空位）；为 NULL 时回退上面三列
    reference_image_end = Column(Text, nullable=True)
    prompt_end = Column(Text, nullable=True)          # 历史视频字段（只读）：结束帧提示词
    frame_rate = Column(Float, nullable=True)          # 历史视频字段（只读）：帧率
    start_frame_count = Column(Integer, nullable=True)  # 历史视频字段（只读）：起始帧长度
    end_frame_count = Column(Integer, nullable=True)    # 历史视频字段（只读）：结束帧长度
    frame_count = Column(Integer, nullable=True)        # 历史视频字段（只读）：总帧数
    workflow_options = Column(JSON, nullable=True)      # 元数据驱动的工作流参数
    prompt_preset = Column(JSON, nullable=True)         # 所选预设快照；content 只存用户描述
    motion_reference_images = Column(JSON, nullable=True)  # 与本轮生成绑定的动作顺序
    motion_reference_video = Column(Text, nullable=True)   # 本轮的动作视频地址，与动作参考图二选一
    motion_prompt = Column(JSON, nullable=True)
    
    created_at = Column(DateTime, default=datetime.now, index=True)
    
    # 关系
    session = relationship("ChatSession", back_populates="messages")
    user = relationship("User", back_populates="messages")
    images = relationship("GeneratedImage", back_populates="message", cascade="all, delete-orphan")

class GeneratedImage(Base):
    """生成的图片表"""
    __tablename__ = "generated_images"
    __table_args__ = (
        UniqueConstraint('message_id', 'image_index', name='uq_generated_images_message_index'),
    )
    
    id = Column(Integer, primary_key=True, index=True)
    message_id = Column(String(50), ForeignKey("chat_messages.message_id", ondelete="CASCADE"), nullable=False)
    image_index = Column(Integer)  # 图片在消息中的索引
    file_path = Column(Text, nullable=False)  # 存储相对文件路径（登录用户）或 base64（游客模式）
    seed = Column(BigInteger, nullable=True)  # 生成该结果所用的种子；不支持种子的工作流、旧结果和编辑结果为空
    created_at = Column(DateTime, default=datetime.now)
    
    # 关系
    message = relationship("ChatMessage", back_populates="images")


class AgentAccessToken(Base):
    """Agent 个人访问令牌：只存 sha256，可过期、可吊销"""
    __tablename__ = "agent_access_tokens"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(100), nullable=False)
    token_prefix = Column(String(16), nullable=False)  # 便于辨认，不足以复原令牌
    token_hash = Column(String(64), unique=True, nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.now, nullable=False)
    last_used_at = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=True)
    revoked_at = Column(DateTime, nullable=True)


class ReviewGate(Base):
    """Agent 审核关卡：agent 提出问题，用户在会话里选用结果后提交"""
    __tablename__ = "review_gates"

    id = Column(Integer, primary_key=True, index=True)
    gate_id = Column(String(40), unique=True, nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    # 会话删除时数据库级联删除关卡；会话模型不声明这层关系
    session_id = Column(String(50), ForeignKey("chat_sessions.session_id", ondelete="CASCADE"), nullable=False, index=True)
    job = Column(String(80), nullable=True)
    step = Column(String(80), nullable=True)
    question = Column(Text, nullable=False)
    min_picks = Column(Integer, nullable=False, default=1)
    max_picks = Column(Integer, nullable=False, default=1)  # 0 表示只需确认，不选结果
    rounds = Column(JSON, nullable=True)  # agent 建议查看的助手消息 ID
    status = Column(String(16), nullable=False, default="open", index=True)  # open / submitted / cancelled
    decision = Column(String(16), nullable=True)  # approve / redo
    picks = Column(JSON, nullable=True)  # [{url, message_id, image_index, seed}]
    note = Column(Text, nullable=True)
    cancel_reason = Column(String(200), nullable=True)
    created_at = Column(DateTime, default=datetime.now, nullable=False)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=False)
    submitted_at = Column(DateTime, nullable=True)


class Live2DProject(Base):
    """Live2D Studio 工程：角色数据和动作存 JSON，贴图按内容命名放在 uploads/live2d/{用户}/{工程}/"""
    __tablename__ = "live2d_projects"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(String(40), unique=True, nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(80), nullable=False)
    revision = Column(Integer, nullable=False, default=1)  # 每次保存加 1，用来发现两处同时修改
    part_count = Column(Integer, nullable=False, default=0)
    document = Column(JSON, nullable=False)  # {character, actions, active}
    original = Column(JSON, nullable=False)  # 导入时的样子，“恢复原样”用
    source_file = Column(String(120), nullable=True)  # 工程目录里的原图
    thumbnail = Column(String(120), nullable=True)  # 工程目录里的缩略图
    # 从聊天结果新建时记下来源，导出时可以回填；来源删了工程照常可用
    source_session_id = Column(String(50), nullable=True)
    source_message_id = Column(String(50), nullable=True)
    created_at = Column(DateTime, default=datetime.now, nullable=False)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=False, index=True)


class Live2DViewSet(Base):
    """一个多朝向工程只有一张工程卡。正面是主记录，两套素材分别使用已有的工程存储和任务接口。"""
    __tablename__ = "live2d_view_sets"

    front_id = Column(String(40), ForeignKey("live2d_projects.project_id", ondelete="CASCADE"), primary_key=True)
    side_id = Column(String(40), ForeignKey("live2d_projects.project_id", ondelete="CASCADE"), unique=True, nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    default_view = Column(String(8), nullable=False, default="front")
    height = Column(Integer, nullable=True)  # 游戏中比例为 1 的角色身高，空值按正面自动测量


class Live2DJob(Base):
    """从图片做成 Live2D 工程的任务，以及重画单个部件的任务。重活由主机上的制作服务领走（tools/live2d_worker）"""
    __tablename__ = "live2d_jobs"

    id = Column(Integer, primary_key=True, index=True)
    job_id = Column(String(40), unique=True, nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    kind = Column(String(16), nullable=False, default="create")  # create / redraw
    name = Column(String(80), nullable=False)
    # planning 正在列清单 / review 等用户 / queued 等制作服务 / running 正在做 / done / failed
    status = Column(String(16), nullable=False, default="planning", index=True)
    stage = Column(String(16), nullable=False, default="plan")  # plan / split / build / redraw
    project_id = Column(String(40), nullable=True, index=True)  # 做好的工程，或要重画部件的工程
    source_file = Column(String(120), nullable=False)  # 任务目录里的原图
    source_session_id = Column(String(50), nullable=True)
    source_message_id = Column(String(50), nullable=True)
    plan = Column(JSON, nullable=True)  # 清单，见 server/live2d/planner.py
    options = Column(JSON, nullable=True)  # 拆层方式、由谁制作、余额上限、这次只画哪几张
    layers = Column(JSON, nullable=True)  # 拆好的图层和补画图
    progress = Column(JSON, nullable=True)  # {text, percent, notes, usage}
    report = Column(JSON, nullable=True)  # 做完后的自动检查
    error = Column(Text, nullable=True)
    stop_requested = Column(Boolean, nullable=False, default=False)
    worker = Column(String(80), nullable=True)
    heartbeat_at = Column(DateTime, nullable=True)
    started_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.now, nullable=False)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=False, index=True)


class StyleProject(Base):
    """风格迁移工程：参考组（旧画风 → 新画风的样例）和设置存 JSON；目标和候选各一张表。
    文件在 uploads/style/{用户}/{工程}/，见 server/style/store.py"""
    __tablename__ = "style_projects"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(String(40), unique=True, nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(80), nullable=False)
    revision = Column(Integer, nullable=False, default=1)  # 参考组和设置每改一次加 1
    settings = Column(JSON, nullable=False, default=dict)  # {count, scale}
    groups = Column(JSON, nullable=False, default=list)  # [{id, name, notes, examples: [...]}]
    created_at = Column(DateTime, default=datetime.now, nullable=False)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=False, index=True)


class StyleTarget(Base):
    """要换画风的一张图。name 是上传时的相对路径，导出时原样使用"""
    __tablename__ = "style_targets"
    __table_args__ = (UniqueConstraint("project_id", "name", name="uq_style_target_name"),)

    id = Column(Integer, primary_key=True, index=True)
    target_id = Column(String(40), unique=True, nullable=False, index=True)
    project_id = Column(String(40), ForeignKey("style_projects.project_id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(255), nullable=False)
    source_file = Column(String(160), nullable=False)  # 工程目录里的原图
    thumbnail = Column(String(160), nullable=True)
    lines_file = Column(String(160), nullable=True)  # 旧线图层，「叠旧线」用
    width = Column(Integer, nullable=False)
    height = Column(Integer, nullable=False)
    has_alpha = Column(Boolean, nullable=False, default=True)
    group_id = Column(String(40), nullable=True)  # 用哪个参考组
    picked_id = Column(String(40), nullable=True)  # 人工选的候选；空表示用自动挑的
    manual_file = Column(String(160), nullable=True)  # 用户传的手修版
    position = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, default=datetime.now, nullable=False)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=False)


class StyleCandidate(Base):
    """一张目标的一个候选结果，同时也是排队项：后端进程里的 server/style/runner.py 按 id 顺序做"""
    __tablename__ = "style_candidates"

    id = Column(Integer, primary_key=True, index=True)
    candidate_id = Column(String(40), unique=True, nullable=False, index=True)
    target_id = Column(String(40), ForeignKey("style_targets.target_id", ondelete="CASCADE"), nullable=False, index=True)
    project_id = Column(String(40), ForeignKey("style_projects.project_id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    # queued 排队 / running 正在转 / done / failed / cancelled
    status = Column(String(16), nullable=False, default="queued", index=True)
    file = Column(String(160), nullable=True)
    thumbnail = Column(String(160), nullable=True)
    metrics = Column(JSON, nullable=True)
    flags = Column(JSON, nullable=True)  # [{code, text}]
    request = Column(JSON, nullable=True)  # 倍数、参考组、用了哪些样例、提示词版本
    error = Column(Text, nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    retry_at = Column(DateTime, nullable=True)  # 出错后最早什么时候再试
    created_at = Column(DateTime, default=datetime.now, nullable=False)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
