# ai-draw

> 面向 AI 图像、视频生成与素材处理的浏览器工作台。

![ai-draw 界面预览](frontend/public/example.png)

ai-draw 采用 FastAPI + React 前后端分离架构。生成任务分发到 ComfyUI、GPT Image（经 Codex 订阅反代）和 Antigravity；提示词扩写、标题总结和看图分析都经 Codex 反代调用 `gpt-6-astra`。用户、会话、消息、配置和媒体记录持久化到 PostgreSQL，任务状态和结果通过 WebSocket 推送到前端。

除了聊天式的图片和视频生成，ai-draw 还有三块功能：
- Live2D Studio：把角色图做成会动的角色。
- 风格迁移：按样例批量换画风。
- Agent 接口：让命令行 agent 用用户自己的账号出图，并在网页里请用户挑选。

## 主要功能

### 对话式生成

- 图片：
  - Qwen-Image-2.1：文生图和参考图编辑，最多 3 张参考图，可叠 LoRA。
  - GPT Image：多图编辑，最多 16 张参考图。
  - 每次出 1–16 张，每张结果都能单独删除。
- 视频：MiniMax H3 首尾帧、动作参考和整体换人。动作参考用 1–8 张有序姿势图，或一段不超过 5 秒的动作视频，生成前会自动看图分析动作。默认无声，可以在生成设置里开启原生音频。
- 提示词：
  - 加号菜单选预设。图片预设有参考姿势、参考图成品化、仅参考姿势构图；视频预设有自然动作、首尾帧过渡、固定镜头动作、参考镜头动作。
  - 输入 `@图片1` 引用参考图。
  - 「扩写助手」只扩写文字，草稿按会话保存。
- 种子：每张结果记下实际用的种子，可以一键复用，也可以固定种子。
- 会话：
  - 项目分组（桌面端可拖动归组）、置顶、标题总结。
  - 轮次导航、历史分页、改提示词后重新生成、删除轮次。
- 停止生成时保留已经出来的结果；连续提交相同内容时，新结果追加到上一轮。生图和生视频各自保留输入，来回切换不会互相覆盖。
- 跟随系统的深浅色主题，适配手机布局。

### 素材处理

- 图片背景移除、2x/4x 放大和批量放大。
- 视频抽帧、帧范围与帧率控制、逐帧编辑、背景处理和颜色替换。
- 导出原始帧 ZIP、精灵图、GIF 和 APNG。

### Live2D Studio

把一张角色图做成会动的角色：原画像素直接当贴图，部件沿墨线剪开，放在三角网格上变形，头发和衣服由弹簧带动。做好后可以调整部件、参数和动作，并导出 PNG、PSD、网页包、MP4、GIF、APNG 和精灵图。

- 入口：侧栏的「Live2D Studio」，或结果图上的「Live2D」。
- 「从图片新建」由 AI 列清单、拆层和制作，需要在主机上运行制作服务（`tools/live2d_worker/`），而且只对制作服务登录的那个账号开放。
- 不是官方 Live2D，不产出 `.moc3`。
- 详见 [Live2D Studio](docs/live2d_studio.md) 和 [工程数据格式](docs/live2d_format.md)。

### 风格迁移

给一组「旧画风 → 新画风」的样例，把一批图（比如 Spine 拆好的碎图）换成新画风，形状和位置不变，导出同名、同尺寸的透明 PNG。

- 只用 GPT Image。任务在后端排队，关掉网页也会接着转，转完会提醒。
- 每张出 1–4 张候选并自动挑一张。可以对比审核、上传手修版，最后在浏览器里打包 ZIP，附 `report.csv`。
- 所有登录账号都能用，不限次数；开跑前会显示要调用多少次、大概要多久。
- 详见 [风格迁移](docs/style_transfer.md)。

### Agent 接口

命令行 `aidraw` 和共用技能 `skills/aidraw` 让 Claude Code、OpenCode、Codex 用个人访问令牌驱动 ai-draw：生成、把处理好的素材发进会话，并在网页里开审核关卡请用户选用。

