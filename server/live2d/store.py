"""Live2D 工程的文件：导入工程包、贴图按内容命名存放、清理不再使用的贴图。

目录是 uploads/live2d/{用户}/{工程}/。它不在 USER_SCOPED_ROOTS 里，所以删聊天记录时的清理规则碰不到工程文件；
工程文件只由这里清理。
"""
import hashlib
import io
import json
import os
import re
import shutil
import time
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional

from PIL import Image, UnidentifiedImageError

from server.live2d.schema import ACTION_NAME, MAX_TEXTURE_EDGE, TEXTURE, check_action, check_character
from utils.file_storage import get_file_storage

ROOT = "live2d"
PROJECT_ID = re.compile(r"l2d_[0-9a-f]{24}")
MAX_BUNDLE_BYTES = 80 * 1024 * 1024
MAX_BUNDLE_ENTRIES = 1000
MAX_UNPACKED_BYTES = 240 * 1024 * 1024
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_JSON_BYTES = 5 * 1024 * 1024
MAX_ACTIONS = 40
UNUSED_TEXTURE_AGE = 7 * 24 * 3600


class ProjectError(ValueError):
    """给用户看的问题说明。"""

    def __init__(self, message: str, problems: Iterable[str] = (), status_code: int = 422):
        super().__init__(message)
        self.problems = list(problems)
        self.status_code = status_code


@dataclass
class Bundle:
    character: dict
    actions: list[dict]
    textures: dict[str, bytes]  # 工程包里的路径 → PNG
    source: Optional[bytes] = None
    active: Optional[str] = None
    side: Optional["Bundle"] = None
    default_view: str = "front"
    height: Optional[int] = None


def new_project_id() -> str:
    return f"l2d_{uuid.uuid4().hex[:24]}"


def project_dir(user_id: int, project_id: str) -> Path:
    if not PROJECT_ID.fullmatch(project_id):
        raise ProjectError("工程编号不对", status_code=404)
    return get_file_storage().upload_dir / ROOT / str(int(user_id)) / project_id


def project_url(user_id: int, project_id: str) -> str:
    return f"/uploads/{ROOT}/{int(user_id)}/{project_id}/"


def check_document(document: Any) -> dict:
    """保存前的检查：角色、每个动作、动作编号。"""
    if not isinstance(document, dict):
        raise ProjectError("工程数据不完整")
    character, actions = document.get("character"), document.get("actions")
    problems = check_character(character)
    if not isinstance(actions, list) or not 1 <= len(actions) <= MAX_ACTIONS:
        problems.append(f"动作应该有 1～{MAX_ACTIONS} 个")
    elif not problems:
        names = [action.get("id") if isinstance(action, dict) else None for action in actions]
        if any(not isinstance(name, str) or not ACTION_NAME.fullmatch(name) for name in names) or len(set(names)) != len(names):
            problems.append("动作编号只能用字母、数字、下划线和短横线，而且不能重复")
        for action, name in zip(actions, names):
            problems += check_action(action, character, f"动作 {name}")
    if problems:
        raise ProjectError("工程数据有问题，没有保存", problems)
    active = document.get("active")
    clean = {"character": character, "actions": actions, "active": active if active in [action["id"] for action in actions] else actions[0]["id"]}
    try:
        size = len(json.dumps(clean, ensure_ascii=False, allow_nan=False).encode("utf-8"))
    except (ValueError, UnicodeEncodeError) as error:  # 数据库的 JSON 列存不了 NaN 和残缺字符
        raise ProjectError("工程数据里有存不了的数值或字符") from error
    if size > MAX_JSON_BYTES:
        raise ProjectError("工程数据太大", status_code=413)
    return clean


def decode_png(data: bytes, where: str, edge: int = MAX_TEXTURE_EDGE) -> tuple[bytes, tuple[int, int]]:
    """确认是能用的 PNG。已经是 RGBA 的原样保留，其余转成 RGBA。"""
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise ProjectError(f"{where}：图片为空或超过 {MAX_IMAGE_BYTES // 1024 // 1024}MB", status_code=413)
    try:
        with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
            if max(image.size) > edge:
                raise ProjectError(f"{where}：单边不能超过 {edge} 像素", status_code=413)
            size, plain = image.size, image.mode == "RGBA" and getattr(image, "n_frames", 1) == 1
            image.load()
            if plain:
                return data, size
            output = io.BytesIO()
            image.convert("RGBA").save(output, format="PNG")
            return output.getvalue(), size
    except ProjectError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
        raise ProjectError(f"{where}：不是能用的 PNG 图片") from error


