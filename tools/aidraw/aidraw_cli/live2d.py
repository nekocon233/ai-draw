"""Live2D Studio 的角色交付到 Phaser 游戏。

`aidraw live2d export <工程> --to <游戏目录> --key <名字>`：
- 下载工程数据和部件贴图，拼成一张图集，写出 public/<目录>/<key>/<key>.json、<key>.png 和缩略图 <key>.thumb.png；
- 把运行时（tools/live2d_runtime/live2d.ts）和播放引擎拷进游戏的 src/vendor/live2d/；
- 在 asset pack 里登记 {"type": "live2d"}，在 art/spec.json 里记下来源和状态，可选写任务日志。
"""
import hashlib
import io
import json
import math
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from . import jobs
from .errors import CliError, EXIT_OK, EXIT_USAGE

FORMAT = "ai-draw-live2d"
VERSION = 1
REPO = Path(__file__).resolve().parents[3]
ENGINE_DIR = REPO / "frontend/src/features/live2d"
RUNTIME_DIR = REPO / "tools/live2d_runtime"
SKILL_SCRIPTS = REPO / "skills/aidraw/scripts"
KEY = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
PROJECT_ID = re.compile(r"l2d_[0-9a-f]{24}")
ATLAS_LIMIT = 8192
PADDING = 2
THUMB_EDGE = 256


# ---------------------------------------------------------------- 图集

def pack_atlas(sizes: dict[str, tuple[int, int]], limit: int = ATLAS_LIMIT) -> tuple[tuple[int, int], dict[str, list[int]]]:
    """按高度从高到低一行一行摆（贴图之间留 PADDING）。试几种宽度，取面积最小、单边不超过 limit 的。"""
    if not sizes:
        return (1, 1), {}
    order = sorted(sizes, key=lambda path: (-sizes[path][1], -sizes[path][0], path))
    widest = max(w for w, _ in sizes.values()) + PADDING
    best = None
    for width in sorted({max(widest, 1 << n) for n in range(8, 14)}):
        if width > limit:
            continue
        frames, x, y, row = {}, 0, 0, 0
        for path in order:
            w, h = sizes[path]
            if x and x + w > width:
                x, y, row = 0, y + row + PADDING, 0
            frames[path] = [x, y, w, h]
            x, row = x + w + PADDING, max(row, h)
        height = y + row
        if height <= limit and (best is None or width * height < best[0][0] * best[0][1]):
            best = ((width, height), frames)
    if best is None:
        raise CliError(f"贴图太多，图集单边超过 {limit} 像素", EXIT_USAGE)
    return best


def default_action(document: dict, actions: dict) -> str:
    """游戏里不指定动作时播哪个：idle；没有就是第一个循环的动作；都不循环时才用工程当前的动作。
    工程的当前动作是编辑器的状态，AI 加了新动作以后会切到新动作上，不能拿来当游戏的默认。"""
    if "idle" in actions:
        return "idle"
    looping = next((name for name, action in actions.items() if action.get("loop") is not False), None)
    return looping or (document.get("active") if document.get("active") in actions else next(iter(actions)))


def ground_y(character: dict, textures: dict[str, Image.Image], fallback: float) -> float:
    """侧面角色用鞋底对齐地面。只看腿的 IK 目标骨头，忽略透明边和原图的下留白。"""
    if not character.get("facing"):
        return fallback
    feet = {bone["end"] for bone in character.get("bones", []) if bone.get("kind") == "ik"
            and bone.get("parent") == "hip" and bone.get("end") and bone["to"][1] > bone["at"][1]}
    soles = []
    for part in character["parts"]:
        bind = part.get("bind")
        if not isinstance(bind, str) or bind not in feet or part.get("hidden") or not part.get("alpha", 1):
            continue
        alpha = textures[part["texture"]].convert("RGBA").getchannel("A")
        box = alpha.point(lambda a: 255 if a > 128 else 0).getbbox()
        if box:
            soles.append(part["rect"][1] + box[3])
    return max(soles, default=fallback)