- 结果一出来就开关卡，用户挑完后自动交付进项目。
- 会话里只放生成结果、用户的编辑和处理好的素材（说明在同一条帖子里）。
- 交付后留一个可选关卡：用户可以直接通过，也可以在「编辑帧」或「编辑」里自己改，选用编辑结果后由 agent 接着交付。
- 循环动画只给首帧，由 MiniMax H3 生成视频，再转成对齐好的精灵图。
- 抠图只用背景处理算法：13 种各抠一次，由 agent 对比后挑选。
- [OpenChamber 扩展](integrations/openchamber/README.md) 可以在 OpenChamber 的对话旁直接挑关卡。
- 详见 [Agent 接口与审核关卡](docs/agent_bridge.md)。

### 账号

- 注册需要邀请码。浏览器登录 30 天有效，最后 7 天自动续期，也可以主动退出。
- Agent 用个人访问令牌（`aidp_` 开头，默认 90 天有效，可吊销），令牌只能在后端容器里签发。
- 用户配置、会话和创作记录都会持久化。

## 生成工作流

可选工作流来自 `configs/app_config.yaml` 的 `workflow_defaults.workflow_metadata`，前端通过 `/api/service/workflows` 动态加载。

| ID | 生成方式 | 后端 | 输入 | 输出 |
|---|---|---|---|---|
| `qwen_image_21_t2i` | Qwen-Image-2.1 | ComfyUI / Qwen-Image-2.1 | 文本，可选 LoRA | RGBA PNG，1–16 张 |
| `qwen_image_21_i2i` | Qwen-Image-2.1 | ComfyUI / Qwen-Image-2.1 | 文本、1–3 张参考图，可选 LoRA | RGBA PNG，1–16 张 |
| `gpt_image` | GPT Image | OpenAI 兼容 API（Codex 订阅反代） | 文本，可选 1–16 张参考图 | 图片，1–16 张 |
| `agy_image` | Antigravity · 订阅生图 | 官方 Antigravity CLI（ACP） | 文本，可选 1–3 张参考图 | 图片，1 张 |
| `minimax_h3` | MiniMax H3 · 首尾帧 | ComfyUI / MiniMax H3 | 文本，可选首尾关键帧 | 视频（默认无声，可选音频） |
| `minimax_h3_ref` | MiniMax H3 · 动作参考 | ComfyUI / MiniMax H3 Ref2VA | 角色图 + 1–8 张有序姿势图或一段动作视频 | 视频（默认无声，可选音频） |
| `minimax_h3_face` | MiniMax H3 · 换人 | ComfyUI / MiniMax H3 Ref2VA + SAM3 | 主体图 + 1–8 张有序参考图或一段动作视频（参考视频先经 SAM3 蒙版） | 视频（默认无声，可选音频） |

- Qwen-Image-2.1 的两条执行工作流共用一个生成方式，按有没有参考图自动切换。可选 LoRA 有 Ameniwa、Sen、Daikei、CZN 和 Darkest Dungeon，在 `lora_models` 里登记。官方模型、ComfyUI 依赖和 AI Toolkit LoRA 训练见 [Qwen-Image-2.1 接入说明](docs/qwen_image_21.md)。
- Qwen 和 H3 可以固定种子，留空为随机；固定种子时第 n 张用种子 + n − 1。
- `agy_image` 只对 `AGY_IMAGE_OWNER_ID` 指定的账号可见。启用和登录见 [Antigravity 订阅生图](docs/antigravity_image.md)。
- 动作参考视频的用法、模型安装和数据迁移见 [MiniMax H3 动作参考](docs/minimax_h3_reference.md)。
- `image_upscale` 和 `image_upscale_invsr` 是内部放大工作流，不会出现在生成方式选择器中。
- Z-Image、Wan 等旧生成方式已经退役，历史结果继续保留；已停用方式的记录要换一个可用的方式重新生成。资源清理与历史图片迁移记录见 [工作流清理说明](docs/workflow_retirement.md)。

