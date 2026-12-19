"""一条命令跑完验收，并拼好给人看的图。

用法：python kit/check.py <成品目录> --ref inputs/ref.png --work work/check [--layers inputs/layers] [--face 左,上,右,下] [--quick]
                         [--action 动作编号 --controls 新滑块,…]
  --layers 是拆好的图层，用来认出哪里是背景；--face 是脸部区域（角色坐标），用来拼放大图；--quick 只取 24 fps，边做边看用，最后一次不要加。
  --action 查的是 actions/<编号>.json（默认 idle）。给做好的角色加动作时用：只查这段动作，滑块范围不查，推到头只看 --controls 列出的新滑块。
  --view side 是横版游戏用的正侧面角色：滑块范围按侧面的目标查（四肢分近侧 N、远侧 F，腿用 ik 和脚的目标点）。不写时，character.json 有 facing 就当侧面。

结果在 --work 里：
  compare.png   静止时和原图并排对比
  lines.png     描线断得最多的部件，红色是没有墨线的边
  spots.png     查出来的具体位置：动起来没有描线的边、被填上颜色的背景，上面是成品，下面是原图同一处
  turn.png      每个滑块推到两头，品红底，看漏缝和断线
  dark.png      同样的姿势，深色底，看白边
  sheet.png     动作全程 24 格；face.png 是同样时刻的脸部放大
  report.json   各项结论，编辑器会显示给用户看
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from skimage.metrics import structural_similarity

KIT = Path(__file__).resolve().parent
sys.path.insert(0, str(KIT))
from pack import pack  # noqa: E402

FONT = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
INK_GOAL, INK_FLOOR = .84, .80
# 标准通道的滑块范围至少要这么大（角度）：(通道, 分量, 名字, 两边各要到多少, 往一边最远要到多少, 两头加起来至少多宽)。
# 和 brief.md「滑块范围」一节、前端「放宽骨骼幅度」的预设一致。手臂往哪边是正由制作的人定，所以手臂只看最远和总宽。
RANGES = (
    ("faceX", 0, "脸朝左右", 20, 0, 0), ("faceY", 0, "抬头低头", 15, 0, 0), ("faceZ", 0, "歪头", 15, 0, 0),
    ("armL", 0, "左臂肩角", 0, 60, 90), ("armL", 1, "左臂肘角", 0, 45, 50), ("armL", 2, "左臂腕角", 30, 0, 0),
    ("armR", 0, "右臂肩角", 0, 60, 90), ("armR", 1, "右臂肘角", 0, 45, 50), ("armR", 2, "右臂腕角", 30, 0, 0),
)
# 侧面角色：(通道, 分量, 名字, 往负方向至少到, 往正方向至少到)。和 brief.md 侧面的「滑块范围」一致，正负按那里写的方向
SIDE_RANGES = (
    ("faceY", 0, "抬头低头", -15, 15), ("faceX", 0, "往镜头转、往里转", -8, 8),
    ("armN", 0, "近侧肩角（往前为正）", -45, 60), ("armN", 1, "近侧肘角（往前弯为正）", -5, 90), ("armN", 2, "近侧腕角", -30, 30),
    ("armF", 0, "远侧肩角（往前为正）", -45, 60), ("armF", 1, "远侧肘角（往前弯为正）", -5, 90), ("armF", 2, "远侧腕角", -30, 30),
    ("footN", 2, "近侧脚尖", -30, 30), ("footF", 2, "远侧脚尖", -30, 30),
)
# 脚的目标点按腿长算：(通道, 分量, 名字, 往负方向至少到几倍腿长, 往正方向至少到几倍腿长)
SIDE_REACH = (
    ("footN", 0, "近侧脚前后", .45, .45), ("footF", 0, "远侧脚前后", .45, .45),
    ("footN", 1, "近侧脚抬起", 0, .45), ("footF", 1, "远侧脚抬起", 0, .45),
)
facts, spots = [], []  # spots：要放大看的具体位置，最后拼进 spots.png


def fact(key: str, label: str, value: str, level: str = "ok", hint: str = "") -> None:
    """level：ok 没问题，look 要人看一眼，bad 不合格。"""
    facts.append({"id": key, "label": label, "value": value, "level": level, **({"hint": hint} if hint else {})})
    print(f"  {({'ok': '通过', 'look': '看一下', 'bad': '不通过'})[level]}  {label}：{value}" + (f"（{hint}）" if hint else ""))


def node(script: str, *values) -> dict:
    done = subprocess.run(["node", str(KIT / script), *map(str, values)], capture_output=True, text=True)
    if done.returncode:
        raise SystemExit((done.stdout + done.stderr)[-1500:])
    return json.loads(done.stdout.strip().splitlines()[-1])


def gather(found: list[tuple], reach: int = 50) -> list[list[tuple]]:
    """（大小，时间，x，y）按位置归成一处一处的，大的在前。"""
    groups: list[list[tuple]] = []
    for item in sorted(found, reverse=True):
        near = next((group for group in groups if abs(group[0][2] - item[2]) <= reach and abs(group[0][3] - item[3]) <= reach), None)
        groups.append([item]) if near is None else near.append(item)
    return groups


def on_color(image: Image.Image, color) -> Image.Image:
    base = Image.new("RGB", image.size, color)
    base.paste(image, (0, 0), image)
    return base


# ---------------------------------------------------------------- 静止对比
def edge_overlap(first: np.ndarray, second: np.ndarray, tolerance: int = 2) -> float:
    """两张图的轮廓线在 2 像素容差内的重合度（F1）。"""
    edges = [cv2.Canny(cv2.cvtColor(image, cv2.COLOR_RGB2GRAY), 60, 160) > 0 for image in (first, second)]
    kernel = np.ones((2 * tolerance + 1,) * 2, np.uint8)
    wide = [cv2.dilate(edge.astype(np.uint8), kernel) > 0 for edge in edges]
    precision = (edges[1] & wide[0]).sum() / max(1, edges[1].sum())
    recall = (edges[0] & wide[1]).sum() / max(1, edges[0].sum())
    return float(2 * precision * recall / max(1e-9, precision + recall))


def check_rest(out: Path, reference: Path, work: Path, stage: list) -> None:
    print("== 静止时和原图比")
    node("render.mjs", "still", out / "rest.html", work / "rest.png", "--bg", "#ffffff")
    with Image.open(reference) as opened:
        ref = on_color(opened.convert("RGBA"), (255, 255, 255))
    left, top = stage[0], stage[1]
    with Image.open(work / "rest.png") as opened:
        rest = opened.convert("RGB").crop((-left, -top, -left + ref.width, -top + ref.height))
    a, b = np.asarray(ref), np.asarray(rest)
    ssim = float(structural_similarity(cv2.cvtColor(a, cv2.COLOR_RGB2GRAY), cv2.cvtColor(b, cv2.COLOR_RGB2GRAY)))
    difference = np.abs(a.astype(np.int16) - b.astype(np.int16))
    edges, mean = edge_overlap(a, b), float(difference.mean())
    heat = cv2.applyColorMap(np.clip(difference.max(axis=2) * 2, 0, 255).astype(np.uint8), cv2.COLORMAP_INFERNO)[..., ::-1]
    sheet, font = Image.new("RGB", (ref.width * 3 + 40, ref.height + 44), "#20222b"), ImageFont.truetype(FONT, 18)
    draw = ImageDraw.Draw(sheet)
    for index, (image, title) in enumerate(((ref, "原图"), (rest, "静止画面"), (Image.fromarray(heat), "差异（越亮差越大）"))):
        sheet.paste(image, (10 + index * (ref.width + 10), 34))
        draw.text((10 + index * (ref.width + 10), 6), title, fill="#e8e8f0", font=font)
    sheet.save(work / "compare.png")
    print(f"  SSIM {ssim:.4f}（要 ≥ 0.985），边缘 F1 {edges:.4f}（要 ≥ 0.99），平均色差 {mean:.2f}（要 ≤ 3）")
    good = ssim >= .985 and edges >= .99 and mean <= 3
    fact("rest", "静止时和原图", f"相似度 {ssim:.1%}，线条重合 {edges:.1%}", "ok" if good else "look" if ssim >= .97 and edges >= .97 else "bad")


def check_paper(out: Path, reference: Path, layers: Path, work: Path, stage: list) -> None:
    """原图是背景、每张图层里也都没有东西，成品却填上了颜色的地方。被线条围住的空当常被当成白布，换个底色就露馅。"""
    node("render.mjs", "still", out / "rest.html", work / "rest_clear.png")
    with Image.open(reference) as opened:
        ref = np.asarray(on_color(opened.convert("RGBA"), (255, 255, 255))).astype(np.int16)
    height, width = ref.shape[:2]
    drawn = np.zeros((height, width), np.uint8)
    for path in sorted(layers.glob("[0-9]*.png")):
        with Image.open(path) as opened:
            layer = np.asarray(opened.convert("RGBA"))[..., 3]
        if layer.shape == drawn.shape:
            drawn = np.maximum(drawn, layer)
    rim = np.concatenate([ref[0], ref[-1], ref[:, 0], ref[:, -1]])
    paper = (np.abs(ref - np.median(rim, axis=0)).max(axis=2) <= 10) & (drawn < 40)
    left, top = -stage[0], -stage[1]
    with Image.open(work / "rest_clear.png") as opened:
        solid = np.asarray(opened.convert("RGBA"))[top:top + height, left:left + width, 3] > 128
    filled = cv2.erode((paper & solid).astype(np.uint8), np.ones((3, 3), np.uint8), iterations=2)
    total, _, stats, centers = cv2.connectedComponentsWithStats(filled, connectivity=8)
    found = sorted(((int(stats[i][4]), 0.0, round(centers[i][0]), round(centers[i][1])) for i in range(1, total) if stats[i][4] >= 60), reverse=True)
    for area, _, x, y in found[:8]:
        print(f"  ({x}, {y}) 原图这里是背景，成品却有 {area} 像素的颜色")
        spots.append({"title": f"静止 ({x},{y}) 背景被填色", "time": 0.0, "x": x, "y": y, "what": "原图这里是背景，成品却填上了颜色", "should": "这一块是透明的"})
    fact("paper", "被填上颜色的背景", "没有" if not found else f"{len(found)} 处，最大 {found[0][0]} 像素", "ok" if not found else "look", "" if not found else "这里该是透明的，看 spots.png")


# ---------------------------------------------------------------- 描线
def rim_and_ink(image: Image.Image) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    pixels = np.pad(np.asarray(image.convert("RGBA")), ((3, 3), (3, 3), (0, 0)))
    solid = (pixels[..., 3] > 128).astype(np.uint8)
    rim = (solid & ~cv2.erode(solid, np.ones((3, 3), np.uint8)) & 1) > 0
    dark = ((pixels[..., :3].max(axis=2) < 80) & (pixels[..., 3] > 128)).astype(np.uint8)
    return rim, cv2.dilate(dark, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))) > 0, pixels


def check_lines(out: Path, character: dict, work: Path) -> None:
    print("== 描线：部件边缘往里 4 像素内有墨线的比例（眼睛、口型、腮红不算）")
    rows = []
    for part in character["parts"]:
        if part.get("eye") or part.get("mouth") or (part.get("opacity") and part["rect"][2] * part["rect"][3] < 2500):
            continue
        with Image.open(out / part["texture"]) as image:
            rim, near, pixels = rim_and_ink(image)
        rows.append({"label": part["label"], "good": int((rim & near).sum()), "total": int(rim.sum()), "missing": rim & ~near, "pixels": pixels})
    plain = [row["label"] for row in rows if row["good"] < .03 * row["total"]]
    rows = sorted((row for row in rows if row["good"] >= .03 * row["total"]), key=lambda row: row["good"] - row["total"])
    share = lambda row: row["good"] / max(1, row["total"])
    ratio = sum(row["good"] for row in rows) / max(1, sum(row["total"] for row in rows))
    print("  缺得最多的：" + "、".join(f"{row['label']} {share(row):.0%}" for row in rows[:12]))
    if plain:
        print("  完全没有墨线的（应该只有腮红、阴影、同色叠在一起的发束）：" + "、".join(plain))
    cell, font = 260, ImageFont.truetype(FONT, 16)
    board = Image.new("RGB", (5 * cell, 3 * (cell + 26)), "#20222b")
    draw = ImageDraw.Draw(board)
    for index, row in enumerate(rows[:15]):
        picture = np.asarray(on_color(Image.fromarray(row["pixels"]), "#dfe6ee")).copy()
        picture[cv2.dilate(row["missing"].astype(np.uint8), np.ones((2, 2), np.uint8)) > 0] = (255, 30, 60)
        image = Image.fromarray(picture)
        k = min((cell - 8) / image.width, (cell - 8) / image.height, 4)
        image = image.resize((max(1, round(image.width * k)), max(1, round(image.height * k))), Image.LANCZOS)
        x, y = index % 5 * cell, index // 5 * (cell + 26)
        draw.text((x + 4, y + 3), f"{row['label']} {share(row):.0%}", fill="#f2f2f8", font=font)
        board.paste(image, (x + 4, y + 24))
    board.save(work / "lines.png")
    fact("ink", "部件边缘带墨线", f"{ratio:.0%}", "ok" if ratio >= INK_GOAL else "look" if ratio >= INK_FLOOR else "bad", "" if ratio >= INK_FLOOR else "描线可能切断了，看 lines.png")


# ---------------------------------------------------------------- 极限姿势
def extreme_poses(controls: dict) -> list[dict]:
    def reach(name: str, index: int = 0) -> tuple[float, float]:
        field = controls[name]["fields"][index]
        return field["min"], field["max"]

    poses, turn = [{}], ("faceX", "faceY", "faceZ")
    if all(name in controls for name in turn):
        (x0, x1), (y0, y1), (z0, z1) = map(reach, turn)
        poses += [{"faceX": [x0]}, {"faceX": [x1]}, {"faceY": [y0]}, {"faceY": [y1]}, {"faceZ": [z0]}, {"faceZ": [z1]}]
        poses += [{"faceX": [x], "faceY": [y], "faceZ": [z]} for x, y, z in ((x0, y0, z1), (x0, y1, z0), (x1, y0, z0), (x1, y1, z1))]
    for name, control in controls.items():
        if control.get("dynamicOnly") or name in turn:
            continue
        count = len(control["fields"])
        poses += [{name: [value if i == j else 0 for i in range(count)]} for j in range(count) for value in reach(name, j) if value]
    if "eyeL" in controls and "eyeR" in controls:
        poses += [{"eyeL": [value], "eyeR": [value]} for value in (.25, .5, .75, 1)]
    if "mouthOpen" in controls and "mouthForm" in controls:
        poses += [{"mouthOpen": [a], "mouthForm": [b]} for a, b in ((0, 1), (1, 0), (1, 1), (.4, 0))]
    return poses


def short_ranges(controls: dict) -> tuple[list[str], bool]:
    """比目标窄的标准通道，以及有没有按 armL / armR 命名的手臂。"""
    short = []
    for channel, index, label, both, reach, span in RANGES:
        fields = (controls.get(channel) or {}).get("fields") or []
        if index >= len(fields):
            continue
        low, high = fields[index]["min"], fields[index]["max"]
        if min(-low, high) < both - 1e-6 or max(-low, high) < reach - 1e-6 or high - low < span - 1e-6:
            short.append(f"{label} {low:g}～{high:g}°")
    return short, any(name in controls for name in ("armL", "armR"))


def legs(character: dict):
    """侧面角色用胯上的两条 IK 链控制脚，手臂的 IK 不参与落脚检查。"""
    for bone in character.get("bones") or []:
        if bone.get("kind") != "ik" or bone.get("parent") != "hip" or not bone.get("end"):
            continue
        length = float(np.hypot(*np.subtract(bone["hinge"], bone["at"])) + np.hypot(*np.subtract(bone["to"], bone["hinge"])))
        if bone["to"][1] - bone["at"][1] > .6 * length:
            yield bone, length


def leg_length(character: dict) -> float:
    return max((length for _, length in legs(character)), default=0.0)


def short_side_ranges(character: dict) -> list[str]:
    """侧面角色比目标窄的滑块，和缺的东西。"""
    controls, short = character["controls"], []
    if character.get("facing") not in ("right", "left"):
        short.append("character.json 没写 facing（侧面朝右写 \"right\"）")

    def field(channel: str, index: int):
        fields = (controls.get(channel) or {}).get("fields") or []
        return fields[index] if index < len(fields) else None

    for channel, index, label, low, high in SIDE_RANGES:
        found = field(channel, index)
        if found is None:
            short.append(f"没有 {channel} 的{label}")
        elif found["min"] > low + 1e-6 or found["max"] < high - 1e-6:
            short.append(f"{label} {found['min']:g}～{found['max']:g}°，要到 {low:g}～{high:g}°")
    leg = leg_length(character)
    if not leg:
        short.append("腿没有用 ik（髋、膝、踝），找不到腿长")
        return short
    targets = {bone["end"] for bone, _ in legs(character)}
    if len(targets) < 2:
        short.append("两条腿需要各自独立的 ik 和脚部目标点")
    for bone, _ in legs(character):
        x, y = bone["at"]
        dx, dy = bone["to"][0] - x, bone["to"][1] - y
        bend = (bone["hinge"][0] - x) * dy - (bone["hinge"][1] - y) * dx
        if bend * (-1 if character.get("facing") == "left" else 1) <= 0:
            short.append(f"{bone['id']} 的膝盖要在髋踝连线前方，否则抬腿不能向前弯")
    for channel, index, label, low, high in SIDE_REACH:
        found = field(channel, index)
        if found is None:
            short.append(f"没有 {channel} 的{label}")
        elif found["min"] > -low * leg + 1e-6 or found["max"] < high * leg - 1e-6:
            short.append(f"{label} {found['min']:g}～{found['max']:g} 像素，腿长 {leg:.0f}，要到 {-low * leg:.0f}～{high * leg:.0f}")
    hip = field("hip", 1)
    if hip is None:
        short.append("没有 hip 的胯纵移")
    elif hip["max"] < .15 * leg - 1e-6:
        short.append(f"胯纵移 {hip['min']:g}～{hip['max']:g} 像素，下蹲要到腿长的一成五（{.15 * leg:.0f}）")
    return short


def check_ranges(character: dict, view: str = "front") -> None:
    if view == "side":
        short = short_side_ranges(character)
        if short:
            fact("range", "滑块范围（侧面）", "；".join(short[:8]), "bad", "目标见任务书侧面的「滑块范围」一节，推到头也要干净")
        else:
            fact("range", "滑块范围（侧面）", f"达到目标，腿长 {leg_length(character):.0f} 像素")
        return
    short, arms = short_ranges(character["controls"])
    if short:
        fact("range", "滑块范围", "比目标窄：" + "、".join(short), "bad", "范围目标见任务书「滑块范围」一节，推到头也要干净")
    else:
        fact("range", "滑块范围", "达到目标" if arms else "转头达到目标；没有 armL / armR，手臂没有查", "ok" if arms else "look", "" if arms else "能自由活动的手臂通道要叫 armL / armR")


def check_poses(out: Path, character: dict, work: Path, only: list[str] | None = None) -> None:
    controls = character["controls"] if only is None else {name: character["controls"][name] for name in only if name in character["controls"]}
    if not controls:
        print("== 极限姿势：没有新加的滑块，不用查")
        return
    poses = extreme_poses(controls)
    print(f"== 极限姿势 {len(poses)} 个：turn.png 看漏缝和断线，dark.png 看白边。要自己放大看")
    for name, background in (("turn", "#ff00ff"), ("dark", "#10142a")):
        node("poses.mjs", out, work / f"{name}.png", json.dumps(poses), "--cols", 8, "--cell", 300, "--bg", background)


# ---------------------------------------------------------------- 动作
def bare_rims(pixels: np.ndarray) -> list[tuple[int, float, float]]:
    """外轮廓上往里 5 像素都找不到墨线的地方：（长度，x，y）。整块都没有描线的是星星、光点这类特效，不算。"""
    alpha = pixels[..., 3]
    solid = cv2.morphologyEx((alpha > 128).astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    rim = solid & ~cv2.erode(solid, np.ones((3, 3), np.uint8)) & 1
    dark = ((pixels[..., :3].mean(axis=2) < 95) & (alpha > 60)).astype(np.uint8)
    inked = rim & cv2.dilate(dark, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11)))
    _, island = cv2.connectedComponents(solid, connectivity=8)
    count = island.max() + 1
    drawn = np.bincount(island[inked > 0], minlength=count) > .6 * np.maximum(1, np.bincount(island[rim > 0], minlength=count))
    bare = (rim & ~inked & 1) & drawn[island].astype(np.uint8)
    total, _, stats, centers = cv2.connectedComponentsWithStats(bare, connectivity=8)
    return [(int(stats[i][4]), *centers[i]) for i in range(1, total) if stats[i][4] >= 6]


def sample_rate(seconds: float, target: int) -> float:
    """整圈等间距取样，最后一个样本正好在动作终点。15 帧 / 24 fps 在 60 Hz 下是 37.5 个间隔。"""
    return max(1, round(seconds * target)) / seconds


def check_motion(out: Path, character: dict, work: Path, seconds: float, fps: float, face: list, loop: bool = True) -> list[dict]:
    folder, stage = work / "frames", character["stage"]
    shutil.rmtree(folder, ignore_errors=True)
    node("render.mjs", "frames", out / "idle.html", folder, "--fps", fps, "--duration", seconds + 1 / fps)
    files = sorted(folder.glob("*.png"))
    count, left, top = len(files) - 1, stage[0], stage[1]
    small, first, touching, holes, bare, pace = [], None, [], {}, [], max(1, round(fps / 12))
    for index, path in enumerate(files):
        with Image.open(path) as opened:
            pixels = np.asarray(opened.convert("RGBA")).astype(np.float32)
        alpha = pixels[..., 3]
        first = pixels if first is None else first
        if max(alpha[0].max(), alpha[-1].max(), alpha[:, 0].max(), alpha[:, -1].max()) > 4:
            touching.append(index)
        if index % pace == 0:
            bare += [(size, index / fps, round(x + left), round(y + top)) for size, x, y in bare_rims(pixels)]
        flat = np.dstack([pixels[..., :3] * alpha[..., None] / 255, alpha])
        small.append(cv2.resize(flat, None, fx=.25, fy=.25, interpolation=cv2.INTER_AREA))
        total, _, stats, centers = cv2.connectedComponentsWithStats((alpha < 110).astype(np.uint8), connectivity=4)
        for j in range(1, total):
            x, y, w, h, area = stats[j]
            if 3 < area < 160 and x and y and x + w < alpha.shape[1] and y + h < alpha.shape[0]:
                spot = (round(centers[j][0] + left), round(centers[j][1] + top))
                holes.setdefault((round(spot[0] / 24), round(spot[1] / 24)), []).append((int(area), index, *spot))
    last = pixels
    print("== 动作")
    if loop:
        seam = int((np.abs(first - last).max(axis=2) > 2).sum())
        fact("loop", "首尾相接", "同一画面" if not seam else f"{seam} 个像素不同", "ok" if not seam else "bad")
    fact("edge", "碰到画布边缘", "没有" if not touching else f"{len(touching)} 帧", "ok" if not touching else "bad", "" if not touching else f"从 {touching[0] / fps:.2f} 秒开始")

    places = gather(bare)
    for group in places[:8]:
        size, at, x, y = group[0]
        times = [item[1] for item in group]
        print(f"  没有描线的边 {at:.2f} 秒 ({x}, {y}) {size} 像素，{min(times):.1f}～{max(times):.1f} 秒都有")
        spots.append({"title": f"{at:.2f} 秒 ({x},{y}) 没有描线", "time": round(at, 2), "x": x, "y": y, "what": f"露在外面的边有 {size} 像素没有描线", "should": "有连续的墨线，粗细和旁边一致"})
    fact("bare", "动起来没有描线的边", "没有" if not places else f"{len(places)} 处，最长 {places[0][0][0]} 像素", "ok" if not places else "look", "" if not places else "描线断了，或者露出了没画边的部分，看 spots.png")

    moves = np.array([np.abs(small[i + 1] - small[i]).mean() for i in range(count)])
    middle = float(np.median(moves))
    around = [np.median(np.r_[moves[max(0, i - 4):i], moves[i + 1:i + 5]]) for i in range(count)]
    jumps = sorted(((moves[i] / max(1e-6, around[i]), i / fps) for i in range(count) if moves[i] > 2.6 * around[i] and moves[i] > 1.2 * middle), reverse=True)
    fact("jump", "突跳", "没有" if not jumps else "、".join(f"{at:.2f} 秒" for _, at in jumps[:5]), "ok" if not jumps else "look", "" if not jumps else "换表情、道具突然出现这类可以忽略")
    still = int((moves < middle * .04).sum())
    # 只播一遍的动作可以在命中、收招时停一下，只提醒
    fact("still", "完全定住的时刻", "没有" if not still else f"{still / fps:.1f} 秒", "ok" if still < count * .03 else "bad" if loop else "look")
    rare = sorted((max(group) + (len(group),) for group in holes.values() if len(group) < count * .5), reverse=True)
    for area, index, x, y, times in rare[:10]:
        print(f"  小空隙 {index / fps:.2f} 秒 ({x}, {y}) {area} 像素，出现 {times} 帧")
    gaps = [hole for hole in rare if hole[0] >= 20]
    fact("gap", "动作里的小空隙", "没有" if not gaps else f"{len(gaps)} 处，最大 {gaps[0][0]} 像素", "ok" if not gaps else "look", "" if not gaps else "手臂和身体之间本来就有的空当可以忽略")

    node("render.mjs", "probe", out / "idle.html", work / "probe.json", "--fps", fps, "--duration", seconds)
    rows, report = json.loads((work / "probe.json").read_text(encoding="utf-8")), []
    for name in rows[0]:
        points = np.array([row.get(name) or rows[0][name] for row in rows], float)
        if points.ndim != 2 or not np.isfinite(points).all():
            continue
        speed = np.diff(points, axis=0) * fps
        shake = float(np.abs(np.diff(speed, axis=0)).max() / fps) if len(speed) > 1 else 0
        report.append((float(np.hypot(*np.ptp(points, axis=0))), name, float(np.hypot(*speed.T).max()), shake))
    report.sort(reverse=True)
    print("  各部件的幅度 / 最快速度（像素、像素每秒）：" + "，".join(f"{name} {reach:.0f}/{speed:.0f}" for reach, name, speed, _ in report))
    sudden = sorted(((shake, name) for _, name, _, shake in report if shake > 14), reverse=True)
    if sudden:
        print("  单帧速度突变大的（可能抖动；眼睛眨动时正常）：" + "、".join(f"{name} {shake:.0f}" for shake, name in sudden[:12]))
    stiff = [name for reach, name, *_ in report if reach < 1.5]
    labels = {part["id"]: part["label"] for part in character["parts"]}
    fact("stiff", "没有动的部件", "没有" if not stiff else "、".join(labels.get(name, name) for name in stiff[:6]), "ok" if not stiff else "look", "" if not stiff else "踩在地上的鞋子不动是正常的")
    cost = node("render.mjs", "bench", out / "idle.html", "-", "--duration", seconds)["milliseconds"]
    fact("speed", "每帧计算", f"{cost} 毫秒", "ok" if cost <= 3 else "look")
    contact_sheets(files, work, fps, stage, face)
    return rows


def contact_speeds(rows: list[dict], part: str, fps: float) -> list[float]:
    """按鞋的实际轨迹找支撑期。两只鞋在原图上的落点可能一高一低，不能共用画面最低的一行。"""
    points = [row.get(part) for row in rows]
    ground = max((p[1] for p in points if p is not None), default=0)
    return [(b[0] - a[0]) * fps for a, b in zip(points, points[1:])
            if a is not None and b is not None and min(a[1], b[1]) >= ground - 3]


def check_slide(character: dict, rows: list[dict], fps: float, seconds: float, travel) -> None:
    """各自求两只鞋支撑期的速度误差，较差的一只决定评级。"""
    if not travel:
        fact("slide", "支撑脚打滑", "没写 travel", "bad", "原地走、跑必须写 travel，值是支撑脚的后移速度乘以完整一圈的时长")
        return
    want = (1 if character["facing"] == "left" else -1) * travel / seconds
    errors = {}
    for bone, _ in legs(character):
        shoes = [part for part in character["parts"] if part.get("bind") == bone["end"] and not part.get("hidden")]
        if not shoes:
            continue
        shoe = max(shoes, key=lambda part: part["rect"][2] * part["rect"][3])
        speeds = contact_speeds(rows, shoe["id"], fps)
        if len(speeds) >= 3:
            errors[bone["end"]] = float(np.median(np.abs(np.array(speeds) - want))) / abs(want)
    share = max(errors.values(), default=0)
    result = "、".join(f"{name} 差 {error:.1%}" for name, error in errors.items())
    if len(errors) < 2:
        result += "（未测到两只鞋完整的支撑期）"
    level = "bad" if share > .35 else "look" if share > .15 or len(errors) < 2 else "ok"
    fact("slide", "支撑脚打滑", f"应每秒后移 {abs(want):.0f} 像素，{result}", level,
         "" if level == "ok" else "两只鞋分别直接绑定脚的目标点，踩地期间匀速后移，速度为 travel ÷ 时长")


def check_jump(action: dict) -> None:
    takeoff = [f for f, name in action.get("events") or [] if name == "takeoff"]
    land = [f for f, name in action.get("events") or [] if name == "land"]
    if action.get("loop") is not False or len(takeoff) != 1 or len(land) != 1 or not 0 < takeoff[0] < land[0] <= action["frames"]:
        fact("flight", "起跳与落地", "起落事件或循环设置不正确", "bad", "跳跃只播一次，蹬地时写 takeoff，随后着地时写 land")
        return
    duration = (land[0] - takeoff[0]) / action["fps"]
    fact("flight", "起跳与落地", f"腾空 {duration:.2f} 秒", "ok" if .4 <= duration <= .6 else "look")


def contact_sheets(files: list[Path], work: Path, fps: float, stage: list, face: list) -> None:
    count, font = len(files) - 1, ImageFont.truetype(FONT, 20)
    for name, box, background in (("sheet", None, "#f4f1ea"), ("face", face, "#10142a")):
        tiles = []
        for step in range(24):
            index = round(step * count / 24)
            with Image.open(files[index]) as opened:
                image = opened.convert("RGBA")
            if box:
                image = image.crop(tuple(round(value - origin) for value, origin in zip(box, (stage[0], stage[1]) * 2)))
            k = min(330 / image.width, 396 / image.height)
            tiles.append((f"{index / fps:.2f} 秒", on_color(image.resize((round(image.width * k), round(image.height * k)), Image.LANCZOS), background)))
        width, height = tiles[0][1].size
        sheet = Image.new("RGB", (8 * (width + 6) + 6, 3 * (height + 28) + 6), "#20222b")
        draw = ImageDraw.Draw(sheet)
        for index, (label, tile) in enumerate(tiles):
            x, y = 6 + index % 8 * (width + 6), 4 + index // 8 * (height + 28)
            draw.text((x, y), label, fill="#e8e8f0", font=font)
            sheet.paste(tile, (x, y + 25))
        sheet.save(work / f"{name}.png")


def spot_sheet(folder: Path, reference: Path, work: Path, fps: float, stage: list) -> None:
    """每处放大六倍：上面是成品那一刻，下面是原图同一处。"""
    (work / "spots.png").unlink(missing_ok=True)
    if not spots:
        return
    reach, scale, font = 34, 6, ImageFont.truetype(FONT, 17)
    side, rows = reach * 2 * scale, -(-min(len(spots), 12) // 6)
    board = Image.new("RGB", (min(len(spots), 6) * (side + 8) + 8, rows * (side * 2 + 40) + 8), "#20222b")
    draw = ImageDraw.Draw(board)
    with Image.open(reference) as opened:
        ref = on_color(opened.convert("RGBA"), (255, 255, 255))
    for index, spot in enumerate(spots[:12]):
        x, y = spot["x"], spot["y"]
        with Image.open(folder / f"f{round(spot['time'] * fps):04d}.png") as opened:
            frame = on_color(opened.convert("RGBA"), "#9fc4ee")
        left, top = 8 + index % 6 * (side + 8), index // 6 * (side * 2 + 40)
        draw.text((left, top + 5), spot["title"], fill="#f2f2f8", font=font)
        for row, (image, dx, dy) in enumerate(((frame, stage[0], stage[1]), (ref, 0, 0))):
            box = (x - dx - reach, y - dy - reach, x - dx + reach, y - dy + reach)
            board.paste(image.crop(box).resize((side, side), Image.NEAREST), (left, top + 30 + row * (side + 4)))
    board.save(work / "spots.png")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("out")
    parser.add_argument("--ref", required=True)
    parser.add_argument("--work", required=True)
    parser.add_argument("--layers", default="")
    parser.add_argument("--face", default="")
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--action", default="idle")
    parser.add_argument("--controls", default=None)
    parser.add_argument("--view", choices=("front", "side"), default=None)
    args = parser.parse_args()
    out, work = Path(args.out), Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    if not (out / f"actions/{args.action}.json").is_file():
        print(f"没有 actions/{args.action}.json")
        return 1
    if pack(out, args.action):
        return 1
    character = json.loads((out / "character.json").read_text(encoding="utf-8"))
    action = json.loads((out / f"actions/{args.action}.json").read_text(encoding="utf-8"))
    whole = args.action == "idle" and args.controls is None  # 做整个角色；否则是给做好的角色加一段动作
    view = args.view or ("side" if character.get("facing") else "front")
    stage = character["stage"]
    left, top, width, height = stage
    face = [float(value) for value in args.face.split(",")] if args.face else [left + width * .25, top + height * .1, left + width * .75, top + height * .5]
    seconds = action["frames"] / action["fps"]
    fps = sample_rate(seconds, 24 if args.quick else 60)
    check_rest(out, Path(args.ref), work, stage)
    if args.layers:
        check_paper(out, Path(args.ref), Path(args.layers), work, stage)
    check_lines(out, character, work)
    if whole:
        check_ranges(character, view)
    check_poses(out, character, work, None if whole else [name for name in (args.controls or "").split(",") if name])
    rows = check_motion(out, character, work, seconds, fps, face, action.get("loop") is not False)
    if character.get("facing") and not whole:
        label = action.get("label") or ""
        if re.match(r"jump(?:$|[_-])", args.action, re.I) or label in ("跳", "跳跃", "原地跳"):
            check_jump(action)
        elif action.get("travel") or re.match(r"(walk|run|jog|sprint)(?:$|[_-])", args.action, re.I) or label in ("走路", "跑步"):
            if action.get("loop") is False:
                fact("slide", "支撑脚打滑", "走、跑需要循环播放", "bad")
            else:
                check_slide(character, rows, fps, seconds, action.get("travel"))
    spot_sheet(work / "frames", Path(args.ref), work, fps, stage)
    bad = [item for item in facts if item["level"] == "bad"]
    report = {"facts": facts, "spots": spots, "parts": len(character["parts"]), "chains": len((character.get("physics") or {}).get("chains") or {}), "seconds": action["frames"] / action["fps"], **({} if whole else {"action": args.action})}
    (work / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print("结论：" + ("通过" if not bad else "没通过：" + "、".join(item["label"] for item in bad)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