def _standing_bounds(character: dict, textures: dict[str, Image.Image]) -> tuple[float, float, float]:
    """用静止时可见的部件估计头顶、鞋底和两脚的水平中心。不受原图留白和动作替换件影响。"""
    bounds = []
    for part in character["parts"]:
        opacity = part.get("opacity")
        if part.get("hidden") or not part.get("alpha", 1) or (opacity and -opacity[1] / (opacity[2] - opacity[1]) <= 0):
            continue
        alpha = textures[part["texture"]].convert("RGBA").getchannel("A")
        box = alpha.point(lambda a: 255 if a > 128 else 0).getbbox()
        if not box:
            continue
        x, y, w, h = part["rect"]
        adjust = part.get("adjust") or []
        dx, dy, angle, sx, sy = [*adjust, *[0, 0, 0, 1, 1][len(adjust):]]
        cos, sin = math.cos(math.radians(angle)), math.sin(math.radians(angle))
        corners = [((u - w / 2) * sx, (v - h / 2) * sy) for u in box[::2] for v in box[1::2]]
        xs = [x + w / 2 + dx + u * cos - v * sin for u, v in corners]
        ys = [y + h / 2 + dy + u * sin + v * cos for u, v in corners]
        bounds.append((min(xs), min(ys), max(xs), max(ys)))
    if not bounds:
        raise CliError("没有可见部件，无法对齐两个朝向", EXIT_USAGE)
    head, floor = min(box[1] for box in bounds), max(box[3] for box in bounds)
    if floor <= head:
        raise CliError("角色身高为零，请检查部件缩放", EXIT_USAGE)
    # 远侧鞋在原画上可能比近侧高一点，把底部 5% 内的部件一起考虑。
    feet = [box for box in bounds if box[3] >= floor - (floor - head) * .05]
    return head, floor, round((min(b[0] for b in feet) + max(b[2] for b in feet)) / 2)


def _view_data(project: dict, textures: dict[str, Image.Image], *, paired: bool) -> dict:
    document = project["document"]
    character = document["character"]
    actions = {action["id"]: action for action in document["actions"]}
    if not actions:
        raise CliError("工程里没有动作", EXIT_USAGE)
    missing = sorted({part["texture"] for part in character["parts"]} - set(textures))
    if missing:
        raise CliError(f"缺少贴图：{'、'.join(missing[:5])}", EXIT_USAGE)
    left, top, width, height = character["stage"]
    source = character.get("source") or {"width": width + left, "height": height + top}
    if paired:
        head, floor, center = _standing_bounds(character, textures)
        # 只向较窄的一边补透明边，保证左右翻转都绕着同一落脚点，不裁切动作范围。
        half = math.ceil(max(center - left, left + width - center))
        left, width = center - half, half * 2
        character = {**character, "stage": [left, top, width, height]}
    else:
        center = source["width"] / 2
        floor = ground_y(character, textures, source["height"])
    return {
        "character": character, "actions": actions, "default": default_action(document, actions),
        "anchor": [round((center - left) / width, 4), round((floor - top) / height, 4)],
        **({"standingHeight": floor - head} if paired else {}),
    }


