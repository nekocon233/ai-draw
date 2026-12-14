"""剪件的公用函数，从见习小法师的制作脚本整理而来。可以直接用，也可以复制走改。

图层都是 高×宽×4 的 uint8 数组（不预乘），和原图逐像素对齐；蒙版是同样大小的布尔数组。

    from cutlib import *
    R = setup("inputs/ref.png", "out")      # R 是抠掉白底的原图；之后 X()、Y() 是每个像素的坐标
"""
import math
from pathlib import Path

import cv2
import numpy as np
from PIL import Image
from scipy.ndimage import distance_transform_edt

cv2.setNumThreads(2)
OUT = Path("out")
parts = {}  # save() 记下的 {名字: {"texture", "rect"}}
_state = {}


def setup(ref, out, seeds=()):
    """seeds：被线条围住、但其实是白底的地方（例如手臂和身体之间），各给一个坐标。"""
    global OUT
    with Image.open(ref) as image:
        width, height = image.size
    ys, xs = np.mgrid[:height, :width]
    _state.update(width=width, height=height, x=xs, y=ys)
    OUT = Path(out)
    (OUT / "textures").mkdir(parents=True, exist_ok=True)
    _state["ref"] = matte(ref, seeds)
    return _state["ref"]


def X():
    return _state["x"]


def Y():
    return _state["y"]


def size():
    return _state["width"], _state["height"]


def load(path):
    """读一张图，缩放到和原图一样大。"""
    with Image.open(path) as image:
        image = image.convert("RGBA")
    return np.array(image if image.size == size() else image.resize(size(), Image.LANCZOS))


def blank():
    return np.zeros((_state["height"], _state["width"], 4), np.uint8)


# ---------------------------------------------------------------- 蒙版
def poly(points):
    """多边形，点写成 "x y x y …" 或数组。沿着看到的墨线外缘点，一条线整条归一件。"""
    values = [float(value) for value in points.split()] if isinstance(points, str) else points
    shape = np.round(np.array(values, float).reshape(-1, 2)).astype(np.int32)
    return cv2.fillPoly(np.zeros((_state["height"], _state["width"]), np.uint8), [shape], 1).astype(bool)


def rect(left, top, right, bottom):
    return (X() >= left) & (Y() >= top) & (X() < right) & (Y() < bottom)


def disk(radius):
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (1 + 2 * radius, 1 + 2 * radius))


def grow(mask, radius=1):
    """radius 为负时收缩。"""
    return (cv2.dilate if radius > 0 else cv2.erode)(mask.astype(np.uint8), disk(abs(radius))).astype(bool)


def smooth_shape(mask, radius=2):
    return grow(grow(mask, -radius), radius)


def largest(mask, count=1):
    _, labels, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8))
    return np.isin(labels, 1 + np.argsort(stats[1:, 4])[-count:]) if len(stats) > 1 else mask


def feather(mask, radius=1.4):
    return cv2.GaussianBlur(mask.astype(np.float32), (0, 0), radius)


# ---------------------------------------------------------------- 白底转透明
def matte(path, seeds=(), paper=234, ink=104):
    """描边外侧的混色拆成墨色加透明度，深色底上就没有白边。"""
    layer = load(path)
    light = layer[..., :3].min(axis=2)
    lines = light < ink
    sealed = grow(grow(lines, 2), -2)
    _, labels = cv2.connectedComponents((~sealed & (light > paper - 60)).astype(np.uint8), connectivity=4)
    border = np.unique(np.r_[labels[0], labels[-1], labels[:, 0], labels[:, -1]])
    background = np.isin(labels, border[border > 0]) & (light > paper)
    for x, y in seeds:
        if labels[y, x]:
            background |= labels == labels[y, x]
    background = grow(background, 2) & ~lines
    for _ in range(6):
        background |= grow(background) & ~lines & (light > paper - 40)

    rim, color = grow(background, 2), layer[..., :3].astype(np.float32)
    dark = (light < 42).astype(np.float32)
    weight = cv2.blur(dark, (9, 9))
    near = cv2.blur(dark[..., None] * color, (9, 9)) / np.maximum(1e-4, weight[..., None])
    near[weight < .03] = np.median(color[light < 42], axis=0) if (light < 42).any() else 20
    alpha = np.clip(((254 - color) * (254 - near)).sum(2) / np.maximum(1, ((254 - near) ** 2).sum(2)), 0, 1)
    alpha[(alpha < .063) & background] = 0
    alpha[(alpha < .16) & (weight < .012)] = 0
    alpha[~rim] = 1
    mixed = rim & (alpha < .975) & (background | (light > 24))
    layer[mixed, :3] = near[mixed].round()
    layer[mixed, 3] = np.rint(255 * alpha[mixed])
    layer[layer[..., 3] == 0] = 0
    return layer


