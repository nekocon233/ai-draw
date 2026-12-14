"""图层的图像处理：白底转透明、左右分开、和原图对照检查。图层都是 高×宽×4 的 uint8 数组，不预乘。"""
from typing import Optional

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

cv2.setNumThreads(2)
PAPER = 254.0
ORDER_NOTE = "前后次序按原图调整过"
FONT = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"


def _disk(r: int) -> np.ndarray:
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))


def grow(mask: np.ndarray, r: int) -> np.ndarray:
    return (cv2.dilate if r > 0 else cv2.erode)(mask.astype(np.uint8), _disk(abs(r))) > 0


def flood(light: np.ndarray, seal: int = 2) -> np.ndarray:
    """从四边连通的白色算白底。描边上几个像素宽的缺口先封住，免得白布、白毛被当成白底抠掉。"""
    far = np.pad(cv2.erode(light.astype(np.uint8), _disk(seal)), 1, constant_values=1)
    cv2.floodFill(far, None, (0, 0), 2)
    core = (far[1:-1, 1:-1] == 2).astype(np.uint8)
    for _ in range(seal + 2):
        core = cv2.dilate(core, np.ones((3, 3), np.uint8)) & light.astype(np.uint8)
    return core > 0


def unmix(rgb: np.ndarray, background: np.ndarray) -> np.ndarray:
    """描边外侧混了白纸的像素拆成“墨色 + 透明度”，放到深色背景上没有白边。"""
    c = rgb.astype(np.float32)
    ink = ((c[..., 1] < 46) & (c[..., 0] < 62) & (c[..., 2] < 90)).astype(np.float32)
    weight = cv2.blur(ink, (9, 9))
    near = cv2.blur(ink[..., None] * c, (9, 9)) / np.maximum(1e-4, weight[..., None])
    near[weight < .03] = (18, 18, 40)
    t = np.clip(((PAPER - c) * (PAPER - near)).sum(2) / ((PAPER - near) ** 2).sum(2), 0, 1)
    rim = grow(background, 2)
    alpha = np.ones(background.shape, np.float32)
    alpha[rim] = np.where(weight[rim] > .012, t[rim], np.where(background[rim], 0, 1))
    alpha[(alpha < .07) | (background & (alpha < .16) & (weight < .03))] = 0
    out, mixed = c.copy(), rim & (alpha < .975)
    out[mixed] = near[mixed]
    return np.clip(np.rint(np.dstack([out, alpha * 255])), 0, 255).astype(np.uint8)


def cut_out(image: Image.Image, size: tuple[int, int], hair: bool = False) -> np.ndarray:
    """白底图变透明图层。毛发图层里的白色一律当白底，缝隙里才不会留下白块；圈在里面的白色太多时，那就是它自己的颜色。"""
    rgb = np.asarray(image.convert("RGB").resize(size, Image.LANCZOS))
    light = rgb.min(axis=2) > 234
    outside = flood(light)
    gaps = (light & ~outside).sum() / max(1, (~outside).sum())
    layer = unmix(rgb, light if hair and gaps < .12 else outside)
    count, labels, stats, _ = cv2.connectedComponentsWithStats((layer[..., 3] > 60).astype(np.uint8))
    layer[np.isin(labels, [i for i in range(1, count) if stats[i][4] < 14])] = 0
    return layer


def content_box(layer: np.ndarray, margin: int = 6) -> list[int]:
    """有内容的范围 [左, 上, 宽, 高]，网页上按它裁缩略图。"""
    ys, xs = np.nonzero(layer[..., 3] > 8)
    height, width = layer.shape[:2]
    if not len(xs):
        return [0, 0, width, height]
    left, top = max(0, int(xs.min()) - margin), max(0, int(ys.min()) - margin)
    return [left, top, min(width, int(xs.max()) + 1 + margin) - left, min(height, int(ys.max()) + 1 + margin) - top]