def build_bundle(project: dict, textures: dict[str, Image.Image], thumbnail: Image.Image | None, exported_at: str,
                 alternate: dict | None = None) -> tuple[dict, Image.Image, Image.Image]:
    """单朝向沿用旧格式。多朝向共用一张图集，顶层仍可单独播放默认朝向。"""
    primary = _view_data(project, textures, paired=alternate is not None)
    source = {"project": project["project_id"], "revision": project.get("revision"), "exported_at": exported_at}
    if alternate is not None:
        other = _view_data(alternate, textures, paired=True)
        settings = project["views"]
        front, side = (primary, other) if project["view"] == "front" else (other, primary)
        height = settings["height"] or front["standingHeight"]
        for view in (front, side):
            view["viewScale"] = height / view["standingHeight"]
            if max(view["character"]["stage"][2:]) * view["viewScale"] > ATLAS_LIMIT:
                raise CliError("按游戏身高缩放后画布太大，请在朝向设置里降低身高", EXIT_USAGE)
        primary, other = (side, front) if settings["default_view"] == "side" else (front, side)
        primary["alternate"] = other
        revisions = {item["view"]: item["revision"] for item in (project, alternate)}
        source.update(project=settings["front"], revision=revisions["front"], revisions=revisions)
    size, frames = pack_atlas({path: image.size for path, image in textures.items()})
    atlas = Image.new("RGBA", size, (0, 0, 0, 0))
    for path, (x, y, _, _) in frames.items():
        atlas.paste(textures[path].convert("RGBA"), (x, y))
    data = {
        "format": FORMAT, "version": VERSION, "name": project["name"], **primary,
        "atlas": {"frames": frames}, "source": source,
    }
    thumb = (thumbnail or atlas).convert("RGBA")
    thumb.thumbnail((THUMB_EDGE, THUMB_EDGE), Image.LANCZOS)
    return data, atlas, thumb


# ---------------------------------------------------------------- 写进游戏

def png_bytes(image: Image.Image) -> bytes:
    data = io.BytesIO()
    image.save(data, format="PNG", optimize=True)
    return data.getvalue()


def write_if_changed(path: Path, data: bytes) -> bool:
    """内容一样就不动（不惊动开发服务器的文件监视）；不一样就先写临时文件再换过去。"""
    if path.exists() and path.read_bytes() == data:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f".{path.name}.part")
    partial.write_bytes(data)
    partial.replace(path)
    return True


def runtime_files() -> dict[str, bytes]:
    """拷进游戏的运行时：引擎、类型、运行时，以及记版本的 VERSION.json。"""
    engine = (ENGINE_DIR / "engine/engine.js").read_bytes()
    declarations = (ENGINE_DIR / "engine/engine.d.ts").read_text(encoding="utf-8").replace("from '../types'", "from './types'")
    runtime = (RUNTIME_DIR / "live2d.ts").read_bytes()
    version = re.search(rb"LIVE2D_RUNTIME_VERSION = (\d+)", runtime)
    files = {
        "engine.js": engine,
        "engine.d.ts": declarations.encode("utf-8"),
        "types.ts": (ENGINE_DIR / "types.ts").read_bytes(),
        "live2d.ts": runtime,
    }
    record = {
        "runtime": int(version[1]) if version else None,
        "engine_sha256": hashlib.sha256(engine).hexdigest()[:16],
        "note": "由 aidraw live2d export 生成，不要手改；要改去 ai-draw 仓库的 tools/live2d_runtime，再导出一次。",
    }
    files["VERSION.json"] = (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return files


def asset_pack_module():
    """skills/aidraw/scripts/asset_pack.py：asset pack 和 art/spec.json 的读写都用它，规则只有一份。"""
    if str(SKILL_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SKILL_SCRIPTS))
    import asset_pack  # noqa: E402
    return asset_pack


def register(pack: Path, key: str, url: str, section: str) -> dict:
    asset_pack = asset_pack_module()
    return asset_pack.cmd_register(SimpleNamespace(pack=str(pack), key=key, url=url, type="live2d", section=section,
                                                   frame_width=None, frame_height=None, end_frame=None, atlas_url=None))


def update_spec(spec_path: Path, key: str, entry: dict) -> dict:
    """art/spec.json 里这个角色的记录：保留已有的说明，写入来源，状态回到 generated（用户验收后再改 final）。"""
    asset_pack = asset_pack_module()
    spec = asset_pack.read_json(spec_path) if spec_path.exists() else {"version": 1, "assets": {}}
    old = spec.setdefault("assets", {}).get(key) or {}
    spec["assets"][key] = {**old, **entry, "notes": old.get("notes", ""), "updated_at": datetime.now().astimezone().isoformat(timespec="seconds")}
    asset_pack.write_json(spec_path, spec, 2)
    return spec["assets"][key]


