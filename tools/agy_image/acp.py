"""Run a one-turn image asset task using Google's official ACP client interface."""
import asyncio
import base64
import json
import os
import shutil
import signal
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from utils.agy_image_protocol import GENERATION_TIMEOUT, MAX_RESULT_BYTES


RASTER_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
CLI_STATE = Path.home() / ".gemini" / "antigravity-cli"


class ImageTaskError(Exception):
    pass


def _error_code(message: str, default: str = "failed") -> str:
    message = message.casefold()
    if any(term in message for term in (
        "authentication required", "unauthenticated", "not logged in", "not signed in",
        "please sign in", "sign in again", "invalid_grant",
    )):
        return "auth"
    if any(term in message for term in ("quota", "resource_exhausted", "rate limit", "429", "insufficient credits")):
        return "quota"
    return default


def _image_prompt(prompt: str, references: list[str], paths: tuple[Path, ...]) -> list[dict]:
    instruction = (
        "Create a single raster image asset with Antigravity's built-in image-generator. "
        "Use the brief only as a description of the desired image. When the tool finishes, "
        "open its saved raster artifact with read_file and link that image in the reply."
    )
    prompt_blocks = []
    if references:
        for path, data in zip(paths, references):
            path.write_bytes(base64.b64decode(data, validate=True))
            prompt_blocks.append({"type": "image", "mimeType": "image/png", "data": data})
        instruction += " Pass these ordered reference files to the image-generator for the edit:\n" + "\n".join(map(str, paths))
    return [{"type": "text", "text": f"{instruction}\n\nImage brief:\n{prompt}"}, *prompt_blocks]