def split_sides(layer: np.ndarray) -> Optional[tuple[np.ndarray, np.ndarray]]:
    """成对的东西按左右分开。两边连在一起、分不开时返回 None。"""
    solid = (layer[..., 3] > 60).astype(np.uint8)
    for reach in (9, 5, 3, 1):  # 先把挨着的碎块并到一起；两边离得很近时也会粘上，所以再往细里试
        count, labels, stats, centers = cv2.connectedComponentsWithStats(cv2.dilate(solid, np.ones((reach, reach), np.uint8)))
        if count < 3:
            continue
        middle = np.average(centers[1:, 0], weights=stats[1:, 4])
        sides = []
        for left in (True, False):
            side = layer.copy()
            side[~np.isin(labels, [i for i in range(1, count) if (centers[i][0] < middle) == left])] = 0
            sides.append(side)
        sizes = [int((side[..., 3] > 60).sum()) for side in sides]
        if min(sizes) > .12 * max(sizes):
            return sides[0], sides[1]
    return None


def fill_eyes(layer: np.ndarray) -> np.ndarray:
    """脸底上留白的两只眼睛连同外面那圈描线填成周围的肤色，眼白由后面的步骤单独画。"""
    solid = layer[..., 3] > 60
    white = cv2.morphologyEx((solid & (layer[..., :3].min(axis=2) > 246)).astype(np.uint8), cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(white)
    out = layer.copy()
    for index in sorted(range(1, count), key=lambda i: -stats[i][4])[:2]:
        if stats[index][4] < 150:
            continue
        hole = grow(labels == index, 2)
        near = grow(hole, 9)
        line = near & solid & (layer[..., :3].max(axis=2) < 130)
        hole |= near & grow(line, 2)
        ring = grow(hole, 5) & ~hole & solid & (layer[..., :3].min(axis=2) > 150)
        if ring.any():
            out[hole, :3] = np.median(layer[ring][:, :3], axis=0)
            out[hole, 3] = 255
    return out


def over(base: np.ndarray, top: np.ndarray) -> np.ndarray:
    result = Image.fromarray(base)
    result.alpha_composite(Image.fromarray(top))
    return np.asarray(result)


def paper_of(reference: np.ndarray) -> np.ndarray:
    return flood(reference.min(axis=2) > 240)


def _drift(reference: np.ndarray, layer: np.ndarray, seen: np.ndarray) -> float:
    """整件一致地错开了几个像素。取几十块有纹理的小图去原图附近找，多数指向同一个方向才算。"""
    gray = cv2.cvtColor(reference, cv2.COLOR_RGB2GRAY)
    k = layer[..., 3:].astype(np.float32) / 255
    flat = cv2.cvtColor(np.clip(layer[..., :3] * k + 255 * (1 - k), 0, 255).astype(np.uint8), cv2.COLOR_RGB2GRAY)
    size, (h, w), moves = (28 if (layer[..., 3] > 128).sum() > 4000 else 16), gray.shape, []
    for y in range(8, h - size - 8, size // 2):
        for x in range(8, w - size - 8, size // 2):
            if seen[y:y + size, x:x + size].mean() < .7 or flat[y:y + size, x:x + size].std() < 12:
                continue
            score = cv2.matchTemplate(gray[y - 8:y + size + 8, x - 8:x + size + 8], flat[y:y + size, x:x + size], cv2.TM_CCOEFF_NORMED)
            _, best, _, at = cv2.minMaxLoc(score)
            if best > .86:
                # 没有花纹的直边沿着自己滑动都对得上，原地也对得上就算没偏
                moves.append((0, 0) if best - score[8, 8] < .02 else (at[0] - 8, at[1] - 8))
    if len(moves) < 4:
        return 0.0
    middle = np.median(moves, axis=0)
    steady = np.mean(np.hypot(*(np.array(moves) - middle).T) < 1.6) > .6
    return float(np.hypot(*middle)) if steady else 0.0


def review(layers: list[tuple[dict, np.ndarray]], reference: np.ndarray) -> tuple[dict, np.ndarray]:
    """按前后次序叠起来和原图比，结果写进每层的 check，返回（总分，漏画示意图）。

    探出：画到原图轮廓外面，被挡住的东西不可能出现在白底上，所以探出就是画错了。
    不一样：这件露在最上面的地方有多少和原图不同，太高说明漏画了东西或者改了设计。
    脸底的眼睛已经填成肤色，原图那里是眼白，不算画错。
    """
    ordered = sorted(layers, key=lambda pair: pair[0]["z"])
    paper, stack, top = paper_of(reference), np.full((*reference.shape[:2], 3), 255, np.float32), np.full(reference.shape[:2], -1)
    for index, (_, layer) in enumerate(ordered):
        k = layer[..., 3:].astype(np.float32) / 255
        stack = stack * (1 - k) + layer[..., :3] * k
        top[layer[..., 3] > 128] = index
    different = cv2.blur(np.abs(stack - reference).mean(axis=2), (3, 3))
    pale = (reference.min(axis=2) > 214) & (np.ptp(reference, axis=2) < 34)
    for index, (info, _) in enumerate(ordered):
        if info.get("face"):
            different[(top == index) & grow(pale, 2)] = 0
    away = cv2.distanceTransform(paper.astype(np.uint8), cv2.DIST_L2, 5) > 3
    for index, (info, layer) in enumerate(ordered):
        solid = layer[..., 3] > 128
        pixels, seen, beyond = int(solid.sum()), (top == index) & ~away, int((solid & away).sum())
        wrong = float((different[seen] > 34).mean()) if seen.sum() > 60 else 0.0
        drift, why = _drift(reference, layer, seen), []
        if not pixels:
            why.append("这一层是空的")
        elif beyond / pixels > .03 and beyond > 150:
            why.append(f"画到轮廓外面 {beyond / pixels:.0%}")
        if wrong > .3 and seen.sum() > 300:
            why.append(f"露出来的部分有 {wrong:.0%} 和原图不一样")
        if drift > 2:
            why.append(f"整体偏了 {drift:.0f} 像素")
        info["check"] = {"ok": not why, "why": "、".join(why), "outside": round(beyond / max(1, pixels), 4), "wrong": round(wrong, 3), "drift": round(drift, 1), "seen": int(seen.sum())}
    body, white = ~paper, reference.min(axis=2) > 236

    def tidy(mask: np.ndarray) -> np.ndarray:
        return cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_OPEN, np.ones((5, 5), np.uint8)) > 0

    gap, maybe = tidy(body & (top < 0) & ~white), tidy(body & (top < 0) & white)
    note = (reference * .35 + 165).clip(0, 255)
    note[gap] = reference[gap] * .55 + np.array([230, 30, 60]) * .45
    note[maybe] = (255, 226, 130)
    size = max(1, int(body.sum()))
    return {"different": round(float((body & (different > 34)).sum()) / size, 4), "missing": round(float(gap.sum()) / size, 4)}, note.astype(np.uint8)


def settle_order(layers: list[tuple[dict, np.ndarray]], reference: np.ndarray) -> list[str]:
    """清单里的前后次序偶尔会写错，例如把身后的飘带排到最前面，这种错重画也没用。

    露出来的地方和原图差很多的层，逐个换到别的位置试，明显更像原图才采用。要先跑过 review；返回动过的图层名。
    """
    half = (reference.shape[1] // 2, reference.shape[0] // 2)
    target = cv2.resize(reference, half, interpolation=cv2.INTER_AREA).astype(np.float32)
    body = cv2.resize(paper_of(reference).astype(np.uint8), half, interpolation=cv2.INTER_NEAREST) == 0

    def small(layer: np.ndarray) -> np.ndarray:
        alpha = layer[..., 3:].astype(np.float32) / 255
        return cv2.resize(np.dstack([layer[..., :3] * alpha, alpha]), half, interpolation=cv2.INTER_AREA)  # 预乘过的

    def put(below: np.ndarray, above: np.ndarray) -> np.ndarray:
        return above + below * (1 - above[..., 3:])

    order = sorted(({"info": info, "picture": small(layer)} for info, layer in layers), key=lambda item: item["info"]["z"])
    paper, empty, moved = np.full((*target.shape[:2], 4), 255, np.float32), np.zeros((*target.shape[:2], 4), np.float32), []
    paper[..., 3] = 1
    doubtful = sorted((item for item in order if item["info"]["check"].get("wrong", 0) > .3 and item["info"]["check"].get("seen", 0) > 300), key=lambda item: -item["info"]["check"]["wrong"] * item["info"]["check"]["seen"])
    for item in doubtful:
        others, now = [other for other in order if other is not item], order.index(item)
        under, over_ = [paper], [empty]  # under[k]：前 k 层叠在纸上；over_[k]：第 k 层往上的叠在一起
        for other in others:
            under.append(put(under[-1], other["picture"]))
        for other in reversed(others):
            over_.append(put(other["picture"], over_[-1]))
        over_.reverse()
        costs = []
        for k in range(len(others) + 1):
            stack = put(put(under[k], item["picture"]), over_[k])[..., :3]
            costs.append(int((body & (cv2.blur(np.abs(stack - target).mean(axis=2), (3, 3)) > 34)).sum()))
        best = min(range(len(costs)), key=lambda k: (costs[k], abs(k - now)))
        if costs[now] - costs[best] < .15 * item["info"]["check"]["seen"] / 4:
            continue
        order = [*others[:best], item, *others[best:]]
        moved.append(item["info"]["name"])
    if moved:  # 次序定了再写回数值：没动过的保持原样，挤在一起时往前推一点
        for index, item in enumerate(order):
            behind = order[index - 1]["info"]["z"] if index else None
            front = next((other["info"]["z"] for other in order[index + 1:] if other["info"]["name"] not in moved), None)
            if item["info"]["name"] in moved:
                item["info"]["z"] = round(((behind if behind is not None else front - 2) + (front if front is not None and (behind is None or front > behind) else (behind or 0) + 2)) / 2, 3)
                item["info"]["note"] = ORDER_NOTE
            if behind is not None and item["info"]["z"] <= behind and (item["info"]["name"] in moved or order[index - 1]["info"]["name"] in moved):
                item["info"]["z"] = round(behind + .01, 3)
    return moved


def badness(check: dict) -> float:
    """重画以后留更好的那张，用这个分数比，越小越好。"""
    return check.get("outside", 0) * 4 + check.get("wrong", 0) + (1 if "空的" in check.get("why", "") else 0) + min(1, check.get("drift", 0) / 8)


def review_extra(image: Image.Image, reference: np.ndarray, limit: float) -> tuple[np.ndarray, dict]:
    """补画图和表情图只该改一处：检查没改的地方还对得上。返回（缩放到原图大小的图，检查结果）。"""
    size = (reference.shape[1], reference.shape[0])
    picture = np.asarray(image.convert("RGB").resize(size, Image.LANCZOS))
    a, b = (cv2.cvtColor(value, cv2.COLOR_RGB2GRAY).astype(np.float32) for value in (reference, picture))
    (dx, dy), _ = cv2.phaseCorrelate(a, b, cv2.createHanningWindow(size, cv2.CV_32F))
    changed, drift, why = float((np.abs(picture.astype(int) - reference).max(axis=2) > 48).mean()), float(np.hypot(dx, dy)), []
    if drift > 1.5:
        why.append(f"和原图错开了 {drift:.0f} 像素")
    if changed > limit:
        why.append(f"改动了画面的 {changed:.0%}，比要求的多")
    if changed < .0015:
        why.append("几乎没有改动")
    return picture, {"ok": not why, "why": "、".join(why), "changed": round(changed, 3), "drift": round(drift, 1)}


def contact_sheet(layers: list[tuple[dict, np.ndarray]], cell: int = 230, columns: int = 7) -> Image.Image:
    """给 AI 看的总览：每层裁到外框，写上名字。"""
    font = ImageFont.truetype(FONT, 20)
    sheet = Image.new("RGB", (columns * cell, -(-len(layers) // columns) * (cell + 30)), "#ffffff")
    draw = ImageDraw.Draw(sheet)
    for index, (info, layer) in enumerate(layers):
        image, x, y = Image.fromarray(layer), index % columns * cell, index // columns * (cell + 30)
        box = image.getchannel("A").point(lambda value: 255 if value > 60 else 0).getbbox()
        draw.rounded_rectangle([x + 4, y + 4, x + cell - 4, y + cell + 26], 8, fill="#dfe6ee")
        draw.text((x + cell / 2, y + cell + 10), info["label"][:14], fill="#1f2a37", font=font, anchor="mm")
        if box:
            image = image.crop(box)
            k = min((cell - 30) / image.width, (cell - 30) / image.height, 3)
            image = image.resize((max(1, round(image.width * k)), max(1, round(image.height * k))), Image.LANCZOS)
            sheet.paste(image, (x + (cell - image.width) // 2, y + 6 + (cell - 20 - image.height) // 2), image)
    return sheet
