"""Live2D 工程数据的格式检查，字段说明见 docs/live2d_format.md。

只用标准库：后端导入、主机上的 AI 制作任务和命令行用的是同一份规则。
命令行：python schema.py <工程目录>，目录里是 character.json、actions/*.json 和 textures/*.png。
"""
import json
import math
import re
import struct
import sys
from pathlib import Path
from typing import Any, Iterable, Optional

MAX_PARTS = 400
MAX_BONES = 200
MAX_CHAINS = 120
MAX_NODES = 16
MAX_CHANNELS = 200
MAX_FIELDS = 12
MAX_KEYS = 2000
MAX_FRAMES = 3600
MAX_VERTICES = 200_000
MAX_TEXTURE_EDGE = 2048
MAX_PROBLEMS = 40

IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,39}")
TEXTURE = re.compile(r"textures/[A-Za-z0-9_-]{1,80}\.png")
ACTION_NAME = re.compile(r"[A-Za-z0-9_-]{1,60}")
COLOR = re.compile(r"#[0-9a-fA-F]{6}")
BONE_KINDS = {"pin", "span", "ik", "orient", "local"}
EYE_ROLES = {"window", "upper", "lower", "joy"}
EASE_MODES = ("in", "out", "both")  # 缓入、缓出、两头都缓
FACINGS = ("right", "left")  # 侧面角色画的朝向


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


class Checker:
    def __init__(self) -> None:
        self.problems: list[str] = []

    def add(self, where: str, text: str) -> bool:
        if len(self.problems) < MAX_PROBLEMS:
            self.problems.append(f"{where}：{text}")
        return False

    def number(self, value: Any, where: str, low: float = -1e5, high: float = 1e5) -> bool:
        if not _is_number(value):
            return self.add(where, "应该是数字")
        return low <= value <= high or self.add(where, f"数值 {value} 超出 {low:g}～{high:g}")

    def numbers(self, value: Any, where: str, shortest: int, longest: Optional[int] = None, low: float = -1e5, high: float = 1e5) -> bool:
        longest = shortest if longest is None else longest
        if not isinstance(value, list) or not shortest <= len(value) <= longest:
            count = str(shortest) if shortest == longest else f"{shortest}～{longest}"
            return self.add(where, f"应该是 {count} 个数字")
        return all([self.number(item, f"{where}[{index}]", low, high) for index, item in enumerate(value)])

    def text(self, value: Any, where: str, longest: int = 60) -> bool:
        return (isinstance(value, str) and 0 < len(value) <= longest) or self.add(where, f"应该是 1～{longest} 个字的文字")

    def identifier(self, value: Any, where: str) -> bool:
        return (isinstance(value, str) and IDENTIFIER.fullmatch(value) is not None) or self.add(where, "编号只能用字母、数字和下划线，以字母开头")

    def items(self, value: Any, where: str, kind: type, most: int, least: int = 0) -> Iterable:
        if not isinstance(value, kind) or not least <= len(value) <= most:
            self.add(where, f"应该有 {least}～{most} 项")
            return []
        return value.items() if kind is dict else value

    def expression(self, value: Any, where: str, channels: set[str], depth: int = 0) -> bool:
        """数字、通道名、[通道, 分量, 倍率]，或这些的列表（相加）。"""
        if value is None or _is_number(value):
            return True
        if isinstance(value, str):
            return value in channels or self.add(where, f"没有叫 {value} 的通道")
        if not isinstance(value, list) or depth > 2 or not value or len(value) > 24:
            return self.add(where, "绑定写法不对")
        if isinstance(value[0], str):
            good = value[0] in channels or self.add(where, f"没有叫 {value[0]} 的通道")
            if len(value) > 3 or (len(value) > 1 and not (isinstance(value[1], int) and 0 <= value[1] < MAX_FIELDS)):
                return self.add(where, "绑定应写成 [通道, 分量, 倍率]")
            return bool(good and (len(value) < 3 or self.number(value[2], where)))
        return all([self.expression(item, where, channels, depth + 1) for item in value])

    def rows(self, value: Any, where: str, fields: int, last: Optional[float] = None) -> bool:
        """关键帧表：每行 [帧, 数值…]，帧号递增。"""
        if not isinstance(value, list) or not 1 <= len(value) <= MAX_KEYS:
            return self.add(where, f"关键帧应该有 1～{MAX_KEYS} 行")
        width = len(value[0]) if isinstance(value[0], list) else 0
        if not 2 <= width <= fields + 1:
            return self.add(where, f"每行应该是帧号加 1～{fields} 个数值")
        before = -math.inf
        for index, row in enumerate(value):
            if not self.numbers(row, f"{where}[{index}]", width):
                return False
            if row[0] <= before:
                return self.add(f"{where}[{index}]", "帧号要从小到大，不能重复")
            before = row[0]
        if last is not None:
            if value[0][0] != 0:
                return self.add(where, "第一行应该在第 0 帧")
            if before > last:
                return self.add(where, f"最后一行超过了总帧数 {last:g}")
        return True


