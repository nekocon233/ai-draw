"""风格迁移的重合成：线条用模型画的并整理干净，轮廓和透明边回到原图，颜色按设置来。

2026-12-17 同事试了 112 张碎图后反馈三个问题：边缘毛刺、清晰度像被压过、每张单独算颜色不统一。
量了美术给的新旧样例：新画风的填色是纯平涂（同一块颜色的亮度起伏约 1），配色只做了有规律的替换
（同一种旧颜色总是变成同一种新颜色），变的主要是描线。模型却会在填色里加排线、颗粒，颜色每张都飘，
还会在轮廓外画一圈散点。所以这里只取模型画的线，轮廓和透明边由原图决定：

- 透明通道：原图的，一个像素都不改，Spine 的网格和包围框照样能用；
- 填色：按原图的色块铺平涂色，从离旧线远的像素往外铺，铺到模型的线就停，所以颜色边界跟着模型的线走，
  不会露出细缝。每块用什么颜色由 Settings.colors 定：
  - examples（默认）：尽量照参考图（样例）的变化换色。参考图里有的颜色按「旧色 → 新色」对照表换
    （从同一组的样例里学，见 Palette），所有碎图一致，参考图里没变的也不变；参考图里没有的颜色
    （特效、别的角色的颜色）用模型画的；中间按 Palette.trust 过渡。2026-12-17 用户先说「颜色保持上一版的做法」，
    随后补充「颜色尽量理解参考图的变化去做迁移」，于是这样合起来：参考图说了算，参考图没说的听模型的；
  - model：全用模型画的颜色。原图每种颜色在这张碎图里被模型画成了什么，取中位数整块平涂；
    每张碎图单独配色，同一种颜色在不同碎图之间会有差别；
  - original：保持原图颜色；
  填色纹理（texture）把模型画在填色里的笔触按比例加回来，模型画的线（排线、散点）不算纹理；
  颜色取模型的时候拉到 1 就是模型画的填色原样；
- 描线：只改原图的黑线，不加线也不删线。模型画的线只留原图黑线附近的，颜色整体挪到样例新图的
  描线色，笔触的深浅照留；离原图的线远的（切口上补的线、给没描边的特效加的边、散点）都不要。
  原图外轮廓上的线一定画上（模型把线画进去了一点，外沿也不会露出填色），模型漏掉的线按原图补回；
- 原图里成块的黑（大眼睛、黑色剪影）也换成描线色：新画风里没有纯黑。

都在原尺寸上做，原图的像素不经过缩放。只依赖 numpy、OpenCV、SciPy、Pillow 和 scikit-image。
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Optional, Sequence

import cv2
import numpy as np
from PIL import Image
from scipy import ndimage
from skimage.morphology import skeletonize

from server.style import imaging

VERSION = 4  # 2：加了「模型画的颜色」，纹理不再带回被去掉的模型线条；3：差一两个色值的原色一起取模型的颜色；4：按参考图换色时，参考图里没有的颜色用模型画的
KERNEL = 13  # 找细线用的黑帽核（原尺寸像素），比描线宽、比色块窄
DEFAULT_INK = (22.0, 30.0, 22.0)  # 样例里没有描线时用的深酒红（Lab）
PALETTE_EXACT = 1.5  # 和对照表里的旧颜色差这么点（ΔE）以内，按表里的换
PALETTE_REACH = 6.0  # 差得比这远就不换：样例里没有的颜色不去猜
TEXTURES = (0.0, 1.0)
COLORS = ("examples", "model", "original")
MODEL_SHARE = 0.25  # 原图这种颜色的像素里，至少这么多模型没画线，才取模型的颜色；不然按样例换色
LOST_LIMIT = 0.15  # 原图的线有这么多是按原图补的，就提示一下


@dataclass(frozen=True)
class Settings:
    """工程设置里的后处理选项。colors：examples 按参考图（样例）换色，参考图里没有的颜色用模型画的；
    model 全用模型画的颜色（整块平涂）；original 保持原图颜色；texture：0 是纯平涂，1 是把模型画的填色纹理原样叠回去；restore：补回模型漏掉的内部线。"""
    mode: str = "compose"  # compose 重合成；raw 只切回、不重合成
    colors: str = "examples"
    texture: float = 0.0
    restore: bool = True

    @classmethod
    def read(cls, settings: Optional[dict]) -> "Settings":
        post = dict((settings or {}).get("post") or {})
        mode = post.get("mode") if post.get("mode") in ("compose", "raw") else cls.mode
        colors = post.get("colors") if post.get("colors") in COLORS else cls.colors
        try:
            texture = float(post.get("texture", cls.texture))
        except (TypeError, ValueError):
            texture = cls.texture
        texture = float(np.clip(texture if math.isfinite(texture) else 0.0, *TEXTURES))
        return cls(mode=mode, colors=colors, texture=round(texture, 2), restore=bool(post.get("restore", cls.restore)))

    def key(self) -> dict:
        """记在候选上，和工程设置比，不一样就重新处理。"""
        return {"version": VERSION, "mode": self.mode, "colors": self.colors, "texture": self.texture, "restore": self.restore}


# ------------------------------------------------------------------ 基础
def to_lab(rgb: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(np.ascontiguousarray(rgb, dtype=np.float32) / 255.0, cv2.COLOR_RGB2Lab)


def to_rgb(lab: np.ndarray) -> np.ndarray:
    rgb = cv2.cvtColor(np.ascontiguousarray(lab, dtype=np.float32), cv2.COLOR_Lab2RGB)
    return np.clip(rgb * 255.0, 0, 255)


def over_white(rgba: np.ndarray) -> np.ndarray:
    alpha = rgba[..., 3:4].astype(np.float32) / 255.0
    return rgba[..., :3].astype(np.float32) * alpha + 255.0 * (1.0 - alpha)


def black_hat(lightness: np.ndarray, size: int = KERNEL) -> np.ndarray:
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))
    return cv2.morphologyEx(lightness.astype(np.float32), cv2.MORPH_BLACKHAT, kernel, borderType=cv2.BORDER_REPLICATE)


def dilate(mask: np.ndarray, radius: int) -> np.ndarray:
    if radius <= 0:
        return mask.copy()
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * radius + 1, 2 * radius + 1))
    return cv2.dilate(mask.astype(np.uint8), kernel) > 0


def distance_to(mask: np.ndarray) -> np.ndarray:
    """每个像素到 mask 的距离；mask 为空时全是无穷大。"""
    if not mask.any():
        return np.full(mask.shape, np.inf, np.float32)
    return ndimage.distance_transform_edt(~mask).astype(np.float32)


def flood(values: np.ndarray, known: np.ndarray, blocked: Optional[np.ndarray] = None, allowed: Optional[np.ndarray] = None,
          limit: int = 400) -> tuple[np.ndarray, np.ndarray]:
    """从 known 的像素一圈圈往外铺，blocked 的像素不铺也不传，只铺到 allowed 里。新铺到的像素取周围已知像素的平均。"""
    channels = values.shape[2]
    known = known.copy()
    vals = np.where(known[..., None], values, 0).astype(np.float32)
    open_ = ~known if blocked is None else ~known & ~blocked
    if allowed is not None:
        open_ &= allowed
    kernel = np.ones((3, 3), np.float32)
    for _ in range(limit):
        weight = cv2.filter2D(known.astype(np.float32), -1, kernel, borderType=cv2.BORDER_CONSTANT)
        fresh = open_ & (weight > 0)
        if not fresh.any():
            break
        summed = cv2.filter2D(vals * known[..., None], -1, kernel, borderType=cv2.BORDER_CONSTANT)
        if channels == 1:
            summed = summed[..., None]
        vals[fresh] = summed[fresh] / weight[fresh][:, None]
        known |= fresh
        open_ &= ~fresh
    return vals, known


# ------------------------------------------------------------------ 从样例学颜色
@dataclass
class Palette:
    """样例里「旧颜色 → 新颜色」的对照表（Lab），以及新图描线的颜色。"""
    old: np.ndarray  # K×3
    new: np.ndarray  # K×3
    weight: np.ndarray  # K
    ink: Optional[np.ndarray] = None  # 3，新图的描线色
    ink_old: Optional[np.ndarray] = None  # 3，旧图的描线色（一般是黑）

    @classmethod
    def empty(cls) -> "Palette":
        return cls(np.zeros((0, 3), np.float32), np.zeros((0, 3), np.float32), np.zeros(0, np.float32))

    @classmethod
    def learn(cls, pairs: Iterable[tuple[Image.Image, Image.Image]]) -> "Palette":
        """pairs：（旧图，配准到旧图坐标的新图），都是 RGBA。只看两边都是填色、离线有一段距离的像素，
        按旧图的颜色值分组（旧画风是平涂），取新图同位置的中位色；新图里这一块颜色不齐（多半是改了设计
        或没对准）就不要。"""
        rows: dict[int, list] = {}
        inks, old_inks = [], []
        for old_image, new_image in pairs:
            old, new = np.array(old_image.convert("RGBA")), np.array(new_image.convert("RGBA"))
            if old.shape != new.shape:
                continue
            lab_old, lab_new = to_lab(over_white(old)), to_lab(over_white(new))
            line_old = (black_hat(lab_old[..., 0]) > 12) & (lab_old[..., 0] < 45)
            line_new = (black_hat(lab_new[..., 0]) > 12) & (lab_new[..., 0] < 50)
            fill = (old[..., 3] > 250) & (new[..., 3] > 250) & ~dilate(line_old, 3) & ~dilate(line_new, 2)
            keys = (old[..., 0].astype(np.int64) << 16) | (old[..., 1].astype(np.int64) << 8) | old[..., 2]
            values, counts = np.unique(keys[fill], return_counts=True)
            for value, count in zip(values, counts):
                if count < 150:
                    continue
                mask = fill & (keys == value)
                target = np.median(lab_new[mask], axis=0)
                spread = float(np.median(np.linalg.norm(lab_new[mask] - target, axis=1)))
                if spread > 4.0:
                    continue
                rows.setdefault(int(value), []).append((target, float(count)))
            core = line_new & (black_hat(lab_new[..., 0]) > 25) & (new[..., 3] > 250)
            if core.sum() > 100:
                inks.append((np.median(lab_new[core], axis=0), float(core.sum())))
            core = line_old & (black_hat(lab_old[..., 0]) > 25) & (old[..., 3] > 250)
            if core.sum() > 100:
                old_inks.append((np.median(lab_old[core], axis=0), float(core.sum())))
        average = lambda found: (sum(value * count for value, count in found) / sum(count for _, count in found)).astype(np.float32) if found else None
        ink, ink_old = average(inks), average(old_inks)
        if not rows:
            return cls(np.zeros((0, 3), np.float32), np.zeros((0, 3), np.float32), np.zeros(0, np.float32), ink, ink_old)
        olds, shifts, weights = [], [], []
        for value, found in rows.items():
            rgb = np.array([[[(value >> 16) & 255, (value >> 8) & 255, value & 255]]], np.float32)
            old_lab = to_lab(rgb)[0, 0]
            for target, count in found:
                olds.append(old_lab)
                shifts.append(target - old_lab)
                weights.append(count)
        olds, shifts, weights = np.array(olds, np.float32), np.array(shifts, np.float32), np.array(weights, np.float32)
        # 相近的旧颜色（抗锯齿、各样例里的同一种颜色）归成一组，按面积投票定新颜色；
        # 跟多数不一致的（那一块多半改了设计）不要，多数都不成立的整组不换
        merged_old, merged_new, merged_weight = [], [], []
        free = np.ones(len(olds), bool)
        for index in np.argsort(-weights):
            if not free[index]:
                continue
            members = np.where(free & (np.linalg.norm(olds - olds[index], axis=1) < 3.0))[0]
            free[members] = False
            middle = np.array([weighted_median(shifts[members, channel], weights[members]) for channel in range(3)])
            keep = members[np.linalg.norm(shifts[members] - middle, axis=1) < 8.0]
            if weights[keep].sum() < 0.6 * weights[members].sum():
                continue
            share = weights[keep] / weights[keep].sum()
            old_lab = (olds[keep] * share[:, None]).sum(axis=0)
            merged_old.append(old_lab)
            merged_new.append(old_lab + (shifts[keep] * share[:, None]).sum(axis=0))
            merged_weight.append(weights[keep].sum())
        return cls(np.array(merged_old, np.float32).reshape(-1, 3), np.array(merged_new, np.float32).reshape(-1, 3),
                   np.array(merged_weight, np.float32), ink, ink_old)

    def changes(self, minimum: float = 3.0, limit: int = 12) -> list[dict]:
        """给界面看的换色清单：只列变化明显的，按面积排序，颜色相近的合成一条。"""
        out = []
        for index in np.argsort(-self.weight):
            delta = float(np.linalg.norm(self.new[index] - self.old[index]))
            if delta < minimum:
                continue
            old_hex, new_hex = (hex_color(to_rgb(color[None, None])[0, 0]) for color in (self.old[index], self.new[index]))
            if any(item["old"] == old_hex or np.linalg.norm(self.old[index] - np.array(item["lab"], np.float32)) < 3 for item in out):
                continue
            out.append({"old": old_hex, "new": new_hex, "delta": round(delta, 1), "lab": [round(float(v), 2) for v in self.old[index]]})
            if len(out) >= limit:
                break
        return [{key: value for key, value in item.items() if key != "lab"} for item in out]

    def map(self, lab: np.ndarray, fills: bool = True) -> np.ndarray:
        """按对照表换色：和某个旧颜色几乎一样的换成它的新颜色，差得比 PALETTE_REACH 远就不动。
        旧墨色（成块的黑）总是换成新描线色；fills 为 False 时只换这一项（「保持原图颜色」）。"""
        old, new, weight = (self.old, self.new, self.weight) if fills else (self.old[:0], self.new[:0], self.weight[:0])
        if self.ink is not None and self.ink_old is not None:
            old = np.vstack([old, self.ink_old[None]])
            new = np.vstack([new, self.ink[None]])
            weight = np.append(weight, max(float(weight.sum()) if len(weight) else 1.0, 1.0))
        if not len(old):
            return lab
        flat = lab.reshape(-1, 3)
        colors, inverse = np.unique(np.round(flat, 1), axis=0, return_inverse=True)
        distance = np.linalg.norm(colors[:, None, :] - old[None, :, :], axis=2)
        near = np.exp(-(distance / 2.5) ** 2) * np.sqrt(weight)[None, :]
        near[distance > PALETTE_REACH] = 0
        total = near.sum(axis=1)
        shift = (near @ (new - old)) / np.maximum(total, 1e-9)[:, None]
        reach = np.clip((PALETTE_REACH - distance.min(axis=1)) / (PALETTE_REACH - PALETTE_EXACT), 0, 1)[:, None]
        mapped = colors + shift * reach * (total > 0)[:, None]
        return mapped[inverse.reshape(-1)].reshape(lab.shape).astype(np.float32)

    def trust(self, lab: np.ndarray) -> np.ndarray:
        """每个颜色在样例里有多少依据（0–1）：和样例里的某个旧颜色（含旧墨色）几乎一样是 1，差到 PALETTE_REACH
        以外是 0，中间渐变，和 map 的过渡一致。样例里「没变」的颜色也算依据（比如棕色保持棕色）。"""
        old = self.old if self.ink is None or self.ink_old is None else np.vstack([self.old, self.ink_old[None]])
        if not len(old):
            return np.zeros(lab.shape[:-1], np.float32)
        colors, inverse = np.unique(np.round(lab.reshape(-1, 3), 1), axis=0, return_inverse=True)
        distance = np.linalg.norm(colors[:, None, :] - old[None, :, :], axis=2).min(axis=1)
        trust = np.clip((PALETTE_REACH - distance) / (PALETTE_REACH - PALETTE_EXACT), 0, 1)
        return trust[inverse.reshape(-1)].reshape(lab.shape[:-1]).astype(np.float32)


def weighted_median(values: np.ndarray, weights: np.ndarray) -> float:
    order = np.argsort(values)
    cumulative = np.cumsum(weights[order])
    return float(values[order][np.searchsorted(cumulative, cumulative[-1] / 2.0)])


def hex_color(rgb) -> str:
    red, green, blue = (int(round(float(v))) for v in rgb)
    return f"#{red:02x}{green:02x}{blue:02x}"


# ------------------------------------------------------------------ 原图的线
def dark_lines(light: np.ndarray, inside: np.ndarray, darkest: float) -> tuple[np.ndarray, float]:
    """找比周围暗的细线，返回（线，大致线宽）。

    先用黑帽找确定是线的像素（两个尺寸：两条线交汇处会有一团比核还宽的暗色），
    再顺着相连的暗像素往外长，最多长一个线宽，把交汇处整团吃进来；更大的暗色块仍然算填色。"""
    hat = black_hat(light)
    wide = black_hat(light, 2 * KERNEL - 1)
    lines = ((hat > 12) | (wide > 30)) & (light < darkest) & inside
    width = 3.0
    if lines.sum() > 30:
        skeleton = skeletonize(lines)
        if skeleton.sum() > 10:
            width = float(np.clip(2.0 * np.median(ndimage.distance_transform_edt(lines)[skeleton]), 2.0, 14.0))
    dark = (light < darkest - 10) & inside
    for _ in range(int(math.ceil(width))):
        grown = lines | (dilate(lines, 1) & dark)
        if (grown == lines).all():
            break
        lines = grown
    lines |= dilate(lines, 1) & ((hat > 6) | (wide > 15)) & inside  # 线边上的抗锯齿
    return lines, width


@dataclass
class Structure:
    inside: np.ndarray  # 有内容（alpha > 0）
    lines: np.ndarray  # 原图的黑线（含抗锯齿）
    rim: np.ndarray  # 贴着外轮廓的那段线
    cut: np.ndarray  # 切口附近：原图在这里没有轮廓线
    width: float  # 原图描线大致多宽


def structure(original: np.ndarray) -> Structure:
    alpha = original[..., 3].astype(np.float32) / 255.0
    inside = alpha > 0.02
    lab = to_lab(over_white(original))
    lines, width = dark_lines(lab[..., 0], inside, 45.0)
    to_outside = ndimage.distance_transform_edt(inside) if (~inside).any() else np.full(alpha.shape, np.inf)
    # 图的四条边不算轮廓（不透明的整张图、贴边的碎图）
    border = np.zeros_like(inside)
    border[0, :] = border[-1, :] = border[:, 0] = border[:, -1] = True
    edge = inside & (to_outside <= 1.5)
    # 外轮廓：从边缘上的线出发，沿着线往里最多走一个线宽，不会顺着分叉跑进内部
    seeds = lines & edge
    rim = seeds.copy()
    for _ in range(int(math.ceil(width)) + 1):
        grown = dilate(rim, 1) & lines
        if (grown == rim).all():
            break
        rim = grown
    cut_edge = (edge | (border & inside)) & ~dilate(lines, 2)
    cut = inside & (distance_to(cut_edge) <= width + 2) & (distance_to(lines) > 2)
    return Structure(inside, lines, rim, cut, width)


# ------------------------------------------------------------------ 重合成
def compose(original: Image.Image, raw: Image.Image, palette: Palette, settings: Settings,
            debug: Optional[dict] = None) -> tuple[Image.Image, dict]:
    """original：原图 RGBA；raw：模型的结果，已经切回原尺寸（RGB，或带透明的 RGBA，透明处当白底）。
    debug 传一个 dict 进来时，把中间结果放进去（测试和排查用）。"""
    source = np.array(original.convert("RGBA"))
    if raw.size != original.size:
        raw = raw.resize(original.size, Image.LANCZOS)
    drawn = over_white(np.array(raw.convert("RGBA")))
    alpha = source[..., 3]
    shape = structure(source)
    if settings.mode == "raw":
        out = np.dstack([np.clip(drawn + 0.5, 0, 255).astype(np.uint8), alpha])
        return Image.fromarray(out, "RGBA"), {"mode": "raw"}

    inside = shape.inside
    lab_ai = to_lab(drawn)
    light = lab_ai[..., 0]
    hat = black_hat(light)
    strong = (hat > 20) & (light < 45) & inside
    ink_ai = np.median(lab_ai[strong], axis=0) if strong.sum() > 30 else np.array(DEFAULT_INK, np.float32)
    # 描线色总是对齐样例新图的描线（「保持原图颜色」只管填色）
    ink_target = palette.ink if palette.ink is not None else ink_ai

    # 模型这张图里的填色参照：从不像线的像素往外铺。只在有内容的地方和外面一圈铺，透明的大片不用管；
    # 外面那一圈是模型的白底，孤立的笔画（闭眼、眉毛）靠它才知道自己是线
    found, _ = dark_lines(light, inside, 55.0)
    coarse = found | ((hat > 8) & (light < 62) & inside)
    reach = dilate(inside, 2)
    plain = reach & ~dilate(coarse, 1) & (hat < 4)
    fill_ai, known = flood(lab_ai, plain, coarse, reach)
    fill_ai, known = flood(fill_ai, known, allowed=reach)
    fill_ai = np.where(known[..., None], fill_ai, lab_ai)

    # 每个像素有几成是线：把它看成「线色 × a + 填色 × (1 - a)」
    toward = ink_ai[None, None, :] - fill_ai
    span = np.maximum((toward ** 2).sum(axis=2), 1.0)
    share = ((lab_ai - fill_ai) * toward).sum(axis=2) / span
    # 不在「填色 → 线色」连线上的颜色不是线（比如耳朵里的橙色小记号），离得越远越不算
    residual = np.linalg.norm(lab_ai - fill_ai - np.clip(share, 0, 1)[..., None] * toward, axis=2)
    ink = np.clip((share - 0.12) / 0.76, 0, 1) * np.clip(1.0 - (residual - 8.0) / 12.0, 0, 1)
    ink[np.sqrt(span) < 12] = 0  # 填色和线一样深，分不出来
    ink *= dilate(coarse, 1)
    ink[~inside] = 0
    if debug is not None:
        debug.update(ink_raw=ink.copy(), shape=shape, fill_ai=fill_ai)

    # 淡的只留在实线边上（那是线的抗锯齿边），离线远的是填色里的排线和颗粒
    ink[(ink <= 0.6) & ~dilate(ink > 0.6, 2)] = 0
    # 去掉散点：太小、又不挨着大块线的
    count, labels, stats, _ = cv2.connectedComponentsWithStats((ink > 0.35).astype(np.uint8), 8)
    if count > 1:
        areas = stats[:, cv2.CC_STAT_AREA]
        big = np.zeros(count, bool)
        big[1:] = areas[1:] >= max(12, shape.width ** 2)
        near_big = dilate(big[labels], 2)
        small = (labels > 0) & ~big[labels] & ~near_big
        ink[dilate(small, 1) & ~near_big] = 0

    # 只改原图的黑线：离原图的线远的不要（切口上补的线、给没描边的地方加的边），切口附近的也不要
    support = np.clip(1.0 - (distance_to(shape.lines) - max(3.0, shape.width / 2 + 2.0)) / 2.0, 0, 1)
    dropped = int(((ink > 0.5) & ((support < 0.5) | shape.cut)).sum())
    ink *= support
    ink[shape.cut] = 0
    if debug is not None:
        debug.update(ink=ink.copy())

    # 填色：按原图的色块，从离旧线远的像素铺开，铺到模型的线就停
    lab_orig = to_lab(source[..., :3].astype(np.float32))
    core = inside & ~dilate(shape.lines, 1)
    wall = ink > 0.5
    fill, known = flood(lab_orig, core & ~wall, wall, reach)
    fill, known = flood(fill, known, allowed=reach)
    fill = np.where(known[..., None], fill, lab_orig)
    # 模型在这里没画线：取模型的颜色、加纹理都只看这些像素，排线、散点和被去掉的线不算
    bare = inside & ~dilate(coarse, 1)
    if settings.colors == "original":
        fill = palette.map(fill, fills=False)
    else:
        # examples：参考图（样例）里有的颜色照参考图换，没有的用模型画的颜色（它也看过参考图）；model：全用模型的
        painted = model_colors(np.array(raw.convert("RGBA"))[..., :3], alpha)
        fill = fill + color_shift(source[..., :3], core & ~wall, painted, bare, palette, wall, reach,
                                  follow=settings.colors == "examples")
    if settings.texture > 0:
        if settings.colors == "model":
            # 往模型画的颜色上靠，拉到 1 就是模型画的填色原样
            fill = np.where(bare[..., None], fill + settings.texture * (painted - fill), fill)
        else:
            detail = light - cv2.GaussianBlur(light, (0, 0), 1.5)
            fill[..., 0] = fill[..., 0] + settings.texture * detail * bare

    # 线的颜色：模型的笔触，整体挪到目标描线色
    solid = ink > 0.7
    if solid.any():
        _, (rows, cols) = ndimage.distance_transform_edt(~solid, return_indices=True)
        line_lab = lab_ai[rows, cols] + (ink_target - ink_ai)[None, None, :]
    else:
        line_lab = np.broadcast_to(np.asarray(ink_target, np.float32), lab_ai.shape).copy()

    # 原图外轮廓上的线一定要有；模型漏掉的内部线补回
    rim = np.clip(1.0 - distance_to(shape.rim), 0, 1)
    final = np.maximum(ink, rim)
    restored = 0
    if settings.restore:
        far = distance_to(ink > 0.5) > max(3.0, shape.width)
        lost = shape.lines & ~shape.rim & far & ~shape.cut
        restored = int(lost.sum())
        final = np.maximum(final, np.clip(1.0 - distance_to(lost), 0, 1))

    if debug is not None:
        debug.update(fill=fill, final=final, core=core, wall=wall)
    color = final[..., None] * to_rgb(line_lab) + (1 - final[..., None]) * to_rgb(fill)
    out = np.dstack([np.clip(color + 0.5, 0, 255).astype(np.uint8), alpha])
    line_pixels = max(int(shape.lines.sum()), 1)
    info = {
        "mode": "compose",
        "ink": hex_color(to_rgb(np.asarray(ink_ai, np.float32)[None, None])[0, 0]),
        "restored": round(restored / line_pixels, 3),
        "dropped": dropped,
    }
    return Image.fromarray(out, "RGBA"), info


def model_colors(rgb: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    """模型画的颜色（Lab）。模型看到的碎图是叠在白底上的：原图半透明的地方（影子之类），
    把白底扣掉再用，不然成品再套一次透明度会发白。很透明的抗锯齿边不扣，免得放大噪点。"""
    rgb = rgb.astype(np.float32)
    share = alpha.astype(np.float32)[..., None] / 255.0
    under = np.clip((rgb - (1.0 - share) * 255.0) / np.maximum(share, 1e-3), 0, 255)
    return to_lab(np.where((share >= 0.5) & (share < 0.995), under, rgb))


def whiteness(lab: np.ndarray) -> np.ndarray:
    """接近纯白的程度（0–1）。纯白不换：模型常在白色里画渐变（泡泡边上发粉），压平以后是一块脏粉色。"""
    chroma = np.hypot(lab[..., 1], lab[..., 2])
    return np.clip((lab[..., 0] - 95.0) / 2.0, 0, 1) * np.clip((6.0 - chroma) / 2.0, 0, 1)


def color_shift(rgb: np.ndarray, usable: np.ndarray, painted: np.ndarray, bare: np.ndarray, palette: Palette,
                wall: np.ndarray, reach: np.ndarray, follow: bool = True) -> np.ndarray:
    """每种原色换成什么，返回每个像素要加的色差（Lab）。follow 时先看参考图（样例）：参考图里有这种颜色的
    （Palette.trust，纯白也算），照参考图换；没有的，用模型在这张碎图里把它画成的颜色（取中位数）；
    中间按依据多少过渡。不 follow 时全用模型画的。整块决定，过渡色跟着两边的色块走，交界处不会多出一圈暗边。

    只看原图平涂的色块（3×3 邻域同色）；抗锯齿的过渡色和线下面的像素，跟着旁边的色块走。
    原图里看着是一种颜色的，常由差一两个色值的几种拼成（#f65c59、#f65d5a…），模型在其中一种上画了高光，
    分开取就会多出一条原图没有的深浅分界：色差 3 以内的先归成一种，一起取。
    模型在这种颜色上几乎全画了线、取不到样的（比如特效的浅色描边被模型描成了深线），按样例换色。"""
    rgb = np.ascontiguousarray(rgb, dtype=np.uint8)
    kernel = np.ones((3, 3), np.uint8)
    flat = usable.copy()
    for channel in range(3):
        flat &= cv2.dilate(rgb[..., channel], kernel) == cv2.erode(rgb[..., channel], kernel)
    keys = (rgb[..., 0].astype(np.int64) << 16) | (rgb[..., 1].astype(np.int64) << 8) | rgb[..., 2]
    shift = np.zeros(painted.shape, np.float32)
    have = np.zeros(flat.shape, bool)
    values, counts = np.unique(keys[flat], return_counts=True)
    values, counts = values[counts >= 12], counts[counts >= 12]
    if not len(values):
        return shift
    labs = to_lab(np.stack([(values >> 16) & 255, (values >> 8) & 255, values & 255], axis=1).astype(np.float32)[None])[0]
    group = np.full(len(values), -1)
    for index in np.argsort(-counts):  # 面积大的颜色先挑，把和它差 3 以内的收进来
        if group[index] < 0:
            group[(group < 0) & (np.linalg.norm(labs - labs[index], axis=1) < 3.0)] = index
    for leader in np.unique(group):
        members = np.where(group == leader)[0]
        parts = [flat & (keys == values[member]) for member in members]
        region = np.logical_or.reduce(parts)
        samples = painted[region & bare]
        taken = len(samples) >= max(8, MODEL_SHARE * counts[members].sum())
        target = np.median(samples, axis=0) if taken else None
        for member, part in zip(members, parts):
            reference = palette.map(labs[member][None, None])[0, 0]
            goal = target if taken else reference
            if follow:
                trust = max(float(palette.trust(labs[member][None, None])[0, 0]), float(whiteness(labs[member])))
                goal = trust * reference + (1.0 - trust) * goal
            shift[part] = goal - labs[member]
        have |= region
    if not have.any():
        return shift
    shift, known = flood(shift, have, wall, reach)
    shift, known = flood(shift, known, allowed=reach)
    shift[~known] = 0
    return shift


# ------------------------------------------------------------------ 给排队和接口用的
@lru_cache(maxsize=64)
def _palette(folder: str, pairs: tuple[tuple[str, str], ...]) -> Palette:
    loaded = []
    for old, new in pairs:
        try:
            with Image.open(Path(folder) / old) as first, Image.open(Path(folder) / new) as second:
                loaded.append((first.convert("RGBA"), second.convert("RGBA")))
        except OSError:
            continue
    return Palette.learn(loaded)


def example_pairs(group: Optional[dict]) -> tuple[tuple[str, str], ...]:
    """组里全部样例（启用没启用都算：没启用多半是改了设计，配色照样能学）的（旧图，对齐后的新图）。"""
    return tuple((example["old"], example["new"]) for example in (group or {}).get("examples", []) if example.get("old") and example.get("new"))


def palette_for(folder: Path, pairs: Sequence[tuple[str, str]]) -> Palette:
    """文件名带内容编码，样例一换，键就变了，缓存不会用到旧的。"""
    return _palette(str(folder), tuple(tuple(pair) for pair in pairs))


def fingerprint(pairs: Sequence[tuple[str, str]]) -> str:
    return hashlib.sha1("|".join(f"{old}>{new}" for old, new in pairs).encode("utf-8")).hexdigest()[:12]


def wanted(settings: Settings, pairs: Sequence[tuple[str, str]]) -> dict:
    """候选应当按什么处理：设置加上样例的指纹（样例变了，换色表跟着变，要重新处理）。"""
    key = settings.key()
    if settings.mode == "compose":
        key["palette"] = fingerprint(pairs)
    return key


def problems(metrics: dict, info: dict, scale: Optional[float], settings: Settings) -> list[dict]:
    """成品上的问题标记。重合成以后，切口补线、画到外面、线色没变都已经处理掉了，只留下还要人看的。"""
    found = imaging.problems(metrics or {}, scale)
    if settings.mode == "raw":
        return found
    kept = [flag for flag in found if flag["code"] in ("shifted", "large")]
    restored = float((info or {}).get("restored") or 0)
    if restored > LOST_LIMIT:
        kept.append({"code": "lost", "text": f"有 {round(restored * 100)}% 的线模型没画，按原图补上了"})
    return kept
