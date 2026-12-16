"""风格迁移的图像处理：拆样例、配准、摆画布、切回原尺寸、算指标。

都是纯函数，只依赖 numpy、OpenCV、Pillow 和 scikit-image（后端镜像里都有）。
画布统一是 1024×1024 白底。指标里的距离和线宽都换算成目标原尺寸的像素（画布像素 ÷ 倍数）。
做法和门槛来自 2026-12-15 的零样本测试（基线 1）：GPT Image 在 1.25 倍（旧线在画布上约 8.6 px）的画布上，
轮廓偏移约 1 px，IoU 0.97–0.99。
"""
from __future__ import annotations

import base64
import io
import math
from dataclasses import dataclass
from typing import Optional, Sequence

import cv2
import numpy as np
from PIL import Image, ImageChops, ImageFilter, ImageOps
from skimage.morphology import skeletonize

CANVAS = 1024
MARGIN = 12
TARGET_LINE = 8.6  # 旧线在画布上的线宽（像素）：基线 1 的 MMG 碎图线宽 6.9，1.25 倍时约 8.6
DEFAULT_LINE = 8.0  # 量不出线宽时按这个算
MIN_SCALE, MAX_SCALE = 0.75, 2.0
DESIGN_CHANGED_IOU = 0.88  # 样例的新旧两张吻合度低于这个，多半改了设计，默认不用
LINE_COLOR = (0, 200, 255)  # 「叠旧线」用的青色

# 问题标记的门槛，按基线 1 里 GPT 的实测定
SHIFT_LIMIT = 1.5  # 旧线到新线的平均距离、整体平移（像素）
IOU_LIMIT = 0.95
KEPT_LIMIT = 0.9  # 旧线在新图里还找得到的比例
CUT_LIMIT = 0.2  # 切口附近新长出来的深色线占比
EXTRA_LIMIT = 0.003  # 碎图外面多画的面积占目标面积的比例
UNCHANGED_GAP = 15.0  # 样例新旧线色相差超过这个，才检查「线色没变」


# ------------------------------------------------------------------ 基础
def rgba(image: Image.Image) -> Image.Image:
    return ImageOps.exif_transpose(image).convert("RGBA")


def has_alpha(image: Image.Image) -> bool:
    return image.mode == "RGBA" and image.getchannel("A").getextrema()[0] < 250


def on_white(image: Image.Image) -> Image.Image:
    base = Image.new("RGBA", image.size, (255, 255, 255, 255))
    base.alpha_composite(image.convert("RGBA"))
    return base.convert("RGB")


def png_bytes(image: Image.Image) -> bytes:
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def png_base64(image: Image.Image) -> str:
    return base64.b64encode(png_bytes(image)).decode("ascii")


def lum(array: np.ndarray) -> np.ndarray:
    array = array.astype(np.float32)
    return 0.299 * array[..., 0] + 0.587 * array[..., 1] + 0.114 * array[..., 2]


def ellipse(size: int) -> np.ndarray:
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))


def premul_resize(image: Image.Image, size: tuple[int, int]) -> Image.Image:
    """按预乘透明度缩放，透明边不会发黑或发白。"""
    return image.convert("RGBa").resize(size, Image.LANCZOS).convert("RGBA")


def thumbnail(image: Image.Image, edge: int = 256) -> Image.Image:
    scale = min(1.0, edge / max(image.size))
    size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
    return premul_resize(image.convert("RGBA"), size) if scale < 1 else image.convert("RGBA")


def border_mask(rgb: np.ndarray, tolerance: int = 24) -> np.ndarray:
    """没有透明通道时，和底色（四边 8 像素的中位色）差得明显的就是内容。"""
    edge = min(8, rgb.shape[0] // 2, rgb.shape[1] // 2) or 1
    border = np.concatenate([rgb[:edge].reshape(-1, 3), rgb[-edge:].reshape(-1, 3), rgb[:, :edge].reshape(-1, 3), rgb[:, -edge:].reshape(-1, 3)])
    background = np.median(border, axis=0)
    mask = (np.abs(rgb.astype(np.int16) - background.astype(np.int16)).max(axis=2) > tolerance).astype(np.uint8)
    return cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8)) > 0