def check_character(data: Any) -> list[str]:
    """返回发现的问题；空列表表示可以用。"""
    if not isinstance(data, dict):
        return ["character.json：应该是一个对象"]
    c = Checker()
    try:
        _check_character(c, data)
    except (TypeError, KeyError, AttributeError, ValueError, IndexError, RecursionError):
        c.problems.append("character.json：有字段的类型不对")
    return c.problems


def _check_character(c: Checker, data: dict) -> None:
    if c.numbers(data.get("stage"), "stage", 4) and not (0 < data["stage"][2] <= 4096 and 0 < data["stage"][3] <= 4096):
        c.add("stage", "宽和高应在 1～4096")
    if data.get("atlas") is not None and data["atlas"] not in (512, 1024, 2048, 4096, 8192):
        c.add("atlas", "只能是 512、1024、2048、4096 或 8192")
    # 侧面角色画的是朝哪边；游戏要往另一边走时水平翻转。正面和四分之三侧面的角色不写
    if data.get("facing") is not None and data["facing"] not in FACINGS:
        c.add("facing", "只能是 right 或 left")

    controls = data.get("controls")
    sizes: dict[str, int] = {}
    for name, control in c.items(controls, "controls", dict, MAX_CHANNELS, 1):
        where = f"controls.{name}"
        if not c.identifier(name, where) or not isinstance(control, dict):
            continue
        c.text(control.get("label"), f"{where}.label")
        fields = control.get("fields")
        sizes[name] = len(fields) if isinstance(fields, list) else 0
        for index, field in enumerate(c.items(fields, f"{where}.fields", list, MAX_FIELDS, 1)):
            at = f"{where}.fields[{index}]"
            if not isinstance(field, dict):
                c.add(at, "应该是一个对象")
                continue
            c.text(field.get("label"), f"{at}.label")
            if c.number(field.get("min"), f"{at}.min") and c.number(field.get("max"), f"{at}.max") and field["min"] >= field["max"]:
                c.add(at, "min 应该小于 max")
    channels = set(sizes)
    for index, response in enumerate(c.items(data.get("responses", []), "responses", list, MAX_CHANNELS)):
        where = f"responses[{index}]"
        if not isinstance(response, dict) or not c.identifier(response.get("id"), f"{where}.id"):
            continue
        c.expression(response.get("driver"), f"{where}.driver", channels)
        c.rows(response.get("keys"), f"{where}.keys", MAX_FIELDS)
        channels.add(response["id"])

    bones: set[str] = set()
    for index, bone in enumerate(c.items(data.get("bones"), "bones", list, MAX_BONES, 1)):
        where = f"bones[{index}]"
        if not isinstance(bone, dict) or not c.identifier(bone.get("id"), f"{where}.id"):
            continue
        where = f"骨头 {bone['id']}"
        if bone["id"] in bones:
            c.add(where, "编号重复")
        kind = bone.get("kind", "pin")
        if kind not in BONE_KINDS:
            c.add(where, f"kind 只能是 {'、'.join(sorted(BONE_KINDS))}")
        c.numbers(bone.get("at"), f"{where}.at", 2)
        for key in ("parent", "end"):
            target = bone.get(key)
            if target is not None and target not in bones:
                c.add(f"{where}.{key}", f"{target} 要写在它前面")
        for key in {"span": ("to",), "ik": ("to", "hinge")}.get(kind, ()):
            c.numbers(bone.get(key), f"{where}.{key}", 2)
        if kind in ("span", "ik") and not bone.get("end"):
            c.add(f"{where}.end", "span 和 ik 要指定末端跟着哪根骨头")
        c.expression(bone.get("control"), f"{where}.control", channels)
        bones.add(bone["id"])
        if kind == "ik" and c.identifier(bone.get("second"), f"{where}.second"):
            bones.add(bone["second"])

    volumes: set[str] = set()
    for name, volume in c.items(data.get("volumes", {}), "volumes", dict, 20):
        volumes.add(name)
        if not isinstance(volume, dict):
            c.add(f"volumes.{name}", "应该是一个对象")
            continue
        c.numbers(volume.get("center"), f"volumes.{name}.center", 2, 4)
        c.expression(volume.get("yaw"), f"volumes.{name}.yaw", channels)
        c.expression(volume.get("pitch"), f"volumes.{name}.pitch", channels)

    physics = data.get("physics")
    chains: set[str] = set()
    if physics is not None:
        if not isinstance(physics, dict):
            c.add("physics", "应该是一个对象")
            physics = {}
        c.number(physics.get("hz"), "physics.hz", 30, 240)
        c.number(physics.get("warmup"), "physics.warmup", 1, 4)
        for name, chain in c.items(physics.get("chains", {}), "physics.chains", dict, MAX_CHAINS):
            where = f"弹簧 {name}"
            chains.add(name)
            if not c.identifier(name, where) or not isinstance(chain, dict):
                continue
            for index, point in enumerate(c.items(chain.get("line"), f"{where}.line", list, MAX_NODES, 3)):
                if c.numbers(point, f"{where}.line[{index}]", 2) and index and point == chain["line"][index - 1]:
                    c.add(f"{where}.line[{index}]", "和上一个点重合")
            for key, low, high in (("hz", .2, 20), ("damping", 0, 4), ("phase", -3600, 3600), ("follow", 0, .95), ("air", 0, 20), ("gravity", 0, 400)):
                c.number(chain.get(key), f"{where}.{key}", low, high)
            for key in ("inertia", "wind"):
                c.numbers(chain.get(key), f"{where}.{key}", 2)
            c.numbers(chain.get("limit"), f"{where}.limit", 2, low=.1, high=1000)
            for key in ("coupling", "arc", "falloff"):
                if chain.get(key) is not None:
                    c.number(chain[key], f"{where}.{key}")
            for key in ("force", "sway"):
                value = chain.get(key)
                if value is not None and not (isinstance(value, list) and len(value) == 2 and all([c.expression(item, f"{where}.{key}", channels) for item in value])):
                    c.add(f"{where}.{key}", "应该是 [横向, 纵向] 两个绑定")

    eyes: dict[str, dict] = {}
    for index, eye in enumerate(c.items(data.get("eyes", []), "eyes", list, 4)):
        if not isinstance(eye, dict) or not isinstance(eye.get("key"), str):
            c.add(f"eyes[{index}]", "缺少 key")
            continue
        eyes[eye["key"]] = eye

    parts = data.get("parts")
    ids = {p.get("id") for p in parts if isinstance(p, dict)} if isinstance(parts, list) else set()
    seen: set[str] = set()
    vertices = 0.0
    for index, part in enumerate(c.items(parts, "parts", list, MAX_PARTS, 1)):
        where = f"parts[{index}]"
        if not isinstance(part, dict) or not c.identifier(part.get("id"), f"{where}.id"):
            continue
        where = f"部件 {part['id']}"
        if part["id"] in seen:
            c.add(where, "编号重复")
        seen.add(part["id"])
        c.text(part.get("label"), f"{where}.label")
        if not isinstance(part.get("texture"), str) or not TEXTURE.fullmatch(part["texture"]):
            c.add(f"{where}.texture", "应该写成 textures/名字.png")
        sized = c.numbers(part.get("rect"), f"{where}.rect", 4)
        if sized and not all(isinstance(v, int) and 1 <= v <= MAX_TEXTURE_EDGE for v in part["rect"][2:]):
            sized = c.add(f"{where}.rect", f"宽和高应该是 1～{MAX_TEXTURE_EDGE} 的整数")
        c.number(part.get("z"), f"{where}.z")
        if c.numbers(part.get("mesh"), f"{where}.mesh", 2, low=1, high=4096) and sized:
            vertices += (part["rect"][2] / part["mesh"][0] + 1) * (part["rect"][3] / part["mesh"][1] + 1)
        _check_bind(c, part.get("bind"), f"{where}.bind", bones)
        if part.get("volume") is not None:
            if part["volume"] not in volumes:
                c.add(f"{where}.volume", f"没有叫 {part['volume']} 的体积")
            c.numbers(part.get("depth"), f"{where}.depth", 2, 5)
            if isinstance(part.get("depth"), list) and len(part["depth"]) == 3:
                c.add(f"{where}.depth", "过渡高度要成对写：[基准, 隆起, 起点, 终点, 根部深度]")
        if part.get("spring") is not None and part["spring"] not in chains:
            c.add(f"{where}.spring", f"没有叫 {part['spring']} 的弹簧")
        if part.get("eye") is not None and part["eye"] not in eyes:
            c.add(f"{where}.eye", f"没有叫 {part['eye']} 的眼睛")
        if part.get("role") is not None and (part["role"] not in EYE_ROLES or part.get("eye") is None):
            c.add(f"{where}.role", "role 只给眼睛部件用：window、upper、lower、joy")
        if part.get("mask") is not None and (part["mask"] not in ids or part.get("eye") is None or part["mask"] == part["id"]):
            c.add(f"{where}.mask", "mask 应该是同一只眼睛的眼白部件")
        if part.get("highlight") and part.get("probe") is None:
            c.add(f"{where}.probe", "高光要用 probe 写出中心点")
        _check_opacity(c, part.get("opacity"), f"{where}.opacity", channels)
        for key, count in (("probe", 2), ("wrap", 4), ("fit", 4)):
            if part.get(key) is not None:
                c.numbers(part[key], f"{where}.{key}", count)
        if part.get("pitch") is not None:
            c.number(part["pitch"], f"{where}.pitch", -10, 10)
        if part.get("alpha") is not None:
            c.number(part["alpha"], f"{where}.alpha", 0, 1)
        if part.get("adjust") is not None:
            c.numbers(part["adjust"], f"{where}.adjust", 1, 5)
    if vertices > MAX_VERTICES:
        c.add("parts", f"网格太密：约 {vertices:.0f} 个顶点，上限 {MAX_VERTICES}")

    for key, eye in eyes.items():
        _check_eye(c, eye, f"眼睛 {key}", channels, ids)
    if data.get("mouth") is not None:
        _check_mouth(c, data["mouth"], channels, ids)
    _check_panels(c, data, sizes, ids)


