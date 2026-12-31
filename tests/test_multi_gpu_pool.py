"""Tests for multi-GPU ComfyUI node pool, batch splitting, concurrent tasks, and gpu-broker."""
from __future__ import annotations

import asyncio
import base64
import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image

from comfyui.comfyui_service import ComfyUIService
from comfyui.node_pool import ComfyUINode, ComfyUINodeConfig, ComfyUINodePool, NodeProbeState
from comfyui.structures.comfyui_request_result import ComfyUIRequestResult
from comfyui.structures.comfyui_request_state import ComfyUIRequestState
from server.generation.contracts import GenerationParameters, MediaOutput, TaskContext
from server.generation.coordinator import GenerationCoordinator
from server.generation.engine import GenerationEngine
from server.generation.events import EventPublisher
from server.generation.providers import ProviderRegistry
from server.generation.storage import ArtifactStorage
from server.generation.tasks import TaskBusyError, TaskConflictError, TaskManager
from server.generation.workflows import WorkflowCatalog
from tools.gpu_broker.broker import BrokerState, detect_game_processes


def png_b64(color=(20, 40, 60)) -> str:
    buf = BytesIO()
    Image.new("RGBA", (8, 8), (*color, 255)).save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


class FakeNodeRequest:
    def __init__(self, node_id: str, *, loras=("Ameniwa.safetensors", "Sen.safetensors"), delay: float = 0.0, fail_error=None):
        self.node_id = node_id
        self.api_address = f"http://{node_id}:8188/"
        self.loras = list(loras)
        self.delay = delay
        self.fail_error = fail_error
        self.calls: list[dict] = []
        self.interrupted: list = []
        self.freed_count = 0
        self.online = True

    async def start_connect(self):
        return None

    def close_connect(self):
        return None

    async def get_state(self):
        return ComfyUIRequestState(type_="local", api_address=self.api_address, available=self.online, status="ready" if self.online else "offline")

    async def get_system_stats(self):
        if not self.online:
            raise ConnectionError("offline")
        return {
            "devices": [
                {
                    "name": self.node_id,
                    "vram_total": 16 * 1024**3,
                    "vram_free": 14 * 1024**3,
                    "torch_vram_total": 1 * 1024**3,
                    "torch_vram_free": 512 * 1024**2,
                }
            ]
        }

    async def get_queue(self):
        return {"queue_running": [], "queue_pending": []}

    async def get_object_info(self, node_name: str):
        if node_name == "LoraLoaderModelOnly":
            return {"input": {"required": {"lora_name": [self.loras]}}}
        return {}

    async def get_upscale_models(self):
        return ["RealESRGAN_x4plus.pth"]

    async def free_memory(self, *, unload_models=True, free_memory=True):
        self.freed_count += 1
        return True

    async def interrupt(self, task=None):
        self.interrupted.append(task)

    async def generate_qwen_image_21(self, workflow, prompt_text, images, loras, seed, *args):
        self.calls.append({"node": self.node_id, "seed": seed, "prompt": prompt_text})
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail_error is not None:
            if isinstance(self.fail_error, Exception):
                raise self.fail_error
            return ComfyUIRequestResult(success=False, data=None, error=str(self.fail_error))
        return ComfyUIRequestResult(success=True, data=f"{self.node_id}:{seed}", error="")


def make_broker_payload(
    *,
    online=True,
    total_mb=24564,
    used_mb=2000,
    comfy_torch_mb=0,
    util_pct=5,
    game_processes=(),
    external_gpu_busy=False,
    paused=False,
    leases=(),
    running_count=0,
) -> dict:
    external_used = max(0, used_mb - comfy_torch_mb)
    usable = max(0, total_mb - external_used)
    return {
        "ok": True,
        "paused": paused,
        "gpu": {
            "gpu_name": "NVIDIA GeForce RTX 4090",
            "vram_total_mb": total_mb,
            "vram_used_mb": used_mb,
            "vram_free_mb": max(0, total_mb - used_mb),
            "gpu_util_pct": util_pct,
            "temperature_c": 42,
        },
        "comfyui": {
            "online": online,
            "running_count": running_count,
            "pending_count": 0,
            "torch_vram_total_mb": comfy_torch_mb,
            "torch_vram_free_mb": 0,
        },
        "vram": {
            "total_mb": total_mb,
            "used_mb": used_mb,
            "free_mb": max(0, total_mb - used_mb),
            "comfyui_torch_mb": comfy_torch_mb,
            "external_used_mb": external_used,
            "comfyui_usable_mb": usable,
        },
        "game_detected": bool(game_processes),
        "game_processes": list(game_processes),
        "external_gpu_busy": external_gpu_busy,
        "leases": list(leases),
    }


