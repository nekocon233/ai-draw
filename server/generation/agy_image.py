"""Send an image asset task to the isolated official Antigravity CLI runner."""
import asyncio
import base64
import json
from contextlib import suppress
from io import BytesIO

from PIL import Image, ImageOps

from utils.agy_image_protocol import (
    ERROR_MESSAGES, GENERATION_TIMEOUT, MAX_REQUEST_BYTES, MAX_RESULT_BYTES,
    SOCKET_PATH, STOP_TIMEOUT, read_frame, write_frame,
)
from utils.image_mentions import resolve_image_mentions

from .contracts import MediaOutput, ProviderInput


def _png(image: Image.Image) -> bytes:
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _reference_data(encoded: str) -> str:
    with Image.open(BytesIO(base64.b64decode(encoded))) as original:
        image = ImageOps.exif_transpose(original).convert("RGBA")
        image.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
        return base64.b64encode(_png(image)).decode("ascii")


def _request_bytes(request: ProviderInput) -> bytes:
    prompt = resolve_image_mentions(request.parameters.prompt, request.images, "ordinal")
    payload = json.dumps({
        "prompt": prompt,
        "references": [_reference_data(image) for image in request.images if image],
    }, ensure_ascii=False).encode("utf-8")
    if len(payload) > MAX_REQUEST_BYTES:
        raise ValueError("Antigravity 的参考图过大，请缩小后重试")
    return payload


def _result_png(data: bytes) -> bytes:
    try:
        with Image.open(BytesIO(data), formats=["PNG", "JPEG", "WEBP"]) as original:
            if original.format == "PNG":
                original.verify()
                return data
            image = ImageOps.exif_transpose(original)
            return _png(image.convert("RGBA" if "A" in image.getbands() else "RGB"))
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
        raise RuntimeError(ERROR_MESSAGES["no_image"]) from error


async def _exchange(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, payload: bytes) -> bytes:
    await write_frame(writer, payload)
    status = (await read_frame(reader, 32)).decode("ascii")
    if status != "image":
        raise RuntimeError(ERROR_MESSAGES.get(status, ERROR_MESSAGES["failed"]))
    return await read_frame(reader, MAX_RESULT_BYTES)


class AgyImageProvider:
    def __init__(self, socket_path: str = SOCKET_PATH):
        self.socket_path = socket_path

    async def generate(self, request: ProviderInput) -> MediaOutput:
        payload = await asyncio.to_thread(_request_bytes, request)
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(self.socket_path), 5)
        except (OSError, asyncio.TimeoutError) as error:
            raise RuntimeError(ERROR_MESSAGES["unavailable"]) from error
        try:
            data = await asyncio.wait_for(_exchange(reader, writer, payload), GENERATION_TIMEOUT + STOP_TIMEOUT + 15)
        except (asyncio.CancelledError, asyncio.TimeoutError) as error:
            # End the request and wait for the runner to stop and reap the CLI.
            with suppress(OSError, asyncio.TimeoutError):
                writer.write_eof()
                await asyncio.wait_for(reader.read(1), STOP_TIMEOUT)
            if isinstance(error, asyncio.TimeoutError):
                raise RuntimeError(ERROR_MESSAGES["timeout"]) from error
            raise
        except (OSError, asyncio.IncompleteReadError, ValueError) as error:
            raise RuntimeError(ERROR_MESSAGES["unavailable"]) from error
        finally:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), 1)
            except (OSError, asyncio.TimeoutError):
                writer.transport.abort()
        return MediaOutput(await asyncio.to_thread(_result_png, data), "image")