def _check_bind(c: Checker, bind: Any, where: str, bones: set[str]) -> None:
    if isinstance(bind, str):
        if bind not in bones:
            c.add(where, f"没有叫 {bind} 的骨头")
        return
    if not isinstance(bind, dict):
        c.add(where, "应该是骨头编号，或 {axis, keys}")
        return
    c.numbers(bind.get("axis"), f"{where}.axis", 2)
    before = -math.inf
    for index, key in enumerate(c.items(bind.get("keys"), f"{where}.keys", list, 16, 2)):
        if not isinstance(key, list) or len(key) != 2 or not _is_number(key[0]):
            c.add(f"{where}.keys[{index}]", "应该写成 [位置, 骨头]")
            continue
        if key[0] <= before:
            c.add(f"{where}.keys[{index}]", "位置要从小到大")
        before = key[0]
        if key[1] not in bones:
            c.add(f"{where}.keys[{index}]", f"没有叫 {key[1]} 的骨头")
    if bind.get("ease") is not None:
        c.number(bind["ease"], f"{where}.ease", 0, 1)


def _check_opacity(c: Checker, value: Any, where: str, channels: set[str]) -> None:
    if value is None:
        return
    if not isinstance(value, list) or len(value) != 3 or value[0] not in channels or not _is_number(value[1]) or not _is_number(value[2]) or value[1] == value[2]:
        c.add(where, "应该写成 [通道, 全透明时的值, 全显示时的值]，两个值不能相等")


