"""拆层：照清单把角色拆成和原图逐像素对齐的透明图层，再画补画图、表情图和动作姿势图。

每张图用哪种方法写在清单里。混合方式下，本地模型拆得不好的会自动改用 Nano Banana 重画。画好一张就交一张，
中途停下或制作服务重启，画好的都还在，接着画剩下的。
"""
import json
from pathlib import Path
from typing import Callable, Optional

import numpy as np
from PIL import Image

import images
import nano
import seethrough
from task import Stopped, Task

Layer = tuple[dict, np.ndarray]
EXTRAS = {"hints": "hint", "expressions": "expression", "poses": "pose"}  # 清单里的字段，和画好以后记的种类
CHANGE_LIMIT = {"hint": .45, "expression": .12, "pose": .25}  # 补画图去掉一样东西，改动大；表情图只该动脸；姿势图只该动一条手臂


def wanted(plan: dict) -> tuple[list[dict], list[dict]]:
    """要画的图层，和要画的补画图、表情图、姿势图。以前的清单里没有姿势图。"""
    extras = [{**item, "kind": kind} for key, kind in EXTRAS.items() for item in plan.get(key) or [] if item["use"]]
    return [item for item in plan["images"] if item["use"]], extras


def engine_of(item: dict, mode: str) -> str:
    """整体选了一种方法时全部用它；混合时看每张自己的设置。和网页上的 engineOf 一致。"""
    return item["engine"] if mode == "mixed" else mode


def arrange(item: dict, pictures: list[np.ndarray], engine: str) -> list[Layer]:
    """一张图变成一层或左右两层。pictures 有两张时已经分好左右。"""
    base = {"item": item["id"], "z": item["z"], "engine": engine}
    if item["split"] == "pair":
        sides = pictures if len(pictures) == 2 else images.split_sides(pictures[0])
        if sides is not None:
            return [({**base, "name": f"{item['id']}-{index + 1}", "label": item["labels"][index]}, side) for index, side in enumerate(sides)]
        return [({**base, "name": item["id"], "label": item["title"], "note": "左右连在一起，剪件时会分开"}, pictures[0])]
    if item["split"] == "face":
        return [({**base, "name": item["id"], "label": item["labels"][0], "face": True}, images.fill_eyes(pictures[0]))]
    return [({**base, "name": item["id"], "label": item["labels"][0]}, pictures[0])]


def from_model(item: dict, found: dict[str, np.ndarray]) -> Optional[list[Layer]]:
    """从本地模型拆出的层里取清单要的那一件；模型没拆出来时返回 None。"""
    names = [name for name in seethrough.ORDER if name in item["seethrough"] and name in found]
    if not names:
        return None

    def join(parts: list[str]) -> np.ndarray:
        result = found[parts[0]]
        for name in parts[1:]:
            result = images.over(result, found[name])
        return result

    left, right = [name for name in names if name.endswith("-r")], [name for name in names if name.endswith("-l")]
    if item["split"] == "pair" and left and right and len(left) + len(right) == len(names):
        return arrange(item, [join(left), join(right)], "seethrough")
    return arrange(item, [join(names)], "seethrough")