def content_mask(image: Image.Image, threshold: int = 8) -> np.ndarray:
    image = image.convert("RGBA")
    if has_alpha(image):
        return np.array(image.getchannel("A")) > threshold
    return border_mask(np.array(image.convert("RGB")))


def line_mask(luminance: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """比周围暗的细结构（黑帽变换），和线条本身多深无关。返回（线条，黑帽值）。"""
    hat = cv2.morphologyEx(luminance.astype(np.float32), cv2.MORPH_BLACKHAT, ellipse(21))
    lines = (hat > 30).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(lines, 8)
    keep = np.zeros(count, bool)
    keep[1:] = stats[1:, cv2.CC_STAT_AREA] >= 20
    return keep[labels], hat


def line_width(image: Image.Image) -> Optional[float]:
    """平均线宽：线条面积 ÷ 骨架长度。线太少时返回 None。"""
    ink, _ = line_mask(lum(np.array(on_white(image))))
    length = int(skeletonize(ink).sum())
    return round(float(ink.sum() / length), 2) if length > 50 else None


def to_lab(array: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(array.astype(np.float32) / 255.0, cv2.COLOR_RGB2Lab)


def ink_lab(image: Image.Image) -> Optional[list[float]]:
    """深色线条的中位色（Lab）。"""
    features = Features(np.array(on_white(image)))
    value = features.ink_lab()
    return None if value is None else [round(float(item), 2) for item in value]


def line_overlay(image: Image.Image) -> Image.Image:
    """把旧线画成青色的透明图层，叠在结果上看有没有跑形。"""
    ink, _ = line_mask(lum(np.array(on_white(image))))
    layer = np.zeros((*ink.shape, 4), np.uint8)
    layer[ink] = (*LINE_COLOR, 255)
    return Image.fromarray(layer, "RGBA")


# ------------------------------------------------------------------ 拆样例
@dataclass
class Piece:
    box: tuple[int, int, int, int]  # 在原图里的 左、上、右、下
    image: Image.Image  # 只留这个物体的 RGBA 裁图

    @property
    def center(self) -> tuple[float, float]:
        return (self.box[0] + self.box[2]) / 2, (self.box[1] + self.box[3]) / 2


def split_objects(image: Image.Image, limit: int = 8) -> list[Piece]:
    """按连通区拆成单个物体，从左到右排。小碎块（发饰、汗滴）归到离它最近的大块。"""
    image = image.convert("RGBA")
    mask = content_mask(image)
    if mask.mean() > 0.92:
        raise ValueError("看不出背景：请上传透明 PNG 或白底图")
    count, labels, stats, centroids = cv2.connectedComponentsWithStats(mask.astype(np.uint8), 8)
    if count <= 1:
        raise ValueError("图里没有找到内容")
    areas = stats[1:, cv2.CC_STAT_AREA]
    largest = int(areas.max())
    big = [index for index in range(1, count) if stats[index, cv2.CC_STAT_AREA] >= max(400, 0.15 * largest)]
    big = sorted(big, key=lambda index: -stats[index, cv2.CC_STAT_AREA])[:limit]
    owner = np.zeros(count, np.int32)
    for index in big:
        owner[index] = index
    for index in range(1, count):
        if owner[index]:
            continue
        cx, cy = centroids[index]

        def gap(other: int) -> float:
            x, y, w, h = stats[other, :4]
            return math.hypot(max(x - cx, 0, cx - (x + w)), max(y - cy, 0, cy - (y + h)))

        owner[index] = min(big, key=gap)
    owned = owner[labels]
    rgba_array = np.array(image)
    plain = not has_alpha(image)
    pieces = []
    for index in big:
        region = owned == index
        ys, xs = np.nonzero(region)
        left, top = max(int(xs.min()) - 2, 0), max(int(ys.min()) - 2, 0)
        right, bottom = min(int(xs.max()) + 3, image.width), min(int(ys.max()) + 3, image.height)
        keep = cv2.dilate(region.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
        crop = rgba_array[top:bottom, left:right].copy()
        inside = keep[top:bottom, left:right]
        crop[..., 3] = np.where(inside, 255 if plain else crop[..., 3], 0)
        pieces.append(Piece((left, top, right, bottom), Image.fromarray(crop, "RGBA")))
    return sorted(pieces, key=lambda piece: piece.center[0])


def pair_pieces(old: Sequence[Piece], new: Sequence[Piece]) -> list[tuple[Piece, Piece]]:
    """按在整体里的相对位置把旧图和新图的物体一一配对，配不上的丢掉。"""

    def normalized(pieces: Sequence[Piece]) -> list[tuple[float, float]]:
        left = min(piece.box[0] for piece in pieces)
        top = min(piece.box[1] for piece in pieces)
        width = max(max(piece.box[2] for piece in pieces) - left, 1)
        height = max(max(piece.box[3] for piece in pieces) - top, 1)
        return [((piece.center[0] - left) / width, (piece.center[1] - top) / height) for piece in pieces]

    if not old or not new:
        return []
    old_points, new_points = normalized(old), normalized(new)
    options = sorted(
        (math.hypot(a[0] - b[0], a[1] - b[1]), i, j)
        for i, a in enumerate(old_points) for j, b in enumerate(new_points)
    )
    used_old, used_new, pairs = set(), set(), []
    for _, i, j in options:
        if i in used_old or j in used_new:
            continue
        used_old.add(i)
        used_new.add(j)
        pairs.append((old[i], new[j]))
    return sorted(pairs, key=lambda pair: pair[0].center[0])


# ------------------------------------------------------------------ 配准
def _match(base: np.ndarray, template: np.ndarray, scale: float, pad: int):
    h, w = template.shape
    tw, th = max(1, round(w * scale)), max(1, round(h * scale))
    if th >= base.shape[0] or tw >= base.shape[1]:
        return None
    resized = cv2.resize(template, (tw, th), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    result = cv2.matchTemplate(base, resized, cv2.TM_CCORR_NORMED)
    _, _, _, (bx, by) = cv2.minMaxLoc(result)
    placed = np.zeros_like(base)
    placed[by:by + th, bx:bx + tw] = resized
    inter = np.logical_and(placed > 0.5, base > 0.5).sum()
    union = np.logical_or(placed > 0.5, base > 0.5).sum()
    return float(inter / max(union, 1)), bx - pad, by - pad


def _search(old_mask: np.ndarray, new_mask: np.ndarray, factor: float, scales: Sequence[float]):
    size = lambda mask: (max(1, round(mask.shape[1] * factor)), max(1, round(mask.shape[0] * factor)))
    old_small = cv2.resize(old_mask.astype(np.float32), size(old_mask), interpolation=cv2.INTER_AREA)
    new_small = cv2.resize(new_mask.astype(np.float32), size(new_mask), interpolation=cv2.INTER_AREA)
    pad = max(16, int(0.2 * max(old_small.shape)))
    base = np.pad(old_small, pad)
    best = None
    for scale in scales:
        found = _match(base, new_small, scale, pad)
        if found and (best is None or found[0] > best[0]):
            best = (found[0], float(scale), found[1] / factor, found[2] / factor)
    return best


def register(old_mask: np.ndarray, new_mask: np.ndarray) -> dict:
    """求新图到旧图的等比缩放和平移（旧 = 新 × s + (dx, dy)），让两边的轮廓最重合。

    先在缩小到 400 像素的掩码上粗找，再在 800 像素上细找。新图的分辨率可以和旧图不同。
    """
    if not old_mask.any() or not new_mask.any():
        raise ValueError("样例里没有内容")
    start = math.sqrt(old_mask.sum() / new_mask.sum())
    coarse_factor = min(1.0, 400 / max(*old_mask.shape, *new_mask.shape))
    coarse = _search(old_mask, new_mask, coarse_factor, start * np.arange(0.85, 1.1501, 0.015))
    if coarse is None:
        raise ValueError("新旧两张对不上")
    fine_factor = min(1.0, 800 / max(*old_mask.shape, *new_mask.shape))
    fine = _search(old_mask, new_mask, fine_factor, coarse[1] + np.arange(-0.014, 0.0141, 0.002)) or coarse
    _, scale, dx, dy = fine
    aligned = warp_mask(new_mask, scale, dx, dy, old_mask.shape)
    iou = np.logical_and(aligned, old_mask).sum() / max(np.logical_or(aligned, old_mask).sum(), 1)
    return {"s": round(scale, 4), "dx": round(float(dx), 1), "dy": round(float(dy), 1), "iou": round(float(iou), 4)}


def warp_mask(mask: np.ndarray, scale: float, dx: float, dy: float, shape: tuple[int, int]) -> np.ndarray:
    matrix = np.array([[scale, 0, dx], [0, scale, dy]], np.float32)
    return cv2.warpAffine(mask.astype(np.float32), matrix, (shape[1], shape[0]), flags=cv2.INTER_LINEAR) > 0.5


def warp_rgba(image: Image.Image, scale: float, dx: float, dy: float, size: tuple[int, int]) -> Image.Image:
    """按预乘透明度做缩放加平移，画到 size 大小的透明底上。"""
    array = np.array(image.convert("RGBA")).astype(np.float32) / 255.0
    alpha = array[..., 3:4]
    premultiplied = np.concatenate([array[..., :3] * alpha, alpha], axis=2)
    matrix = np.array([[scale, 0, dx], [0, scale, dy]], np.float32)
    flags = cv2.INTER_AREA if scale < 1 else cv2.INTER_LANCZOS4
    out = np.clip(cv2.warpAffine(premultiplied, matrix, size, flags=flags, borderMode=cv2.BORDER_CONSTANT, borderValue=0), 0, 1)
    alpha = out[..., 3:4]
    colour = np.where(alpha > 1e-4, out[..., :3] / np.maximum(alpha, 1e-4), 0)
    return Image.fromarray((np.concatenate([np.clip(colour, 0, 1), alpha], axis=2) * 255 + 0.5).astype(np.uint8), "RGBA")


def align_pair(old: Image.Image, new: Image.Image, align: Optional[dict] = None) -> tuple[Image.Image, dict]:
    """把新图配准到旧图上，返回和旧图一样大的新图及对齐参数。给了 align 就按它摆（手动微调）。"""
    old_mask, new_mask = content_mask(old, 127), content_mask(new, 127)
    if align is None:
        align = register(old_mask, new_mask)
    else:
        aligned_mask = warp_mask(new_mask, align["s"], align["dx"], align["dy"], old_mask.shape)
        iou = np.logical_and(aligned_mask, old_mask).sum() / max(np.logical_or(aligned_mask, old_mask).sum(), 1)
        align = {"s": round(float(align["s"]), 4), "dx": round(float(align["dx"]), 1), "dy": round(float(align["dy"]), 1), "iou": round(float(iou), 4)}
    source = new.convert("RGBA") if has_alpha(new.convert("RGBA")) else _masked(new, new_mask)
    return warp_rgba(source, align["s"], align["dx"], align["dy"], old.size), align


def _masked(image: Image.Image, mask: np.ndarray) -> Image.Image:
    """白底图：把底色以外的地方当作内容，四周外扩一点，免得线条被削掉。"""
    array = np.array(image.convert("RGBA"))
    array[..., 3] = np.where(cv2.dilate(mask.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0, 255, 0)
    return Image.fromarray(array, "RGBA")


# ------------------------------------------------------------------ 画布
@dataclass
class Placement:
    scale: float
    offset: tuple[int, int]
    size: tuple[int, int]  # 在画布上的宽高


def group_scale(widths: Sequence[Optional[float]], override: Optional[float] = None) -> float:
    """工程倍数：让旧线在画布上约 TARGET_LINE 像素。"""
    if override:
        return float(np.clip(override, 0.25, 4.0))
    measured = [width for width in widths if width]
    width = float(np.median(measured)) if measured else DEFAULT_LINE
    return round(float(np.clip(TARGET_LINE / max(width, 1.0), MIN_SCALE, MAX_SCALE)), 3)


def fit_scale(size: tuple[int, int], scale: float) -> float:
    """目标放不下时缩小到正好放下。"""
    return round(min(scale, (CANVAS - 2 * MARGIN) / max(size)), 4)


def place(image: Image.Image, scale: float) -> tuple[Image.Image, np.ndarray, Placement]:
    """按倍数居中放到白底画布上。返回（画布，画布上的透明度，摆放）。"""
    width, height = max(1, round(image.width * scale)), max(1, round(image.height * scale))
    if max(width, height) > CANVAS:
        raise ValueError("目标放不进画布")
    left, top = (CANVAS - width) // 2, (CANVAS - height) // 2
    layer = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 0))
    layer.alpha_composite(premul_resize(image.convert("RGBA"), (width, height)), (left, top))
    return on_white(layer), np.array(layer.getchannel("A")), Placement(scale, (left, top), (width, height))


def densest_window(image: Image.Image, size: tuple[int, int]) -> tuple[int, int]:
    """线条最密的那块区域的左上角。"""
    ink, _ = line_mask(lum(np.array(on_white(image))))
    width, height = size
    if width >= image.width and height >= image.height:
        return 0, 0
    density = cv2.boxFilter(ink.astype(np.float32), -1, (width, height), normalize=False, borderType=cv2.BORDER_CONSTANT)
    half_w, half_h = width // 2, height // 2
    valid = density[half_h:image.height - (height - half_h) + 1, half_w:image.width - (width - half_w) + 1]
    if valid.size == 0:
        return max(0, (image.width - width) // 2), max(0, (image.height - height) // 2)
    y, x = np.unravel_index(int(np.argmax(valid)), valid.shape)
    return int(x), int(y)


def example_canvases(old: Image.Image, new: Image.Image, scale: float) -> tuple[Image.Image, Image.Image]:
    """样例按目标同样的倍数画到各自的画布上；放不下时截旧图线条最密的一块，新图截同一块。"""
    room = (CANVAS - 2 * MARGIN) / scale
    width, height = min(old.width, int(room)), min(old.height, int(room))
    if (width, height) != old.size:
        left, top = densest_window(old, (width, height))
        box = (left, top, left + width, top + height)
        old, new = old.crop(box), new.crop(box)
    return place(old, scale)[0], place(new, scale)[0]


def output_canvas(image: Image.Image) -> np.ndarray:
    """模型的结果铺白底、缩回 1024 画布。不是正方形的等比放进去，四周补白。"""
    image = on_white(image.convert("RGBA"))
    if image.size != (CANVAS, CANVAS):
        if abs(image.width / image.height - 1) > 0.02:
            ratio = CANVAS / max(image.size)
            small = image.resize((round(image.width * ratio), round(image.height * ratio)), Image.LANCZOS)
            image = Image.new("RGB", (CANVAS, CANVAS), "white")
            image.paste(small, ((CANVAS - small.width) // 2, (CANVAS - small.height) // 2))
        else:
            image = image.resize((CANVAS, CANVAS), Image.LANCZOS)
    return np.array(image)


SHIFT_MIN, SHIFT_MAX = 0.5, 8.0  # 整体平移在这个范围（原尺寸像素）才自动挪回去


def undo_shift(canvas: np.ndarray, shift: Sequence[float], scale: float) -> Optional[np.ndarray]:
    """模型常把整张图挪一两个像素。measure 量出的 shift 是结果相对原图往右、往下挪了多少，这里反向挪回去。
    太小不值得挪、太大多半不是平移（画错了），都返回 None。"""
    dx, dy = shift
    if not SHIFT_MIN <= math.hypot(dx, dy) <= SHIFT_MAX:
        return None
    matrix = np.array([[1, 0, -dx * scale], [0, 1, -dy * scale]], np.float32)
    return cv2.warpAffine(canvas, matrix, (canvas.shape[1], canvas.shape[0]), flags=cv2.INTER_LINEAR,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255))


def settle(source: np.ndarray, output: np.ndarray, alpha: Optional[np.ndarray], scale: float,
           example_inks=None) -> tuple[np.ndarray, dict]:
    """量一遍；有整体平移就挪回去再量，确实更贴合才用挪过的，并在指标里记下挪了多少。"""
    metrics = measure(source, output, alpha, scale, example_inks)
    moved = undo_shift(output, metrics["shift"], scale)
    if moved is None:
        return output, metrics
    again = measure(source, moved, alpha, scale, example_inks)
    before, after = metrics.get("line_shift"), again.get("line_shift")
    if after is not None and before is not None and after < before - 0.05 and again["iou"] >= metrics["iou"] - 0.002:
        return moved, {**again, "corrected": metrics["shift"]}
    return output, metrics


# ------------------------------------------------------------------ 切回
def defringe(image: Image.Image, radius: int = 2, passes: int = 4) -> Image.Image:
    """半透明边上的颜色换成旁边不透明处的颜色，叠到深色底上不出白边。
    做法同 skills/aidraw/scripts/sprite_tools.py 的 defringe。"""
    alpha = image.getchannel("A")
    solid = alpha.point(lambda value: 255 if value >= 250 else 0)
    bled = image.copy()
    bled.putalpha(solid)
    for _ in range(passes):
        spread = bled.convert("RGBa").filter(ImageFilter.BoxBlur(radius)).convert("RGBA")
        known = bled.getchannel("A")
        bled = Image.composite(bled, spread, known.point(lambda value: 255 if value >= 250 else 0))
        bled.putalpha(ImageChops.lighter(known, spread.getchannel("A").point(lambda value: 255 if value > 0 else 0)))
    result = Image.composite(bled, image, solid.point(lambda value: 255 - value))
    result.putalpha(alpha)
    return result


def crop_back(canvas: np.ndarray, placement: Placement, target: Image.Image, keep_alpha: bool) -> Image.Image:
    """从结果画布截回目标那块，缩回原尺寸，再套上原图的透明通道。

    透明通道向外扩 2 像素：新画风的外轮廓常比原来粗一点，扩出来的那一圈只留深色线条。
    """
    left, top = placement.offset
    width, height = placement.size
    region = Image.fromarray(canvas[top:top + height, left:left + width]).resize(target.size, Image.LANCZOS)
    if not keep_alpha:
        return region.convert("RGB")
    colour = np.array(region.convert("RGB"))
    alpha = np.array(target.convert("RGBA").getchannel("A"))
    grown = cv2.dilate((alpha > 0).astype(np.uint8), ellipse(5)) > 0
    ring = grown & (alpha == 0)
    ring_alpha = np.clip((170.0 - lum(colour)) / 80.0, 0, 1) * 255
    new_alpha = alpha.astype(np.float32)
    new_alpha[ring] = ring_alpha[ring]
    result = Image.fromarray(np.dstack([colour, new_alpha.round().astype(np.uint8)]), "RGBA")
    return defringe(result)


# ------------------------------------------------------------------ 指标
class Features:
    def __init__(self, array: np.ndarray):
        self.a = array
        self.L = lum(array)
        self.content = border_mask(array)
        self.ink, self.hat = line_mask(self.L)
        self.skeleton = skeletonize(self.ink)
        self.core = self.ink & (self.hat > 60)

    def line_width(self, scale: float) -> Optional[float]:
        length = int(self.skeleton.sum())
        return round(float(self.ink.sum() / length / scale), 2) if length > 50 else None

    def ink_lab(self) -> Optional[np.ndarray]:
        return np.median(to_lab(self.a)[self.core], axis=0) if self.core.sum() > 100 else None

    def ink_hex(self) -> Optional[str]:
        if self.core.sum() <= 100:
            return None
        red, green, blue = np.median(self.a[self.core], axis=0).astype(int)
        return f"#{red:02x}{green:02x}{blue:02x}"


def _chamfer(source: np.ndarray, target: np.ndarray, cap: float = 20.0):
    """source 骨架上每一点到 target 骨架的平均距离（截断），以及 3 像素内的比例。"""
    if not source.any() or not target.any():
        return None, None
    distance = cv2.distanceTransform((~target).astype(np.uint8), cv2.DIST_L2, 5)
    values = np.minimum(distance[source], cap)
    return float(values.mean()), float((values <= 3).mean())


def measure(source: np.ndarray, output: np.ndarray, alpha: Optional[np.ndarray], scale: float,
            example_inks: Optional[tuple[Optional[Sequence[float]], Optional[Sequence[float]]]] = None) -> dict:
    """比较画布上的原图（source）和结果（output）。alpha 是原图在画布上的透明度，不透明的目标传 None。"""
    before, after = Features(source), Features(output)
    inter = np.logical_and(before.content, after.content).sum()
    union = np.logical_or(before.content, after.content).sum()
    _, near_in = _chamfer(after.skeleton, before.skeleton)
    in_to_out, kept = _chamfer(before.skeleton, after.skeleton)
    window = cv2.createHanningWindow(before.L.shape[::-1], cv2.CV_32F)
    blur = lambda mask: cv2.GaussianBlur(mask.astype(np.float32), (0, 0), 2.0)
    (dx, dy), _ = cv2.phaseCorrelate(blur(before.ink), blur(after.ink), window)
    metrics = {
        "iou": round(float(inter / max(union, 1)), 4),
        "line_shift": None if in_to_out is None else round(in_to_out / scale, 2),
        "kept": None if kept is None else round(kept, 3),
        "shift": [round(float(dx) / scale, 2), round(float(dy) / scale, 2)],
        "ink": after.ink_hex(),
        "line_width": after.line_width(scale),
        "cut_ink": None,
        "extra_area": 0.0,
        "area": round(float(before.content.sum()) / scale / scale, 1),
        "ink_to_new": None,
        "ink_to_old": None,
        "examples_gap": None,
    }
    if alpha is not None:
        solid = (alpha > 127).astype(np.uint8)
        boundary = (solid - cv2.erode(solid, np.ones((3, 3), np.uint8))) > 0
        cut = boundary & ~(cv2.dilate(before.ink.astype(np.uint8), ellipse(9)) > 0)
        band = cv2.dilate(cut.astype(np.uint8), ellipse(9)) > 0
        outside = ~(cv2.dilate(solid, ellipse(15)) > 0)
        metrics["cut_ink"] = None if band.sum() < 20 else round(float((after.ink & band).sum() / band.sum()), 3)
        metrics["extra_area"] = round(float((after.content & outside).sum()) / scale / scale, 1)
        metrics["area"] = round(float(solid.sum()) / scale / scale, 1)
    out_lab = after.ink_lab()
    old_lab, new_lab = example_inks or (None, None)
    if out_lab is not None and new_lab is not None:
        metrics["ink_to_new"] = round(float(np.linalg.norm(out_lab - np.asarray(new_lab))), 1)
    if out_lab is not None and old_lab is not None:
        metrics["ink_to_old"] = round(float(np.linalg.norm(out_lab - np.asarray(old_lab))), 1)
    if old_lab is not None and new_lab is not None:
        metrics["examples_gap"] = round(float(np.linalg.norm(np.asarray(old_lab) - np.asarray(new_lab))), 1)
    return metrics


def problems(metrics: dict, scale: Optional[float] = None) -> list[dict]:
    """把指标变成给人看的问题标记。"""
    found = []
    shift = math.hypot(*metrics.get("shift") or (0, 0))
    line_shift = metrics.get("line_shift")
    if (line_shift is not None and line_shift > SHIFT_LIMIT) or metrics.get("iou", 1) < IOU_LIMIT or shift > SHIFT_LIMIT:
        worst = max(line_shift or 0, shift)
        found.append({"code": "shifted", "text": f"轮廓偏了约 {worst:.1f} 像素" if worst > SHIFT_LIMIT else f"形状对不上（重合度 {metrics.get('iou', 0):.2f}）"})
    if metrics.get("kept") is not None and metrics["kept"] < KEPT_LIMIT:
        found.append({"code": "lost", "text": f"有 {round((1 - metrics['kept']) * 100)}% 的线条没了"})
    if metrics.get("cut_ink") is not None and metrics["cut_ink"] > CUT_LIMIT:
        found.append({"code": "cut", "text": "切口补了线"})
    area = metrics.get("area") or 0
    if metrics.get("extra_area", 0) > max(30.0, EXTRA_LIMIT * area):
        found.append({"code": "extra", "text": "画到了碎图外面"})
    gap, to_new, to_old = metrics.get("examples_gap"), metrics.get("ink_to_new"), metrics.get("ink_to_old")
    if gap is not None and gap > UNCHANGED_GAP and to_new is not None and to_old is not None and to_old < to_new:
        found.append({"code": "unchanged", "text": "线色还是旧画风的"})
    if scale is not None and scale < MIN_SCALE:
        found.append({"code": "large", "text": f"目标太大，缩到 {round(scale * 100)}% 转的，细节可能变糊"})
    return found


def rank(metrics: dict, flags: Sequence[dict]) -> tuple:
    """自动挑候选：没有问题标记的优先，再看轮廓偏移和线色离样例多远。"""
    serious = [flag for flag in flags if flag.get("code") != "large"]
    shift = math.hypot(*metrics.get("shift") or (0, 0))
    return (len(serious) > 0, (metrics.get("line_shift") or 0) + shift + 0.02 * (metrics.get("ink_to_new") or 0))