def _check_eye(c: Checker, eye: dict, where: str, channels: set[str], parts: set) -> None:
    c.numbers(eye.get("origin"), f"{where}.origin", 2)
    xs = eye.get("x")
    if not isinstance(xs, list) or not 2 <= len(xs) <= 64 or not c.numbers(xs, f"{where}.x", 2, 64):
        c.add(f"{where}.x", "应该是 2～64 个从小到大的横坐标")
        return
    if any(b <= a for a, b in zip(xs, xs[1:])):
        c.add(f"{where}.x", "横坐标要从小到大")
    for key in ("top", "bottom", "closed", "happy"):
        c.numbers(eye.get(key), f"{where}.{key}", len(xs))
    for key in ("look", "lid", "smile", "pupil"):
        c.expression(eye.get(key), f"{where}.{key}", channels)
    c.numbers(eye.get("catchlight"), f"{where}.catchlight", 3)
    c.number(eye.get("scale"), f"{where}.scale", 0, 2)
    edge = eye.get("edge")
    if edge is not None:
        if not isinstance(edge, dict) or edge.get("part") not in parts or edge.get("sign") not in (1, -1):
            c.add(f"{where}.edge", "应该写成 {part, sign: 1 或 -1, points}")
        else:
            points = edge.get("points")
            for index, point in enumerate(c.items(points, f"{where}.edge.points", list, 64, 2)):
                c.numbers(point, f"{where}.edge.points[{index}]", 2)
    stroke = eye.get("stroke")
    if stroke is not None:
        if not isinstance(stroke, dict) or stroke.get("pair") not in parts:
            c.add(f"{where}.stroke", "pair 应该是笑眼部件")
            return
        marks = stroke.get("x")
        if not isinstance(marks, list) or not 2 <= len(marks) <= 400:
            c.add(f"{where}.stroke.x", "应该是 2～400 个横坐标")
            return
        for key in ("x", "middle", "target", "width"):
            c.numbers(stroke.get(key), f"{where}.stroke.{key}", len(marks))
        c.numbers(stroke.get("dest"), f"{where}.stroke.dest", 2)


