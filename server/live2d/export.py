"""Live2D 导出：浏览器逐帧画好分批传上来，这里合成 MP4、GIF、APNG 或精灵图。

没合成的帧放在工程目录的 render/{编号}/ 里，合成完就删；中途关掉页面留下的，下次导出时清理。
成品放进现有的 video、gif、apng、spritesheet 目录，沿用原来的归属和清理规则。
"""
import json
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Optional

from PIL import Image

from server.live2d.store import ProjectError, decode_png
from utils.file_storage import get_file_storage
from utils.video_frames import build_apng, build_gif, build_spritesheet

FORMATS = {"mp4": ("video", "mp4"), "gif": ("gif", "gif"), "apng": ("apng", "png"), "sheet": ("spritesheet", "png")}
RENDER_ID = re.compile(r"[0-9a-f]{32}")
COLOR = re.compile(r"#[0-9a-fA-F]{6}")
MAX_FRAMES = 900
MAX_EDGE = 4096
MAX_SHEET_EDGE = 16384
# MP4 边读边编码；其余三种要把全部帧放进内存
MAX_PIXELS = {"mp4": 3_000_000_000, "gif": 420_000_000, "apng": 420_000_000, "sheet": 180_000_000}
ABANDONED_SECONDS = 6 * 3600
FFMPEG_TIMEOUT = 900


def _renders(project: Path) -> Path:
    return project / "render"


def sweep_renders(project: Path, now: Optional[float] = None) -> None:
    cutoff = (time.time() if now is None else now) - ABANDONED_SECONDS
    for folder in _renders(project).glob("*"):
        try:
            if folder.stat().st_mtime < cutoff:
                shutil.rmtree(folder, ignore_errors=True)
        except OSError:
            continue


