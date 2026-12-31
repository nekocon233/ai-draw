from __future__ import annotations

import contextlib
import contextvars
import copy
import json
import os
import random
from typing import Any, Optional

from comfy_api_simplified import ComfyWorkflowWrapper

from comfyui.node_pool import ComfyUINodePool
from comfyui.structures.comfyui_request_state import ComfyUIRequestState
from utils.config_loader import get_config
from utils.thread_runner import ThreadRunner

_ctx_workflow_type: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("comfyui_workflow_type", default=None)
_ctx_task_id: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("comfyui_task_id", default=None)
_ctx_parent_runner: contextvars.ContextVar[Any] = contextvars.ContextVar("comfyui_parent_runner", default=None)


@contextlib.contextmanager
def comfyui_execution_context(*, workflow_type: Optional[str] = None, task_id: Optional[str] = None, parent_runner=None):
    """Bind per-coroutine workflow/task identity so concurrent tasks never race on shared service state."""
    tokens = []
    if workflow_type is not None:
        tokens.append((_ctx_workflow_type, _ctx_workflow_type.set(workflow_type)))
    if task_id is not None:
        tokens.append((_ctx_task_id, _ctx_task_id.set(task_id)))
    if parent_runner is not None:
        tokens.append((_ctx_parent_runner, _ctx_parent_runner.set(parent_runner)))
    try:
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)