def _check_mouth(c: Checker, mouth: Any, channels: set[str], parts: set) -> None:
    if not isinstance(mouth, dict):
        c.add("mouth", "应该是一个对象")
        return
    for key in ("open", "form"):
        c.expression(mouth.get(key), f"mouth.{key}", channels)
    c.numbers(mouth.get("center"), "mouth.center", 2)
    for key in ("rise", "arc"):
        c.number(mouth.get(key), f"mouth.{key}")
    if mouth.get("shift") is not None:
        c.number(mouth["shift"], "mouth.shift")
    shapes = mouth.get("shapes")
    if not isinstance(shapes, list) or len(shapes) != 4:
        c.add("mouth.shapes", "应该按 闭、闭且微笑、张、张且微笑 写四张")
        return
    for index, shape in enumerate(shapes):
        if not isinstance(shape, list) or len(shape) != 3 or shape[0] not in parts or not _is_number(shape[1]) or not _is_number(shape[2]):
            c.add(f"mouth.shapes[{index}]", "应该写成 [部件, 中心 x, 中心 y]")


def _check_panels(c: Checker, data: dict, sizes: dict[str, int], parts: set) -> None:
    def field(value: Any, where: str) -> None:
        if not isinstance(value, list) or not 2 <= len(value) <= 3 or value[0] not in sizes or not isinstance(value[1], int) or not 0 <= value[1] < sizes[value[0]]:
            c.add(where, "应该写成 [通道, 分量]，而且要在 controls 里")

    placed: set[str] = set()
    for index, group in enumerate(c.items(data.get("groups", []), "groups", list, 60)):
        where = f"groups[{index}]"
        if not isinstance(group, dict) or not c.identifier(group.get("id"), f"{where}.id"):
            continue
        c.text(group.get("label"), f"{where}.label")
        for part in c.items(group.get("parts"), f"{where}.parts", list, MAX_PARTS):
            if part not in parts:
                c.add(where, f"没有叫 {part} 的部件")
            elif part in placed:
                c.add(where, f"部件 {part} 已经在别的组里")
            else:
                placed.add(part)
    for index, panel in enumerate(c.items(data.get("panels", []), "panels", list, 20)):
        where = f"panels[{index}]"
        if not isinstance(panel, dict) or not c.identifier(panel.get("id"), f"{where}.id"):
            continue
        c.text(panel.get("label"), f"{where}.label")
        for value in c.items(panel.get("fields"), f"{where}.fields", list, 200):
            field(value, f"{where}.fields")
    for name, preset in c.items(data.get("expressions", {}), "expressions", dict, 60):
        where = f"expressions.{name}"
        if not c.identifier(name, where) or not isinstance(preset, dict):
            continue
        c.text(preset.get("label"), f"{where}.label", 30)
        for channel, values in c.items(preset.get("values"), f"{where}.values", dict, MAX_CHANNELS, 1):
            if channel not in sizes:
                c.add(f"{where}.values", f"controls 里没有通道 {channel}")
            else:
                c.numbers(values, f"{where}.values.{channel}", 1, sizes[channel])
    for index, handle in enumerate(c.items(data.get("handles", []), "handles", list, 100)):
        where = f"handles[{index}]"
        if not isinstance(handle, dict) or not c.text(handle.get("label"), f"{where}.label"):
            continue
        for part in c.items(handle.get("parts"), f"{where}.parts", list, MAX_PARTS, 1):
            if part not in parts:
                c.add(where, f"没有叫 {part} 的部件")
        for key in ("drag", "shift"):
            for value in c.items(handle.get(key, []), f"{where}.{key}", list, 4):
                field(value, f"{where}.{key}")