# ---------------------------------------------------------------- 图层
def keep(layer, mask):
    result = layer.copy()
    result[~mask] = 0
    return result


def restore(layer, mask):
    """看得见的地方用回原图像素。"""
    layer[mask] = _state["ref"][mask]


def over(below, above):
    """above 盖在 below 上面。"""
    base, top = below.astype(np.float32), above.astype(np.float32)
    a = top[..., 3:] / 255
    b = base[..., 3:] / 255 * (1 - a)
    total = a + b
    result = np.zeros_like(base)
    result[..., :3] = np.where(total > 0, (top[..., :3] * a + base[..., :3] * b) / np.maximum(total, 1e-6), 0)
    result[..., 3:] = total * 255
    result = np.rint(result).astype(np.uint8)
    untouched = above[..., 3] == 0
    result[untouched] = below[untouched]
    return result


def blend(first, second, mask):
    weight = np.clip(mask, 0, 1)[..., None].astype(np.float32)
    return (first * (1 - weight) + second * weight + .5).astype(np.uint8)


def match(layer, near=22):
    """补画图的整体色调往原图校正：取两边都不透明、颜色本来就接近的像素，按中位差平移。"""
    ref = _state["ref"]
    same = (layer[..., 3] > 250) & (ref[..., 3] > 250) & (ref[..., 1] > 60) & (np.abs(layer[..., :3].astype(int) - ref[..., :3]).max(axis=2) < near)
    if not same.any():
        return layer
    shift = np.median(ref[same, :3].astype(float) - layer[same, :3], axis=0)
    result = layer.copy()
    result[..., :3] = np.clip(layer[..., :3] + (np.minimum(1, layer[..., 1:2] / 103) * shift * .95).round(), 0, 255)
    return result


def patch(layer, good, hole):
    """用最近的好像素填洞。"""
    _, index = distance_transform_edt(~good, return_indices=True)
    layer[hole] = layer[tuple(index[:, hole])]


def sample(layer, source, target, scale_x=1., scale_y=1.):
    """从别处借一块纹理：layer 里 source 处的内容搬到 target。"""
    map_x = ((X() - target[0]) * scale_x + source[0]).astype(np.float32)
    map_y = ((Y() - target[1]) * scale_y + source[1]).astype(np.float32)
    return cv2.remap(layer, map_x, map_y, cv2.INTER_LINEAR)


def ink(layer, mask, width=5, seed=3212):
    """给 layer 在 mask 范围内的轮廓补一圈墨线。

    颜色从原图的墨线里抽，边缘带毛刺，被挡住的边露出来时才不会像切口。
    """
    ref = _state["ref"]
    depth = cv2.distanceTransform((layer[..., 3] > 64).astype(np.uint8), cv2.DIST_L2, 5)
    random = np.random.default_rng(seed)
    noise = feather(random.normal(size=depth.shape), .64)
    pool = ref[(ref[..., :3].max(axis=2) < 48) & (ref[..., 3] == 255)]
    edge = mask & (depth > 0) & (depth <= width + .7 + noise * 1.4)
    layer[edge] = pool[random.integers(len(pool), size=edge.sum())]
    layer[edge, 3] = np.rint(255 * np.clip((depth[edge] - 1.1 + noise[edge] * .98) * .8 + .58, 0, 1))


def save(name, layer, pad=5, box=None):
    """裁到外框，存成 out/textures/<name>.png；parts[name] 里记下 texture 和 rect。"""
    width, height = size()
    if box is None:
        ys, xs = np.nonzero(layer[..., 3] > 0)
        box = (xs.min() - pad, ys.min() - pad, xs.max() + 1 + pad, ys.max() + 1 + pad)
    left, top, right, bottom = map(int, box)
    big = np.zeros((bottom - top, right - left, 4), np.uint8)
    y0, x0, y1, x1 = max(0, top), max(0, left), min(height, bottom), min(width, right)
    big[y0 - top:y1 - top, x0 - left:x1 - left] = layer[y0:y1, x0:x1]
    Image.fromarray(big).save(OUT / f"textures/{name}.png")
    parts[name] = {"texture": f"textures/{name}.png", "rect": [left, top, right - left, bottom - top]}
    return parts[name]


def board(names, path, cell=240, cols=6, background="#ff00ff"):
    """把几件贴图放大拼在一起，看边缘用。"""
    sheet = Image.new("RGB", (cols * cell, math.ceil(len(names) / cols) * cell), background)
    for index, name in enumerate(names):
        with Image.open(OUT / f"textures/{name}.png") as opened:
            image = opened.convert("RGBA")
        k = min(cell / image.width, cell / image.height)
        image = image.resize((max(1, round(image.width * k)), max(1, round(image.height * k))), Image.LANCZOS)
        sheet.paste(image, (index % cols * cell, index // cols * cell), image)
    sheet.save(path)
