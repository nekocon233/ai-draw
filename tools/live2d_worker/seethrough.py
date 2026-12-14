"""用 ComfyUI 里装好的 See-through 节点，把一张角色图一次拆成二十来层。约 2.5 分钟，不经过 ai-draw 的生成位。"""
import json
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Callable, Optional

import cv2
import numpy as np
import requests
from PIL import Image

import settings

# 模型给各层起的名字，从后往前。-r 是角色自己的右边，也就是画面左边
ORDER = (
    "wings", "tail", "back_hair", "legwear", "footwear", "bottomwear", "neck", "topwear", "objects", "handwear-r", "handwear-l", "ears-r", "ears-l", "face", "earwear",
    "nose", "mouth", "eyewhite-r", "eyewhite-l", "irides-r", "irides-l", "eyelash-r", "eyelash-l", "eyebrow-r", "eyebrow-l", "front_hair", "headwear", "eyewear",
)
POINTER = "seethrough_psd_info.log"  # 节点每次运行都会改写这份清单，用完要还原，不影响用户自己的“下载 PSD”
LIMIT_SECONDS = 1500
QUEUE_SECONDS = 2 * 3600


class SeeThroughError(RuntimeError):
    pass


def available() -> bool:
    try:
        nodes = requests.get(f"{settings.COMFYUI}/object_info/SeeThrough_GenerateLayers", timeout=5).json()
    except (requests.RequestException, ValueError):
        return False
    return "SeeThrough_GenerateLayers" in nodes and settings.COMFYUI_OUTPUT.is_dir()


def _graph(upload: str, prefix: str, seed: int) -> dict:
    node = lambda kind, **inputs: {"class_type": f"SeeThrough_{kind}", "inputs": inputs}
    return {
        "1": {"class_type": "LoadImage", "inputs": {"image": upload}},
        "2": node("LoadLayerDiffModel", model="layerdifforg/seethroughv0.0.2_layerdiff3d", vae_ckpt="", unet_ckpt="", cache_tag_embeds=True, group_offload=False),
        "3": node("GenerateLayers", image=["1", 0], layerdiff_model=["2", 0], seed=seed, resolution=1024, num_inference_steps=30),
        "4": node("LoadDepthModel", model="24yearsold/seethroughv0.0.1_marigold", cache_tag_embeds=True, group_offload=False),
        "5": node("GenerateDepth", layers=["3", 0], depth_model=["4", 0], seed=seed, resolution_depth=-1),
        "6": node("PostProcess", layers_depth=["5", 0], tblr_split=True, use_lama=True),
        "7": node("SavePSD", parts=["6", 0], filename_prefix=prefix),
    }


def _read(folder: Path, size: tuple[int, int], offset: tuple[int, int]) -> dict[str, np.ndarray]:
    """把节点存的裁切图放回原图坐标。同名的层合在一起。"""
    meta = json.loads(next(folder.glob("*_layers.json")).read_text(encoding="utf-8"))
    layers: dict[str, Image.Image] = {}
    for item in meta["layers"]:
        page = Image.new("RGBA", (meta["width"], meta["height"]))
        with Image.open(folder / Path(item["filename"]).name) as image:
            page.paste(image.convert("RGBA"), (item["left"], item["top"]))
        page = page.crop((*offset, offset[0] + size[0], offset[1] + size[1]))
        if (np.asarray(page)[..., 3] > 32).sum() < 30:
            continue
        name = item["name"].replace(" ", "_")
        if name in layers:
            layers[name].alpha_composite(page)
        else:
            layers[name] = page
    return {name: clean(np.array(page)) for name, page in layers.items()}


