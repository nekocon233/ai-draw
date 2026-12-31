"""
数据库连接和会话管理
"""
from datetime import datetime
from sqlalchemy import create_engine, inspect as sa_inspect, text
from sqlalchemy.orm import sessionmaker, declarative_base
from contextlib import contextmanager
from utils.config_loader import get_database_config
import time

# 从配置加载数据库连接信息
db_config = get_database_config()

DATABASE_URL = f"postgresql://{db_config.user}:{db_config.password}@{db_config.host}:{db_config.port}/{db_config.name}"

# 创建数据库引擎
engine = create_engine(
    DATABASE_URL,
    pool_size=10,  # 连接池大小
    max_overflow=20,  # 最大溢出连接数
    pool_pre_ping=True,  # 连接前测试
    echo=False,  # 生产环境设为 False
    connect_args={"connect_timeout": 10}  # 连接超时
)

# 会话工厂
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# ORM 基类
Base = declarative_base()


def migrate_ungrouped_agent_sessions(conn):
    """一次性为尚无 Agent 系统分组的账号归类历史未分组 Agent 会话；不动已手动整理进项目分组的会话。"""
    inspector = sa_inspect(conn)
    tables = set(inspector.get_table_names())
    if "chat_sessions" not in tables or "chat_session_groups" not in tables:
        return
    session_cols = {col["name"] for col in inspector.get_columns("chat_sessions")}
    if not {"user_id", "session_id", "title", "group_id"}.issubset(session_cols):
        return

    match_clauses = ["s.title LIKE 'Agent%'"]
    if "review_gates" in tables:
        match_clauses.append("EXISTS (SELECT 1 FROM review_gates g WHERE g.session_id = s.session_id)")
    if "chat_messages" in tables:
        msg_cols = {col["name"] for col in inspector.get_columns("chat_messages")}
        if "workflow" in msg_cols:
            match_clauses.append(
                "EXISTS (SELECT 1 FROM chat_messages m "
                "WHERE m.session_id = s.session_id AND m.workflow IN ('agent_post', 'agent_gate'))"
            )
    agent_predicate = "(" + " OR ".join(match_clauses) + ")"

    user_rows = conn.execute(text(
        f"SELECT DISTINCT s.user_id FROM chat_sessions s "
        f"WHERE s.group_id IS NULL AND {agent_predicate} "
        f"AND NOT EXISTS ("
        f"  SELECT 1 FROM chat_session_groups g "
        f"  WHERE g.user_id = s.user_id AND g.system_key = 'agent'"
        f")"
    )).fetchall()

    now = datetime.now()
    for (user_id,) in user_rows:
        conn.execute(
            text(
                "INSERT INTO chat_session_groups (user_id, name, system_key, is_pinned, is_collapsed, created_at) "
                "VALUES (:user_id, 'Agent', 'agent', FALSE, TRUE, :created_at)"
            ),
            {"user_id": user_id, "created_at": now},
        )
        group_id = conn.execute(
            text(
                "SELECT id FROM chat_session_groups "
                "WHERE user_id = :user_id AND system_key = 'agent'"
            ),
            {"user_id": user_id},
        ).scalar_one()
        update_sql = (
            f"UPDATE chat_sessions SET group_id = :group_id"
            + (", updated_at = updated_at" if "updated_at" in session_cols else "")
            + f" WHERE user_id = :user_id AND group_id IS NULL AND session_id IN ("
            f"SELECT s.session_id FROM chat_sessions s WHERE s.user_id = :user_id AND s.group_id IS NULL AND {agent_predicate})"
        )
        conn.execute(text(update_sql), {"group_id": group_id, "user_id": user_id})


def migrate_session_groups(conn):
    """create_all 创建分组表后，为已有部署补上归属、未分组折叠状态及 Agent 系统分组。"""
    inspector = sa_inspect(conn)
    if "chat_sessions" in inspector.get_table_names():
        session_cols = {col["name"] for col in inspector.get_columns("chat_sessions")}
        if "group_id" not in session_cols:
            conn.execute(text(
                "ALTER TABLE chat_sessions ADD COLUMN group_id INTEGER "
                "REFERENCES chat_session_groups(id) ON DELETE SET NULL"
            ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_chat_sessions_group_id ON chat_sessions (group_id)"
        ))
    if "user_configs" in inspector.get_table_names():
        cfg_cols = {col["name"] for col in inspector.get_columns("user_configs")}
        if "ungrouped_collapsed" not in cfg_cols:
            conn.execute(text(
                "ALTER TABLE user_configs ADD COLUMN ungrouped_collapsed "
                "BOOLEAN NOT NULL DEFAULT FALSE"
            ))
    if "chat_session_groups" in inspector.get_table_names():
        group_cols = {col["name"] for col in inspector.get_columns("chat_session_groups")}
        if "system_key" not in group_cols:
            conn.execute(text(
                "ALTER TABLE chat_session_groups ADD COLUMN system_key VARCHAR(32)"
            ))
        conn.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_chat_session_groups_user_system_key "
            "ON chat_session_groups (user_id, system_key) WHERE system_key IS NOT NULL"
        ))
    migrate_ungrouped_agent_sessions(conn)