def check_action(action: Any, character: dict, where: str = "动作") -> list[str]:
    if not isinstance(action, dict):
        return [f"{where}：应该是一个对象"]
    c = Checker()
    try:
        _check_action(c, action, character, where)
    except (TypeError, KeyError, AttributeError, ValueError, IndexError, RecursionError):
        c.problems.append(f"{where}：有字段的类型不对")
    return c.problems


def _check_action(c: Checker, action: dict, character: dict, where: str) -> None:
    c.number(action.get("fps"), f"{where}.fps", 1, 120)
    frames = action.get("frames")
    if not isinstance(frames, int) or not 1 <= frames <= MAX_FRAMES:
        c.add(f"{where}.frames", f"应该是 1～{MAX_FRAMES} 的整数")
        return
    sizes = {name: len(control.get("fields", [])) for name, control in (character.get("controls") or {}).items()}
    for name, channel in c.items(action.get("channels"), f"{where}.channels", dict, MAX_CHANNELS):
        at = f"{where}.{name}"
        if name not in sizes:
            c.add(at, "controls 里没有这个通道")
        elif isinstance(channel, list):
            c.rows(channel, at, sizes[name], frames)
        elif isinstance(channel, dict) and isinstance(channel.get("waves"), list) and len(channel["waves"]) <= sizes[name]:
            for terms in channel["waves"]:
                for term in c.items(terms, f"{at}.waves", list, 12):
                    if c.numbers(term, f"{at}.waves", 2, 4) and term[1] != int(term[1]):
                        c.add(f"{at}.waves", "每圈次数要是整数，否则接不上")
        else:
            c.add(at, "应该是关键帧表，或 {waves: […]}")
    for term in c.items(action.get("wind") or [], f"{where}.wind", list, 12):
        if c.numbers(term, f"{where}.wind", 3) and term[1] != int(term[1]):
            c.add(f"{where}.wind", "每圈次数要是整数，否则接不上")
    # 走、跑这类原地循环：一圈下来角色往前走了多少像素（角色坐标）。游戏按 travel ÷ 时长 的速度移动角色，支撑脚才不打滑
    if action.get("travel") is not None:
        c.number(action["travel"], f"{where}.travel", 0, 20000)
    # 动作事件：游戏运行时播到那一帧发出 event（攻击命中、脚步声之类）
    for index, event in enumerate(c.items(action.get("events") or [], f"{where}.events", list, 60)):
        if not (isinstance(event, list) and len(event) == 2 and _is_number(event[0]) and 0 <= event[0] <= frames and isinstance(event[1], str) and 0 < len(event[1]) <= 40):
            c.add(f"{where}.events[{index}]", "应该写成 [帧号, 名字]，帧号在 0 到 frames 之间，名字 1～40 个字")
    # 缓入缓出：{通道: [[帧号, "in" | "out" | "both"], …]}，帧号要对上这个通道已有的关键帧
    channels = action.get("channels") if isinstance(action.get("channels"), dict) else {}
    for name, marks in c.items(action.get("ease") or {}, f"{where}.ease", dict, MAX_CHANNELS):
        rows = channels.get(name)
        keys = {row[0] for row in rows if isinstance(row, list) and row and _is_number(row[0])} if isinstance(rows, list) else set()
        if not keys:
            c.add(f"{where}.ease.{name}", "只能给关键帧表的通道设缓动")
            continue
        for index, mark in enumerate(c.items(marks, f"{where}.ease.{name}", list, MAX_KEYS)):
            if not (isinstance(mark, list) and len(mark) == 2 and _is_number(mark[0]) and mark[1] in EASE_MODES):
                c.add(f"{where}.ease.{name}[{index}]", "应该写成 [帧号, \"in\" | \"out\" | \"both\"]")
            elif mark[0] not in keys:
                c.add(f"{where}.ease.{name}[{index}]", "帧号要对上这个通道已有的关键帧")
    bones = {b.get("id") for b in character.get("bones", []) if isinstance(b, dict)}
    for index, effect in enumerate(c.items(action.get("effects") or [], f"{where}.effects", list, 60)):
        at = f"{where}.effects[{index}]"
        if not isinstance(effect, dict) or effect.get("type") != "burst" or effect.get("pass") not in ("back", "front"):
            c.add(at, "只支持 type 为 burst，pass 为 back 或 front")
            continue
        if c.number(effect.get("start"), f"{at}.start", 0, frames) and c.number(effect.get("end"), f"{at}.end", 0, frames) and effect["end"] <= effect["start"]:
            c.add(at, "end 应该大于 start")
        if effect.get("origin") is not None:
            c.numbers(effect["origin"], f"{at}.origin", 2)
        elif effect.get("bone") not in bones or not c.numbers(effect.get("point"), f"{at}.point", 2):
            c.add(at, "要写 origin，或 bone 加 point")
        c.number(effect.get("gravity"), f"{at}.gravity")
        if not isinstance(effect.get("core"), str) or not COLOR.fullmatch(effect["core"]):
            c.add(f"{at}.core", "颜色写成 #rrggbb")
        for mark in c.items(effect.get("marks"), f"{at}.marks", list, 60, 1):
            if not isinstance(mark, list) or not 6 <= len(mark) <= 7 or not all(_is_number(v) for v in mark[:5] + mark[6:]) or not isinstance(mark[5], str) or not COLOR.fullmatch(mark[5]) or mark[4] not in (3, 4, 5, 6, 7, 8):
                c.add(f"{at}.marks", "每片写成 [dx, dy, 半径, 转角, 角数 3～8, 颜色, 延迟]")


