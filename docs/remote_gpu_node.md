# 局域网 RTX 4090 通用算力节点与多卡调度

本文档说明局域网主机 `nekocon-4090`（`nekocon-9950x3d.lan` / `192.168.100.236`，Windows 11 + RTX 4090 24 GB）作为通用 GPU 算力节点接入 `ai-draw` 的架构、日常运维、模型同步及跨应用租约用法。

## 架构概览

- **本机节点（`local`）**：RTX 5070 Ti 16 GB，7×24 常驻主节点与兜底节点，负责全部工作流及 `InvSR` 放大。
- **远端节点（`lan-4090`）**：RTX 4090 24 GB，原生 Windows Python 3.12 运行与本机同版本（commit `b0f4b7b2`）的无插件 ComfyUI，配合独立轻量代理 `gpu-broker` 协同共享显存。
- **多卡协同策略**：
  - **并发任务池**：`ai-draw` 后端按当前可调度 GPU 节点数动态开放 ComfyUI 并发槽位（双卡就绪时为 2，4090 离线/避让/暂停时自动降为 1）；同一会话内仍互斥，不同会话或网页 + `aidraw` CLI 可同时在两张卡上执行；云端 API 工作流（`gpt_image` / `agy_image`）不占 GPU 卡槽。
  - **同批多图拆卡**：Qwen-Image-2.1 一次请求多张图（`count > 1`）时，预先分配好全部索引的种子（保持固定种子 `seed + index` 语义），按空闲卡并行生成，最终落库仍严格按逻辑索引排序。
  - **自动避让与故障回退**：调度前通过 `gpu-broker` 实时判定 4090 是否在线、手动启用、无外部租约、无游戏运行、无外部高 GPU 负载，且可支配显存（`总显存 - 外部进程占用`，已将 ComfyUI 自持缓存显存计入可复用空间）满足工作流门槛（生图 12 GB、MiniMax H3 视频 18 GB、放大 4 GB）。若 4090 在执行中意外断连或 CUDA OOM，自动冷却 30 秒并无缝重派给本机 5070 Ti。

## 4090 端目录与服务

| 路径 / 任务 | 说明 |
| --- | --- |
| `D:\ComfyUI-aidraw\ComfyUI` | 原生 ComfyUI（commit `b0f4b7b2`，监听 `0.0.0.0:8188`，无第三方插件） |
| `D:\ComfyUI-aidraw\.venv` | 独立 Python 3.12 + PyTorch 2.9.0+cu128 虚拟环境 |
| `D:\ComfyUI-aidraw\models` | 共享模型库（经 `extra_model_paths.yaml` 挂载，也可供其他本地工具复用） |
| `D:\ComfyUI-aidraw\launch_comfyui.pyw` | 无窗口后台启动器（日志写入 `D:\ComfyUI-aidraw\logs\comfyui.log`） |
| `D:\GPU-Broker\broker.py` | 通用 GPU 协调代理（零第三方依赖，监听 `0.0.0.0:18189`，源码位于 `tools/gpu_broker/broker.py`） |
| `D:\GPU-Broker\config.json` | 代理配置（含 Bearer Token、空闲自动清显存时间 `180s`、高负载阈值 `35%`） |
| 计划任务 `AI-Draw-GPU-Broker` / `AI-Draw-ComfyUI` | 用户登录时后台自动拉起，无弹窗 |

### 防火墙规则

4090 上的 Windows 防火墙仅向局域网放行，不暴露公网：
- `AI-Draw-ComfyUI-8188`：TCP `8188`，仅允许 `192.168.100.0/24`
- `AI-Draw-GPU-Broker-18189`：TCP `18189`，仅允许 `192.168.100.0/24`
- `AI-Draw-Model-Sync-18190`：TCP `18190`，仅允许本机 `192.168.100.195`（仅同步脚本运行时短暂监听）

## 跨应用共享 4090（`gpu-broker` 租约 API 与 CLI）

