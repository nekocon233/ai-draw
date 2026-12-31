"""Multi-node ComfyUI scheduler with broker-aware VRAM/load/lease avoidance and fallback.

Design goals:
- Keep the local 7x24 GPU node (e.g. RTX 5070 Ti) as the always-available primary fallback.
- Support optional remote LAN GPU nodes (e.g. RTX 4090) with higher priority when idle.
- Respect gpu-broker telemetry (real external VRAM usage, game detection, external GPU load,
  exclusive leases, remote pause) plus per-node user toggle persisted in the uploads volume.
- Prevent concurrent jobs on the same physical card while allowing different cards to run
  concurrently (both across tasks and when splitting a multi-image batch).
- Automatically fall back to another healthy node (such as local 5070 Ti) if a remote node
  disconnects, times out during submission, or hits CUDA OOM before producing a result.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

import aiohttp

from comfyui.requests.comfyui_request_interface import ComfyUIRequestInterface
from comfyui.requests.local_comfyui_request import LocalComfyUIRequest
from server.lora_catalog import installed_lora_names

logger = logging.getLogger(__name__)

DEFAULT_VRAM_THRESHOLDS_MB = {
    "image": 12000,
    "video": 18000,
    "upscale": 4000,
}

TRANSIENT_FAILURE_KEYWORDS = (
    "out of memory",
    "cuda error",
    "cannot connect",
    "connection refused",
    "connection reset",
    "server disconnected",
    "timed out",
    "timeout",
    "clientconnectorerror",
    "clientoserror",
    "broken pipe",
    "host is unreachable",
    "no route to host",
)


def workflow_vram_category(workflow: Optional[str]) -> str:
    if not workflow:
        return "image"
    if workflow.startswith("minimax_h3"):
        return "video"
    if workflow.startswith("image_upscale"):
        return "upscale"
    return "image"


def is_fallback_worthy_error(error: BaseException | str) -> bool:
    if isinstance(error, asyncio.CancelledError):
        return False
    if isinstance(error, (aiohttp.ClientError, ConnectionError, TimeoutError, OSError)):
        return True
    text = str(error).lower()
    return any(keyword in text for keyword in TRANSIENT_FAILURE_KEYWORDS)


@dataclass(frozen=True)
class ComfyUINodeConfig:
    id: str
    label: str
    host: str
    port: int
    is_local: bool = False
    priority: int = 50
    broker_url: str = ""
    broker_token: str = ""
    workflows: Optional[frozenset[str]] = None  # None means all workflows supported
    min_free_vram_mb: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_VRAM_THRESHOLDS_MB))
    max_external_util_pct: int = 35
    timeout: int = 30
    cooldown_seconds: float = 30.0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ComfyUINodeConfig":
        node_id = str(data.get("id") or "").strip()
        host = str(data.get("host") or "").strip()
        if not node_id or not host:
            raise ValueError("ComfyUI extra node requires non-empty 'id' and 'host'")
        raw_workflows = data.get("workflows")
        workflows = frozenset(str(w) for w in raw_workflows) if raw_workflows else None
        raw_vram = data.get("min_free_vram_mb") or {}
        vram_thresholds = dict(DEFAULT_VRAM_THRESHOLDS_MB)
        if isinstance(raw_vram, dict):
            for key, val in raw_vram.items():
                vram_thresholds[str(key)] = int(val)
        return cls(
            id=node_id,
            label=str(data.get("label") or node_id),
            host=host,
            port=int(data.get("port") or 8188),
            is_local=bool(data.get("is_local", False)),
            priority=int(data.get("priority", 100)),
            broker_url=str(data.get("broker_url") or "").rstrip("/"),
            broker_token=str(data.get("broker_token") or ""),
            workflows=workflows,
            min_free_vram_mb=vram_thresholds,
            max_external_util_pct=int(data.get("max_external_util_pct", 35)),
            timeout=int(data.get("timeout", 30)),
            cooldown_seconds=float(data.get("cooldown_seconds", 30.0)),
        )


@dataclass
class NodeProbeState:
    online: bool = False
    checked_at: float = 0.0
    gpu_name: str = ""
    vram_total_mb: int = 0
    vram_used_mb: int = 0
    vram_free_mb: int = 0
    comfyui_torch_mb: int = 0
    external_used_mb: int = 0
    usable_vram_mb: int = 0
    gpu_util_pct: Optional[int] = None
    temperature_c: Optional[int] = None
    remote_running_count: int = 0
    remote_pending_count: int = 0
    broker_online: bool = False
    broker_paused: bool = False
    game_detected: bool = False
    game_processes: list[str] = field(default_factory=list)
    external_gpu_busy: bool = False
    leases: list[dict[str, Any]] = field(default_factory=list)
    error: Optional[str] = None


class ComfyUINode:
    def __init__(self, config: ComfyUINodeConfig, request: ComfyUIRequestInterface):
        self.config = config
        self.request = request
        self.user_enabled: bool = True
        self.probe = NodeProbeState()
        self.in_flight: int = 0
        self.active_workflow: Optional[str] = None
        self.cooldown_until: float = 0.0
        self.cooldown_reason: str = ""
        self.installed_loras: Optional[frozenset[str]] = None
        self.loras_checked_at: float = 0.0

    def supports_workflow(self, workflow: Optional[str]) -> bool:
        if not workflow or self.config.workflows is None:
            return True
        return workflow in self.config.workflows

    def has_loras(self, required_loras: tuple[str, ...]) -> tuple[bool, list[str]]:
        if not required_loras or self.installed_loras is None:
            return True, []
        missing = [name for name in required_loras if name not in self.installed_loras]
        return not missing, missing

    def in_cooldown(self, now: float) -> bool:
        return self.cooldown_until > now

    def set_cooldown(self, reason: str, now: float) -> None:
        self.cooldown_until = now + self.config.cooldown_seconds
        self.cooldown_reason = reason

    def clear_cooldown(self) -> None:
        self.cooldown_until = 0.0
        self.cooldown_reason = ""


class ComfyUINodePool:
    """Manage one or more ComfyUI nodes with real-time broker avoidance and failover."""

    def __init__(
        self,
        nodes: list[ComfyUINode],
        *,
        state_path: Optional[Path] = None,
        clock: Callable[[], float] = time.time,
        probe_interval: float = 5.0,
        on_change: Optional[Callable[[list[dict[str, Any]], bool], None]] = None,
        broker_fetcher: Optional[Callable[[str, str], Awaitable[dict[str, Any]]]] = None,
        broker_poster: Optional[Callable[[str, str, str, dict[str, Any]], Awaitable[dict[str, Any]]]] = None,
    ):
        if not nodes:
            raise ValueError("ComfyUINodePool requires at least one node")
        self.nodes = list(nodes)
        self._by_id = {node.config.id: node for node in self.nodes}
        self._state_path = state_path
        self._clock = clock
        self._probe_interval = probe_interval
        self._on_change = on_change
        self._broker_fetcher = broker_fetcher or self._default_broker_get
        self._broker_poster = broker_poster or self._default_broker_post

        self._condition = asyncio.Condition()
        self._monitor_task: Optional[asyncio.Task] = None
        self._last_broadcast_signature: Optional[str] = None
        # Track running (node, asyncio.Task) pairs per generation task_id for precise cancellation.
        self._task_allocations: dict[str, set[tuple[ComfyUINode, asyncio.Task]]] = {}
        self._runner_allocations: dict[asyncio.Task, set[tuple[ComfyUINode, asyncio.Task]]] = {}

        self._load_persisted_state()

    @classmethod
    def from_config(
        cls,
        local_config,
        *,
        upload_dir: str = "",
        local_request: Optional[ComfyUIRequestInterface] = None,
        on_change: Optional[Callable[[list[dict[str, Any]], bool], None]] = None,
    ) -> "ComfyUINodePool":
        primary_cfg = ComfyUINodeConfig(
            id="local",
            label="本机 GPU",
            host=local_config.host,
            port=local_config.port,
            is_local=True,
            priority=50,
            workflows=None,
            timeout=local_config.timeout,
        )
        primary_req = local_request if local_request is not None else LocalComfyUIRequest(
            host=local_config.host,
            port=local_config.port,
            timeout=local_config.timeout,
            comfyui_path=local_config.path,
            python_executable=local_config.python_executable,
            node_id="local",
        )
        nodes = [ComfyUINode(primary_cfg, primary_req)]
        seen_ids = {"local"}
        for raw in getattr(local_config, "extra_nodes", []) or []:
            cfg = ComfyUINodeConfig.from_dict(raw)
            if cfg.id in seen_ids:
                raise ValueError(f"Duplicate ComfyUI node id: {cfg.id}")
            seen_ids.add(cfg.id)
            req = LocalComfyUIRequest(
                host=cfg.host,
                port=cfg.port,
                timeout=cfg.timeout,
                comfyui_path="",
                python_executable="",
                node_id=cfg.id,
            )
            nodes.append(ComfyUINode(cfg, req))

        state_path = (Path(upload_dir) / ".system" / "comfyui_nodes.json") if upload_dir else None
        return cls(nodes, state_path=state_path, on_change=on_change)

    @property
    def primary(self) -> ComfyUINode:
        return next((n for n in self.nodes if n.config.is_local), self.nodes[0])

    @property
    def is_multi_node(self) -> bool:
        return len(self.nodes) > 1

    def get_node(self, node_id: str) -> ComfyUINode:
        node = self._by_id.get(node_id)
        if node is None:
            raise KeyError(f"未知 GPU 节点: {node_id}")
        return node

    def _load_persisted_state(self) -> None:
        if not self._state_path or not self._state_path.is_file():
            return
        try:
            payload = json.loads(self._state_path.read_text(encoding="utf-8"))
            enabled_map = payload.get("enabled") if isinstance(payload, dict) else None
            if isinstance(enabled_map, dict):
                for node in self.nodes:
                    if not node.config.is_local and node.config.id in enabled_map:
                        node.user_enabled = bool(enabled_map[node.config.id])
        except Exception as exc:
            logger.warning("Failed to load ComfyUI node state from %s: %s", self._state_path, exc)

    def _save_persisted_state(self) -> None:
        if not self._state_path:
            return
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            data = {
                "enabled": {node.config.id: node.user_enabled for node in self.nodes if not node.config.is_local}
            }
            tmp = self._state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self._state_path)
        except Exception as exc:
            logger.warning("Failed to save ComfyUI node state to %s: %s", self._state_path, exc)

    @staticmethod
    async def _default_broker_get(broker_url: str, token: str) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        timeout = aiohttp.ClientTimeout(total=3.0)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(f"{broker_url}/status", headers=headers) as resp:
                resp.raise_for_status()
                return await resp.json()

    @staticmethod
    async def _default_broker_post(
        broker_url: str, token: str, path: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        timeout = aiohttp.ClientTimeout(total=10.0)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(f"{broker_url}{path}", headers=headers, json=body) as resp:
                resp.raise_for_status()
                return await resp.json()

    async def refresh_node(self, node: ComfyUINode, *, refresh_loras: bool = False) -> NodeProbeState:
        now = self._clock()
        probe = NodeProbeState(checked_at=now)

        if node.config.broker_url:
            try:
                data = await self._broker_fetcher(node.config.broker_url, node.config.broker_token)
                gpu = data.get("gpu") or {}
                vram = data.get("vram") or {}
                comfy = data.get("comfyui") or {}
                probe.broker_online = True
                probe.online = bool(comfy.get("online"))
                probe.gpu_name = str(gpu.get("gpu_name") or "")
                probe.vram_total_mb = int(vram.get("total_mb") or gpu.get("vram_total_mb") or 0)
                probe.vram_used_mb = int(vram.get("used_mb") or gpu.get("vram_used_mb") or 0)
                probe.vram_free_mb = int(vram.get("free_mb") or gpu.get("vram_free_mb") or 0)
                probe.comfyui_torch_mb = int(vram.get("comfyui_torch_mb") or comfy.get("torch_vram_total_mb") or 0)
                probe.external_used_mb = int(vram.get("external_used_mb") or 0)
                probe.usable_vram_mb = int(vram.get("comfyui_usable_mb") or probe.vram_free_mb)
                probe.gpu_util_pct = int(gpu["gpu_util_pct"]) if gpu.get("gpu_util_pct") is not None else None
                probe.temperature_c = int(gpu["temperature_c"]) if gpu.get("temperature_c") is not None else None
                probe.remote_running_count = int(comfy.get("running_count") or 0)
                probe.remote_pending_count = int(comfy.get("pending_count") or 0)
                probe.broker_paused = bool(data.get("paused"))
                probe.game_detected = bool(data.get("game_detected"))
                probe.game_processes = list(data.get("game_processes") or [])
                probe.external_gpu_busy = bool(data.get("external_gpu_busy"))
                probe.leases = list(data.get("leases") or [])
                if not probe.online:
                    probe.error = "ComfyUI 未启动"
            except Exception as exc:
                # Broker unreachable: fall back to direct ComfyUI state probe to detect if host is completely offline.
                probe.broker_online = False
                probe.error = f"无法连接节点代理: {exc}"
                try:
                    state = await node.request.get_state()
                    probe.online = bool(state.available)
                except Exception:
                    probe.online = False
        else:
            try:
                get_stats = getattr(node.request, "get_system_stats", None)
                if callable(get_stats):
                    stats = await get_stats()
                    devices = stats.get("devices") or []
                    if devices:
                        dev = devices[0]
                        total_mb = int(round(float(dev.get("vram_total", 0)) / (1024 * 1024)))
                        free_mb = int(round(float(dev.get("vram_free", 0)) / (1024 * 1024)))
                        torch_mb = int(round(float(dev.get("torch_vram_total", 0)) / (1024 * 1024)))
                        used_mb = max(0, total_mb - free_mb)
                        ext_mb = max(0, used_mb - torch_mb)
                        probe.gpu_name = str(dev.get("name") or "")
                        probe.vram_total_mb = total_mb
                        probe.vram_free_mb = free_mb
                        probe.vram_used_mb = used_mb
                        probe.comfyui_torch_mb = torch_mb
                        probe.external_used_mb = ext_mb
                        probe.usable_vram_mb = max(0, total_mb - ext_mb)
                    probe.online = True
                    get_queue = getattr(node.request, "get_queue", None)
                    if callable(get_queue):
                        try:
                            queue = await get_queue()
                            probe.remote_running_count = len(queue.get("queue_running") or [])
                            probe.remote_pending_count = len(queue.get("queue_pending") or [])
                        except Exception:
                            pass
                else:
                    state = await node.request.get_state()
                    probe.online = bool(state.available)
            except Exception as exc:
                probe.online = False
                probe.error = str(exc)

        node.probe = probe
        if probe.online and (refresh_loras or node.installed_loras is None or (now - node.loras_checked_at) >= 60.0):
            try:
                info = await node.request.get_object_info("LoraLoaderModelOnly")
                node.installed_loras = frozenset(installed_lora_names(info))
                node.loras_checked_at = now
            except Exception:
                pass
        return probe

    async def refresh_all(self, *, refresh_loras: bool = False) -> list[dict[str, Any]]:
        await asyncio.gather(*(self.refresh_node(node, refresh_loras=refresh_loras) for node in self.nodes))
        views = self.list_nodes()
        self._maybe_emit_change(views)
        return views

    def _maybe_emit_change(self, views: list[dict[str, Any]]) -> None:
        if not self._on_change:
            return
        # Broadcast when online/enabled/schedulable/busy/reason/leases change (skip minor VRAM/temp jitter).
        summary = [
            (
                v["id"], v["enabled"], v["online"], v["schedulable"], v["busy"],
                v["reason"], len(v.get("leases") or []),
            )
            for v in views
        ]
        sig = json.dumps(summary, ensure_ascii=False)
        if sig != self._last_broadcast_signature:
            self._last_broadcast_signature = sig
            any_online = any(v["online"] for v in views)
            try:
                self._on_change(views, any_online)
            except Exception:
                logger.exception("Failed to emit ComfyUI node state change")

    def start_monitor(self) -> None:
        if self._monitor_task is not None and not self._monitor_task.done():
            return

        async def _loop():
            while True:
                try:
                    await self.refresh_all()
                except asyncio.CancelledError:
                    break
                except Exception:
                    logger.exception("ComfyUI node monitor tick failed")
                await asyncio.sleep(self._probe_interval)

        self._monitor_task = asyncio.create_task(_loop())

    async def stop_monitor(self) -> None:
        task = self._monitor_task
        self._monitor_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    def evaluate_node(
        self,
        node: ComfyUINode,
        *,
        workflow: Optional[str] = None,
        required_loras: tuple[str, ...] = (),
        vram_category: Optional[str] = None,
    ) -> tuple[bool, str]:
        """Return (can_schedule_for_capacity, human_readable_reason).

        Note: `node.in_flight > 0` does NOT mark the node unschedulable for capacity; it only
        affects immediate acquisition order so concurrent tasks see full multi-card capacity.
        """
        now = self._clock()
        if not node.user_enabled:
            return False, "已手动暂停"
        if not node.probe.online:
            return False, "离线或 ComfyUI 未启动"
        if node.in_cooldown(now):
            return False, node.cooldown_reason or "异常冷却中，稍后自动恢复"
        if not node.supports_workflow(workflow):
            return False, "该节点未启用此工作流"

        if not node.config.is_local and node.config.broker_url:
            if not node.probe.broker_online:
                return False, "节点协调代理离线，自动避让"
            if node.probe.broker_paused:
                return False, "远端代理已暂停"
            if node.probe.leases:
                owners = ", ".join(str(item.get("owner") or "外部任务") for item in node.probe.leases)
                return False, f"已被外部租约占用（{owners}）"
            if node.probe.game_detected:
                games = ", ".join(node.probe.game_processes) or "游戏"
                return False, f"检测到游戏运行（{games}），自动避让"
            # High GPU utilization while this pool isn't running ComfyUI on the node means external load.
            if node.probe.external_gpu_busy and node.in_flight == 0 and node.probe.remote_running_count == 0:
                util = node.probe.gpu_util_pct
                return False, f"外部 GPU 高负载（{util}%），自动避让"
            category = vram_category or workflow_vram_category(workflow)
            min_vram = int(node.config.min_free_vram_mb.get(category, DEFAULT_VRAM_THRESHOLDS_MB.get(category, 12000)))
            if node.probe.vram_total_mb > 0 and node.probe.usable_vram_mb < min_vram:
                return (
                    False,
                    f"显存不足自动避让（需 {min_vram / 1024:.0f} GB，可支配 {node.probe.usable_vram_mb / 1024:.1f} GB）",
                )

        ok_loras, missing = node.has_loras(required_loras)
        if not ok_loras:
            return False, f"缺少 LoRA：{', '.join(missing)}"

        # External ComfyUI queue (e.g. Krita plugin directly calling 4090) occupies the card temporarily.
        if node.in_flight == 0 and (node.probe.remote_running_count > 0 or node.probe.remote_pending_count > 0):
            return False, "正被其他外部 ComfyUI 请求占用"

        if node.in_flight > 0:
            return True, f"正在运行（{node.active_workflow or '生成任务'}）"
        return True, "空闲可用"

    def schedulable_capacity(self, workflow: Optional[str] = None) -> int:
        """How many ComfyUI nodes can concurrently serve this workflow right now (minimum 1 if local exists)."""
        count = 0
        for node in self.nodes:
            ok, _ = self.evaluate_node(node, workflow=workflow)
            if ok:
                count += 1
        # Even if probe hasn't succeeded yet, keep single-slot reservation compatible with local fallback.
        return max(1, count)

    def any_available(self) -> bool:
        return any(node.probe.online for node in self.nodes)

    def describe_node(self, node: ComfyUINode) -> dict[str, Any]:
        ok_image, reason_image = self.evaluate_node(node, vram_category="image")
        ok_video, reason_video = self.evaluate_node(node, vram_category="video")
        probe = node.probe
        return {
            "id": node.config.id,
            "label": node.config.label,
            "is_local": node.config.is_local,
            "host": node.config.host,
            "port": node.config.port,
            "priority": node.config.priority,
            "enabled": node.user_enabled,
            "online": probe.online,
            "broker_online": probe.broker_online if node.config.broker_url else None,
            "schedulable": ok_image,
            "schedulable_video": ok_video,
            "busy": node.in_flight > 0 or probe.remote_running_count > 0,
            "active_workflow": node.active_workflow,
            "reason": reason_image,
            "video_reason": reason_video,
            "gpu_name": probe.gpu_name or node.config.label,
            "vram_total_mb": probe.vram_total_mb,
            "vram_used_mb": probe.vram_used_mb,
            "vram_free_mb": probe.vram_free_mb,
            "comfyui_torch_mb": probe.comfyui_torch_mb,
            "external_used_mb": probe.external_used_mb,
            "usable_vram_mb": probe.usable_vram_mb,
            "gpu_util_pct": probe.gpu_util_pct,
            "temperature_c": probe.temperature_c,
            "game_detected": probe.game_detected,
            "game_processes": list(probe.game_processes),
            "leases": list(probe.leases),
            "workflows": sorted(node.config.workflows) if node.config.workflows is not None else None,
        }

    def list_nodes(self) -> list[dict[str, Any]]:
        ordered = sorted(self.nodes, key=lambda n: (-n.config.priority, n.config.id))
        return [self.describe_node(node) for node in ordered]

    async def toggle_node(self, node_id: str, enabled: bool, *, free_vram: bool = False) -> dict[str, Any]:
        node = self.get_node(node_id)
        if node.config.is_local and not enabled:
            raise ValueError("本机兜底 GPU 节点不可暂停")
        node.user_enabled = bool(enabled)
        if enabled:
            node.clear_cooldown()
        self._save_persisted_state()

        freed = False
        if not enabled and free_vram and node.in_flight == 0:
            freed = await self.free_node_vram(node_id)

        await self.refresh_node(node)
        async with self._condition:
            self._condition.notify_all()
        views = self.list_nodes()
        self._maybe_emit_change(views)
        return {"node": self.describe_node(node), "nodes": views, "freed": freed}

    async def free_node_vram(self, node_id: str) -> bool:
        node = self.get_node(node_id)
        if node.in_flight > 0:
            raise RuntimeError(f"节点 {node.config.label} 正在执行任务，请等待完成后再释放显存")
        if node.config.broker_url:
            try:
                res = await self._broker_poster(
                    node.config.broker_url,
                    node.config.broker_token,
                    "/comfyui/free",
                    {"unload_models": True, "free_memory": True},
                )
                await self.refresh_node(node)
                return bool(res.get("freed", res.get("ok")))
            except Exception as exc:
                logger.warning("Broker /comfyui/free failed for %s: %s", node_id, exc)
        free_fn = getattr(node.request, "free_memory", None)
        if callable(free_fn):
            ok = await free_fn(unload_models=True, free_memory=True)
            await self.refresh_node(node)
            return bool(ok)
        return False

    def _pick_candidates(
        self,
        *,
        workflow: Optional[str],
        required_loras: tuple[str, ...],
        vram_category: str,
        exclude_ids: set[str],
    ) -> tuple[Optional[ComfyUINode], list[ComfyUINode]]:
        eligible: list[ComfyUINode] = []
        for node in self.nodes:
            if node.config.id in exclude_ids:
                continue
            ok, _ = self.evaluate_node(
                node,
                workflow=workflow,
                required_loras=required_loras,
                vram_category=vram_category,
            )
            if ok:
                eligible.append(node)

        # Fallback: if no node passed strict probe (e.g. cold start before first probe), still try local node.
        if not eligible and self.primary.config.id not in exclude_ids and self.primary.supports_workflow(workflow):
            eligible = [self.primary]

        eligible.sort(key=lambda n: (-n.config.priority, n.config.id))
        idle = [n for n in eligible if n.in_flight == 0]
        return (idle[0] if idle else None), eligible

    async def _acquire_node(
        self,
        *,
        workflow: Optional[str],
        required_loras: tuple[str, ...],
        vram_category: str,
        exclude_ids: set[str],
    ) -> ComfyUINode:
        # Refresh stale probes (>4s old) before choosing a node so avoidance reacts immediately.
        now = self._clock()
        stale = [
            node for node in self.nodes
            if node.config.id not in exclude_ids and node.user_enabled and (now - node.probe.checked_at) >= 4.0
        ]
        if stale:
            await asyncio.gather(*(self.refresh_node(n) for n in stale))

        async with self._condition:
            while True:
                chosen, eligible = self._pick_candidates(
                    workflow=workflow,
                    required_loras=required_loras,
                    vram_category=vram_category,
                    exclude_ids=exclude_ids,
                )
                if chosen is not None:
                    chosen.in_flight += 1
                    chosen.active_workflow = workflow
                    self._maybe_emit_change(self.list_nodes())
                    return chosen
                if not eligible:
                    raise RuntimeError("没有可用的 ComfyUI 节点可执行此任务，请检查节点状态")
                await self._condition.wait()

    async def _release_node(self, node: ComfyUINode) -> None:
        async with self._condition:
            node.in_flight = max(0, node.in_flight - 1)
            if node.in_flight == 0:
                node.active_workflow = None
            self._condition.notify_all()
        self._maybe_emit_change(self.list_nodes())

    def _track_allocation(self, task_id: Optional[str], runner: Optional[asyncio.Task], node: ComfyUINode, sub_task: Optional[asyncio.Task]) -> None:
        if sub_task is None:
            return
        pair = (node, sub_task)
        if task_id:
            self._task_allocations.setdefault(task_id, set()).add(pair)
        if runner is not None:
            self._runner_allocations.setdefault(runner, set()).add(pair)

    def _untrack_allocation(self, task_id: Optional[str], runner: Optional[asyncio.Task], node: ComfyUINode, sub_task: Optional[asyncio.Task]) -> None:
        if sub_task is None:
            return
        pair = (node, sub_task)
        if task_id and task_id in self._task_allocations:
            self._task_allocations[task_id].discard(pair)
            if not self._task_allocations[task_id]:
                self._task_allocations.pop(task_id, None)
        if runner is not None and runner in self._runner_allocations:
            self._runner_allocations[runner].discard(pair)
            if not self._runner_allocations[runner]:
                self._runner_allocations.pop(runner, None)

    async def execute(
        self,
        *,
        workflow: Optional[str],
        executor: Callable[[ComfyUINode], Awaitable[Any]],
        required_loras: tuple[str, ...] = (),
        vram_category: Optional[str] = None,
        task_id: Optional[str] = None,
        parent_runner: Optional[asyncio.Task] = None,
        on_node_selected: Optional[Callable[[ComfyUINode], None]] = None,
    ) -> Any:
        """Acquire the best compatible node and run `executor`, failing over if a remote node breaks."""
        category = vram_category or workflow_vram_category(workflow)
        exclude_ids: set[str] = set()
        current_subtask = asyncio.current_task()

        while True:
            node = await self._acquire_node(
                workflow=workflow,
                required_loras=required_loras,
                vram_category=category,
                exclude_ids=exclude_ids,
            )
            if on_node_selected:
                try:
                    on_node_selected(node)
                except Exception:
                    pass
            self._track_allocation(task_id, parent_runner, node, current_subtask)
            try:
                result = await executor(node)
                # ComfyUIRequestResult-like failures may encode OOM / connection drop without raising.
                if (
                    hasattr(result, "is_success")
                    and not result.is_success
                    and not node.config.is_local
                    and is_fallback_worthy_error(getattr(result, "error", ""))
                ):
                    error_text = str(getattr(result, "error", "") or "远端节点执行失败")
                    logger.warning(
                        "[ComfyUINodePool] Remote node %s failed (%s); cooling down and failing over",
                        node.config.id, error_text,
                    )
                    node.set_cooldown("上次请求异常，已自动回退本机", self._clock())
                    exclude_ids.add(node.config.id)
                    if len(exclude_ids) < len(self.nodes):
                        continue
                return result
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if not node.config.is_local and is_fallback_worthy_error(exc):
                    logger.warning(
                        "[ComfyUINodePool] Remote node %s raised %s; cooling down and failing over",
                        node.config.id, exc,
                    )
                    node.set_cooldown("连接断开或显存异常，已自动回退本机", self._clock())
                    exclude_ids.add(node.config.id)
                    if len(exclude_ids) < len(self.nodes):
                        continue
                raise
            finally:
                self._untrack_allocation(task_id, parent_runner, node, current_subtask)
                await self._release_node(node)

    async def interrupt(self, runner: Optional[asyncio.Task] = None, *, task_id: Optional[str] = None) -> None:
        pairs: set[tuple[ComfyUINode, asyncio.Task]] = set()
        if task_id and task_id in self._task_allocations:
            pairs.update(self._task_allocations[task_id])
        if runner is not None and runner in self._runner_allocations:
            pairs.update(self._runner_allocations[runner])
        if pairs:
            await asyncio.gather(
                *(node.request.interrupt(sub_task) for node, sub_task in pairs),
                return_exceptions=True,
            )
            return
        if runner is not None:
            await asyncio.gather(
                *(node.request.interrupt(runner) for node in self.nodes),
                return_exceptions=True,
            )