class Split:
    def __init__(self, task: Task, draw: Callable = nano.draw, local: Callable = seethrough.split) -> None:
        self.task, self.draw, self.local = task, draw, local
        job = task.job
        self.options, self.plan = job["options"], job["plan"]
        self.notes = self.options.get("notes") or {}
        self.only = set(self.options.get("only") or [])
        self.items, self.extras = wanted(self.plan)
        self.source = task.source()
        with Image.open(self.source) as image:
            self.reference = np.array(image.convert("RGB"))
        self.size = (self.reference.shape[1], self.reference.shape[0])
        self.session = self.options.get("chat_session") or ""
        self.done = self.total = self.failures = 0
        self.missed: list[str] = []
        self.renewed = False  # 这一次已经新建过会话
        saved = job.get("layers") or {}
        ids, extra_ids = {item["id"] for item in self.items}, {item["id"] for item in self.extras}
        self.layers: dict[str, list[Layer]] = {}
        for info in saved.get("layers") or []:
            if info.get("item") in ids and info.get("file"):
                picture = task.picture(info["file"])
                self.layers.setdefault(info["item"], []).append(({"box": images.content_box(picture), "size": list(self.size), **info}, picture))
        self.pictures = {info["id"]: dict(info) for info in saved.get("extras") or [] if info.get("id") in extra_ids and info.get("file")}

    # ---------------------------------------------------------------- 记录
    def keep(self, item: dict, layers: list[Layer]) -> None:
        """记下一张图的图层，马上给用户看。"""
        for info, picture in layers:
            info.update(file=self.task.upload(f"layers/{info['name']}", picture), box=images.content_box(picture), size=list(self.size))
            info.setdefault("check", {"ok": True, "why": ""})
        self.layers[item["id"]] = layers
        self.task.show(layers={"layers": [info for info, _ in layers]})

    def failed(self, item: dict, why: str) -> None:
        """没有画出来的也记一笔，用户才知道缺了哪张。重画没成时原来那张还在，所以另外说明。"""
        if self.only:
            self.missed.append(f"“{item['title']}”没有重画出来，还是原来那张：{why}")
        blank = {"check": {"ok": False, "why": f"没有画出来：{why}"}, "file": None, "engine": "nanobanana"}
        if "kind" in item:
            self.pictures.setdefault(item["id"], {"id": item["id"], "kind": item["kind"], "title": item["title"], **blank})
            self.task.show(layers={"extras": [self.pictures[item["id"]]]})
        elif item["id"] not in self.layers:
            info = {"name": item["id"], "item": item["id"], "label": item["title"], "z": item["z"], **blank}
            self.layers[item["id"]] = [(info, np.zeros((self.size[1], self.size[0], 4), np.uint8))]
            self.task.show(layers={"layers": [info]})

    def step(self, text: str) -> None:
        self.task.say(text, percent=round(100 * self.done / max(1, self.total)))

    # ---------------------------------------------------------------- 画
    def paint(self, item: dict, prompt: str) -> Image.Image:
        if not self.session:
            self.session = nano.new_session(f"Live2D 拆层 · {self.task.job['name']}")
            self.task.show(options={"chat_session": self.session})
            self.renewed = True
        try:
            path = self.draw(prompt, [self.source], self.task.folder / "raw" / item["id"], self.session, self.task.stopped, self.task.say)
        except nano.SessionGone:
            if self.renewed:
                raise
            self.session = ""
            return self.paint(item, prompt)
        except nano.NanoError:
            self.task.check()  # 因为用户按了停止才没画出来
            raise
        with Image.open(path) as image:
            return image.convert("RGB")

    def place(self, item: dict, layers: list[Layer]) -> list[Layer]:
        """重画的图层留在原来的前后位置：检查时可能已经把清单里写错的次序调好了。"""
        before = {info["name"]: info for info, _ in self.layers.get(item["id"], []) if info.get("file")}
        for info, _ in layers:
            if info["name"] in before:
                info["z"] = before[info["name"]]["z"]
                if before[info["name"]].get("note") == images.ORDER_NOTE:
                    info["note"] = images.ORDER_NOTE
        return layers

    def paint_layer(self, item: dict, why: str = "") -> list[Layer]:
        picture = self.paint(item, nano.layer_prompt(item, why, self.notes.get(item["id"], "")))
        return self.place(item, arrange(item, [images.cut_out(picture, self.size, item["hair"])], "nanobanana"))

    def paint_extra(self, item: dict, why: str = "") -> tuple[dict, np.ndarray]:
        picture = self.paint(item, nano.extra_prompt(item, why, self.notes.get(item["id"], "")))
        fitted, check = images.review_extra(picture, self.reference, CHANGE_LIMIT[item["kind"]])
        return {"id": item["id"], "kind": item["kind"], "title": item["title"], "engine": "nanobanana", "check": check}, fitted

    def keep_extra(self, info: dict, picture: np.ndarray) -> None:
        info["file"] = self.task.upload(f"extras/{info['id']}", picture)
        self.pictures[info["id"]] = info
        self.task.show(layers={"extras": [info]})

    def model_layers(self, again: bool) -> dict[str, np.ndarray]:
        """本地模型一次拆出全部类别，结果留着给后面用；要求重画时换一个随机种子再拆。"""
        folder = self.task.folder / "seethrough" / self.source.stem
        book = folder / "run.json"
        seed = json.loads(book.read_text(encoding="utf-8"))["seed"] if book.is_file() else None
        if seed is not None and not again:
            return {path.stem: np.array(Image.open(path)) for path in (folder / str(seed)).glob("*.png")}
        seed = 42 if seed is None else seed + 1
        found = self.local(self.source, self.task.stopped, self.step, seed)
        (folder / str(seed)).mkdir(parents=True, exist_ok=True)
        for name, picture in found.items():
            Image.fromarray(picture).save(folder / str(seed) / f"{name}.png")
        book.write_text(json.dumps({"seed": seed}), encoding="utf-8")
        return found

    # ---------------------------------------------------------------- 检查
    def review(self) -> dict:
        """要等清单里的都画过才有意义：还没画的会让别的图层看起来像画错了。"""
        drawn = [layer for layers in self.layers.values() for layer in layers if layer[0].get("file")]
        if not drawn or any(item["id"] not in self.layers for item in self.items):
            return {}
        score, missing = images.review(drawn, self.reference)
        return {"score": score, "missing": missing}

    def result(self) -> dict:
        """整份图层记录。用户从清单里去掉的不再留着。"""
        checked = self.review()
        order = {item["id"]: index for index, item in enumerate(self.extras)}
        return {
            "layers": [info for layers in self.layers.values() for info, _ in layers], "replace_layers": True,
            "extras": sorted(self.pictures.values(), key=lambda info: order[info["id"]]), "replace_extras": True,
            "score": checked.get("score"), "missing": self.task.upload("checks/missing", checked["missing"]) if checked else None,
        }

    # ---------------------------------------------------------------- 流程
    def run(self) -> None:
        task, mode = self.task, self.options.get("mode") or "mixed"
        mixed = mode == "mixed"
        chosen = lambda item: item["id"] in self.only if self.only else item["id"] not in (self.pictures if "kind" in item else self.layers)
        items, extras = [item for item in self.items if chosen(item)], [item for item in self.extras if chosen(item)]
        engine = lambda item: item["engine"] if self.only else engine_of(item, mode)  # 指定重画的，用户单独选了画法
        local, remote = [item for item in items if engine(item) == "seethrough"], [item for item in items if engine(item) != "seethrough"]
        self.total = len(remote) + len(extras) + (2 if local else 0)
        if local:
            remote = self.run_local(local, mixed) + remote
        for item in remote:
            self.step(f"第 {self.done + 1} / {self.total} 张：{item['title']}（Nano Banana）")
            self.attempt(item, lambda: self.keep(item, self.paint_layer(item)))
        for item in extras:
            self.step(f"第 {self.done + 1} / {self.total} 张：{item['title']}（补画）")
            self.attempt(item, lambda: self.keep_extra(*self.paint_extra(item)))
        if not self.only:
            self.retry(mixed)
        self.step("正在检查图层")
        task.check()

    def run_local(self, items: list[dict], mixed: bool) -> list[dict]:
        """用本地模型拆，返回它拆不出来、要改用 Nano Banana 的。"""
        self.step("用本地模型拆层")
        again = any(item["id"] in self.only and self.layers.get(item["id"], [({}, None)])[0][0].get("engine") == "seethrough" for item in items)
        try:
            found = self.model_layers(again)
        except seethrough.SeeThroughError:
            self.task.check()
            if not mixed:
                raise
            self.total += len(items) - 2
            return items
        self.done += 2
        left = []
        for item in items:
            layers = from_model(item, found)
            if layers:
                self.keep(item, self.place(item, layers))
            elif mixed:
                left.append(item)
            else:
                self.failed(item, "本地模型没有拆出这一件，可以改用 Nano Banana")
        self.total += len(left)
        return left

    def attempt(self, item: dict, action: Callable[[], None]) -> None:
        """一张画不出来不影响其余的；连着两张都画不出来，多半是 Nano Banana 用不了，就停下。"""
        self.task.check()
        try:
            action()
            self.failures = 0
        except nano.NanoUnavailable:
            raise
        except nano.NanoError as error:
            self.failures += 1
            if self.failures > 1:
                raise nano.NanoUnavailable(f"连着两张都没有画出来，先停下，过一会儿可以接着画：{error}") from error
            self.failed(item, str(error))
        self.done += 1

    def retry(self, mixed: bool) -> None:
        """没过检查的带着原因重画一次，留更好的那张。前后次序写错的先调次序，重画没有用。"""
        if self.review():
            images.settle_order([layer for layers in self.layers.values() for layer in layers if layer[0].get("file")], self.reference)
            self.review()
        plan = {item["id"]: item for item in self.items}

        def bad(layers: list[Layer]) -> bool:
            engine = layers[0][0]["engine"]
            return bool(layers[0][0].get("file")) and any(not info["check"]["ok"] for info, _ in layers) and (engine == "nanobanana" or engine == "seethrough" and mixed)

        todo = [key for key, layers in self.layers.items() if bad(layers)]
        again = [item for item in self.extras if self.pictures.get(item["id"], {}).get("file") and not self.pictures[item["id"]]["check"]["ok"]]
        self.total += len(todo) + len(again)
        for key in todo:
            item, before = plan[key], self.layers[key]
            why = "、".join(info["check"]["why"] for info, _ in before if not info["check"]["ok"])
            self.step(f"重画 {item['title']}：{why}")
            self.attempt(item, lambda: self.better(item, before, self.paint_layer(item, why)))
        for item in again:
            old = self.pictures[item["id"]]
            self.step(f"重画 {item['title']}：{old['check']['why']}")

            def redraw() -> None:
                info, picture = self.paint_extra(item, old["check"]["why"])
                if info["check"]["ok"] or info["check"]["changed"] > old["check"].get("changed", 0) and "没有改动" in old["check"]["why"]:
                    self.keep_extra(info, picture)

            self.attempt(item, redraw)

    def better(self, item: dict, before: list[Layer], after: list[Layer]) -> None:
        def badness() -> float:
            self.review()
            return sum(images.badness(info["check"]) for info, _ in self.layers[item["id"]])

        old = badness()
        for info, _ in after:
            info["file"] = "new"
        self.layers[item["id"]] = after
        if badness() < old:
            self.keep(item, after)
        else:
            self.layers[item["id"]] = before


def run(task: Task, **tools) -> None:
    """做完、停下、做不下去，都把已经画好的交回去。"""
    work, error = Split(task, **tools), None
    try:
        work.run()
        error = "；".join(work.missed)[:600] or None
    except Stopped:
        error = "已停止，画好的都留着，可以接着画"
    except (nano.NanoError, seethrough.SeeThroughError) as problem:
        error = str(problem)
    task.backend.release(task.id, layers=work.result(), error=error)