def init_db():
    """初始化数据库（创建所有表），支持重试"""
    max_retries = 5
    retry_delay = 2
    
    for attempt in range(max_retries):
        try:
            # 测试连接
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            
            # 创建表
            Base.metadata.create_all(bind=engine)
            # 现有部署尚未引入 Alembic，先用幂等 DDL 补齐持久化字段。
            with engine.begin() as conn:
                migrate_session_groups(conn)
                conn.execute(text(
                    "ALTER TABLE chat_sessions "
                    "ADD COLUMN IF NOT EXISTS is_pinned BOOLEAN NOT NULL DEFAULT FALSE"
                ))
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS ix_chat_sessions_is_pinned "
                    "ON chat_sessions (is_pinned)"
                ))
                conn.execute(text(
                    "ALTER TABLE chat_sessions "
                    "ADD COLUMN IF NOT EXISTS config_workflow_options JSON"
                ))
                conn.execute(text(
                    "ALTER TABLE chat_messages "
                    "ADD COLUMN IF NOT EXISTS workflow_options JSON"
                ))
                conn.execute(text(
                    "ALTER TABLE chat_sessions "
                    "ADD COLUMN IF NOT EXISTS config_prompt_preset JSON"
                ))
                conn.execute(text(
                    "ALTER TABLE chat_sessions "
                    "ADD COLUMN IF NOT EXISTS config_prompt_preset_choices JSON"
                ))
                conn.execute(text(
                    "ALTER TABLE chat_sessions "
                    "ADD COLUMN IF NOT EXISTS config_input_drafts JSON"
                ))
                conn.execute(text(
                    "ALTER TABLE chat_messages "
                    "ADD COLUMN IF NOT EXISTS prompt_preset JSON"
                ))
                # Preserve NULL for old rows: their original dimensions were never recorded.
                for table, prefix in (("chat_sessions", "config_"), ("chat_messages", "")):
                    conn.execute(text(
                        f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {prefix}motion_reference_images JSON"
                    ))
                    conn.execute(text(
                        f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {prefix}motion_prompt JSON"
                    ))
                    conn.execute(text(
                        f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {prefix}motion_reference_video TEXT"
                    ))
                    # 有序参考图槽位列表；为 NULL 的历史行回退读取 legacy 三列
                    conn.execute(text(
                        f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {prefix}reference_images JSON"
                    ))
                    for field, sql_type in (("width", "INTEGER"), ("height", "INTEGER"), ("use_original_size", "BOOLEAN")):
                        conn.execute(text(
                            f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {prefix}{field} {sql_type}"
                        ))
                # Seeds are recorded from 2026-09-30; older results keep NULL.
                conn.execute(text("ALTER TABLE generated_images ADD COLUMN IF NOT EXISTS seed BIGINT"))
                conn.execute(text(
                    "DELETE FROM generated_images older USING generated_images newer "
                    "WHERE older.message_id = newer.message_id "
                    "AND older.image_index = newer.image_index "
                    "AND older.id > newer.id"
                ))
                conn.execute(text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_generated_images_message_index "
                    "ON generated_images (message_id, image_index)"
                ))
                from server.legacy_media import migrate_retired_style_references
                migrate_retired_style_references(conn)
            print("[Database] 数据库表初始化完成")
            return
        except Exception as e:
            if attempt < max_retries - 1:
                print(f"[Database] 连接失败 (尝试 {attempt + 1}/{max_retries}): {e}")
                print(f"[Database] {retry_delay} 秒后重试...")
                time.sleep(retry_delay)
            else:
                print(f"[Database] 数据库初始化失败: {e}")
                raise

def get_db():
    """
    依赖注入：获取数据库会话
    用于 FastAPI 路由
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

@contextmanager
def get_db_session():
    """
    上下文管理器：获取数据库会话
    用于非 FastAPI 场景
    """
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