def loop_notes(action: dict, character: dict, where: str = "动作") -> list[str]:
    """循环接不上的通道。整圈旋转和当时看不见的部件可以不管，所以只提醒，不算格式错误。"""
    notes = []
    for name, channel in (action.get("channels") or {}).items() if action.get("loop") else ():
        if not isinstance(channel, list):
            continue
        fields = character["controls"][name]["fields"]
        gaps = [b - a for a, b in zip(channel[0][1:], channel[-1][1:])]
        if any(abs(gap) > 1e-6 and not (field.get("unit") == "°" and gap % 360 == 0) for gap, field in zip(gaps, fields)):
            notes.append(f"{where}.{name}：最后的数值和第 0 帧不一样，循环时会跳")
    return notes


def png_size(data: bytes) -> Optional[tuple[int, int]]:
    """只看文件头，不解码。"""
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", data[16:24])


def check_folder(folder: Path) -> tuple[list[str], list[str]]:
    """检查磁盘上的一个工程目录，包括贴图尺寸。返回（问题，提醒）。"""
    try:
        character = json.loads((folder / "character.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return [f"character.json 读不出来：{error}"], []
    problems = check_character(character)
    if problems:
        return problems, []
    for part in character["parts"]:
        path = folder / part["texture"]
        size = png_size(path.read_bytes()[:32]) if path.is_file() else None
        if size is None:
            problems.append(f"部件 {part['id']}：找不到贴图 {part['texture']}，或者不是 PNG")
        elif list(size) != part["rect"][2:]:
            problems.append(f"部件 {part['id']}：贴图是 {size[0]}×{size[1]}，rect 写的是 {part['rect'][2]}×{part['rect'][3]}")
    notes: list[str] = []
    actions = sorted((folder / "actions").glob("*.json"))
    if not actions:
        problems.append("actions：至少要有一个动作")
    for path in actions:
        where = f"动作 {path.stem}"
        try:
            action = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as error:
            problems.append(f"{path.name} 读不出来：{error}")
            continue
        found = check_action(action, character, where)
        problems += found
        if not found:
            notes += loop_notes(action, character, where)
    return problems, notes


if __name__ == "__main__":
    found, reminders = check_folder(Path(sys.argv[1]))
    print("\n".join([*found, *(f"提醒　{note}" for note in reminders)] or ["格式正确"]))
    sys.exit(1 if found else 0)