class ComfyUIService:
    """ComfyUI 服务门面：无状态工作流模板缓存 + 可选多节点池调度。"""

    def __init__(self, request, pool: Optional[ComfyUINodePool] = None):
        self.request = request
        self.pool = pool

        self.workflow = None
        self.temp_workflow_file = None  # 保留只读/兼容字段（不再写共享临时文件）
        self._templates: dict[str, dict] = {}

        config = get_config()
        workflow_defaults = config.workflow_defaults
        self.workflow_configs = workflow_defaults.workflow_files
        self.current_workflow_type = workflow_defaults.current_workflow_type
        self.config_dir = config.paths.workflows

        self.load_workflow(self.current_workflow_type)

    def _read_template(self, workflow_type: str) -> dict:
        if workflow_type in self._templates:
            return self._templates[workflow_type]
        if workflow_type not in self.workflow_configs:
            raise ValueError(
                f"[ComfyUIService] 未知的工作流类型: {workflow_type}，可用类型: {list(self.workflow_configs.keys())}"
            )
        config_file = self.workflow_configs[workflow_type]
        workflow_path = os.path.join(self.config_dir, config_file)
        if not os.path.exists(workflow_path):
            raise FileNotFoundError(f"[ComfyUIService] 工作流配置文件不存在: {workflow_path}")

        content = None
        for encoding in ("utf-8", "gbk"):
            try:
                with open(workflow_path, "r", encoding=encoding) as file:
                    content = file.read()
                break
            except UnicodeDecodeError:
                continue
        if content is None:
            raise RuntimeError(f"无法读取工作流文件: {workflow_path}")

        parsed = json.loads(content)
        self._templates[workflow_type] = parsed
        return parsed

    def _build_workflow(self, workflow_type: Optional[str] = None) -> ComfyWorkflowWrapper:
        resolved = workflow_type or _ctx_workflow_type.get() or self.current_workflow_type
        template = self._read_template(resolved)
        if self.temp_workflow_file is None:
            self.temp_workflow_file = os.path.join(self.config_dir, self.workflow_configs[resolved])
        return ComfyWorkflowWrapper(copy.deepcopy(template))

    def load_workflow(self, workflow_type: str) -> None:
        template = self._read_template(workflow_type)
        self.workflow = ComfyWorkflowWrapper(copy.deepcopy(template))
        self.current_workflow_type = workflow_type
        self.temp_workflow_file = os.path.join(self.config_dir, self.workflow_configs[workflow_type])

    def _cleanup_temp_file(self) -> None:
        # 不再创建磁盘临时文件；仅重置标记以保持旧停启语义兼容。
        self.temp_workflow_file = None

    def switch_workflow(self, workflow_type: str) -> None:
        if workflow_type != self.current_workflow_type or self.temp_workflow_file is None:
            self.load_workflow(workflow_type)

    def get_current_workflow_type(self) -> str:
        return self.current_workflow_type

    def start_connect(self) -> None:
        ThreadRunner.instance().run_thread_async(self.request.start_connect, "[ComfyUIService] ComfyUI服务连接")

    def close_connect(self) -> None:
        print("[ComfyUIService] ComfyUI服务关闭中...")
        self.request.close_connect()
        self._cleanup_temp_file()
        print("[ComfyUIService] ComfyUI服务连接已关闭。")

    def __del__(self):
        self._cleanup_temp_file()

    async def _dispatch(
        self,
        workflow_type: str,
        call,
        *,
        required_loras: tuple[str, ...] = (),
        vram_category: Optional[str] = None,
        task_id: Optional[str] = None,
    ):
        if self.pool is None:
            return await call(self.request)
        effective_task_id = task_id or _ctx_task_id.get()
        parent_runner = _ctx_parent_runner.get()
        return await self.pool.execute(
            workflow=workflow_type,
            executor=lambda node: call(node.request),
            required_loras=required_loras,
            vram_category=vram_category,
            task_id=effective_task_id,
            parent_runner=parent_runner,
        )

    async def generate_qwen_image_21(
        self, finish_callback, prompt_text, images, loras, width=1024, height=1024,
        use_original_size=True, steps=40, reference_resolution=1024, seed=None,
        workflow_type: Optional[str] = None, task_id: Optional[str] = None,
    ):
        resolved_wf = workflow_type or _ctx_workflow_type.get() or (
            "qwen_image_21_i2i" if images else self.current_workflow_type
        )
        if resolved_wf not in ("qwen_image_21_t2i", "qwen_image_21_i2i"):
            resolved_wf = "qwen_image_21_i2i" if images else "qwen_image_21_t2i"
        chosen_seed = random.randrange(0, 2**63) if seed is None else seed
        required_loras = tuple(name for name, _ in (loras or ()))

        async def _run(req):
            workflow = self._build_workflow(resolved_wf)
            return await req.generate_qwen_image_21(
                workflow, prompt_text, images, loras, chosen_seed,
                width, height, use_original_size, steps, reference_resolution,
            )

        result = await self._dispatch(
            resolved_wf, _run, required_loras=required_loras, vram_category="image", task_id=task_id,
        )
        if not result.is_success:
            raise RuntimeError(result.error or "Qwen-Image-2.1 生成失败")
        finish_callback(result.data)

    async def get_upscale_models(self) -> list[str]:
        """返回 ComfyUI 已安装的放大模型（优先主节点）。"""
        if self.pool is not None:
            for node in (self.pool.primary, *(n for n in self.pool.nodes if n is not self.pool.primary)):
                try:
                    return await node.request.get_upscale_models()
                except Exception:
                    continue
        return await self.request.get_upscale_models()

    async def get_object_info(self, node_name: str) -> dict:
        """返回 ComfyUI 节点定义（优先主节点）。"""
        if self.pool is not None:
            for node in (self.pool.primary, *(n for n in self.pool.nodes if n is not self.pool.primary)):
                try:
                    return await node.request.get_object_info(node_name)
                except Exception:
                    continue
        return await self.request.get_object_info(node_name)

    async def interrupt(self, task=None, *, task_id: Optional[str] = None) -> None:
        """中断指定生成协程或任务 ID 对应的 ComfyUI 执行。"""
        if self.pool is not None:
            await self.pool.interrupt(task, task_id=task_id)
            return
        await self.request.interrupt(task)

    async def upscale_image(self, image_base64: str, model_name: str, scale: int, native_scale: int) -> str:
        """使用独立工作流放大图片，不切换当前生成工作流。"""
        if "image_upscale" not in self.workflow_configs:
            raise RuntimeError("未配置图片放大工作流")

        async def _run(req):
            workflow = self._build_workflow("image_upscale")
            return await req.upscale_image(workflow, image_base64, model_name, scale, native_scale)

        result = await self._dispatch("image_upscale", _run, vram_category="upscale")
        if not result.is_success or not result.data:
            raise RuntimeError(result.error or "AI 放大未返回图片")
        return result.data

    async def upscale_image_invsr(
        self,
        image_base64: str,
        scale: int,
        sd_model: str,
        invsr_model: str,
        dtype: str,
        chopping_size: int,
    ) -> str:
        """使用 InvSR 独立扩散工作流放大图片（固定调度到支持 InvSR 的节点）。"""
        if "image_upscale_invsr" not in self.workflow_configs:
            raise RuntimeError("未配置 InvSR 放大工作流")

        async def _run(req):
            workflow = self._build_workflow("image_upscale_invsr")
            return await req.upscale_image_invsr(
                workflow, image_base64, scale, sd_model, invsr_model, dtype, chopping_size,
            )

        result = await self._dispatch("image_upscale_invsr", _run, vram_category="upscale")
        if not result.is_success or not result.data:
            raise RuntimeError(result.error or "InvSR 未返回图片")
        return result.data

    async def generate_minimax_h3(
        self,
        finish_callback,
        prompt_text: str,
        start_image_base64=None,
        end_image_base64=None,
        seed=None,
        duration: float = 5,
        aspect_ratio: str = "auto",
        audio: bool = False,
        workflow_type: Optional[str] = None,
        task_id: Optional[str] = None,
    ):
        """使用 H3-Base-FL2VA 生成视频；audio 为 True 时保留原生双声道音轨。"""
        chosen_seed = random.randrange(0, 2**63) if seed is None else seed
        resolved_wf = workflow_type or _ctx_workflow_type.get() or "minimax_h3"

        async def _run(req):
            fresh_workflow = self._build_workflow(resolved_wf)
            return await req.generate_minimax_h3(
                fresh_workflow,
                prompt_text,
                chosen_seed,
                start_image_base64=start_image_base64,
                end_image_base64=end_image_base64,
                duration=duration,
                aspect_ratio=aspect_ratio,
                audio=audio,
            )

        result = await self._dispatch(resolved_wf, _run, vram_category="video", task_id=task_id)
        if not result.is_success or not result.data:
            raise RuntimeError(result.error or "MiniMax H3 未返回有效视频")
        print(f"[ComfyUIService] MiniMax H3 {'音视频' if audio else '无声视频'}生成成功")
        finish_callback(result.data)

    async def generate_minimax_h3_ref(
        self, finish_callback, prompt_text, images, duration=5, aspect_ratio="auto", seed=None, audio=False,
        canvas_image_index=0, video_path=None, workflow_type: Optional[str] = None, task_id: Optional[str] = None,
    ):
        chosen_seed = random.randrange(0, 2**63) if seed is None else seed
        resolved_wf = workflow_type or _ctx_workflow_type.get() or "minimax_h3_ref"

        async def _run(req):
            workflow = self._build_workflow(resolved_wf)
            return await req.generate_minimax_h3_ref(
                workflow, prompt_text, chosen_seed,
                images, duration=duration, aspect_ratio=aspect_ratio, audio=audio,
                canvas_image_index=canvas_image_index, video_path=video_path,
            )

        result = await self._dispatch(resolved_wf, _run, vram_category="video", task_id=task_id)
        if not result.is_success or not result.data:
            raise RuntimeError(result.error or "MiniMax H3 动作参考未返回有效视频")
        finish_callback(result.data)

    async def get_state(self) -> ComfyUIRequestState:
        """获取当前 ComfyUI 服务状态；多节点时任一节点在线即视为可用。"""
        if self.pool is not None:
            await self.pool.refresh_all()
            available = self.pool.any_available()
            primary_addr = getattr(self.pool.primary.request, "api_address", "")
            return ComfyUIRequestState(
                type_="pool",
                api_address=primary_addr,
                available=available,
                status="ready" if available else "offline",
            )
        return await self.request.get_state()
