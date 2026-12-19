"""挑毛病：做的人说做完以后，另开一个对话放大看，和原图逐处对，把毛病按“第几秒、哪个坐标”列出来交回去改。

自动检查只认得出没描线的边、被填色的背景这几种；线条重影、碎线、手画得不像，要靠眼睛看。做的人看自己的
东西看久了会漏，分数一过线就收尾，所以看的人不能是他。分两步：先看全身和头部的大图找可疑的地方，再把每一处
放大到六倍，和原图并排复核一遍，去掉看错的。
"""
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

FONT = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
CLEAR = "#8fbbea"  # 透明的地方垫这个颜色：白边、黑线和露底都看得出来
SIDE = 1240  # 一张图最长的边。再大会被看图模型缩小，细线就看不清了
MARGIN = 34  # 图边上写坐标的地方
MOMENTS = 8
MOST = 14


@dataclass
class Flaw:
    """一处毛病。坐标是角色坐标，weight 3 一眼看得见，2 停下来看得见，1 放大才看得见。"""
    time: float
    x: int
    y: int
    what: str
    should: str = ""
    weight: int = 2
    kind: str = "draw"  # draw 看一处就能判断；act 是姿势、动作别扭，要看整体

    def line(self) -> str:
        return f"{self.time:.1f} 秒 ({self.x},{self.y})：{self.what.rstrip('。')}。{self.should.rstrip('。') + '。' if self.should else ''}"


