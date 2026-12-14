"""用 Nano Banana 重画工程里的一件。结果是一张和原图一样大的透明图，交给用户看过再决定用不用。

hidden：只补被挡住的地方，看得见的部分仍然用原来的像素；whole：整件换成新画的。
"""
import cv2
import numpy as np
from PIL import Image

import images
import nano
from task import Stopped, Task

CANVAS = "位置、大小和 <image1> 完全对齐，画布和构图不变。不要画角色的其它任何部分。纯白色背景，无阴影，无文字。"


def prompt_for(options: dict, why: str = "") -> str:
    name = f"「{options['label']}」" + (f"（属于{options['group']}）" if options.get("group") else "")
    note = options.get("note", "").rstrip("。")
    again = "".join(text for key, text in nano.AGAIN if key in why)
    if options["mode"] == "whole":
        return f"<image1> 是角色原图，<image2> 是从它上面剪下来的{name}。请把这一件重新画一遍{f'：{note}' if note else ''}。画风、描线粗细和原图一致，边缘一圈都要有完整的描线。{again}{CANVAS}"
    return (
        f"<image1> 是角色原图，<image2> 是从它上面剪下来的{name}，有一部分在原图里被别的东西挡住了，所以缺了一块或者补得不好。"
        f"请只画这一件，把被挡住的地方按原画风补画完整，边缘一圈都要有和原图一样粗细的描线；看得见的部分照原样描下来，形状、颜色和线条都不要改。{f'特别注意：{note}。' if note else ''}{again}{CANVAS}"
    )


def place(texture: np.ndarray, rect: list, size: tuple[int, int]) -> np.ndarray:
    """把贴图放回原图坐标，超出画面的裁掉。"""
    page = Image.new("RGBA", size)
    page.paste(Image.fromarray(texture), (round(rect[0]), round(rect[1])))
    return np.array(page)


def tidy(drawn: np.ndarray, current: np.ndarray) -> np.ndarray:
    """扔掉和这一件不挨着的碎块，多半是画图模型顺手多画的。"""
    count, labels, _, _ = cv2.connectedComponentsWithStats((drawn[..., 3] > 60).astype(np.uint8))
    near = images.grow(current[..., 3] > 60, 24)
    touching = {index for index in range(1, count) if (near & (labels == index)).any()}
    result = drawn.copy()
    result[~np.isin(labels, list(touching)) & (labels > 0)] = 0
    return result


def keep_visible(drawn: np.ndarray, current: np.ndarray, reference: np.ndarray) -> np.ndarray:
    """看得见的地方用回原来的像素，新画的只留在被挡住的地方。"""
    same = np.abs(current[..., :3].astype(int) - reference).max(axis=2) < 14
    visible = images.grow(images.grow((current[..., 3] > 200) & same, -1), 1)
    result = drawn.astype(np.float32)
    overlap = images.grow(visible, -3) & (drawn[..., 3] > 250)
    if overlap.sum() > 400:  # 补画图的整体色调可能差一点，按重叠的地方校正
        shift = np.median(current[overlap][:, :3].astype(float) - drawn[overlap][:, :3], axis=0)
        result[..., :3] = np.clip(result[..., :3] + shift, 0, 255)
    weight = np.maximum(cv2.GaussianBlur(images.grow(visible, -2).astype(np.float32), (0, 0), 1.2), images.grow(visible, -2))[..., None] * (current[..., 3:] > 0)
    result = result * (1 - weight) + current * weight
    # 原来就在轮廓线上的半透明边也保留，不然边缘会糊一圈
    edge = images.grow(visible, 2) & (current[..., 3] > 0) & (result[..., 3] < current[..., 3])
    result[edge] = current[edge]
    # 被挡住的东西不可能出现在白底上
    beyond = cv2.distanceTransform(images.paper_of(reference).astype(np.uint8), cv2.DIST_L2, 5) > 2
    result[beyond & ~visible] = 0
    return np.clip(np.rint(result), 0, 255).astype(np.uint8)