# ---------------------------------------------------------------- 命令

def find_project(client, wanted: str) -> dict:
    if not PROJECT_ID.fullmatch(wanted):
        projects = client.json("GET", "/api/live2d/projects")["projects"]
        named = [project for project in projects if project["name"] == wanted]
        if len(named) != 1:
            raise CliError(f"没有叫“{wanted}”的工程" if not named else f"有 {len(named)} 个工程叫“{wanted}”，请用工程编号", EXIT_USAGE)
        wanted = named[0]["project_id"]
    return client.json("GET", f"/api/live2d/projects/{wanted}")


def fetch_images(client, urls: dict[str, str]) -> dict[str, Image.Image]:
    def one(item):
        name, url = item
        response = client.request("GET", url, auth=False, timeout=120)
        image = Image.open(io.BytesIO(response.content))
        image.load()
        return name, image
    with ThreadPoolExecutor(max_workers=8) as pool:
        return dict(pool.map(one, urls.items()))


def run_live2d_list(args, config, client):
    projects = client.json("GET", "/api/live2d/projects")["projects"]
    return {"ok": True, "projects": [{key: project.get(key) for key in ("project_id", "name", "revision", "part_count", "updated_at", "view", "views")} for project in projects]}, EXIT_OK


def export_inputs(client, project: dict) -> tuple[dict, dict | None, dict[str, str]]:
    """同名部件在两边的贴图可以完全不同。只改交付副本中的引用，不修改原始工程。"""
    settings = project.get("views")
    if not settings:
        paths = {part["texture"] for part in project["document"]["character"]["parts"]}
        return project, None, {path: project["base_url"] + path for path in sorted(paths)}
    urls = {}

    def prepare(view: str) -> dict:
        key = settings[view]
        if not PROJECT_ID.fullmatch(key):
            raise CliError("朝向的工程编号不正确", EXIT_USAGE)
        item = project if key == project["project_id"] else find_project(client, key)
        if item.get("views") != settings or item.get("view") != view:
            raise CliError("朝向设置已变化，请重新导出", EXIT_USAGE)
        doc = item["document"]
        parts = []
        for part in doc["character"]["parts"]:
            path = f"{view}/{part['texture']}"
            urls[path] = item["base_url"] + part["texture"]
            parts.append({**part, "texture": path})
        return {**item, "document": {**doc, "character": {**doc["character"], "parts": parts}}}

    return prepare("front"), prepare("side"), urls