def start_render(project: Path, *, format: str, frames: int, width: int, height: int, fps: float, background: Optional[str] = None, rows: int = 1, meta: Optional[dict] = None) -> str:
    """开一次导出，返回编号。大小超限在这里就拒绝，不让浏览器白画。"""
    if format not in FORMATS:
        raise ProjectError("不支持这种格式")
    if not 1 <= frames <= MAX_FRAMES:
        raise ProjectError(f"一次最多导出 {MAX_FRAMES} 帧，请降低帧率")
    if not (16 <= width <= MAX_EDGE and 16 <= height <= MAX_EDGE):
        raise ProjectError(f"画面的宽高要在 16～{MAX_EDGE} 像素之间")
    if frames * width * height > MAX_PIXELS[format]:
        raise ProjectError("画面太大或帧数太多，请缩小尺寸或降低帧率")
    if background is not None and not COLOR.fullmatch(background):
        raise ProjectError("背景颜色写成 #rrggbb")
    if format == "sheet":
        if not 1 <= rows <= frames:
            raise ProjectError("精灵图的行数不对")
        columns = -(-frames // rows)
        if columns * width > MAX_SHEET_EDGE or rows * height > MAX_SHEET_EDGE:
            raise ProjectError(f"精灵图会有 {columns * width}×{rows * height}，单边不能超过 {MAX_SHEET_EDGE}")
    sweep_renders(project)
    render_id = uuid.uuid4().hex
    folder = _renders(project) / render_id
    folder.mkdir(parents=True)
    settings = {"format": format, "frames": frames, "width": width, "height": height, "fps": fps, "background": background, "rows": rows, "meta": meta or {}}
    (folder / "render.json").write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")
    return render_id


def _open(project: Path, render_id: str) -> tuple[Path, dict]:
    folder = _renders(project) / render_id
    if not RENDER_ID.fullmatch(render_id) or not (folder / "render.json").is_file():
        raise ProjectError("这次导出已经结束或过期，请重新导出", status_code=404)
    return folder, json.loads((folder / "render.json").read_text(encoding="utf-8"))


def add_frame(project: Path, render_id: str, index: int, data: bytes) -> None:
    folder, settings = _open(project, render_id)
    if not 0 <= index < settings["frames"]:
        raise ProjectError("帧的编号超出范围")
    data, size = decode_png(data, f"第 {index + 1} 帧", MAX_EDGE)
    if size != (settings["width"], settings["height"]):
        raise ProjectError(f"第 {index + 1} 帧的大小和其他帧不一样")
    partial = folder / f".{uuid.uuid4().hex}.part"
    partial.write_bytes(data)
    partial.replace(folder / f"{index + 1:05d}.png")


def cancel_render(project: Path, render_id: str) -> None:
    if RENDER_ID.fullmatch(render_id):
        shutil.rmtree(_renders(project) / render_id, ignore_errors=True)


def _hard_edges(frame: Image.Image) -> Image.Image:
    """GIF 只有全透明和不透明。按一半透明度切开，描线边缘保持墨色，不混进白边。"""
    result = frame.copy()
    result.putalpha(frame.getchannel("A").point(lambda value: 255 if value >= 110 else 0))
    return result


def _flatten(frame: Image.Image, background: str) -> Image.Image:
    base = Image.new("RGBA", frame.size, background)
    base.alpha_composite(frame)
    return base


def _encode_mp4(folder: Path, settings: dict, target: Path) -> None:
    width, height, fps = settings["width"], settings["height"], settings["fps"]
    color = "0x" + (settings["background"] or "#ffffff")[1:]
    # H.264 的宽高必须是偶数，多出来的一行一列用背景色补
    even = (width + width % 2, height + height % 2)
    graph = f"color=c={color}:s={even[0]}x{even[1]}:r={fps}[bg];[bg][0:v]overlay=0:0:shortest=1:format=rgb,format=yuv420p[out]"
    command = ["ffmpeg", "-y", "-v", "error", "-framerate", str(fps), "-i", str(folder / "%05d.png"), "-filter_complex", graph, "-map", "[out]",
               "-frames:v", str(settings["frames"]), "-c:v", "libx264", "-preset", "medium", "-crf", "15", "-movflags", "+faststart", "-f", "mp4", str(target)]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=FFMPEG_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ProjectError("视频没有合成，请再试一次", status_code=500) from error
    if done.returncode or not target.is_file() or not target.stat().st_size:
        print(f"[live2d] ffmpeg 失败: {done.stderr[-600:]}")
        raise ProjectError("视频没有合成，请再试一次", status_code=500)


def finish_render(project: Path, render_id: str, user_id: int, name: str) -> dict:
    """帧齐了就合成，返回成品地址和尺寸。"""
    folder, settings = _open(project, render_id)
    files = [folder / f"{index + 1:05d}.png" for index in range(settings["frames"])]
    missing = sum(not path.is_file() for path in files)
    if missing:
        raise ProjectError(f"还有 {missing} 帧没有传上来，请重新导出")
    root, extension = FORMATS[settings["format"]]
    stem = re.sub(r"[^\w-]+", "_", name, flags=re.UNICODE).strip("_")[:40] or "live2d"
    directory = get_file_storage().upload_dir / root / str(int(user_id))
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{stem}_{uuid.uuid4().hex}.{extension}"
    result = {"format": settings["format"], "frames": settings["frames"], "fps": settings["fps"], "width": settings["width"], "height": settings["height"]}
    if settings["format"] == "mp4":
        partial = folder / "out.mp4"
        _encode_mp4(folder, settings, partial)
        shutil.move(partial, target)
    else:
        frames = []
        for path in files:
            with Image.open(path) as image:
                frame = image.convert("RGBA")
            frames.append(_flatten(frame, settings["background"]) if settings["background"] else _hard_edges(frame) if settings["format"] == "gif" else frame)
        if settings["format"] == "gif":
            data, _ = build_gif(frames, settings["fps"])
        elif settings["format"] == "apng":
            data, _ = build_apng(frames, settings["fps"])
        else:
            data, columns, rows = build_spritesheet(frames, settings["rows"], {**settings["meta"], "tool": "ai-draw Live2D Studio", "fps": settings["fps"]})
            result.update(columns=columns, rows=rows, sheet_width=columns * settings["width"], sheet_height=rows * settings["height"])
        target.write_bytes(data)
    shutil.rmtree(folder, ignore_errors=True)
    return {**result, "url": f"/uploads/{root}/{int(user_id)}/{target.name}", "bytes": target.stat().st_size}
