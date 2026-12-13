"""Private, length-prefixed messages between ai-draw and the Antigravity runner."""
import asyncio

WORKFLOW = "agy_image"
SOCKET_PATH = "/run/agy-image/generate.sock"
MAX_REFERENCES = 3
MAX_REQUEST_BYTES = 72 * 1024 * 1024
MAX_RESULT_BYTES = 32 * 1024 * 1024
GENERATION_TIMEOUT = 300
STOP_TIMEOUT = 8

ERROR_MESSAGES = {
    "auth": "Antigravity 登录已失效，请在生图服务中重新登录",
    "quota": "Antigravity 订阅额度不足，请等额度恢复后再试",
    "timeout": "Antigravity 生图超时，请重试",
    "unavailable": "Antigravity 生图服务暂不可用",
    "busy": "Antigravity 正在结束上一轮生成，请稍后重试",
    "no_image": "Antigravity 未返回有效图片，请检查描述后重试",
    "failed": "Antigravity 生图失败，请稍后重试",
}


async def read_frame(reader: asyncio.StreamReader, limit: int) -> bytes:
    size = int.from_bytes(await reader.readexactly(4), "big")
    if not 0 < size <= limit:
        raise ValueError("Invalid Antigravity message size")
    return await reader.readexactly(size)


async def write_frame(writer: asyncio.StreamWriter, data: bytes) -> None:
    writer.write(len(data).to_bytes(4, "big"))
    writer.write(data)
    await writer.drain()