def is_white(current: np.ndarray) -> bool:
    """这一件本身有不少白色时，图里的白色就不能一律当白底。"""
    solid = current[..., 3] > 200
    return bool(solid.any()) and float((current[solid][:, :3].min(axis=1) > 234).mean()) > .03


def check(drawn: np.ndarray, current: np.ndarray, reference: np.ndarray, whole: bool) -> dict:
    solid = drawn[..., 3] > 128
    if solid.sum() < 60:
        return {"ok": False, "why": "这一层是空的"}
    if whole:
        return {"ok": True, "why": ""}
    score, _ = images.review([({"z": 0, "name": "part"}, drawn)], reference)
    away = cv2.distanceTransform(images.paper_of(reference).astype(np.uint8), cv2.DIST_L2, 5) > 3
    outside, why = float((solid & away).sum() / solid.sum()), []
    if outside > .04:
        why.append(f"画到轮廓外面 {outside:.0%}")
    grown = float(solid.sum() / max(1, (current[..., 3] > 128).sum()))
    if grown > 6:
        why.append(f"比原来大了 {grown:.0f} 倍，可能把别的东西也画进来了")
    return {"ok": not why, "why": "、".join(why), "outside": round(outside, 4)}


def make(task: Task, draw=nano.draw) -> dict:
    options, project = task.job["options"], task.backend.project(task.job["project_id"])
    part = next((item for item in project["document"]["character"]["parts"] if item["id"] == options["part"]), None)
    if part is None:
        raise nano.NanoError("工程里已经没有这个部件")
    source = task.source()
    with Image.open(source) as image:
        reference = np.array(image.convert("RGB"))
    size = (reference.shape[1], reference.shape[0])
    texture = task.folder / "part.png"
    texture.write_bytes(task.backend.download(project["base_url"] + part["texture"]))
    with Image.open(texture) as image:
        current = place(np.array(image.convert("RGBA")), part["rect"], size)
    sample = task.folder / "part_on_white.png"
    base = Image.new("RGBA", size, (255, 255, 255, 255))
    base.alpha_composite(Image.fromarray(current))
    base.convert("RGB").save(sample)
    def open_session() -> str:
        fresh = nano.new_session(f"Live2D 重画 · {options['label']}")
        task.show(options={"chat_session": fresh})  # 中途重启时接着用同一个会话
        return fresh

    session = options.get("chat_session") or open_session()
    whole, best, why = options["mode"] == "whole", None, ""
    for attempt in range(2):
        task.check()
        task.say(f"Nano Banana 正在画{f'，第 {attempt + 1} 次（{why}）' if why else ''}，一般 1～4 分钟", percent=20 + 40 * attempt)
        request = (prompt_for(options, why), [source, sample], task.folder / "raw" / f"try{attempt}")
        try:
            try:
                path = draw(*request, session, task.stopped, task.say)
            except nano.SessionGone:
                session = open_session()
                path = draw(*request, session, task.stopped, task.say)
        except nano.NanoError:
            task.check()
            if best:
                break
            raise
        with Image.open(path) as image:
            drawn = tidy(images.cut_out(image.convert("RGB"), size, hair=not is_white(current)), current)
        verdict = check(drawn, current, reference, whole)
        if best is None or verdict["ok"]:
            best = drawn, verdict
        if verdict["ok"]:
            break
        why = verdict["why"]
    drawn, verdict = best
    picture = drawn if whole else keep_visible(drawn, current, reference)
    return {"name": "candidate", "item": "candidate", "label": options["label"], "z": 0, "engine": "nanobanana", "check": verdict, "file": task.upload("layers/candidate", picture)}


def run(task: Task, **tools) -> None:
    layers, error = None, None
    try:
        layers = {"layers": [make(task, **tools)], "replace_layers": True}
    except Stopped:
        error = "已停止"
    except nano.NanoError as problem:
        error = str(problem)
    task.backend.release(task.id, layers=layers, error=error)