class Show:
    """从验收时出的逐帧图里取画面。"""

    def __init__(self, frames: Path, reference: Path, stage: list, seconds: float, face: list, *, side: bool = False) -> None:
        self.files = sorted(frames.glob("f*.png"))
        self.fps = max(1, (len(self.files) - 1) / seconds)
        self.side = side
        self.stage, self.seconds = stage, seconds
        with Image.open(reference) as opened:
            image = opened.convert("RGBA")
        self.reference = Image.new("RGB", image.size, "#ffffff")
        self.reference.paste(image, (0, 0), image)
        self.face = face

    def frame(self, time: float) -> Image.Image:
        """某一刻的画面，裁到原图那么大，透明处垫底色。"""
        index = min(len(self.files) - 1, max(0, round(time * self.fps)))
        with Image.open(self.files[index]) as opened:
            image = opened.convert("RGBA")
        base = Image.new("RGB", image.size, CLEAR)
        base.paste(image, (0, 0), image)
        return base

    def crop(self, time: Optional[float], box: tuple) -> Image.Image:
        """box 是角色坐标；time 不写就取原图。超出画面的地方是黑的。"""
        left, top = (0, 0) if time is None else self.stage[:2]
        return (self.reference if time is None else self.frame(time)).crop(tuple(round(value - origin) for value, origin in zip(box, (left, top, left, top))))

    # ------------------------------------------------------------ 选时刻
    def moments(self, count: int = MOMENTS) -> list[float]:
        """挑差别最大的几个时刻：每次都取离已经选中的最远的那一帧，动作的两头和中途都会选到。脸单独算一份，眨眼、张嘴才不会被漏掉。"""
        step = max(1, round(self.fps / 8))
        rows = []
        for index in range(0, len(self.files) - 1, step):
            with Image.open(self.files[index]) as opened:
                image = np.asarray(opened.convert("RGBA")).astype(np.float32)
            flat = image[..., :3] * image[..., 3:] / 255
            left, top, right, bottom = (round(value - origin) for value, origin in zip(self.face, self.stage[:2] * 2))
            rows.append(np.r_[cv2.resize(flat, (48, 48), interpolation=cv2.INTER_AREA).ravel(), cv2.resize(flat[max(0, top):bottom, max(0, left):right], (32, 32), interpolation=cv2.INTER_AREA).ravel()])
        table = np.array(rows)
        chosen, far = [0], np.linalg.norm(table - table[0], axis=1)
        while len(chosen) < min(count, len(table)):
            best = int(far.argmax())
            chosen.append(best)
            far = np.minimum(far, np.linalg.norm(table - table[best], axis=1))
        return [round(index * step / self.fps, 2) for index in sorted(chosen)]

    def regions(self, times: list[float]) -> dict[str, tuple]:
        """按选中的时刻里角色到过的地方定范围。横版角色再加一块，放大检查两条腿和鞋。"""
        boxes = []
        for time in times:
            with Image.open(self.files[min(len(self.files) - 1, round(time * self.fps))]) as opened:
                box = opened.getchannel("A").point(lambda value: 255 if value > 60 else 0).getbbox()
            boxes.append([value + origin for value, origin in zip(box, self.stage[:2] * 2)])
        left, top, right, bottom = min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)
        x0, y0, x1, y1 = self.face
        wide, high = x1 - x0, y1 - y0
        head = (max(left, x0 - wide * .22), max(top, y0 - high * .2), min(right, x1 + wide * .22), min(bottom, y1 + high * .22))
        body = (left, y1 - high * .25, right, min(bottom, y1 + (bottom - y1) * .52))
        regions = {"头部": head, "身体": body}
        if self.side:
            regions["腿和鞋"] = (left, y1 + (bottom - y1) * .35, right, bottom)
        return {name: tuple(round(value) for value in box) for name, box in regions.items()}

    # ------------------------------------------------------------ 拼图
    def plate(self, time: Optional[float], box: tuple, title: str) -> Image.Image:
        """一块放大图，上边和左边写着角色坐标。"""
        k = min((SIDE - MARGIN) / (box[2] - box[0]), (SIDE - MARGIN) / (box[3] - box[1]))
        image = self.crop(time, box)
        image = image.resize((round(image.width * k), round(image.height * k)), Image.LANCZOS)
        board = Image.new("RGB", (image.width + MARGIN, image.height + MARGIN), "#20222b")
        board.paste(image, (MARGIN, MARGIN))
        draw, font = ImageDraw.Draw(board), ImageFont.truetype(FONT, 13)
        step = next((size for size in (10, 20, 40, 50, 100) if size * k >= 46), 200)
        for value in range(-(-box[0] // step) * step, box[2], step):
            at = MARGIN + (value - box[0]) * k
            draw.line([(at, MARGIN - 6), (at, MARGIN)], fill="#ffd166", width=2)
            draw.text((at, MARGIN - 8), str(value), fill="#ffd166", font=font, anchor="mb")
        for value in range(-(-box[1] // step) * step, box[3], step):
            at = MARGIN + (value - box[1]) * k
            draw.line([(MARGIN - 6, at), (MARGIN, at)], fill="#ffd166", width=2)
            draw.text((MARGIN - 8, at), str(value), fill="#ffd166", font=font, anchor="rm")
        draw.text((2, 1), title, fill="#ffffff", font=ImageFont.truetype(FONT, 12))
        return board

    def strip(self, columns: int = 8, cell: int = 300) -> Image.Image:
        """全程的小图，看动作顺不顺。"""
        count, font = columns * 2, ImageFont.truetype(FONT, 16)
        tiles = [(self.seconds * index / count, self.frame(self.seconds * index / count)) for index in range(count)]
        box = Image.new("L", tiles[0][1].size, 0)
        for path in self.files[::max(1, len(self.files) // 40)]:
            with Image.open(path) as opened:
                box.paste(255, (0, 0), opened.getchannel("A").point(lambda value: 255 if value > 60 else 0))
        area = box.getbbox()
        high = round(cell * (area[3] - area[1]) / (area[2] - area[0]))
        board = Image.new("RGB", (columns * (cell + 4), 2 * (high + 24)), "#20222b")
        draw = ImageDraw.Draw(board)
        for index, (time, image) in enumerate(tiles):
            x, y = index % columns * (cell + 4), index // columns * (high + 24)
            board.paste(image.crop(area).resize((cell, high), Image.LANCZOS), (x, y + 22))
            draw.text((x + 4, y + 2), f"{time:.1f} 秒", fill="#ffffff", font=font)
        board.thumbnail((2000, 2000), Image.LANCZOS)
        return board

    def pair(self, flaw: Flaw, number: int, reach: int = 44, side: int = 400) -> Image.Image:
        """一处毛病放大：左边成品那一刻，右边原图同一处。"""
        box = (flaw.x - reach, flaw.y - reach, flaw.x + reach, flaw.y + reach)
        board, font = Image.new("RGB", (side * 2 + 12, side + 30), "#20222b"), ImageFont.truetype(FONT, 17)
        for index, time in enumerate((flaw.time, None)):
            board.paste(self.crop(time, box).resize((side, side), Image.NEAREST if reach < 60 else Image.LANCZOS), (index * (side + 6) + 3, 28))
        draw = ImageDraw.Draw(board)
        draw.text((6, 3), f"{number}. 成品 {flaw.time:.1f} 秒 ({flaw.x},{flaw.y})", fill="#ffd166", font=font)
        draw.text((side + 12, 3), "原图同一处", fill="#ffffff", font=font)
        return board

    def around(self, flaw: Flaw, number: int, near: int = 85, far: int = 190, side: int = 400) -> Image.Image:
        """姿势、动作类的毛病：左边是那一刻放大，右边是前后八格，看得出手的样子和手臂走的路线。"""
        cell = side // 2
        board, font = Image.new("RGB", (side + cell * 4 + 24, side + 54), "#20222b"), ImageFont.truetype(FONT, 15)
        draw, box = ImageDraw.Draw(board), lambda reach: (flaw.x - reach, flaw.y - reach, flaw.x + reach, flaw.y + reach)
        board.paste(self.crop(flaw.time, box(near)).resize((side, side), Image.LANCZOS), (3, 28))
        draw.text((6, 5), f"{number}. 成品 {flaw.time:.1f} 秒 ({flaw.x},{flaw.y})", fill="#ffd166", font=font)
        for index in range(8):
            time = min(self.seconds, max(0, flaw.time + (index - 3) * .12))
            x, y = side + 9 + index % 4 * (cell + 4), index // 4 * (cell + 26)
            board.paste(self.crop(time, box(far)).resize((cell, cell), Image.LANCZOS), (x, y + 26))
            draw.text((x + 2, y + 5), f"{time:.2f} 秒", fill="#ffd166" if index == 3 else "#ffffff", font=font)
        return board


def sheets(show: Show, flaws: list[Flaw], folder: Path) -> list[Path]:
    """把毛病的放大图拼成几张，序号和单子一致：看一处就能判断的四处一张，姿势类的两处一张。"""
    folder.mkdir(parents=True, exist_ok=True)
    numbered, paths = list(enumerate(flaws, 1)), []
    for kind, columns, most in (("draw", 2, 4), ("act", 1, 2)):
        tiles = [(show.around if kind == "act" else show.pair)(flaw, number) for number, flaw in numbered if flaw.kind == kind]
        for start in range(0, len(tiles), most):
            group = tiles[start:start + most]
            wide, high, rows = group[0].width, group[0].height, -(-len(group) // columns)
            board = Image.new("RGB", ((wide + 10) * min(columns, len(group)) - 10, (high + 10) * rows - 10), "#5a5d68")
            for index, tile in enumerate(group):
                board.paste(tile, (index % columns * (wide + 10), index // columns * (high + 10)))
            paths.append(folder / f"{len(paths) + 1}.png")
            board.save(paths[-1])
    return paths


# ---------------------------------------------------------------- 看图的人
NUMBER, WORDS = {"type": "number"}, {"type": "string"}
FOUND = {
    "type": "object", "additionalProperties": False, "required": ["flaws"], "properties": {"flaws": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["kind", "time", "x", "y", "what", "should", "weight"],
        "properties": {"kind": {"type": "string", "enum": ["draw", "act"]}, "time": NUMBER, "x": NUMBER, "y": NUMBER, "what": WORDS, "should": WORDS, "weight": {"type": "integer", "enum": [1, 2, 3]}},
    }}},
}
JUDGED = {
    "type": "object", "additionalProperties": False, "required": ["checked"], "properties": {"checked": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["number", "real", "what", "should", "weight"],
        "properties": {"number": {"type": "integer"}, "real": {"type": "boolean"}, "what": WORDS, "should": WORDS, "weight": {"type": "integer", "enum": [1, 2, 3]}},
    }}},
}

LOOK = """你是 2D 角色动画的质检，眼睛很尖，也很公道。有人把一张角色原图剪成几十个部件，绑上骨架，做成了{what}。请放大看，把剪件、补画和绑定留下的毛病挑出来，交回去改。不要运行命令，只看图。

附图按次序是：
{listed}

图里的蓝色是透明的地方，本来就该露出背景。每张放大图上边和左边的黄色数字是角色坐标，写位置时照它读。左右都按画面说。

这段动作是这样安排的：
{story}

怎么判断：
- 以原图为准。原图里本来就有的线、花纹、留白和缺口不算毛病；头转动、头发飘动带来的正常移动和遮挡也不算。
- 要挑的是这些：
  - 线断了，或者露在外面的边没有描线；
  - 多出来的线、虚线、碎点、划痕；
  - 同一条线出现两份，例如耳朵、下巴、领口重影；
  - 该连着的地方裂开露出蓝色，或者露出没画的色块、直直的切口；
  - 原图是背景、这里却填着白色或别的颜色；
  - 颜色接不上，糊成一片；
  - 原图有的东西不见了，例如脸颊的红晕、痣、花纹；
  - 手、手指、眼睛、嘴画得不自然，或者盖住了不该盖的地方；
  - 动作别扭：手臂甩出去、穿过身体、停在奇怪的位置。
- kind：线条、颜色、缺漏、重影这类看一处就能判断的写 draw；手放的位置、手的样子、手臂的路线、姿势这类要看整体的写 act。
- weight：正常播放时一眼就看见的写 3，停下来看得见的写 2，放大才看得见的写 1。
- what 说清楚是哪个部件、什么毛病；should 说清楚应该是什么样，让改的人不用猜。
- 同一个毛病在几个时刻都有，只写一条，写最明显的那一刻。
- 先把每张图从左到右、从上到下看完再写。拿不准的不要写。最多 {most} 条，重的在前；没有毛病就给空数组。"""

JUDGE = """你是 2D 角色动画的质检。有人看过一段角色动画，列出了一些可能的毛病。下面把每一处放大了：左边是成品那一刻，右边是原图同一个位置。标着“姿势”的几条没有原图对照，左边是那一刻，右边八格是前后的样子，连起来看手的样子和手臂走的路线。蓝色是透明的地方。动起来以后部件会挪位置，所以和原图不会完全对上，这不算毛病。不要运行命令，只看图。

{listed}

逐条判断：
- real：左边真的看得到这个毛病，而且原图里没有，写 true；看不出来、其实是原图本来的样子、或者只是正常的移动和遮挡，写 false。
- what 和 should：照放大图看到的重新写准确。what 说清楚是哪个部件、什么毛病；should 说应该是什么样。
- weight：正常播放时一眼就看见的写 3，停下来看得见的写 2，放大才看得见的写 1。"""


def story_of(plan: dict) -> str:
    return "\n".join(f"- {beat['time']}：{beat['text']}" for beat in plan.get("story") or []) or "- 安静站着，中间有一个小动作。"


def clean(value: dict, show: Show) -> Optional[Flaw]:
    """坐标和时间收进范围，文字去掉换行。缺了要紧的内容就不要这一条。"""
    tidy = lambda key: re.sub(r"\s+", " ", str(value.get(key) or "")).strip()[:200]
    width, height = show.reference.size
    limit = lambda key, low, high: min(high, max(low, float(value[key])))
    try:
        spot = round(limit("time", 0, show.seconds), 2), round(limit("x", show.stage[0], width - 1)), round(limit("y", show.stage[1], height - 1))
        weight = round(limit("weight", 1, 3)) if value.get("weight") else 2
    except (KeyError, TypeError, ValueError):
        return None
    return Flaw(*spot, tidy("what"), tidy("should"), weight, "act" if value.get("kind") == "act" else "draw") if tidy("what") else None


def find(show: Show, plan: dict, folder: Path, ask: Callable[[Path, str, list[Path], dict], dict], known: Iterable[Flaw] = (), what: str = "一段待机动画") -> list[Flaw]:
    """看一遍，返回复核过的毛病，重的在前。ask 负责把图和话交给看图的人。known 是程序查出来的，也一起复核：特效本来就可以没有描线。"""
    folder.mkdir(parents=True, exist_ok=True)
    times = show.moments()
    pictures, listed = [], []

    def add(name: str, image: Image.Image, text: str) -> None:
        image.save(folder / f"{name}.png")
        pictures.append(folder / f"{name}.png")
        listed.append(f"{len(pictures)}. {text}")

    add("strip", show.strip(), "整段动作的小图，从左到右、从上到下")
    regions = show.regions(times)
    for index, (name, box) in enumerate(regions.items()):
        add(f"ref_{index}", show.plate(None, box, "原图"), f"原图的{name}，放大")
    for time in times:
        for index, (name, box) in enumerate(regions.items()):
            add(f"at_{round(time * 100):04d}_{index}", show.plate(time, box, f"{time:.1f}"), f"成品在 {time:.2f} 秒的{name}，放大")
    reply = ask(folder, LOOK.format(what=what, listed="\n".join(listed), story=story_of(plan), most=MOST), pictures, FOUND)
    flaws = [flaw for flaw in (clean(value, show) for value in reply.get("flaws") or [] if isinstance(value, dict)) if flaw][:MOST]
    return sorted(judge(show, together(known, flaws), folder / "judge", ask), key=lambda flaw: -flaw.weight)


def same(first: Flaw, second: Flaw) -> bool:
    return abs(first.x - second.x) <= 30 and abs(first.y - second.y) <= 30 and abs(first.time - second.time) <= 1.5


def together(first: Iterable[Flaw], second: Iterable[Flaw]) -> list[Flaw]:
    """合成一份，同一处只留看图的人写的那条：他说得更清楚。"""
    second = list(second)
    return [*(flaw for flaw in first if not any(same(flaw, other) for other in second)), *second]


def judge(show: Show, flaws: list[Flaw], folder: Path, ask: Callable[[Path, str, list[Path], dict], dict]) -> list[Flaw]:
    """每一处放大，再问一遍是不是真的。线条类的和原图并排；姿势类的只看一小块判断不了，给前后几格。"""
    if not flaws:
        return []
    pictures = sheets(show, flaws, folder)
    listed = "\n".join(f"{index}. {'（姿势）' if flaw.kind == 'act' else ''}{flaw.line()}" for index, flaw in enumerate(flaws, 1))
    reply = ask(folder, JUDGE.format(listed=listed), pictures, JUDGED)
    answers = {str(value.get("number")): value for value in reply.get("checked") or [] if isinstance(value, dict)}
    kept = []
    for index, old in enumerate(flaws, 1):
        value = answers.get(str(index), {})
        if value.get("real") is True:
            kept.append(clean({**asdict(old), **{key: value[key] for key in ("what", "should", "weight") if value.get(key)}}, show) or old)
    return kept
