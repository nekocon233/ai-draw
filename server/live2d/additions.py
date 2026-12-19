"""给做好的角色加一个动作：读制作服务交来的包，把新动作和它需要的新部件并进工程现在的样子。

包是一个 ZIP：action.json（新动作）、additions.json（新加的部件、骨头、滑块、弹簧等，只有新增的）、textures/*.png（新部件的贴图）。
制作服务是照着开始那一刻的工程做的，用户在这期间可能又改过工程，所以只加新的东西，不覆盖已有的。
"""
import copy
import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from server.live2d.store import MAX_BUNDLE_ENTRIES, MAX_IMAGE_BYTES, MAX_JSON_BYTES, MAX_UNPACKED_BYTES, ProjectError, store_texture

ACTION_NAME = re.compile(r"[A-Za-z0-9_-]{1,60}")
LISTS = ("parts", "bones", "responses", "handles")  # 按编号追加的列表；handles 没有编号，整项追加
KINDS = {"parts": "部件", "bones": "骨头", "responses": "联动"}


@dataclass
class Package:
    action: dict
    additions: dict
    textures: dict[str, bytes] = field(default_factory=dict)  # 包里的路径 → PNG


def read_package(data: bytes) -> Package:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError) as error:
        raise ProjectError("不是有效的动作包", status_code=415) from error
    with archive:
        entries = {info.filename: info for info in archive.infolist() if not info.is_dir()}
        if len(entries) > MAX_BUNDLE_ENTRIES or sum(info.file_size for info in entries.values()) > MAX_UNPACKED_BYTES:
            raise ProjectError("动作包里的文件太多或太大", status_code=413)

        def read(name: str, limit: int) -> bytes:
            info = entries.get(name)
            if info is None:
                raise ProjectError(f"动作包里缺少 {name}")
            if info.file_size > limit:
                raise ProjectError(f"{name} 太大", status_code=413)
            with archive.open(info) as source:
                return source.read(limit + 1)

        def load(name: str) -> dict:
            try:
                value = json.loads(read(name, MAX_JSON_BYTES).decode("utf-8"))
            except (UnicodeDecodeError, ValueError, RecursionError) as error:
                raise ProjectError(f"{name} 不是有效的 JSON") from error
            if not isinstance(value, dict):
                raise ProjectError(f"{name} 应该是一个对象")
            return value

        action, additions = load("action.json"), load("additions.json")
        wanted = {part.get("texture") for part in additions.get("parts") or [] if isinstance(part, dict)}
        textures = {path: read(path, MAX_IMAGE_BYTES) for path in wanted if isinstance(path, str)}
    return Package(action, additions, textures)


def store_textures(folder: Path, package: Package) -> dict[str, tuple[str, tuple[int, int]]]:
    """把新贴图写进工程目录（按内容命名），返回 包里的路径 → （工程里的路径，尺寸）。并进工程失败时它们没人用，过几天会被清掉。"""
    return {path: store_texture(folder, path, data) for path, data in package.textures.items()}


def shown_at_rest(binding: Any) -> bool:
    """[通道, 全透明时的值, 全显示时的值] 在通道为 0 时是不是全显示。和引擎的 opacity() 一样算。"""
    if not (isinstance(binding, list) and len(binding) == 3 and isinstance(binding[0], str) and all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in binding[1:]) and binding[1] != binding[2]):
        return False
    return (0 - binding[1]) / (binding[2] - binding[1]) >= 1


def free_action_id(wanted: Any, taken: set[str]) -> str:
    stem = wanted if isinstance(wanted, str) and ACTION_NAME.fullmatch(wanted) else "action"
    stem, name, index = stem[:50], stem[:50], 2
    while name in taken:
        name, index = f"{stem}-{index}", index + 1
    return name


