"""Private image-only socket server for ai-draw's Antigravity adapter."""
import asyncio
import json
import os
import signal
from contextlib import suppress
from pathlib import Path

from .acp import ImageTaskError, generate_image
from utils.agy_image_protocol import MAX_REFERENCES, MAX_REQUEST_BYTES, SOCKET_PATH, read_frame, write_frame


def _parse_request(payload: bytes) -> tuple[str, list[str]]:
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise ValueError("Invalid Antigravity request")
    prompt, references = data.get("prompt"), data.get("references")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("Invalid Antigravity image brief")
    if not isinstance(references, list) or len(references) > MAX_REFERENCES or not all(isinstance(item, str) for item in references):
        raise ValueError("Invalid Antigravity image reference list")
    return prompt, references


async def _while_connected(reader: asyncio.StreamReader, prompt: str, references: list[str]) -> bytes:
    image = asyncio.create_task(generate_image(prompt, references))
    disconnect = asyncio.create_task(reader.read(1))
    try:
        done, _ = await asyncio.wait({image, disconnect}, return_when=asyncio.FIRST_COMPLETED)
        if image not in done:
            raise ImageTaskError("cancelled")
        return image.result()
    finally:
        disconnect.cancel()
        image.cancel()
        await asyncio.gather(disconnect, image, return_exceptions=True)


class Runner:
    def __init__(self):
        self.slot = asyncio.Lock()

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            try:
                prompt, references = _parse_request(await asyncio.wait_for(read_frame(reader, MAX_REQUEST_BYTES), 20))
                if self.slot.locked():
                    raise ImageTaskError("busy")
                async with self.slot:
                    image = await _while_connected(reader, prompt, references)
            except ImageTaskError as error:
                await write_frame(writer, str(error).encode("ascii"))
            except (ValueError, KeyError, OSError, asyncio.TimeoutError, asyncio.IncompleteReadError):
                await write_frame(writer, b"failed")
            else:
                await write_frame(writer, b"image")
                await write_frame(writer, image)
        except OSError:
            pass
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()


async def main() -> None:
    os.umask(0o077)
    socket = Path(SOCKET_PATH)
    socket.unlink(missing_ok=True)
    stopped = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stopped.set)
    server = await asyncio.start_unix_server(Runner().handle, path=socket)
    socket.chmod(0o600)
    print("Antigravity image runner ready", flush=True)
    try:
        async with server:
            await stopped.wait()
    finally:
        socket.unlink(missing_ok=True)


if __name__ == "__main__":
    asyncio.run(main())