def run_live2d_export(args, config, client):
    game = Path(args.to).resolve()
    if not KEY.fullmatch(args.key):
        raise CliError("--key 只能用字母开头，后面是字母、数字、下划线或减号，最长 64 个字符", EXIT_USAGE)
    if not (game / "package.json").is_file():
        raise CliError(f"{game} 不是游戏项目目录（没有 package.json）", EXIT_USAGE)
    public = game / "public"
    pack = game / (args.pack or "public/assets/asset-pack.json")
    if not pack.is_file():
        raise CliError(f"找不到 asset pack：{pack}（可以用 --pack 指定）", EXIT_USAGE)
    project, alternate, urls = export_inputs(client, find_project(client, args.project))
    textures = fetch_images(client, urls)
    cover = alternate if alternate and project["views"]["default_view"] == "side" else project
    thumb_url = cover.get("thumbnail") or cover.get("source_image")
    thumbnail = fetch_images(client, {"thumb": thumb_url})["thumb"] if thumb_url else None
    exported_at = datetime.now().astimezone().isoformat(timespec="seconds")
    data, atlas, thumb = build_bundle(project, textures, thumbnail, exported_at, alternate)

    folder = public / args.dir / args.key
    written = {
        f"{args.key}.json": write_if_changed(folder / f"{args.key}.json", json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")),
        f"{args.key}.png": write_if_changed(folder / f"{args.key}.png", png_bytes(atlas)),
        f"{args.key}.thumb.png": write_if_changed(folder / f"{args.key}.thumb.png", png_bytes(thumb)),
    }
    url = f"{args.dir}/{args.key}/{args.key}.json"
    runtime = {}
    if not args.no_runtime:
        vendor = game / args.vendor
        runtime = {name: write_if_changed(vendor / name, content) for name, content in runtime_files().items()}
    registered = register(pack, args.key, url, args.section)
    stage = data["character"]["stage"]
    scale = data.get("viewScale", 1)
    revisions = {"revisions": data["source"]["revisions"]} if alternate else {}
    link = f"{config['public_url']}/?live2d={project['project_id']}"
    spec_entry = None
    spec_path = game / args.spec
    if spec_path.exists() or args.spec != "art/spec.json":
        spec_entry = update_spec(spec_path, args.key, {
            "path": str((folder / f"{args.key}.json").relative_to(game)), "kind": "live2d", "status": "generated", "ai": True,
            "size": {"w": round(stage[2] * scale), "h": round(stage[3] * scale)}, "origin": data["anchor"],
            "source": {"live2d_project": project["project_id"], "revision": project.get("revision"), "url": link, **revisions,
                       "sha256": hashlib.sha256((folder / f"{args.key}.json").read_bytes()).hexdigest()},
        })
    jobs.append(args.job, "deliver", kind="live2d", key=args.key, project=project["project_id"], revision=project.get("revision"),
                files=[str((folder / name).relative_to(game)) for name in written], step=args.step, **revisions)
    return {
        "ok": True, "key": args.key, "name": project["name"], "project": project["project_id"], "revision": project.get("revision"),
        "url": url, "folder": str(folder), "written": written, "runtime": runtime, "asset_pack": registered, "spec": spec_entry,
        "atlas": {"width": atlas.width, "height": atlas.height, "parts": len(data["atlas"]["frames"])},
        "actions": {action_id: action.get("label", action_id) for action_id, action in data["actions"].items()},
        "expressions": sorted((data["character"].get("expressions") or {})),
        "default": data["default"], "anchor": data["anchor"], "link": link,
        **({"views": {("side" if view["character"].get("facing") else "front"): {
            "actions": list(view["actions"]), "expressions": list(view["character"].get("expressions") or {}),
            "height": view["standingHeight"] * view["viewScale"], "anchor": view["anchor"],
        } for view in (data, data["alternate"])}, **revisions} if alternate else {}),
        "usage": f'import "./vendor/live2d/live2d";  …  this.add.live2d(x, y, "{args.key}")',
    }, EXIT_OK


def add_live2d_commands(commands, add) -> None:
    live2d = commands.add_parser("live2d", help="Live2D Studio 的角色").add_subparsers(dest="action", required=True)
    add(live2d, "list", run_live2d_list, "列出自己的 Live2D 工程")
    export = add(live2d, "export", run_live2d_export, "把 Live2D 工程交付到 Phaser 游戏（数据、图集、运行时、asset pack、art/spec.json）")
    export.add_argument("project", help="工程编号（l2d_…）或工程名")
    export.add_argument("--to", required=True, help="游戏项目目录（有 package.json 和 public/）")
    export.add_argument("--key", required=True, help="游戏里用的名字，例如 heroine")
    export.add_argument("--dir", default="assets/live2d", help="放在 public/ 下的哪个目录（默认 assets/live2d）")
    export.add_argument("--pack", help="asset pack，相对游戏目录（默认 public/assets/asset-pack.json）")
    export.add_argument("--section", default="live2d", help="登记到 asset pack 的哪一节")
    export.add_argument("--vendor", default="src/vendor/live2d", help="运行时拷到哪里，相对游戏目录")
    export.add_argument("--no-runtime", action="store_true", help="不拷运行时")
    export.add_argument("--spec", default="art/spec.json", help="美术规格，相对游戏目录；默认的文件不存在时不新建")
    export.add_argument("--job", help="把交付记录追加到这个 JSONL 任务日志")
    export.add_argument("--step", help="任务日志里的步骤名")
