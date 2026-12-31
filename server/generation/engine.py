"""Shared preparation and output pipeline, independent of provider-specific APIs."""
import asyncio
import base64
import inspect
from dataclasses import replace
from io import BytesIO
from typing import Callable, Optional

from PIL import Image
from comfyui.comfyui_service import comfyui_execution_context
from comfyui.structures.seed import round_seeds
from utils.image_reference import normalize_image_reference
from utils.reference_video import resolve_reference_video

from .contracts import GenerationParameters, ProviderInput, TaskContext
from .storage import ArtifactStorage
from .workflows import WorkflowCatalog


class GenerationEngine:
    def __init__(self, catalog: WorkflowCatalog, storage: ArtifactStorage):
        self.catalog = catalog
        self.storage = storage

    def validate(self, parameters: GenerationParameters) -> None:
        self.catalog.validate(parameters)

    async def prepare(self, parameters: GenerationParameters, progress: Callable[[str], None]) -> GenerationParameters:
        enrich = self.catalog.registration(parameters.workflow).enrich
        if enrich is None:
            return parameters
        request, _ = await asyncio.to_thread(self._provider_input, parameters)
        prepared = await enrich(request, progress)
        self.catalog.validate(prepared)
        return prepared

    def _provider_input(self, parameters, *, task_id: Optional[str] = None):
        metadata = self.catalog.metadata(parameters.workflow)
        references = [
            normalize_image_reference(value, str(self.storage.upload_dir), f"参考图 {index + 1}") if value else None
            for index, value in enumerate(parameters.reference_images or ())
        ]
        end_reference = (
            normalize_image_reference(parameters.reference_image_end, str(self.storage.upload_dir), "尾帧参考图")
            if parameters.reference_image_end else None
        )
        size = None
        if metadata.get("supports_original_size"):
            first = references[0] if references else None
            if parameters.use_original_size and first:
                with Image.open(BytesIO(base64.b64decode(first))) as image:
                    size = image.size
            elif not parameters.use_original_size and parameters.width and parameters.height:
                size = (parameters.width, parameters.height)
        motion_images = tuple(
            normalize_image_reference(value, str(self.storage.upload_dir), f"动作参考 {index + 1}")
            for index, value in enumerate(parameters.motion_reference_images or ())
        )
        motion_video = (
            str(resolve_reference_video(parameters.motion_reference_video, self.storage.upload_dir))
            if parameters.motion_reference_video else None
        )
        return (
            ProviderInput(
                parameters, tuple(references), end_reference, motion_images,
                motion_video=motion_video, task_id=task_id,
            ),
            size,
        )

    async def generate(
        self,
        parameters: GenerationParameters,
        context: TaskContext,
        on_artifact: Callable[[str, int, int, Optional[int]], None],
        check_cancelled: Callable[[], None],
    ) -> list[str]:
        parameters = parameters.for_provider()
        metadata = self.catalog.metadata(parameters.workflow)
        registration = self.catalog.registration(parameters.workflow)
        if registration.prepare:
            registration.prepare(parameters.workflow)

        provider_input, target_size = await asyncio.to_thread(
            self._provider_input, parameters, task_id=context.task_id,
        )
        # A fixed seed counts up per result (seed, seed + 1, ...); random mode draws a seed for every result.
        seeds = (
            round_seeds(parameters.workflow_options, registration.seed_option, parameters.count)
            if registration.seed_option else None
        )
        expected = metadata.get("output_type", "image")
        resize_mode = metadata.get("output_resize_mode", "cover")
        parent_runner = asyncio.current_task()

        async def run_one(index: int) -> tuple[int, str]:
            check_cancelled()
            request = provider_input if seeds is None else replace(provider_input, seed=seeds[index])
            with comfyui_execution_context(
                workflow_type=parameters.workflow, task_id=context.task_id, parent_runner=parent_runner,
            ):
                output = await registration.provider.generate(request)
            check_cancelled()
            if output.kind != expected or not output.content:
                raise RuntimeError(f"生成服务返回了无效的 {expected} 结果")
            url = await self.storage.save(
                output, context.user_id, target_size, resize_mode=resize_mode,
            )
            # Register each file immediately so later failures or cancellation preserve/clean accurately.
            on_artifact(url, index, parameters.count, request.seed)
            return index, url

        max_workers = 1
        if parameters.count > 1 and registration.parallelism is not None:
            try:
                max_workers = max(1, min(parameters.count, int(registration.parallelism(parameters.workflow))))
            except Exception:
                max_workers = 1

        if max_workers <= 1:
            results = []
            for index in range(parameters.count):
                _, url = await run_one(index)
                results.append(url)
            return results

        # Multi-GPU batch split: pull (index) from shared queue so faster cards naturally process more items,
        # while final list and persisted order remain deterministically sorted by original index.
        work_queue: asyncio.Queue[int] = asyncio.Queue()
        for index in range(parameters.count):
            work_queue.put_nowait(index)
        by_index: dict[int, str] = {}

        async def worker() -> None:
            while True:
                check_cancelled()
                try:
                    index = work_queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                _, url = await run_one(index)
                by_index[index] = url

        workers = [asyncio.create_task(worker()) for _ in range(max_workers)]
        try:
            await asyncio.gather(*workers)
        except BaseException:
            for w in workers:
                if not w.done():
                    w.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            raise
        return [by_index[index] for index in range(parameters.count)]

    async def interrupt(self, workflow: str, runner: asyncio.Task, task_id: Optional[str] = None) -> None:
        interrupt = self.catalog.registration(workflow).interrupt
        if not interrupt:
            return
        try:
            sig = inspect.signature(interrupt)
            if "task_id" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                await interrupt(runner, task_id=task_id)
                return
        except (TypeError, ValueError):
            pass
        await interrupt(runner)