## 技术栈

### 后端

- Python 3.10、FastAPI、Uvicorn
- SQLAlchemy 2.0、PostgreSQL 15
- Pydantic v2、pydantic-settings
- JWT（python-jose）、个人访问令牌、WebSocket
- Pillow、OpenCV、ffmpeg
- rembg、InSPyReNet、BiRefNet、PyTorch

### 生成与模型

- ComfyUI：Qwen-Image-2.1、MiniMax H3、SAM3、放大工作流
- CLIProxyAPI：Codex 订阅反代，提供 GPT Image 和 `gpt-6-astra`
- Antigravity CLI：通过 ACP 运行订阅生图

### 前端

- React 19、TypeScript 5.9
- Zustand 5、Ant Design 6
- Axios、Vite 7

### 部署

- Docker 多阶段构建：Node 22 构建前端，Python 3.10 运行后端
- Docker Compose：FastAPI、PostgreSQL、Caddy，另有可选 profile `codex-proxy`（CLIProxyAPI）和 `agy-image`（Antigravity 运行器）
- SSH Docker Engine：`ssh://nekocon-server`（本机开发时该别名在 `~/.ssh/config` 指向 `127.0.0.1`）

### 主机工具

- `aidraw` 命令行和共用技能（主机 Python 3.12）
- Live2D 制作服务（systemd，调用 Codex 或 agy）
- OpenChamber 扩展（Bun）

## 架构概览