def _write(path: Path, data: bytes) -> None:
    if path.exists():
        path.touch()  # 同样的内容又传了一次，清理的期限从现在重新算
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f".{uuid.uuid4().hex}.part")
    partial.write_bytes(data)
    partial.replace(path)


def store_texture(folder: Path, name: str, data: bytes) -> tuple[str, tuple[int, int]]:
    """存一张贴图，返回（写进部件 texture 字段的路径，尺寸）。"""
    data, size = decode_png(data, name)
    stem = re.sub(r"-[0-9a-f]{10}$", "", re.sub(r"[^A-Za-z0-9_-]", "_", Path(name).stem))[:48] or "part"
    path = f"textures/{stem}-{hashlib.sha256(data).hexdigest()[:10]}.png"
    _write(folder / path, data)
    return path, size


def store_image(folder: Path, stem: str, data: bytes, edge: int) -> str:
    data, _ = decode_png(data, stem, edge)
    name = f"{stem}-{hashlib.sha256(data).hexdigest()[:10]}.png"
    _write(folder / name, data)
    return name


def _read_json(data: bytes, where: str) -> Any:
    if len(data) > MAX_JSON_BYTES:
        raise ProjectError(f"{where} 太大", status_code=413)
    try:
        return json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError) as error:
        raise ProjectError(f"{where} 不是有效的 JSON") from error


def read_bundle(data: bytes) -> Bundle:
    """读工程包。只认 character.json、actions/*.json、textures/*.png、source.png 和 project.json（动作的顺序和当前动作），其余文件忽略；不往磁盘解压。"""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError) as error:
        raise ProjectError("不是有效的 ZIP 工程包", status_code=415) from error
    with archive:
        entries = [info for info in archive.infolist() if not info.is_dir()]
        if len(entries) > MAX_BUNDLE_ENTRIES or sum(info.file_size for info in entries) > MAX_UNPACKED_BYTES:
            raise ProjectError("工程包里的文件太多或太大", status_code=413)
        # 允许整个工程套在一层文件夹里
        roots = [info.filename[:-len("character.json")] for info in entries if re.fullmatch(r"([^/]+/)?character\.json", info.filename)]
        if len(roots) != 1:
            raise ProjectError("工程包里应该正好有一个 character.json")
        files = {info.filename[len(roots[0]):]: info for info in entries if info.filename.startswith(roots[0])}

        def content(name: str, limit: int) -> bytes:
            info = files[name]
            if info.flag_bits & 1:
                raise ProjectError("工程包不能加密")
            try:
                with archive.open(info) as source:
                    data = source.read(limit + 1)
            except (zipfile.BadZipFile, OSError, EOFError, RuntimeError, NotImplementedError) as error:
                raise ProjectError(f"{name} 读不出来，工程包可能已损坏") from error
            if len(data) > limit:
                raise ProjectError(f"{name} 太大", status_code=413)
            return data

        def read_view(prefix: str) -> tuple[Bundle, dict]:
            if prefix + "character.json" not in files:
                raise ProjectError("工程包里缺少侧面的 character.json")
            character = _read_json(content(prefix + "character.json", MAX_JSON_BYTES), "character.json")
            problems = check_character(character)
            if problems:
                raise ProjectError("角色数据有问题，没有导入", problems)
            actions = []
            for path in sorted(files):
                if not path.startswith(prefix):
                    continue
                name = path[len(prefix):]
                if re.fullmatch(r"actions/[A-Za-z0-9_-]{1,60}\.json", name):
                    action = _read_json(content(path, MAX_JSON_BYTES), name)
                    if isinstance(action, dict):
                        actions.append({**action, "id": Path(name).stem, "label": str(action.get("label") or Path(name).stem)[:40]})
            textures = {}
            for path in {part["texture"] for part in character["parts"]}:
                if prefix + path not in files:
                    raise ProjectError(f"工程包里缺少贴图 {path}")
                textures[path] = content(prefix + path, MAX_IMAGE_BYTES)
            source = content(prefix + "source.png", MAX_IMAGE_BYTES) if prefix + "source.png" in files else None
            extra = _read_json(content(prefix + "project.json", MAX_JSON_BYTES), "project.json") if prefix + "project.json" in files else {}
            extra = extra if isinstance(extra, dict) else {}
            order = {name: index for index, name in enumerate(extra.get("actions") or []) if isinstance(name, str)} if isinstance(extra.get("actions"), list) else {}
            actions.sort(key=lambda action: order.get(action["id"], len(order)))
            return Bundle(character, actions, textures, source, extra.get("active") if isinstance(extra.get("active"), str) else None), extra

        main, meta = read_view("")
        if "views" in meta:
            settings = meta["views"]
            if not isinstance(settings, dict) or settings.get("default_view") not in ("front", "side"):
                raise ProjectError("工程包的默认朝向不正确")
            height = settings.get("height")
            if height is not None and (type(height) is not int or not 1 <= height <= 4096):
                raise ProjectError("游戏身高应在 1～4096 像素之间")
            main.side, _ = read_view("views/side/")
            if main.character.get("facing") or not main.side.character.get("facing"):
                raise ProjectError("工程包需要一个正面和一个侧面")
            main.default_view, main.height = settings["default_view"], height
        elif "views/side/character.json" in files:
            raise ProjectError("工程包缺少多朝向设置")
        return main