当你要在 4090 上运行 **LoRA 训练（`ai-toolkit`）**、**开源大模型（如 `qwen4-35b` / Ollama / llama.cpp）**、**TTS / Whisper** 或其他占显存任务时，可通过 `scripts/gpu4090.py` 或直接调用 `gpu-broker` HTTP API 申请租约：

- 申请租约时默认 `preempt_comfyui: true`：只要 ComfyUI 当前无运行中队列，代理会立刻调用 `POST /free` 卸载 ComfyUI 驻留的模型权重，把完整 24 GB 显存让出；
- 持有租约期间，`ai-draw` 会自动识别租约并把新任务全部路由到本机 5070 Ti；
- 租约带 TTL（默认 300 秒）与心跳续约，即便调用进程异常崩溃也不会永久锁卡；
- ComfyUI 平时连续空闲超过 3 分钟后，`gpu-broker` 也会自动释放其缓存显存，避免长期占卡影响打游戏或启动其他本地服务。

### 常用 CLI 命令（本机 Linux）

```bash
# 查看 4090 实时显存、外部占用、游戏检测与租约状态
python3 scripts/gpu4090.py status

# 一键释放 4090 上 ComfyUI 缓存的显存
python3 scripts/gpu4090.py free

# 手动暂停 / 恢复 4090 调度（等同于网页左下角开关）
python3 scripts/gpu4090.py pause --free
python3 scripts/gpu4090.py resume

# 持租约运行外部命令（自动清显存、自动续约、结束自动归还）
python3 scripts/gpu4090.py with-lease --owner qwen4-35b --purpose "serve LLM" -- <your-command>

# 或手动申请/释放长租约
python3 scripts/gpu4090.py lease --owner ai-toolkit --purpose "train LoRA" --ttl 3600
python3 scripts/gpu4090.py release <lease_id>
```

### HTTP API 摘要（`http://192.168.100.236:18189`）

| 接口 | 鉴权 | 说明 |
| --- | --- | --- |
| `GET /health` | 无 | 存活检查 |
| `GET /status` | 无 | 全局 NVSMI 显存/利用率/温度、ComfyUI 显存拆分、游戏检测、租约列表 |
| `POST /leases` | Bearer Token | 申请租约：`{"owner","purpose","ttl_seconds","preempt_comfyui","wait_idle_seconds"}` |
| `POST /leases/{id}/heartbeat` | Bearer Token | 续约：`{"ttl_seconds"}` |
| `DELETE /leases/{id}` | Bearer Token | 释放租约 |
| `POST /comfyui/free` | Bearer Token | 立即触发 ComfyUI `/free` 卸载显存缓存 |
| `POST /pause` | Bearer Token | 代理级暂停/恢复：`{"paused":true,"free_comfyui":true}` |

## 模型增量同步

后续本机新增或更新 Qwen LoRA、或更新核心模型权重后，运行一条命令即可幂等增量同步到 4090（自动跳过已一致文件，支持 `.part` 断点续传，千兆内网约 100 MB/s）：

```bash
# 仅同步活跃 Qwen LoRA（通常 1–3 秒）
python3 scripts/sync_comfyui_models_to_4090.py --loras-only

# 核对并同步全部活跃核心模型（Qwen 2.1 + LoRA + MiniMax H3 + SAM3 + 常规放大）
python3 scripts/sync_comfyui_models_to_4090.py
```

## `ai-draw` 网页端与接口

- **侧边栏左下角 GPU 节点控件**（仅配置多节点时显示）：查看两张卡实时状态、可支配显存、外部占用与避让原因，支持一键暂停/恢复 4090 与手动释放显存缓存。
- **多会话并发追踪**：在会话 A 运行视频或批量生图时，可切到会话 B 立即提交新任务；侧边栏正在运行的会话显示「生成中」标记，断线重连自动恢复所有进行中的会话。
- **后端配置**：通过 `.env` 的 `COMFYUI_EXTRA_NODES`（JSON 数组）声明扩展节点；留空即退回单节点模式。开关持久化保存在 `uploads/.system/comfyui_nodes.json`（随 `uploads-data` 卷保留）。