```text
浏览器 / aidraw 命令行 / OpenChamber 扩展
  |-- REST /api/* ------> Caddy ------> FastAPI 路由（JWT 或个人访问令牌）
  |-- WebSocket /ws ----> Caddy ------> WebSocket 管理器（按用户投递）
  `-- /uploads/* -------> Caddy ------> uploads 卷（静态文件）

FastAPI 进程
  |-- 生成：GenerationCoordinator -> TaskManager（全站一个生成槽）
  |     `-- WorkflowCatalog -> ProviderRegistry
  |           |-- ComfyUI：Qwen-Image-2.1、MiniMax H3、放大
  |           |-- GPT Image：Codex 订阅反代（cli-proxy-api）
  |           `-- Antigravity：agy-image 运行器（ACP）
  |-- 风格迁移队列：server/style/runner.py（GPT Image，最多同时 2 个调用）
  |-- 文字与看图：Codex 反代 gpt-6-astra
  |-- 媒体处理：抽帧、背景处理、放大、导出（CPU）
  `-- PostgreSQL：用户、会话、消息、媒体记录、Live2D 与风格迁移工程

主机上的 Live2D 制作服务（tools/live2d_worker，systemd）
  `-- 用 aidraw 的令牌通过 /api/live2d/worker/* 领任务
```

`POST /api/media/generate` 会立即返回，实际生成在 FastAPI 进程内的后台任务中执行，状态和结果只推送给发起任务的用户。模块边界见 [生成链路的模块边界](docs/architecture.md)。

## 环境要求

### 部署

- Docker 和 Docker Compose
- 可用的 SSH 主机别名 `nekocon-server`
- 一台可从后端容器访问的 ComfyUI 服务，用于 ComfyUI 工作流
- Codex 订阅账号：GPT Image、提示词扩写和看图分析都经 `cli-proxy-api` 反代，需要先完成 OAuth 登录
- 启用 Antigravity 生图时，需要 Antigravity 订阅，并在 `agy-image` 运行器里完成官方登录

`docker-compose.yml` 不包含 ComfyUI、Redis 或 TLS 终止服务。生产域名的 HTTPS 由仓库外部的反向代理提供。

### 本地开发

- Python 3.10+
- Node.js 22，或满足 Vite 要求的 Node.js `^20.19.0 || >=22.12.0`
- PostgreSQL 15+
- ffmpeg 和 ffprobe
- 可访问的 ComfyUI 服务

## 配置

复制完整配置清单：

```bash
cp .env.example .env
```

配置来源：

| 内容 | 来源 |
|---|---|
| 应用、端口、数据库、认证、模型和外部 API | `.env` |
| 工作流文件映射、元数据和参数默认值 | `configs/app_config.yaml` |
| ComfyUI API 工作流 | `configs/workflows/*.json` |
| Codex 订阅反代 | `configs/cliproxy/`（登录步骤见 [说明](configs/cliproxy/README.md)） |

注意事项：

- `.env.example` 中声明的变量都必须存在，不能通过删除变量来禁用功能。
- 未启用的外部服务可将对应 API Key 留空；URL 和模型名等必填字段仍需保留有效值。
- `COMPOSE_PROFILES=codex-proxy` 会启动 Codex 订阅反代 `cli-proxy-api`，`GPT_IMAGE_BASE_URL` 和 `GPT_IMAGE_API_KEY` 指向它。订阅的 OAuth 凭据存在 `codex-proxy-auth` 卷里，不要写进 `.env`。
- `AI_PROMPT_PROVIDER=codex`、`CODEX_LLM_MODEL=gpt-6-astra` 统一控制提示词、标题、看图分析和训练标注，连接复用 `GPT_IMAGE_BASE_URL` 与 `GPT_IMAGE_API_KEY`。
- `AGY_IMAGE_OWNER_ID` 留空即关闭 Antigravity 生图。启用时还要在 `COMPOSE_PROFILES` 里加上 `agy-image`，并完成登录。
- 注册需要 `INVITE_CODE`，请为 `JWT_SECRET_KEY`、数据库密码和邀请码设置安全值。
- `COMFYUI_HOST=comfyui` 只在该主机名对后端容器可解析时有效；Compose 本身不会创建 ComfyUI 服务。
- Redis 配置目前仅为预留字段，应用没有部署或使用 Redis。
- 不要提交包含真实密钥的 `.env`。

## 部署

项目的可部署构建以 Docker 为准。在 VS Code 中运行默认构建任务 `deploy: remote`，等价命令如下：

```bash
export DOCKER_HOST=ssh://nekocon-server
docker compose down
docker volume rm --force ai-draw_frontend-dist
docker compose build
docker compose up -d
docker compose ps
```

在 Windows PowerShell 里先执行 `$env:DOCKER_HOST="ssh://nekocon-server"`，其余命令相同。

- 必须删除 `ai-draw_frontend-dist`，否则 Caddy 可能继续提供旧的前端静态文件。`docker compose build` 本身不会重启服务，也不会刷新这个卷。
- 该流程只删除前端构建卷，PostgreSQL、上传文件、Hugging Face 模型缓存和登录凭据等卷都会保留。
- 部署会重启后端：进行中的生成会丢失，风格迁移中正在转换的图会重新调用一次。部署前请先确认没有任务在跑。
- `aidraw` 命令行、技能和 Live2D 制作服务都不在镜像里，部署网页不会更新它们。改了 `tools/live2d_worker/` 后，要重新运行它的 `install.sh`。

默认访问地址：

- 线上站点：<https://aidraw.nekocon.cn/>
- Caddy HTTP：`http://127.0.0.1:14601`
- 后端 Swagger：`http://127.0.0.1:14600/docs`
- 后端 ReDoc：`http://127.0.0.1:14600/redoc`

常用运维命令：

```bash
export DOCKER_HOST=ssh://nekocon-server
docker compose ps
docker compose logs -f --tail=200
docker compose restart
```

## 本地开发

1. 创建并配置 `.env`。本机运行时，要把容器主机名（`postgres`、`comfyui`）换成本机能访问的地址。Codex 反代不对宿主机开放端口，本地要用 GPT Image 和文字分析时，`GPT_IMAGE_BASE_URL` 需要指向本机能访问的 OpenAI 兼容地址。
2. 安装后端依赖。

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

3. 安装前端依赖。

```bash
npm --prefix frontend ci
```

4. 启动后端。当前 Vite 开发代理指向 `localhost:8000`，因此本地联调需要将后端端口覆盖为 `8000`。环境变量的优先级高于 `.env`。

```bash
DB_HOST=127.0.0.1 COMFYUI_HOST=127.0.0.1 SERVER_PORT=8000 python run.py
```

5. 在另一个终端启动前端。

```bash
npm --prefix frontend run dev
```

访问 `http://localhost:5173`。直接按 `.env.example` 的 `SERVER_PORT=14600` 启动后端时，需要同步修改 `frontend/vite.config.ts` 的代理端口。

## API 概览

所有 REST 路由由 FastAPI 挂载在 `/api` 下。

### 公开接口

| 方法 | 路径 | 用途 |
|---|---|---|
| `POST` | `/api/auth/register` | 使用邀请码注册并获取 JWT |
| `POST` | `/api/auth/login` | 登录并获取 JWT |
| `GET` | `/api/service/status` | 后端和 ComfyUI 状态 |
| `GET` | `/api/service/workflows` | 可选工作流元数据 |
| `GET` | `/api/service/workflow/defaults` | 工作流默认配置 |
| `GET` | `/health` | 健康检查（经 Caddy 访问时由 Caddy 直接回复） |

### 认证接口

所有认证接口和 `/ws` 都接受浏览器登录的 JWT，也接受 agent 的个人访问令牌。

| 路径组 | 用途 |
|---|---|
| `/api/auth/refresh`、`/api/auth/logout` | 续期和退出浏览器登录 |
| `/api/media/*` | 生成、停止、上传参考图和动作视频、抽帧、背景移除、放大和导出 |
| `/api/prompt/*` | 提示词扩写、提示词预设、看图分析和动作参考分析 |
| `/api/chat/*` | 会话、分组、消息、历史、会话配置、轮次大纲和删除单张结果 |
| `/api/config/user` | 用户配置读取、保存和删除 |
| `/api/reference-image` | 用户参考图管理 |
| `/api/service/loras`、`start`、`stop`、`workflow/switch` | LoRA 列表和服务控制 |
| `/api/agent/*` | Agent 接口：自检、生成槽、任务状态、建会话、上传、发结果和审核关卡 |
| `/api/live2d/*` | Live2D 工程、导出渲染、自动制作任务和制作服务接口 |
| `/api/style/*` | 风格迁移工程、参考组、目标、开跑和停止、队列 |
| `/ws?token=<令牌>` | 生成状态与结果推送 |

错误响应目前兼容统一错误结构和 FastAPI 的 `{"detail": "..."}` 结构，前端 Axios 拦截器会处理两种格式。

## 媒体处理

媒体接口集中在 `server/api/media.py`：

- 视频元数据、帧预览、工作帧集和编辑帧保存。
- rembg、InSPyReNet、BiRefNet 和边缘模式背景处理。
- Lanczos、APISR、Real-CUGAN、Real-ESRGAN 和 InvSR 放大。
- ZIP、spritesheet、GIF、APNG 导出及导出进度查询。精灵图的 PNG 里带 `ai-draw` 导出记录（帧数、网格、帧尺寸、源视频、帧率、每帧来源），ZIP 里是 `meta.json`。
- 抽帧按原帧率逐帧解码再按帧号取样，按任意帧率取帧都不会重复或跳帧。

Docker 镜像已安装 ffmpeg。背景处理在后端容器的 CPU 上运行，用过的模型常驻内存。

模型权重在首次使用时下载：
- BiRefNet 等 Hugging Face 权重：下载到持久化的 `huggingface-cache` 卷。
- rembg 和 InSPyReNet 的权重：不在卷里，容器重建后要重新下载。

## 项目结构

```text
ai-draw/
|-- .env.example                 # 完整环境变量清单
|-- .vscode/tasks.json           # 部署、状态、日志和重启任务
|-- AGENTS.md                    # 开发约定和完整架构说明
|-- Dockerfile                   # 前后端多阶段构建
|-- docker-compose.yml           # 服务、可选 profile 和持久卷
|-- run.py                       # 后端启动入口
|-- caddy/Caddyfile              # 前端静态资源、上传文件和反向代理
|-- configs/
|   |-- app_config.yaml          # 工作流映射、元数据和默认值
|   |-- workflows/               # ComfyUI API JSON
|   |-- cliproxy/                # Codex 订阅反代
|   `-- training/                # LoRA 训练配置
|-- server/
|   |-- main.py                  # FastAPI 应用和生命周期
|   |-- ai_draw_service.py       # 应用组装和服务控制
|   |-- api/                     # REST 路由
|   |-- generation/              # 生成任务、工作流目录、provider 适配和结果保存
|   |-- agent_bridge/            # 个人访问令牌、上传和审核关卡
|   |-- live2d/                  # Live2D 工程、导出和制作任务
|   |-- style/                   # 风格迁移：图像处理、提示词和队列
|   |-- websocket/               # 按用户推送事件
|   |-- models.py                # SQLAlchemy 模型
|   `-- database.py              # 建表和幂等 DDL
|-- comfyui/                     # ComfyUI 工作流加载和 HTTP 请求
|-- utils/                       # 配置、Codex 与 GPT Image 客户端、存储和媒体处理
|-- frontend/
|   |-- src/api/                 # REST 和 WebSocket 客户端
|   |-- src/components/          # 输入框、结果、设置和编辑帧
|   |-- src/features/            # generation、sessionGroups、agent、live2d、style
|   |-- src/stores/appStore.ts   # Zustand 全局状态
|   `-- tests/                   # TypeScript 单元测试
|-- tools/
|   |-- aidraw/                  # aidraw 命令行（装在主机上）
|   |-- live2d_worker/           # Live2D 制作服务（主机 systemd）
|   `-- agy_image/               # Antigravity 运行器镜像
|-- skills/aidraw/               # Claude Code、OpenCode、Codex 共用的出图技能
|-- integrations/openchamber/    # OpenChamber 扩展：在对话旁挑审核关卡
|-- scripts/                     # 模型安装、训练数据和环境迁移脚本
|-- docs/                        # 各功能说明
`-- tests/                       # Python unittest 测试
```

## 验证

```bash
# Python 单元测试（本机已装后端依赖时）
python -B -m unittest discover -s tests -p "test_*.py"

# 或在开发机上用部署镜像跑（镜像里没有测试，挂载源码）
docker run --rm --network none -v "$PWD":/src -w /src -e PYTHONDONTWRITEBYTECODE=1 \
  ai-draw-ai-draw-backend:latest python -B -m unittest discover -s tests -p "test_*.py"

# 前端单元测试、静态检查与生产构建
npm --prefix frontend test
npm --prefix frontend run lint
npm --prefix frontend run build

# aidraw 命令行和技能脚本（主机 Python）
python3 -B -m unittest discover -s tools/aidraw/tests
python3 -B -m unittest discover -s skills/aidraw/scripts/tests

# Live2D 制作服务（用它自己的 venv，见 install.sh）
/opt/live2d-worker/venv/bin/python -B -m unittest discover -s tools/live2d_worker/tests

# OpenChamber 扩展
cd integrations/openchamber && bun run typecheck && bun test tests/
```

Docker 构建是最终的可部署构建路径，但 Dockerfile 不跑单元测试；当前仓库没有 CI、后端 lint 或后端类型检查配置。

## 添加工作流

每个可选工作流都要在 `workflow_metadata` 里声明一个已注册的 `provider`。工作流的发现、校验、生成数量上限和 provider 解析都由 `WorkflowCatalog`（`server/generation/workflows.py`）负责。

### ComfyUI 生成工作流

1. 从 ComfyUI 导出 API JSON 到 `configs/workflows/`，并在 `workflow_files` 中添加映射。
2. 在 `workflow_metadata` 中添加标签、分类、能力、`output_type`、参数和 `provider`。
3. 确认 provider 已在 `server/generation/providers.py` 注册，通用分发支持它的输入和输出。
4. 检查 `ChatInput.tsx`、`SettingsModal.tsx` 中按能力或工作流 ID 分支的行为。

### 外部 API 工作流

1. 在 `.env.example` 和 `utils/config_loader.py` 中添加完整配置。
2. 编写 provider 适配器并在注册表中登记。不要伪造 ComfyUI JSON，也不要在 coordinator 里加平台分支。
3. 添加带 `provider` 的 `workflow_metadata`，需要时同步请求字段、前端类型和特殊参数控件。

### 内部工具工作流

只添加 `workflow_files` 映射和使用它的后端逻辑，不进入生成方式选择器，例如 `image_upscale`。

## 当前运行约束

- 全站只有一个生成槽，同一时间只跑一个生成任务；任务的状态和结果只推送给发起的用户。
- 生成没有持久队列，后端重启会丢失进行中的任务。风格迁移是例外：它用数据库排队，重启后会把正在转换的任务放回队列。
- Live2D 自动制作跑在主机的制作服务里，后端重启不影响正在做的任务。
- `/uploads` 由 Caddy 直接提供，生成文件 URL 不具备逐请求授权。
- 数据库启动时使用 `create_all()` 和幂等 DDL；仓库没有 Alembic 迁移目录，修改已有列需要单独的迁移方案。

## 文档

| 文档 | 内容 |
|---|---|
| [docs/architecture.md](docs/architecture.md) | 生成链路的模块边界 |
| [docs/qwen_image_21.md](docs/qwen_image_21.md) | Qwen-Image-2.1 接入、模型文件和 LoRA 训练 |
| [docs/qwen_image_21_upstream_review.md](docs/qwen_image_21_upstream_review.md) | Qwen-Image-2.1 上游工作流与训练问题复核 |
| [docs/dark_gothic_anime.md](docs/dark_gothic_anime.md) | Darkest Dungeon 风格 LoRA 的数据与训练 |
| [docs/minimax_h3_reference.md](docs/minimax_h3_reference.md) | MiniMax H3 动作参考视频 |
| [docs/prompt_presets.md](docs/prompt_presets.md) | 提示词预设和扩写助手 |
| [docs/image_mentions.md](docs/image_mentions.md) | `@图片N` 参考图引用 |
| [docs/pose_editor.md](docs/pose_editor.md) | 姿势编辑器和浏览器扩展安装引导 |
| [docs/antigravity_image.md](docs/antigravity_image.md) | Antigravity 订阅生图的启用和登录 |
| [docs/agent_bridge.md](docs/agent_bridge.md) | Agent 接口、审核关卡和 `aidraw` 命令行 |
| [docs/live2d_studio.md](docs/live2d_studio.md) | Live2D Studio 和制作服务 |
| [docs/live2d_format.md](docs/live2d_format.md) | Live2D 工程数据格式 |
| [docs/style_transfer.md](docs/style_transfer.md) | 风格迁移 |
| [docs/workflow_retirement.md](docs/workflow_retirement.md) | 2026-09-22 工作流清理记录 |
| [configs/cliproxy/README.md](configs/cliproxy/README.md) | Codex 订阅反代的配置和登录（英文） |
| [integrations/openchamber/README.md](integrations/openchamber/README.md) | OpenChamber 扩展的安装和开发 |
| [skills/aidraw/SKILL.md](skills/aidraw/SKILL.md) | agent 用 ai-draw 出图的技能说明 |
| [DESIGN.md](DESIGN.md)、[PRODUCT.md](PRODUCT.md) | 界面设计规范和产品定位（英文） |
| [AGENTS.md](AGENTS.md) | 开发约定和完整架构说明（英文） |

## 反馈

问题和建议请提交到 [GitHub Issues](https://github.com/nekocon233/ai-draw/issues)。