def unpack(folder: Path, bundle: Bundle) -> tuple[dict, Optional[str]]:
    """把工程包写进工程目录，返回（document，原图文件名）。贴图路径改成按内容命名的新路径。"""
    renamed = {}
    for path, data in bundle.textures.items():
        renamed[path] = store_texture(folder, path, data)
    parts = []
    for part in bundle.character["parts"]:
        path, size = renamed[part["texture"]]
        if list(size) != part["rect"][2:]:
            raise ProjectError(f"部件 {part['id']}：贴图是 {size[0]}×{size[1]}，rect 写的是 {part['rect'][2]}×{part['rect'][3]}")
        parts.append({**part, "texture": path})
    document = check_document({"character": {**bundle.character, "parts": parts}, "actions": bundle.actions, "active": bundle.active})
    return document, store_image(folder, "source", bundle.source, 8192) if bundle.source else None


def textures_of(document: Any) -> set[str]:
    parts = ((document or {}).get("character") or {}).get("parts") or []
    return {part["texture"] for part in parts if isinstance(part.get("texture"), str)}


def require_textures(folder: Path, document: dict) -> None:
    """保存的数据只能引用已经传上来的贴图。"""
    missing = [path for path in sorted(textures_of(document)) if not TEXTURE.fullmatch(path) or not (folder / path).is_file()]
    if missing:
        raise ProjectError("有贴图还没有上传，没有保存", [f"缺少 {path}" for path in missing[:10]])


def sweep_textures(folder: Path, *documents: Any, previous: Any = None, now: Optional[float] = None) -> None:
    """删掉当前版本和最初版本都不用、而且已经一周没用过的贴图。没关的编辑器里还能撤销回近几天的贴图。

    previous 是保存之前的版本：这次刚换下来的贴图改一下时间，期限从换下来算，不是从上传算。
    """
    used = set().union(*(textures_of(document) for document in documents))
    moment = time.time() if now is None else now
    for path in textures_of(previous) - used:
        if TEXTURE.fullmatch(path) and (folder / path).is_file():
            os.utime(folder / path, (moment, moment))
    cutoff = moment - UNUSED_TEXTURE_AGE
    for path in (folder / "textures").glob("*.png"):
        try:
            if f"textures/{path.name}" not in used and path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
        except OSError:
            continue


def copy_files(source: Path, target: Path) -> None:
    shutil.copytree(source, target, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".*", "render"))


def remove_project(folder: Path) -> None:
    shutil.rmtree(folder, ignore_errors=True)