class ComfyUINodePoolTests(unittest.IsolatedAsyncioTestCase):
    def _build_pool(self, *, broker_state: dict, remote_req=None, local_req=None, state_path=None):
        local_req = local_req or FakeNodeRequest("local-5070ti")
        remote_req = remote_req or FakeNodeRequest("lan-4090")
        local_node = ComfyUINode(
            ComfyUINodeConfig(id="local", label="RTX 5070 Ti", host="comfyui", port=8188, is_local=True, priority=50),
            local_req,
        )
        remote_node = ComfyUINode(
            ComfyUINodeConfig(
                id="lan-4090",
                label="RTX 4090",
                host="192.168.100.236",
                port=8188,
                is_local=False,
                priority=100,
                broker_url="http://192.168.100.236:18189",
                broker_token="secret",
                workflows=frozenset({"qwen_image_21_t2i", "qwen_image_21_i2i", "minimax_h3", "minimax_h3_ref", "minimax_h3_face", "image_upscale"}),
                min_free_vram_mb={"image": 12000, "video": 18000, "upscale": 4000},
            ),
            remote_req,
        )
        clock = [1000.0]

        async def fetch_broker(url, token):
            return dict(broker_state["payload"])

        posted = []

        async def post_broker(url, token, path, body):
            posted.append((path, body))
            return {"ok": True, "freed": True}

        pool = ComfyUINodePool(
            [local_node, remote_node],
            state_path=state_path,
            clock=lambda: clock[0],
            broker_fetcher=fetch_broker,
            broker_poster=post_broker,
        )
        return pool, local_node, remote_node, clock, posted

    async def test_priority_prefers_idle_4090_and_invsr_stays_on_local(self):
        broker = {"payload": make_broker_payload()}
        pool, local_node, remote_node, _, _ = self._build_pool(broker_state=broker)
        await pool.refresh_all(refresh_loras=True)
        self.assertEqual(pool.schedulable_capacity("qwen_image_21_t2i"), 2)
        self.assertEqual(pool.schedulable_capacity("image_upscale_invsr"), 1)

        chosen_qwen = []
        await pool.execute(
            workflow="qwen_image_21_t2i",
            executor=lambda node: asyncio.sleep(0, result=chosen_qwen.append(node.config.id)),
        )
        self.assertEqual(chosen_qwen, ["lan-4090"])

        chosen_invsr = []
        await pool.execute(
            workflow="image_upscale_invsr",
            executor=lambda node: asyncio.sleep(0, result=chosen_invsr.append(node.config.id)),
        )
        self.assertEqual(chosen_invsr, ["local"])

    async def test_avoids_4090_on_game_lease_high_load_and_low_external_vram_but_keeps_comfyui_cache(self):
        broker = {"payload": make_broker_payload(used_mb=17000, comfy_torch_mb=15000)}
        pool, _, remote_node, _, _ = self._build_pool(broker_state=broker)
        await pool.refresh_all(refresh_loras=True)
        # ComfyUI's own 15 GB cache counts as usable VRAM (24.5 - 2.0 = 22.5 GB usable), NOT external usage.
        ok, _ = pool.evaluate_node(remote_node, workflow="minimax_h3")
        self.assertTrue(ok)

        # External LLM (e.g. qwen4-35b) consumes 18 GB -> only 6.5 GB usable -> avoid both image and video.
        broker["payload"] = make_broker_payload(used_mb=18000, comfy_torch_mb=0)
        await pool.refresh_all()
        ok_img, reason_img = pool.evaluate_node(remote_node, workflow="qwen_image_21_t2i")
        self.assertFalse(ok_img)
        self.assertIn("显存不足", reason_img)
        self.assertEqual(pool.schedulable_capacity("qwen_image_21_t2i"), 1)

        # Game detected -> avoid 4090.
        broker["payload"] = make_broker_payload(game_processes=["ZenlessZoneZero.exe"])
        await pool.refresh_all()
        ok_game, reason_game = pool.evaluate_node(remote_node, workflow="qwen_image_21_t2i")
        self.assertFalse(ok_game)
        self.assertIn("ZenlessZoneZero.exe", reason_game)

        # External lease held by ai-toolkit -> avoid 4090.
        broker["payload"] = make_broker_payload(leases=[{"lease_id": "abc", "owner": "ai-toolkit", "purpose": "train"}])
        await pool.refresh_all()
        ok_lease, reason_lease = pool.evaluate_node(remote_node, workflow="qwen_image_21_t2i")
        self.assertFalse(ok_lease)
        self.assertIn("ai-toolkit", reason_lease)

        # External high GPU utilization -> avoid 4090.
        broker["payload"] = make_broker_payload(util_pct=62, external_gpu_busy=True)
        await pool.refresh_all()
        ok_load, reason_load = pool.evaluate_node(remote_node, workflow="qwen_image_21_t2i")
        self.assertFalse(ok_load)
        self.assertIn("高负载", reason_load)

    async def test_skips_remote_node_missing_required_lora(self):
        broker = {"payload": make_broker_payload()}
        remote_req = FakeNodeRequest("lan-4090", loras=("Ameniwa.safetensors",))
        local_req = FakeNodeRequest("local-5070ti", loras=("Ameniwa.safetensors", "Daikei.safetensors"))
        pool, _, _, _, _ = self._build_pool(broker_state=broker, remote_req=remote_req, local_req=local_req)
        await pool.refresh_all(refresh_loras=True)

        picked = []
        await pool.execute(
            workflow="qwen_image_21_t2i",
            required_loras=("Daikei.safetensors",),
            executor=lambda node: asyncio.sleep(0, result=picked.append(node.config.id)),
        )
        self.assertEqual(picked, ["local"])

    async def test_remote_disconnect_or_oom_fails_over_to_local_and_cools_down(self):
        broker = {"payload": make_broker_payload()}
        remote_req = FakeNodeRequest("lan-4090", fail_error=ConnectionError("Connection refused"))
        local_req = FakeNodeRequest("local-5070ti")
        pool, _, remote_node, clock, _ = self._build_pool(broker_state=broker, remote_req=remote_req, local_req=local_req)
        await pool.refresh_all(refresh_loras=True)

        attempts = []

        async def run(node):
            attempts.append(node.config.id)
            return await node.request.generate_qwen_image_21({}, "cat", [], [], 7)

        res = await pool.execute(workflow="qwen_image_21_t2i", executor=run)
        self.assertTrue(res.is_success)
        self.assertEqual(res.data, "local-5070ti:7")
        self.assertEqual(attempts, ["lan-4090", "local"])
        self.assertTrue(remote_node.in_cooldown(clock[0]))

        # Subsequent call during cooldown skips 4090 immediately.
        attempts.clear()
        await pool.execute(workflow="qwen_image_21_t2i", executor=run)
        self.assertEqual(attempts, ["local"])

        # After cooldown expires, 4090 is eligible again.
        clock[0] += 35.0
        self.assertFalse(remote_node.in_cooldown(clock[0]))

    async def test_toggle_persists_state_and_blocks_disabling_local(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "nodes.json"
            broker = {"payload": make_broker_payload()}
            pool, _, remote_node, _, posted = self._build_pool(broker_state=broker, state_path=state_path)
            await pool.refresh_all()

            with self.assertRaisesRegex(ValueError, "不可暂停"):
                await pool.toggle_node("local", False)

            res = await pool.toggle_node("lan-4090", False, free_vram=True)
            self.assertFalse(res["node"]["enabled"])
            self.assertTrue(res["freed"])
            self.assertEqual(posted[-1][0], "/comfyui/free")
            self.assertEqual(pool.schedulable_capacity("qwen_image_21_t2i"), 1)

            # New pool instance restores persisted disabled flag.
            pool2, _, remote2, _, _ = self._build_pool(broker_state=broker, state_path=state_path)
            self.assertFalse(remote2.user_enabled)


class BatchSplitAndMultiTaskTests(unittest.IsolatedAsyncioTestCase):
    async def test_batch_splits_across_two_cards_and_keeps_deterministic_order_and_seeds(self):
        # Card 1 (index 0) finishes slower than Card 2 (index 1); persisted order & seeds must stay [0, 1].
        slow_started = asyncio.Event()
        fast_done = asyncio.Event()
        concurrent_overlap = False

        class DualProvider:
            def __init__(self):
                self.in_flight = 0
                self.max_concurrent = 0

            async def generate(self, request):
                nonlocal concurrent_overlap
                self.in_flight += 1
                self.max_concurrent = max(self.max_concurrent, self.in_flight)
                try:
                    if request.seed == 100:
                        slow_started.set()
                        await fast_done.wait()
                        return MediaOutput(png_b64((10, 0, 0)), "image")
                    await slow_started.wait()
                    concurrent_overlap = True
                    fast_done.set()
                    return MediaOutput(png_b64((0, 20, 0)), "image")
                finally:
                    self.in_flight -= 1

        provider = DualProvider()
        registry = ProviderRegistry()
        registry.register("dual", provider, seed_option="qwen_fixed_seed", parallelism=lambda wf: 2)
        catalog = WorkflowCatalog(
            {"qwen_image_21_t2i": {"provider": "dual", "output_type": "image", "parameters": [{"name": "count", "max": 4}]}},
            registry,
        )

        class MemRepo:
            def __init__(self):
                self.images = []
                self.seeds = []

            def persist(self, ctx, images, *, replace_existing=True, source_updates=None, seeds=None, append_results=False):
                if replace_existing:
                    self.images = list(images)
                    self.seeds = list(seeds or [])
                return "persisted"

            def discard(self, images):
                pass

        with tempfile.TemporaryDirectory() as tmp:
            engine = GenerationEngine(catalog, ArtifactStorage(tmp))
            repo = MemRepo()
            events = []
            pub = EventPublisher()
            pub.subscribe(events.append)
            coord = GenerationCoordinator(engine, repo, pub, tasks=TaskManager(capacity_provider=lambda p, w: 2))
            params = GenerationParameters("dual test", workflow="qwen_image_21_t2i", count=2, workflow_options={"qwen_fixed_seed": 100})
            task = coord.reserve(TaskContext(1, "t-batch", "qwen_image_21_t2i", "s1", "m1-reply"), params)
            await coord.run(task, params)

            self.assertTrue(concurrent_overlap)
            self.assertEqual(provider.max_concurrent, 2)
            # Even though seed 101 finished before seed 100, final persisted seeds must be strictly [100, 101].
            self.assertEqual(repo.seeds, [100, 101])
            self.assertEqual(len(repo.images), 2)
            # Verify image 0 has color (10, 0, 0) and image 1 has color (0, 20, 0).
            with Image.open(Path(tmp) / repo.images[0].removeprefix("/uploads/")) as im0:
                self.assertEqual(im0.getpixel((0, 0))[:3], (10, 0, 0))
            with Image.open(Path(tmp) / repo.images[1].removeprefix("/uploads/")) as im1:
                self.assertEqual(im1.getpixel((0, 0))[:3], (0, 20, 0))

    async def test_task_manager_allows_two_sessions_concurrently_and_blocks_same_session(self):
        manager = TaskManager(
            pool_classifier=lambda wf: "comfyui" if wf.startswith("qwen") or wf.startswith("minimax") else "cloud",
            capacity_provider=lambda pool, wf: 2 if pool == "comfyui" else 4,
        )
        t1 = manager.reserve(TaskContext(1, "t1", "minimax_h3", "session-a", "m1-reply"))
        # Same session rejected
        with self.assertRaisesRegex(TaskBusyError, "当前会话"):
            manager.reserve(TaskContext(1, "t-dup", "qwen_image_21_t2i", "session-a", "m2-reply"))
        # Different session allowed on second GPU
        t2 = manager.reserve(TaskContext(1, "t2", "qwen_image_21_t2i", "session-b", "m3-reply"))
        # Third ComfyUI task hits capacity 2
        with self.assertRaisesRegex(TaskBusyError, "2/2"):
            manager.reserve(TaskContext(1, "t3", "qwen_image_21_t2i", "session-c", "m4-reply"))
        # Cloud workflow does not consume ComfyUI GPU slot
        t_cloud = manager.reserve(TaskContext(1, "t-cloud", "gpt_image", "session-d", "m5-reply"))
        self.assertEqual(len(manager.active_snapshots(1)), 3)

        # Stopping without task_id when multiple user tasks are running asks for explicit task_id
        with self.assertRaises(TaskConflictError):
            manager.request_cancel(1)
        # Stopping specific task_id cancels only that task
        cancelled, first = manager.request_cancel(1, "t2")
        self.assertIs(cancelled, t2)
        self.assertTrue(first)
        self.assertFalse(t1.cancel_requested)
        manager.finish(t2, "cancelled")
        manager.finish(t1, "completed")
        manager.finish(t_cloud, "completed")


class GpuBrokerLogicTests(unittest.TestCase):
    def test_game_detection_catches_games_and_ignores_wallpaper_engine_and_browsers(self):
        procs = [
            {"pid": 1, "name": "wallpaper64.exe", "path": r"E:\SteamLibrary\steamapps\common\wallpaper_engine\wallpaper64.exe"},
            {"pid": 2, "name": "chrome.exe", "path": r"C:\Program Files\Google\Chrome\Application\chrome.exe"},
            {"pid": 3, "name": "steamwebhelper.exe", "path": r"C:\Program Files (x86)\Steam\bin\cef\steamwebhelper.exe"},
        ]
        self.assertEqual(detect_game_processes(procs), [])

        procs.append({
            "pid": 4,
            "name": "ZenlessZoneZero.exe",
            "path": r"C:\Program Files\miHoYo Launcher\games\ZenlessZoneZero Game\ZenlessZoneZero.exe",
        })
        self.assertEqual(detect_game_processes(procs), ["ZenlessZoneZero.exe"])

    def test_broker_lease_triggers_comfyui_free_and_expires(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            broker = BrokerState({"token": "tok", "idle_free_seconds": 180}, state_path)
            freed_calls = []
            with (
                patch("tools.gpu_broker.broker.query_gpu_metrics", return_value={
                    "gpu_name": "RTX 4090", "vram_total_mb": 24564, "vram_used_mb": 16000,
                    "vram_free_mb": 8564, "gpu_util_pct": 4, "temperature_c": 40,
                }),
                patch("tools.gpu_broker.broker.query_gpu_processes", return_value=[]),
                patch.object(broker, "_probe_comfyui", return_value={
                    "online": True, "running_count": 0, "pending_count": 0,
                    "torch_vram_total_mb": 14000, "torch_vram_free_mb": 0, "comfy_vram_free_mb": 8564,
                }),
                patch.object(broker, "free_comfyui_vram", side_effect=lambda **kw: freed_calls.append(kw) or {"ok": True, "freed": True}),
            ):
                lease = broker.acquire_lease(owner="qwen4-35b", purpose="serve LLM", ttl_seconds=60, preempt_comfyui=True)
                self.assertTrue(lease["comfyui_freed"])
                self.assertEqual(len(freed_calls), 1)
                snap = broker.get_snapshot(fresh=True)
                self.assertEqual(len(snap["leases"]), 1)
                self.assertEqual(snap["vram"]["external_used_mb"], 2000)
                self.assertEqual(snap["vram"]["comfyui_usable_mb"], 22564)

                self.assertTrue(broker.release_lease(lease["lease_id"]))
                self.assertEqual(broker.get_snapshot(fresh=True)["leases"], [])


class ServiceNodesAndAgentSlotHttpTests(unittest.TestCase):
    def test_service_nodes_endpoints_auth_toggle_free_and_dual_slot(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from server.ai_draw_service import get_ai_draw_service
        from server.api.agent import router as agent_router
        from server.api.service import router as service_router
        from server.auth import get_current_user

        broker = {"payload": make_broker_payload()}
        local_req = FakeNodeRequest("local-5070ti")
        remote_req = FakeNodeRequest("lan-4090")
        local_node = ComfyUINode(
            ComfyUINodeConfig(id="local", label="RTX 5070 Ti", host="comfyui", port=8188, is_local=True, priority=50),
            local_req,
        )
        remote_node = ComfyUINode(
            ComfyUINodeConfig(
                id="lan-4090", label="RTX 4090", host="192.168.100.236", port=8188, is_local=False, priority=100,
                broker_url="http://192.168.100.236:18189", broker_token="tok",
            ),
            remote_req,
        )

        async def fetch_broker(url, token):
            return dict(broker["payload"])

        async def post_broker(url, token, path, body):
            return {"ok": True, "freed": True}

        pool = ComfyUINodePool([local_node, remote_node], broker_fetcher=fetch_broker, broker_poster=post_broker)
        asyncio.run(pool.refresh_all())

        tasks = TaskManager(
            pool_classifier=lambda wf: "comfyui",
            capacity_provider=lambda pk, wf: pool.schedulable_capacity(wf),
        )
        events = EventPublisher()
        fake_service = SimpleNamespace(
            comfyui_pool=pool,
            events=events,
            generation=SimpleNamespace(tasks=tasks),
            get_comfyui_nodes=lambda *, refresh=False: asyncio.sleep(0, result={
                "nodes": pool.list_nodes(), "multi_node": pool.is_multi_node, "capacity": pool.schedulable_capacity(),
            }),
            toggle_comfyui_node=lambda nid, en, *, free_vram=False: pool.toggle_node(nid, en, free_vram=free_vram),
            free_comfyui_node_vram=lambda nid: pool.free_node_vram(nid),
        )

        async def free_wrapper(nid):
            freed = await pool.free_node_vram(nid)
            return {"freed": freed, "nodes": pool.list_nodes()}

        fake_service.free_comfyui_node_vram = free_wrapper

        app = FastAPI()
        app.include_router(service_router, prefix="/api")
        app.include_router(agent_router, prefix="/api")
        app.dependency_overrides[get_ai_draw_service] = lambda: fake_service

        # Unauthenticated request rejected.
        anon = TestClient(app)
        self.assertEqual(anon.get("/api/service/nodes").status_code, 401)

        user_box = {"id": 1, "username": "owner"}
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(**user_box)
        client = TestClient(app)

        nodes_resp = client.get("/api/service/nodes").json()
        self.assertTrue(nodes_resp["multi_node"])
        self.assertEqual(nodes_resp["capacity"], 2)
        self.assertEqual([n["id"] for n in nodes_resp["nodes"]], ["lan-4090", "local"])

        # Dual-card slot: 1 active task still leaves slot free for second card.
        t1 = tasks.reserve(TaskContext(1, "t1", "minimax_h3", "s1", "m1-reply"))
        slot_one = client.get("/api/agent/slot").json()
        self.assertFalse(slot_one["busy"])
        self.assertEqual((slot_one["active_count"], slot_one["capacity"]), (1, 2))

        # 2 active tasks fills both cards -> busy=True.
        t2 = tasks.reserve(TaskContext(1, "t2", "qwen_image_21_t2i", "s2", "m2-reply"))
        slot_two = client.get("/api/agent/slot").json()
        self.assertTrue(slot_two["busy"])
        self.assertEqual((slot_two["active_count"], slot_two["capacity"]), (2, 2))
        tasks.finish(t1, "completed")
        tasks.finish(t2, "completed")

        # Cannot disable local fallback node.
        self.assertEqual(client.post("/api/service/nodes/local/toggle", json={"enabled": False}).status_code, 400)
        # Unknown node returns 404.
        self.assertEqual(client.post("/api/service/nodes/nope/toggle", json={"enabled": False}).status_code, 404)

        # Toggle 4090 off and free VRAM.
        toggled = client.post("/api/service/nodes/lan-4090/toggle", json={"enabled": False, "free_vram": True})
        self.assertEqual(toggled.status_code, 200)
        self.assertFalse(toggled.json()["node"]["enabled"])
        self.assertTrue(toggled.json()["freed"])

        # Free endpoint works cleanly.
        freed = client.post("/api/service/nodes/lan-4090/free")
        self.assertEqual(freed.status_code, 200)
        self.assertTrue(freed.json()["freed"])


if __name__ == "__main__":
    unittest.main()
