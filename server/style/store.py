"""风格迁移的文件：工程目录、按内容命名存图、上传检查、ZIP 解包。

目录是 uploads/style/{用户}/{工程}/，下面分 refs/（样例）、targets/（目标）、cands/（候选）、manual/（手修版）。
它不在 USER_SCOPED_ROOTS 里，删聊天记录时的清理碰不到；删工程时整个目录一起删。
"""
from __future__ import annotations

import hashlib
import io
import re
import shutil
import unicodedata
import uuid
import zipfile
from pathlib import Path, PurePosixPath
from typing import Iterable, Optional

from PIL import Image, ImageOps, UnidentifiedImageError

from utils.file_storage import get_file_storage

ROOT = "style"
PROJECT_ID = re.compile(r"stp_[0-9a-f]{24}")
TARGET_ID = re.compile(r"stt_[0-9a-f]{24}")
CANDIDATE_ID = re.compile(r"stc_[0-9a-f]{24}")
GROUP_ID = re.compile(r"stg_[0-9a-f]{12}")
EXAMPLE_ID = re.compile(r"ste_[0-9a-f]{12}")
FOLDERS = ("refs", "targets", "cands", "manual")

MAX_TARGETS = 600
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_EDGE = 4096
MAX_ZIP_BYTES = 300 * 1024 * 1024  # 解开后的总大小
MAX_ZIP_ENTRIES = 2000
MAX_NAME = 255


class StyleError(ValueError):
    """给用户看的问题说明。"""

    def __init__(self, message: str, status_code: int = 422):
        super().__init__(message)
        self.status_code = status_code


def new_id(kind: str) -> str:
    length = 24 if kind in ("stp", "stt", "stc") else 12
    return f"{kind}_{uuid.uuid4().hex[:length]}"


def project_dir(user_id: int, project_id: str) -> Path:
    if not PROJECT_ID.fullmatch(project_id or ""):
        raise StyleError("工程编号不对", status_code=404)
    return get_file_storage().upload_dir / ROOT / str(int(user_id)) / project_id


def project_url(user_id: int, project_id: str) -> str:
    return f"/uploads/{ROOT}/{int(user_id)}/{project_id}/"


def save(folder: Path, sub: str, stem: str, data: bytes) -> str:
    """存一张 PNG，文件名带内容编码；同样的内容只存一份。返回相对工程目录的路径。"""
    if sub not in FOLDERS or not re.fullmatch(r"[a-z0-9_-]{1,40}", stem):
        raise StyleError("文件名不对")
    path = folder / sub / f"{stem}-{hashlib.sha256(data).hexdigest()[:12]}.png"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(f".{uuid.uuid4().hex}.part")
        partial.write_bytes(data)
        partial.replace(path)
    return path.relative_to(folder).as_posix()


def remove(folder: Path, paths: Iterable[Optional[str]]) -> None:
    """删掉不再用的文件；路径不在工程目录里的一律不碰。"""
    root = folder.resolve()
    for relative in paths:
        if not relative:
            continue
        path = (folder / relative).resolve()
        if root in path.parents and path.is_file():
            path.unlink(missing_ok=True)


def delete_project_files(user_id: int, project_id: str) -> None:
    shutil.rmtree(project_dir(user_id, project_id), ignore_errors=True)


def open_image(data: bytes, where: str, formats: tuple[str, ...] = ("PNG",)) -> Image.Image:
    """确认是能用的图片：不超过 20MB、单边不超过 4096，转成 RGBA。"""
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise StyleError(f"{where}：图片为空或超过 {MAX_IMAGE_BYTES // 1024 // 1024}MB", status_code=413)
    kinds = "、".join("JPG" if kind == "JPEG" else kind for kind in formats)
    try:
        with Image.open(io.BytesIO(data), formats=list(formats)) as opened:
            if max(opened.size) > MAX_EDGE:
                raise StyleError(f"{where}：单边不能超过 {MAX_EDGE} 像素", status_code=413)
            if getattr(opened, "n_frames", 1) > 1:
                opened.seek(0)
            image = ImageOps.exif_transpose(opened).convert("RGBA")
            image.load()
            return image
    except StyleError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
        raise StyleError(f"{where}：不是能用的 {kinds} 图片") from error


def safe_name(name: str) -> str:
    """上传时的相对路径：统一成 / 分隔，去掉盘符和开头的斜杠，不许有 ..，必须是 .png。"""
    text = unicodedata.normalize("NFC", (name or "").replace("\\", "/"))
    text = "".join(char for char in text if unicodedata.category(char)[0] != "C")
    text = re.sub(r"^[A-Za-z]:", "", text)
    parts = [part.strip() for part in text.split("/") if part.strip() not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise StyleError(f"文件名不对：{name}")
    clean = "/".join(parts)
    if not clean.lower().endswith(".png"):
        raise StyleError(f"{clean}：目标只收 PNG")
    if len(clean) > MAX_NAME:
        raise StyleError(f"{clean[:40]}…：文件名太长")
    return clean


def _zip_name(info: zipfile.ZipInfo) -> str:
    """Windows 压缩的包没有 UTF-8 标记，中文文件名按 GBK 解。"""
    if info.flag_bits & 0x800:
        return info.filename
    raw = info.filename.encode("cp437", errors="replace")
    for encoding in ("utf-8", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return info.filename


def unzip_pngs(data: bytes, prefix: str = "") -> list[tuple[str, bytes]]:
    """从 ZIP 里取出全部 PNG（含子文件夹），跳过 __MACOSX 和隐藏文件。返回（相对路径，内容）。"""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as error:
        raise StyleError("不是能用的 ZIP 文件") from error
    entries = [info for info in archive.infolist() if not info.is_dir()]
    if len(entries) > MAX_ZIP_ENTRIES:
        raise StyleError(f"ZIP 里的文件超过 {MAX_ZIP_ENTRIES} 个", status_code=413)
    total, found = 0, []
    for info in entries:
        name = _zip_name(info)
        parts = PurePosixPath(name.replace("\\", "/")).parts
        if any(part == ".." for part in parts) or name.startswith(("/", "\\")):
            raise StyleError(f"ZIP 里有不安全的路径：{name}")
        if "__MACOSX" in parts or any(part.startswith(".") for part in parts) or not name.lower().endswith(".png"):
            continue
        if info.file_size > MAX_IMAGE_BYTES:
            raise StyleError(f"{name}：图片超过 {MAX_IMAGE_BYTES // 1024 // 1024}MB", status_code=413)
        total += info.file_size
        if total > MAX_ZIP_BYTES:
            raise StyleError(f"ZIP 解开后超过 {MAX_ZIP_BYTES // 1024 // 1024}MB", status_code=413)
        found.append((safe_name(f"{prefix}/{name}" if prefix else name), archive.read(info)))
    if not found:
        raise StyleError("ZIP 里没有 PNG")
    return found
