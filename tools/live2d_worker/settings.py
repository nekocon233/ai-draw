"""制作服务的配置。都有默认值，需要改时在 systemd 单元里写环境变量，见 install.sh。"""
import os
import socket
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]


def _path(name: str, default) -> Path:
    return Path(os.environ.get(name) or default)


API = (os.environ.get("LIVE2D_API") or "").rstrip("/")  # 空着就用 aidraw 命令行保存的地址
NAME = os.environ.get("LIVE2D_WORKER") or socket.gethostname()
UNIT = os.environ.get("LIVE2D_UNIT") or ""  # 由 systemd 启动时是单元名，AI 进程会跟着它一起停

# 任务目录、依赖和参考成品都在仓库外面：部署会打包整个仓库，AI 也只该看到这里面开放给它的几样
DATA = _path("LIVE2D_DATA", "/opt/live2d-worker")
JOBS = DATA / "jobs"
EXAMPLE = DATA / "example"
PYTHON = DATA / "venv"
NODE_MODULES = DATA / "node_modules"
CHROME = DATA / "chrome/chrome-headless-shell"
KEEP_DAYS = 30  # 和后端留做好的任务一样久（server/live2d/jobs.py 的 DONE_DAYS），这段时间里都能让 AI 接着改

COMFYUI = (os.environ.get("COMFYUI_URL") or "http://127.0.0.1:8188").rstrip("/")
COMFYUI_OUTPUT = _path("COMFYUI_OUTPUT", "/opt/comfyui/storage-user/output")
AIDRAW = os.environ.get("LIVE2D_AIDRAW") or "aidraw"

CODEX = DATA / "codex-cli/bin/codex.js"
CODEX_HOME = DATA / "codex"  # 只把登录文件链接过来，会话和设置都和用户自己的分开
CODEX_MODEL = os.environ.get("LIVE2D_CODEX_MODEL") or "gpt-6.3-astra"
CODEX_EFFORT = os.environ.get("LIVE2D_CODEX_EFFORT") or "max"  # 用户没选时用这一档
CODEX_EFFORTS = ("max", "xhigh", "high")
AGY = _path("LIVE2D_AGY", DATA / "agy")
AGY_HOME = _path("LIVE2D_AGY_HOME", Path.home() / ".gemini")
AGY_MODEL = os.environ.get("LIVE2D_AGY_MODEL") or "gemini-4-neon-xhigh"
AGY_MODELS = {"neon": AGY_MODEL, "opus": "claude-opus-5-5-high"}  # 任务选项 model 能选的；Claude 的额度和 Gemini 分开算
AGY_MINUTES = 150

ENGINE = REPO / "frontend/src/features/live2d/engine/engine.js"
FORMAT = REPO / "docs/live2d_format.md"
SCHEMA = REPO / "server/live2d/schema.py"