def merge(document: dict, package: Package, stored: dict[str, tuple[str, tuple[int, int]]]) -> tuple[dict, str]:
    """把新动作和新增的东西并进 document，返回（新的 document，动作编号）。结果还要经过 store.check_document 检查。

    - 部件、骨头、联动、把手：编号没被占用的追加在后面；被占用的说明用户在这期间加了同名的，报错。
    - 滑块：新的加上；已有的只放宽范围，其余不动。弹簧：新的链加上。
    - 已有部件唯一能改的是加显隐（patches）：原来没有 opacity，通道是这次新加的滑块，滑块为 0 时全显示，旧动作的画面不变。
    - 滑块面板、部件分组：同一个面板（分组）里追加新的项，没有就新建。
    - 画布范围取两者的并集，新动作有时会伸到原来的画布外面。
    - 动作编号被占用时加 -2、-3。新动作设成当前动作。
    """
    result = copy.deepcopy(document)
    character, add = result["character"], package.additions

    def items(key: str) -> list:
        value = add.get(key) or []
        if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
            raise ProjectError(f"additions.json 的 {key} 应该是对象数组")
        return value

    for key in LISTS:
        mine = character.setdefault(key, [])
        taken = {item.get("id") for item in mine if isinstance(item, dict)}
        for item in items(key):
            if key != "handles" and item.get("id") in taken:
                raise ProjectError(f"工程里已经有编号为 {item.get('id')} 的{KINDS[key]}，新动作要加的和它重名。请重新制作")
            if key == "parts":
                found = stored.get(item.get("texture"))
                if found is None:
                    raise ProjectError(f"新部件 {item.get('id')} 的贴图不在动作包里")
                path, size = found
                if list(size) != list(item.get("rect") or [])[2:]:
                    raise ProjectError(f"新部件 {item.get('id')}：贴图是 {size[0]}×{size[1]}，rect 写的是 {item.get('rect')}")
                item = {**item, "texture": path}
            mine.append(item)
            taken.add(item.get("id"))
        if not mine:
            del character[key]

    controls = character.setdefault("controls", {})
    for name, control in (add.get("controls") or {}).items():
        if not isinstance(control, dict) or not isinstance(control.get("fields"), list):
            raise ProjectError(f"additions.json 的滑块 {name} 格式不对")
        if name not in controls:
            controls[name] = control
            continue
        fields = controls[name].get("fields") or []
        for index, wide in enumerate(control["fields"][:len(fields)]):
            if isinstance(wide, dict):
                for key, pick in (("min", min), ("max", max)):
                    if isinstance(wide.get(key), (int, float)) and isinstance(fields[index].get(key), (int, float)):
                        fields[index][key] = pick(fields[index][key], wide[key])

    chains = add.get("chains") or {}
    if chains:
        physics = character.setdefault("physics", {"hz": 120, "warmup": 2, "chains": {}})
        for name, chain in chains.items():
            if name in physics["chains"]:
                raise ProjectError(f"工程里已经有弹簧 {name}，新动作要加的和它重名。请重新制作")
            physics["chains"][name] = chain

    for key, field_name in (("panels", "fields"), ("groups", "parts")):
        mine = character.setdefault(key, [])
        for item in items(key):
            same = next((old for old in mine if isinstance(old, dict) and old.get("id") == item.get("id")), None)
            if same is None:
                mine.append(item)
            else:
                same[field_name] = [*same.get(field_name, []), *(value for value in item.get(field_name, []) if value not in same.get(field_name, []))]
        if not mine:
            del character[key]

    new_controls = set(add.get("controls") or {}) - set(document["character"].get("controls") or {})
    parts = {part.get("id"): part for part in character.get("parts") or []}
    for patch in items("patches"):
        part, binding = parts.get(patch.get("id")), patch.get("opacity")
        if part is None:
            raise ProjectError(f"要加显隐的部件 {patch.get('id')} 已经不在工程里了，请重新制作")
        if "opacity" in part:
            raise ProjectError(f"部件 {part['id']} 已经有显隐了，新动作不能再改它，请重新制作")
        if not shown_at_rest(binding) or binding[0] not in new_controls:
            raise ProjectError(f"部件 {part['id']} 的新显隐要由这次新加的滑块控制，滑块为 0 时全显示")
        part["opacity"] = binding

    stage = add.get("stage")
    if isinstance(stage, list) and len(stage) == 4 and all(isinstance(value, (int, float)) for value in stage):
        left, top, width, height = character["stage"]
        x0, y0 = min(left, stage[0]), min(top, stage[1])
        character["stage"] = [x0, y0, max(left + width, stage[0] + stage[2]) - x0, max(top + height, stage[1] + stage[3]) - y0]

    action = dict(package.action)
    name = free_action_id(action.get("id"), {item["id"] for item in result["actions"]})
    action["id"] = name
    action["label"] = str(action.get("label") or name)[:40]
    result["actions"].append(action)
    result["active"] = name
    return result, name
