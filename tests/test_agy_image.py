import asyncio
import base64
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from server.ai_draw_service import get_ai_draw_service
from server.api.generation import get_generation_coordinator, router as generation_router
from server.api.service import router as service_router
from server.auth import get_current_user, get_current_user_optional
from server.database import get_db
from server.generation.agy_image import AgyImageProvider
from server.generation.contracts import GenerationParameters, ProviderInput
from tools.agy_image.acp import ImageSession, ImageTaskError
from tools.agy_image.worker import Runner
from utils.agy_image_protocol import ERROR_MESSAGES, WORKFLOW
from utils.config_loader import get_config


def image_bytes(color, format="PNG"):
    buffer = BytesIO()
    Image.new("RGB", (4, 3), color).save(buffer, format=format)
    return buffer.getvalue()


class AgyImageAccessTests(unittest.TestCase):
    def setUp(self):
        self.user = SimpleNamespace(id=1)
        self.config = SimpleNamespace(
            agy_image=SimpleNamespace(owner_id=1),
            workflow_defaults=get_config().workflow_defaults,
        )
        config = patch("utils.config_loader.get_config", return_value=self.config)
        config.start()
        self.addCleanup(config.stop)

        app = FastAPI()
        app.include_router(generation_router, prefix="/api/media")
        app.include_router(service_router, prefix="/api")
        self.generation = SimpleNamespace(reserve=Mock(), run=AsyncMock())
        self.service = SimpleNamespace(catalog=SimpleNamespace(list=lambda: [
            {"key": self.config.workflow_defaults.current_workflow_type}, {"key": WORKFLOW},
        ]), switch_workflow=Mock())
        app.dependency_overrides[get_ai_draw_service] = lambda: self.service
        app.dependency_overrides[get_generation_coordinator] = lambda: self.generation
        app.dependency_overrides[get_current_user] = lambda: self.user
        app.dependency_overrides[get_current_user_optional] = lambda: self.user
        app.dependency_overrides[get_db] = lambda: None
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def assert_discovery(self, visible):
        response = self.client.get("/api/service/workflows")
        self.assertEqual(response.headers["Cache-Control"], "private, no-store")
        self.assertEqual(any(item["key"] == WORKFLOW for item in response.json()["workflows"]), visible)
        metadata = self.client.get("/api/service/workflow/defaults").json()["defaults"]["workflow_metadata"]
        self.assertEqual(WORKFLOW in metadata, visible)

    def test_owner_can_discover_and_submit(self):
        self.assert_discovery(True)
        result = self.client.post("/api/media/generate", json={"workflow": WORKFLOW, "prompt": "图案"})
        self.assertEqual(result.status_code, 200, result.text)
        self.generation.reserve.assert_called_once()
        self.assertEqual(self.generation.reserve.call_args.args[0].user_id, 1)

    def test_other_account_and_anonymous_discovery(self):
        self.user = SimpleNamespace(id=2)
        self.assert_discovery(False)
        self.assertEqual(self.client.get(f"/api/service/loras?workflow={WORKFLOW}").status_code, 404)
        result = self.client.post("/api/media/generate", json={"workflow": WORKFLOW, "prompt": "图案"})
        self.assertEqual(result.status_code, 403)
        self.generation.reserve.assert_not_called()
        self.user = None
        self.assert_discovery(False)

    def test_disabled_for_owner_and_excluded_from_global_switch(self):
        response = self.client.post(f"/api/service/workflow/switch?workflow_type={WORKFLOW}")
        self.assertEqual(response.status_code, 422)
        self.service.switch_workflow.assert_not_called()
        self.config.agy_image.owner_id = None
        self.assert_discovery(False)
        response = self.client.post("/api/media/generate", json={"workflow": WORKFLOW, "prompt": "图案"})
        self.assertEqual(response.status_code, 403)
        self.generation.reserve.assert_not_called()


class AgyImageTransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        workdir = TemporaryDirectory()
        self.addCleanup(workdir.cleanup)
        socket = str(Path(workdir.name) / "generate.sock")
        self.runner = Runner()
        self.server = await asyncio.start_unix_server(self.runner.handle, path=socket)
        self.provider = AgyImageProvider(socket)
        self.request = ProviderInput(GenerationParameters(prompt="图案", workflow=WORKFLOW), ())

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()

    async def test_keeps_reference_order_and_converts_result_to_png(self):
        references = tuple(base64.b64encode(image_bytes(color)).decode() for color in ("red", "blue"))
        request = ProviderInput(GenerationParameters(prompt="修改 @图片3", workflow=WORKFLOW), (references[0], None, references[1]))
        generator = AsyncMock(return_value=image_bytes("green", "JPEG"))
        with patch("tools.agy_image.worker.generate_image", generator):
            result = await self.provider.generate(request)
        brief, attachments = generator.call_args.args
        self.assertEqual(brief, "修改 第2张参考图")
        with Image.open(BytesIO(base64.b64decode(attachments[0]))) as first, \
                Image.open(BytesIO(base64.b64decode(attachments[1]))) as second:
            self.assertEqual(first.getpixel((0, 0)), (255, 0, 0, 255))
            self.assertEqual(second.getpixel((0, 0)), (0, 0, 255, 255))
        with Image.open(BytesIO(result.content)) as image:
            self.assertEqual((result.kind, image.format, image.size), ("image", "PNG", (4, 3)))

    async def test_cancellation_waits_for_runner_cleanup(self):
        started = asyncio.Event()
        cleaned = asyncio.Event()

        async def running(*_args):
            try:
                started.set()
                await asyncio.Future()
            finally:
                await asyncio.sleep(0)
                cleaned.set()

        with patch("tools.agy_image.worker.generate_image", running):
            task = asyncio.create_task(self.provider.generate(self.request))
            await asyncio.wait_for(started.wait(), 2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
        self.assertTrue(cleaned.is_set())
        self.assertFalse(self.runner.slot.locked())

    async def test_runner_errors_and_corrupt_results_are_reported(self):
        for status in ("auth", "quota", "timeout"):
            with self.subTest(status=status), patch("tools.agy_image.worker.generate_image", side_effect=ImageTaskError(status)):
                with self.assertRaisesRegex(RuntimeError, ERROR_MESSAGES[status]):
                    await self.provider.generate(self.request)
        with patch("tools.agy_image.worker.generate_image", return_value=b"invalid image"):
            with self.assertRaisesRegex(RuntimeError, ERROR_MESSAGES["no_image"]):
                await self.provider.generate(self.request)


class AgyImageArtifactTests(unittest.TestCase):
    def test_result_must_come_from_the_current_image_tool_session(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            artifacts = root / "current-session"
            artifacts.mkdir()
            outside = root / "older-image.png"
            outside.write_bytes(image_bytes("red"))
            alias = artifacts / "outside.png"
            alias.symlink_to(outside)
            session = ImageSession(None, root)
            session.artifacts = artifacts
            session.image_paths = [outside, alias]
            session.image_tool_used = True
            with self.assertRaisesRegex(ImageTaskError, "no_image"):
                session._image_bytes()

            fresh = image_bytes("blue")
            (artifacts / "new-image.png").write_bytes(fresh)
            session.image_tool_used = False
            with self.assertRaisesRegex(ImageTaskError, "no_image"):
                session._image_bytes()
            session.image_tool_used = True
            self.assertEqual(session._image_bytes(), fresh)

            (artifacts / "another-candidate.png").write_bytes(image_bytes("red"))
            with self.assertRaisesRegex(ImageTaskError, "no_image"):
                session._image_bytes()
            session.session_id = "current"
            session._update({"sessionId": "current", "update": {
                "sessionUpdate": "tool_call_update", "status": "completed", "kind": "read",
                "locations": [{"path": str(artifacts / "new-image.png")}],
            }})
            self.assertEqual(session._image_bytes(), fresh)


class AgyImagePermissionTests(unittest.TestCase):
    def test_approves_only_one_time_reads_of_current_prompt_images(self):
        with TemporaryDirectory() as directory:
            workdir = Path(directory).resolve()
            reference = workdir / "reference-1.png"
            reference.write_bytes(image_bytes("blue"))
            unrelated = workdir / "unrelated.png"
            unrelated.write_bytes(image_bytes("red"))
            artifacts = workdir / "current-artifacts"
            artifacts.mkdir()
            generated = artifacts / "final.png"
            generated.write_bytes(image_bytes("green"))
            metadata = artifacts / "private.md"
            metadata.write_text("other data")
            session = ImageSession(None, workdir)
            session.session_id = "current"
            session.prompt_id = 3
            session.reference_paths = (reference,)
            session.artifacts = artifacts

            def request(path=reference, *, kind="read", name="read_file", session_id="current", option="allow_once", location=None):
                return {
                    "sessionId": session_id,
                    "toolCall": {"kind": kind, "name": name,
                                 "rawInput": {"Path": str(path)}, "locations": [{"path": str(location or path)}]},
                    "options": [{"kind": option, "optionId": "allow"}],
                }

            self.assertEqual(session._permission_outcome(request()), {"outcome": "selected", "optionId": "allow"})
            self.assertEqual(session._permission_outcome(request(generated)), {"outcome": "cancelled"})
            session.image_tool_used = True
            self.assertEqual(session._permission_outcome(request(generated)), {"outcome": "selected", "optionId": "allow"})
            for params in (
                request(unrelated), request(metadata), request(kind="edit"), request(name="run_command"),
                request(session_id="other"), request(option="allow_always"), request(unrelated, location=reference),
            ):
                self.assertEqual(session._permission_outcome(params), {"outcome": "cancelled"})
            reference.unlink()
            reference.symlink_to(unrelated)
            self.assertEqual(session._permission_outcome(request()), {"outcome": "cancelled"})
            session.prompt_id = None
            reference.unlink()
            reference.write_bytes(image_bytes("blue"))
            self.assertEqual(session._permission_outcome(request()), {"outcome": "cancelled"})
