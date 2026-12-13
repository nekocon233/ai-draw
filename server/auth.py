"""
用户认证和授权
"""
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Optional
from jose import JWTError, jwt
from passlib.context import CryptContext
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.orm import Session
from server.agent_bridge.tokens import PAT_PREFIX, user_for_access_token
from server.database import get_db
from server.models import BrowserSession, User
from utils.config_loader import get_auth_config

# 密码加密上下文
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# 从配置加载 JWT 设置
auth_config = get_auth_config()
SECRET_KEY = auth_config.jwt_secret_key
ALGORITHM = auth_config.jwt_algorithm
ACCESS_TOKEN_EXPIRE_MINUTES = auth_config.jwt_access_token_expire_minutes

# HTTP Bearer Token 验证
security = HTTPBearer(auto_error=False)

def hash_password(password: str) -> str:
    """哈希密码"""
    return pwd_context.hash(password)

def verify_password(plain_password: str, hashed_password: str) -> bool:
    """验证密码"""
    return pwd_context.verify(plain_password, hashed_password)

def create_access_token(
    data: dict, expires_delta: Optional[timedelta] = None, *, expires_at: Optional[datetime] = None,
) -> str:
    """创建 JWT Token"""
    to_encode = data.copy()
    expire = expires_at or datetime.utcnow() + (expires_delta or timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES))
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


def decode_access_token(token: str) -> Optional[dict]:
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM], options={"require_exp": True})
    except JWTError:
        return None
    return payload if payload.get("sub") else None


def legacy_browser_session_id(token: str) -> str:
    return sha256(token.encode()).hexdigest()[:32]


def get_user_from_token(token: str, db: Session) -> Optional[User]:
    """验证 JWT 或 Agent 访问令牌，返回仍处于启用状态的用户。"""
    if token.startswith(PAT_PREFIX):
        return user_for_access_token(db, token)
    payload = decode_access_token(token)
    if payload is None:
        return None
    users = db.query(User).filter(User.username == payload["sub"], User.is_active.is_(True))
    if "sid" in payload:
        users = users.join(BrowserSession, BrowserSession.user_id == User.id).filter(
            BrowserSession.id == payload["sid"],
            BrowserSession.revoked_at.is_(None),
            BrowserSession.expires_at > datetime.utcnow(),
        )
    else:
        revoked = db.query(BrowserSession.id).filter(
            BrowserSession.id == legacy_browser_session_id(token), BrowserSession.revoked_at.is_not(None),
        ).exists()
        users = users.filter(~revoked)
    return users.first()

def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    db: Session = Depends(get_db)
) -> User:
    """
    从 JWT Token 获取当前用户
    用于 FastAPI 依赖注入
    """
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="无效的认证凭据",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None:
        raise credentials_exception
    token = credentials.credentials
    
    user = get_user_from_token(token, db)
    if user is None:
        raise credentials_exception
    
    return user

def get_current_user_optional(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(HTTPBearer(auto_error=False)),
    db: Session = Depends(get_db)
) -> Optional[User]:
    """
    获取当前用户（可选）
    游客模式下返回 None，而不是抛出异常
    """
    if not credentials:
        return None
    
    return get_user_from_token(credentials.credentials, db)

def can_use_agy_image(user_id: Optional[int]) -> bool:
    from utils.config_loader import get_config

    return user_id is not None and user_id == get_config().agy_image.owner_id


def authenticate_user(db: Session, username: str, password: str) -> Optional[User]:
    """验证用户名和密码"""
    user = db.query(User).filter(User.username == username).first()
    if not user:
        return None
    if not verify_password(password, user.password_hash):
        return None
    return user