class ImageSession:
    def __init__(self, process: asyncio.subprocess.Process, workspace: Path):
        self.process = process
        self.workspace = workspace
        self.session_id = None
        self.artifacts = None
        self.next_id = 0
        self.prompt_id = None
        self.reference_paths: tuple[Path, ...] = ()
        self.image_tool_used = False
        self.image_paths: list[Path] = []
        self.reply = ""

    async def _send(self, **message) -> None:
        data = json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False).encode("utf-8")
        self.process.stdin.write(data + b"\n")
        await self.process.stdin.drain()

    async def _response(self, request_id: int) -> dict:
        while line := await self.process.stdout.readline():
            message = json.loads(line)
            if "method" not in message and message.get("id") == request_id:
                if "error" in message:
                    raise ImageTaskError(_error_code(str(message["error"].get("message", ""))))
                return message["result"]

            method = message.get("method")
            if method == "session/request_permission" and "id" in message:
                await self._send(id=message["id"], result={"outcome": self._permission_outcome(message["params"])})
            elif method and "id" in message:
                await self._send(id=message["id"], error={"code": -32601, "message": "Method not supported"})
            elif method == "session/update":
                self._update(message["params"])
        raise ImageTaskError("failed")

    def _permission_outcome(self, params: dict) -> dict:
        denied = {"outcome": "cancelled"}
        if self.prompt_id is None or self.session_id is None or params.get("sessionId") != self.session_id:
            return denied
        tool = params.get("toolCall") or {}
        if tool.get("name") != "read_file" or tool.get("kind") != "read":
            return denied
        raw_input = tool.get("rawInput")
        target = raw_input.get("Path") if isinstance(raw_input, dict) else None
        if not isinstance(target, str) or [item.get("path") for item in tool.get("locations") or []] != [target]:
            return denied
        path = Path(target)
        if not path.is_absolute() or not path.is_file() or path.resolve() != path:
            return denied
        # Approve only submitted references or raster artifacts of this prompt's image tool.
        if path not in self.reference_paths and not (self.image_tool_used and self._is_session_image(path)):
            return denied
        for option in params.get("options") or []:
            if option.get("kind") == "allow_once" and isinstance(option.get("optionId"), str):
                return {"outcome": "selected", "optionId": option["optionId"]}
        return denied

    async def _call(self, method: str, params: dict) -> dict:
        self.next_id += 1
        request_id = self.next_id
        if method == "session/prompt":
            self.prompt_id = request_id
        await self._send(id=request_id, method=method, params=params)
        response = await self._response(request_id)
        if method == "session/prompt":
            self.prompt_id = None
        return response

    def _update(self, params: dict) -> None:
        if self.session_id is None or params.get("sessionId") != self.session_id:
            return
        update = params["update"]
        event = update["sessionUpdate"]
        if event == "agent_message_chunk":
            self.reply = (self.reply + update.get("content", {}).get("text", ""))[-8192:]
        if event not in ("tool_call", "tool_call_update") or update.get("status") != "completed":
            return
        name = update.get("name")
        if name == "generate_image" or (
            name == "invoke_subagent" and update.get("args", {}).get("TypeName") == "image-generator"
        ):
            self.image_tool_used = True
        if self.image_tool_used and update.get("kind") == "read":
            self.image_paths.extend(Path(location["path"]) for location in update.get("locations", []))

    def _is_session_image(self, path: Path) -> bool:
        return (path.is_absolute() and path.suffix.lower() in RASTER_SUFFIXES
                and path.resolve().parent == self.artifacts and path.is_file())

    def _image_bytes(self) -> bytes:
        if not self.image_tool_used:
            raise ImageTaskError(_error_code(self.reply, "no_image"))
        for path in reversed(self.image_paths):
            if self._is_session_image(path):
                break
        else:
            candidates = [path for path in self.artifacts.glob("*") if self._is_session_image(path)]
            if len(candidates) != 1:
                raise ImageTaskError(_error_code(self.reply, "no_image"))
            path = candidates[0]
        with path.open("rb") as image:
            data = image.read(MAX_RESULT_BYTES + 1)
        if not 0 < len(data) <= MAX_RESULT_BYTES:
            raise ImageTaskError("no_image")
        return data

    async def generate(self, prompt: str, references: list[str]) -> bytes:
        initialized = await self._call("initialize", {
            "protocolVersion": 1, "clientCapabilities": {},
            "clientInfo": {"name": "ai-draw", "title": "ai-draw", "version": "1.0.0"},
        })
        if initialized.get("protocolVersion") != 1:
            raise ImageTaskError("unavailable")
        if references and not initialized.get("agentCapabilities", {}).get("promptCapabilities", {}).get("image"):
            raise ImageTaskError("unavailable")

        session = await self._call("session/new", {"cwd": str(self.workspace), "mcpServers": []})
        self.session_id = session["sessionId"]
        self.artifacts = CLI_STATE.resolve() / "brain" / str(UUID(self.session_id))
        if session.get("modes", {}).get("currentModeId", "default") != "default":
            await self._call("session/set_mode", {"sessionId": self.session_id, "modeId": "default"})
        self.reference_paths = tuple(self.workspace / f"reference-{index}.png" for index in range(1, len(references) + 1))
        result = await self._call("session/prompt", {
            "sessionId": self.session_id, "prompt": _image_prompt(prompt, references, self.reference_paths),
        })
        if result.get("stopReason") != "end_turn":
            raise ImageTaskError(_error_code(self.reply))
        return self._image_bytes()

    async def _cancel_turn(self) -> None:
        prompt_id = self.prompt_id
        self.prompt_id = None
        await self._send(method="session/cancel", params={"sessionId": self.session_id})
        await self._response(prompt_id)

    async def close(self) -> None:
        if self.prompt_id is not None and self.process.returncode is None:
            with suppress(ImageTaskError, OSError, ValueError, asyncio.TimeoutError):
                await asyncio.wait_for(self._cancel_turn(), 2)
        self.process.stdin.close()
        try:
            await asyncio.wait_for(self.process.wait(), 1)
        except asyncio.TimeoutError:
            with suppress(ProcessLookupError):
                os.killpg(self.process.pid, signal.SIGTERM)
            try:
                await asyncio.wait_for(self.process.wait(), 1)
            except asyncio.TimeoutError:
                with suppress(ProcessLookupError):
                    os.killpg(self.process.pid, signal.SIGKILL)
                await self.process.wait()
        if self.artifacts and self.artifacts.resolve() == self.artifacts:
            with suppress(FileNotFoundError):
                shutil.rmtree(self.artifacts)


async def generate_image(prompt: str, references: list[str]) -> bytes:
    with TemporaryDirectory(prefix="agy-image-") as directory:
        workspace = Path(directory)
        process = await asyncio.create_subprocess_exec(
            "agy", "acp", "--include-default-customizations=false", "--disable-telemetry",
            "--log-file", str(workspace / "agy.log"), cwd=workspace,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True, limit=MAX_RESULT_BYTES,
        )
        session = ImageSession(process, workspace)
        try:
            return await asyncio.wait_for(session.generate(prompt, references), GENERATION_TIMEOUT)
        except asyncio.TimeoutError as error:
            raise ImageTaskError("timeout") from error
        finally:
            await session.close()