def clean(layer: np.ndarray) -> np.ndarray:
    """模型会在整张画面上留一层几乎看不见的噪点，连同零星的碎点一起清掉。"""
    count, labels, stats, _ = cv2.connectedComponentsWithStats((layer[..., 3] > 24).astype(np.uint8))
    keep = [index for index in range(1, count) if stats[index][4] >= 14]
    solid = cv2.dilate(np.isin(labels, keep).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    layer[~solid] = 0
    return layer


def _wait_for_turn(http: requests.Session, stopped: Callable[[], bool], waiting: Callable[[str], None]) -> None:
    """ComfyUI 有别的任务时先等着，不插队。"""
    started = time.monotonic()
    while True:
        queue = http.get(f"{settings.COMFYUI}/queue", timeout=10).json()
        if not queue["queue_running"] and not queue["queue_pending"]:
            return
        if stopped():
            raise SeeThroughError("已停止")
        if time.monotonic() - started > QUEUE_SECONDS:
            raise SeeThroughError("ComfyUI 一直有别的任务，等了两小时")
        waiting("ComfyUI 正在忙别的，排队等着")
        time.sleep(5)


def _place(http: requests.Session, prompt: str) -> str:
    """我们的任务现在在哪：running 正在跑，pending 排着队，gone 不在队里了。"""
    queue = http.get(f"{settings.COMFYUI}/queue", timeout=10).json()
    for name in ("running", "pending"):
        if any(entry[1] == prompt for entry in queue[f"queue_{name}"]):
            return name
    return "gone"


def _withdraw(http: requests.Session, prompt: str) -> None:
    """只撤自己的任务。别人的可能正好排在前面，不能一律打断。"""
    place = _place(http, prompt)
    if place == "running":
        http.post(f"{settings.COMFYUI}/interrupt", timeout=10)
    elif place == "pending":
        http.post(f"{settings.COMFYUI}/queue", json={"delete": [prompt]}, timeout=10)


def _follow(http: requests.Session, prompt: str, stopped: Callable[[], bool]) -> None:
    begun: Optional[float] = None  # 真正开始跑才计时，排队的时间不算
    missing = 0
    while True:
        time.sleep(3)
        place = _place(http, prompt)
        if begun is None and place == "running":
            begun = time.monotonic()
        late = begun is not None and time.monotonic() - begun > LIMIT_SECONDS
        if stopped() or late:
            _withdraw(http, prompt)
            raise SeeThroughError("本地拆层超时" if late else "已停止")
        status = (http.get(f"{settings.COMFYUI}/history/{prompt}", timeout=15).json().get(prompt) or {}).get("status") or {}
        if status.get("completed") is None:
            missing = missing + 1 if place == "gone" else 0
            if missing > 5:  # 不在队里，也没有结果：被人清掉了
                raise SeeThroughError("拆层任务从 ComfyUI 的队列里消失了，请再试一次")
            continue
        if status.get("status_str") == "success":
            return
        errors = [message[1].get("exception_message", "") for message in status.get("messages", []) if message[0] == "execution_error"]
        raise SeeThroughError(f"本地拆层失败：{(errors or ['原因不明'])[0][:160]}")


def split(source: Path, stopped: Callable[[], bool], waiting: Callable[[str], None], seed: int = 42) -> dict[str, np.ndarray]:
    """返回 {类别: 图层}。"""
    http, name = requests.Session(), f"live2d_{uuid.uuid4().hex[:12]}"
    pointer = settings.COMFYUI_OUTPUT / POINTER
    with Image.open(source) as opened:
        image = opened.convert("RGB")
    side = max(image.size)
    offset = ((side - image.width) // 2, (side - image.height) // 2)
    square = Image.new("RGB", (side, side), (255, 255, 255))
    square.paste(image, offset)
    try:
        _wait_for_turn(http, stopped, waiting)
        waiting("本地模型正在拆层，约 2.5 分钟")
        previous = pointer.read_bytes() if pointer.is_file() else None
        with tempfile.TemporaryDirectory(prefix="live2d_") as temporary:
            folder = Path(temporary)
            padded = folder / f"{name}.png"
            square.save(padded)
            http.post(f"{settings.COMFYUI}/upload/image", files={"image": (padded.name, padded.read_bytes(), "image/png")}, data={"overwrite": "true"}, timeout=60).raise_for_status()
            http.post(f"{settings.COMFYUI}/free", json={"unload_models": True, "free_memory": True}, timeout=30)
            reply = http.post(f"{settings.COMFYUI}/prompt", json={"prompt": _graph(padded.name, name, seed), "client_id": "live2d-worker"}, timeout=30)
            if not reply.ok:
                raise SeeThroughError("ComfyUI 没有接受拆层任务")
            try:
                _follow(http, reply.json()["prompt_id"], stopped)
                for path in settings.COMFYUI_OUTPUT.glob(f"{name}_*"):
                    shutil.move(path, folder / path.name)
                return _read(folder, image.size, offset)
            finally:
                for path in settings.COMFYUI_OUTPUT.glob(f"{name}_*"):
                    path.unlink(missing_ok=True)
                (settings.COMFYUI_OUTPUT.parent / "input" / padded.name).unlink(missing_ok=True)
                if previous is not None:
                    pointer.write_bytes(previous)
    except requests.RequestException as error:
        raise SeeThroughError("连不上 ComfyUI") from error
