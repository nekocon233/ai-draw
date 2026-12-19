"""给做好的角色加一个动作：照工程现在的样子摆好工作目录，让 AI 排动作；检查、放大挑毛病、交回去改，
最后只把新动作和新加的东西（部件、贴图、滑块、骨头、弹簧）交回去，由 ai-draw 并进工程。

已有的东西不许改：每一轮都和开始时的工程逐项比对，改了就打回去。比对用的原样放在任务目录的 base/，AI 碰不到。
"""
import hashlib
import io
import json
import re
import shutil
import zipfile
from pathlib import Path

from PIL import Image

import agents
import build
import settings
from task import Stopped, Task

USUAL_MINUTES = 30
FIRST_MINUTES, FIX_MINUTES = 12, (8, 6)
FIXED = ("version", "name", "source", "atlas", "volumes", "eyes", "mouth", "expressions")  # 整块都不能动的字段
LISTED = (("parts", "部件"), ("bones", "骨头"), ("responses", "联动"))
POSE_RULES = build.POSE_RULES
ENDINGS = {
    True: "循环动作的最后一帧回到第 0 帧的数值，首尾接得上。",
    False: "最后一拍回到原图姿势附近（所有通道接近 0），游戏会接着播待机；倒下这类停在结束姿势的除外。",
}


# ---------------------------------------------------------------- 比对
def load_base(base: Path) -> tuple[dict, dict[str, dict]]:
    character = json.loads((base / "character.json").read_text(encoding="utf-8"))
    actions = {path.stem: json.loads(path.read_text(encoding="utf-8")) for path in sorted((base / "actions").glob("*.json"))}
    return character, actions


def _by_id(items) -> dict:
    return {item.get("id"): item for item in items or [] if isinstance(item, dict)}


def shown_at_rest(binding) -> bool:
    """[通道, 全透明时的值, 全显示时的值] 在通道为 0 时是不是全显示。和引擎的 opacity() 一样算。"""
    if not (isinstance(binding, list) and len(binding) == 3 and isinstance(binding[0], str) and all(isinstance(value, (int, float)) for value in binding[1:]) and binding[1] != binding[2]):
        return False
    return (0 - binding[1]) / (binding[2] - binding[1]) >= 1


def hidden_by(base: dict, part: dict, now: dict) -> bool:
    """已有部件只多了一个 opacity：以前没有，通道是新加的滑块，滑块为 0 时全显示。这样可以在新动作里把旧部件藏起来，旧动作不受影响。"""
    old = _by_id(base.get("parts")).get(part.get("id"))
    if not old or "opacity" in old or {key: value for key, value in part.items() if key != "opacity"} != old:
        return False
    binding = part.get("opacity")
    return shown_at_rest(binding) and binding[0] not in (base.get("controls") or {}) and binding[0] in (now.get("controls") or {})


def _without_range(control: dict) -> dict:
    return {**control, "fields": [{key: value for key, value in field.items() if key not in ("min", "max")} for field in control.get("fields") or []]}


def changes(base: dict, base_actions: dict[str, dict], out: Path) -> list[str]:
    """已有的东西被改掉的地方，写给 AI 看。没有就是空的。"""
    try:
        now = json.loads((out / "character.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ["out/character.json 读不出来"]
    problems = []
    restore = "照 inputs/base/ 里的原样改回去"
    for key, label in LISTED:
        fresh = _by_id(now.get(key))
        touched = [name for name, item in _by_id(base.get(key)).items() if fresh.get(name) != item and not (key == "parts" and name in fresh and hidden_by(base, fresh[name], now))]
        if touched:
            problems.append(f"已有的{label}被改了或删了：{'、'.join(map(str, touched[:10]))}。新动作只能新加{label}" + ("（已有部件只能加一个由新滑块控制、滑块为 0 时全显示的 opacity）" if key == "parts" else "") + f"，{restore}")
    for key in FIXED:
        if now.get(key) != base.get(key):
            problems.append(f"character.json 的 {key} 被改了，{restore}")
    controls = now.get("controls") or {}
    for name, control in (base.get("controls") or {}).items():
        mine = controls.get(name)
        if mine is None or _without_range(mine) != _without_range(control):
            problems.append(f"已有的滑块 {name} 被改了或删了，只能放宽范围，{restore}")
            continue
        for old, new in zip(control.get("fields") or [], mine.get("fields") or []):
            if new.get("min", 0) > old.get("min", 0) or new.get("max", 0) < old.get("max", 0):
                problems.append(f"滑块 {name} 的范围被收窄了，只能放宽")
                break
    physics, before = now.get("physics") or {}, base.get("physics") or {}
    if before and ({key: value for key, value in physics.items() if key != "chains"} != {key: value for key, value in before.items() if key != "chains"}
                   or any((physics.get("chains") or {}).get(name) != chain for name, chain in (before.get("chains") or {}).items())):
        problems.append(f"已有的弹簧被改了或删了，只能新加弹簧，{restore}")
    for key, field in (("groups", "parts"), ("panels", "fields")):
        fresh = _by_id(now.get(key))
        if any(name not in fresh or fresh[name].get("label") != item.get("label") or any(value not in fresh[name].get(field, []) for value in item.get(field, [])) for name, item in _by_id(base.get(key)).items()):
            problems.append(f"已有的 {key} 少了东西或改了名字，只能往里加，{restore}")
    if any(handle not in (now.get("handles") or []) for handle in base.get("handles") or []):
        problems.append(f"已有的 handles 被改了，{restore}")
    stage, wide = base.get("stage"), now.get("stage")
    if not (isinstance(wide, list) and len(wide) == 4 and wide[0] <= stage[0] and wide[1] <= stage[1] and wide[0] + wide[2] >= stage[0] + stage[2] and wide[1] + wide[3] >= stage[1] + stage[3]):
        problems.append("stage 只能放大，不能缩小")
    for name, action in base_actions.items():
        path = out / f"actions/{name}.json"
        try:
            same = path.is_file() and json.loads(path.read_text(encoding="utf-8")) == action
        except ValueError:
            same = False
        if not same:
            problems.append(f"已有的动作 actions/{name}.json 被改了或删了，{restore}")
    return problems


def additions_of(base: dict, now: dict) -> dict:
    """新加的东西，交给 ai-draw 并进工程。已有滑块放宽了范围的，只交范围。"""
    found: dict = {}
    for key, _ in LISTED:
        taken = set(_by_id(base.get(key)))
        fresh = [item for item in now.get(key) or [] if isinstance(item, dict) and item.get("id") not in taken]
        if fresh:
            found[key] = fresh
    patches = [{"id": part["id"], "opacity": part["opacity"]} for part in now.get("parts") or [] if isinstance(part, dict) and part.get("id") in _by_id(base.get("parts")) and hidden_by(base, part, now)]
    if patches:
        found["patches"] = patches  # 已有部件新加的显隐
    handles = [handle for handle in now.get("handles") or [] if handle not in (base.get("handles") or [])]
    if handles:
        found["handles"] = handles
    controls, old = {}, base.get("controls") or {}
    for name, control in (now.get("controls") or {}).items():
        if name not in old:
            controls[name] = control
        elif control != old[name]:
            controls[name] = {"label": control.get("label"), "fields": [{"min": field.get("min"), "max": field.get("max")} for field in control.get("fields") or []]}
    if controls:
        found["controls"] = controls
    chains = {name: chain for name, chain in ((now.get("physics") or {}).get("chains") or {}).items() if name not in ((base.get("physics") or {}).get("chains") or {})}
    if chains:
        found["chains"] = chains
    for key, field in (("groups", "parts"), ("panels", "fields")):
        before, entries = _by_id(base.get(key)), []
        for item in now.get(key) or []:
            if not isinstance(item, dict):
                continue
            if item.get("id") not in before:
                entries.append(item)
            else:
                extra = [value for value in item.get(field, []) if value not in before[item["id"]].get(field, [])]
                if extra:
                    entries.append({"id": item["id"], "label": item.get("label"), field: extra})
        if entries:
            found[key] = entries
    if now.get("stage") != base.get("stage"):
        found["stage"] = now.get("stage")
    return found


def new_controls(base: dict, out: Path) -> list[str]:
    """新加的、和放宽了范围的滑块，推到头检查只看它们。"""
    try:
        now = json.loads((out / "character.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    old = base.get("controls") or {}
    return [name for name, control in (now.get("controls") or {}).items() if control != old.get(name)]


def package(out: Path, base: dict, name: str, label: str) -> bytes:
    """动作包：action.json、additions.json 和新部件的贴图。"""
    now = json.loads((out / "character.json").read_text(encoding="utf-8"))
    action = {**json.loads((out / f"actions/{name}.json").read_text(encoding="utf-8")), "id": name}
    action["label"] = str(action.get("label") or label)[:40]
    adds = additions_of(base, now)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("action.json", json.dumps(action, ensure_ascii=False))
        archive.writestr("additions.json", json.dumps(adds, ensure_ascii=False))
        for path in sorted({part["texture"] for part in adds.get("parts", [])}):
            archive.write(out / path, path)
    return data.getvalue()


# ---------------------------------------------------------------- 工作目录
def face_box(character: dict) -> str:
    """脸的范围（角色坐标），放大检查用。用转头的体积；没有时取原图中上部。"""
    source = character.get("source") or {}
    width, height = source.get("width") or character["stage"][2], source.get("height") or character["stage"][3]
    volume = next((item for item in (character.get("volumes") or {}).values() if isinstance(item, dict) and item.get("yaw") == "faceX"), None)
    if volume:
        x, y, rx, ry = volume["center"]
        box = (x - rx * 1.45, y - ry * 1.6, x + rx * 1.45, y + ry * 1.5)
    else:
        box = (width / 4, height / 10, width * 3 / 4, height / 2)
    left, top, right, bottom = max(0, box[0]), max(0, box[1]), min(width, box[2]), min(height, box[3])
    return ",".join(str(round(value)) for value in (left, top, right, bottom))


def free_name(wanted: str, taken: set[str]) -> str:
    stem = wanted if re.fullmatch(r"[A-Za-z0-9_-]{1,50}", wanted or "") else "action"
    name, index = stem, 2
    while name in taken:
        name, index = f"{stem}-{index}", index + 1
    return name


def seconds_text(seconds: float) -> str:
    return f"{seconds:g}"


def write_brief(job: dict, character: dict, actions: dict[str, dict], name: str, face: str, poses: list[dict]) -> str:
    plan, options = job["plan"], job["options"]
    loop, seconds = bool(plan.get("loop")), float(plan.get("seconds") or 1.2)
    source = character.get("source") or {}
    asks = {item["id"]: item for key in ("poses", "expressions") for item in plan.get(key) or []}
    warn = lambda info: "" if (info.get("check") or {}).get("ok", True) else f"（检查没过：{info['check'].get('why')}，只当参考）"
    pose_lines = "\n".join(f"- `inputs/{info['id']}.png`：{info['title']}。{asks.get(info['id'], {}).get('ask', '')}{warn(info)}" for info in poses if info["kind"] == "pose")
    face_lines = "\n".join(f"- `inputs/{info['id']}.png`：{info['title']}。{asks.get(info['id'], {}).get('ask', '')}{warn(info)}" for info in poses if info["kind"] == "expression")
    material = []
    if pose_lines:
        material.append(f"### 姿势图\n\n画的是动作最用力的那一刻，手和手臂的样子：\n\n{pose_lines}\n\n{POSE_RULES}")
    if face_lines:
        material.append(f"### 表情图\n\n五官现成的滑块做不出来的表情，照它剪新的眉、眼或嘴，加一个滑块用 `opacity` 换上去：\n\n{face_lines}")
    events = plan.get("events") or []
    wish = (options.get("wish") or "").strip()
    labels = "、".join(f"{action.get('label') or key}（{action.get('frames', 0) / max(1, action.get('fps') or 24):.1f} 秒）" for key, action in actions.items())
    values = {
        "name": character.get("name") or job["name"], "label": plan.get("name") or job["name"], "action": name, "parts": len(character.get("parts") or []),
        "actions": f"{len(actions)} 段动作：{labels}" if actions else "一段待机", "loop": "循环" if loop else "只播一遍，停在最后", "seconds": seconds_text(seconds), "frames": round(seconds * 24),
        "story": "\n".join(f"{index}. **{beat['time']}**：{beat['text']}" for index, beat in enumerate(plan.get("story") or [], 1)) or "1. 照用户的要求演。",
        "events": "要写的事件：" + "、".join(f"第 {event['time']:g} 秒 `{event['name']}`" for event in events) + "（换成帧号写进 `events`）" if events else "这段动作不用事件。",
        "request": wish or (plan.get("name") or job["name"]), "width": source.get("width", "?"), "height": source.get("height", "?"),
        "poses": "\n\n".join(material) or "这次没有姿势图和表情图，用现有的部件和滑块演。", "ending": ENDINGS[loop], "minutes": FIRST_MINUTES, "face": face,
    }
    # 侧面角色（character.json 写了 facing）多一节横版移动的做法
    text = build.for_view((settings.HERE / "brief_action.md").read_text(encoding="utf-8"), "side" if character.get("facing") else "front")
    return re.sub(r"\{(\w+)\}", lambda found: str(values.get(found[1], found[0])), text)


def prepare(task: Task) -> tuple[Path, agents.Run, list[Path], build.Target]:
    """摆好工作目录：out/ 是工程现在的样子，base/ 是比对用的原样。同一份材料做到一半断了就接着用，否则从头来。"""
    job, workdir, base = task.job, task.folder / "build", task.folder / "base"
    extras = [info for info in (job.get("layers") or {}).get("extras") or [] if info.get("file")]
    materials = [job["plan"], extras, job["options"].get("agent"), job["options"].get("wish"), job["project_id"]]
    stamp = hashlib.sha256(json.dumps(materials, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    mark, run, record = workdir / "stamp.txt", agents.Run.load(task.folder / "run.json"), task.folder / "target.json"
    pictures = [workdir / "inputs/ref.png", *(workdir / f"inputs/{info['id']}.png" for info in extras)]
    if mark.is_file() and mark.read_text(encoding="utf-8") == stamp and run.attempts and record.is_file() and (base / "character.json").is_file():
        return workdir, run, pictures, target_of(json.loads(record.read_text(encoding="utf-8")), base)
    for path in (workdir, base, task.folder / "good", task.folder / "agent"):
        shutil.rmtree(path, ignore_errors=True)
    for path in (workdir / "inputs/base/actions", workdir / "work", workdir / "out/actions", workdir / "out/textures", base / "actions"):
        path.mkdir(parents=True)
    shutil.copytree(build.KIT, workdir / "kit", ignore=shutil.ignore_patterns("__pycache__"))
    task.say("正在取工程")
    detail = task.backend.project(job["project_id"])
    character, actions = detail["document"]["character"], {}
    for action in detail["document"]["actions"]:
        actions[action["id"]] = {key: value for key, value in action.items() if key != "id"}
    for folder in (base, workdir / "out", workdir / "inputs/base"):
        (folder / "character.json").write_text(json.dumps(character, ensure_ascii=False, indent=1), encoding="utf-8")
        for key, action in actions.items():
            (folder / f"actions/{key}.json").write_text(json.dumps(action, ensure_ascii=False), encoding="utf-8")
    for path in sorted({part["texture"] for part in character["parts"]}):
        task._save(workdir / "out" / path, task.backend.download(detail["base_url"] + path))
    with Image.open(task.source()) as image:
        image.convert("RGB").save(workdir / "inputs/ref.png")
    for info in extras:
        Image.fromarray(task.picture(info["file"])).convert("RGB").save(workdir / f"inputs/{info['id']}.png")
    name = free_name(job["plan"].get("id") or "action", set(actions))
    face = face_box(character)
    target = {"name": name, "label": job["plan"].get("name") or job["name"], "face": face}
    (workdir / "BRIEF.md").write_text(write_brief(job, character, actions, name, face, extras), encoding="utf-8")
    record.write_text(json.dumps(target, ensure_ascii=False), encoding="utf-8")
    mark.write_text(stamp, encoding="utf-8")
    run = agents.Run(task.folder / "run.json")
    run.save()
    return workdir, run, pictures, target_of(target, base)


def target_of(record: dict, base: Path) -> build.Target:
    character, actions = load_base(base)
    return build.Target(name=record["name"], label=record["label"], guard=lambda out: changes(character, actions, out), controls=lambda out: new_controls(character, out), usual=USUAL_MINUTES, fixes=FIX_MINUTES)


def make(task: Task) -> tuple[Path, agents.Run, build.Keeper]:
    workdir, run, pictures, target = prepare(task)
    run.attempts += 1
    run.save()
    keeper = build.Keeper(task, workdir / "out", target)
    if run.made and not build.problems_of(keeper.out) and not target.problems(keeper.out):
        return keeper.out, run, keeper
    if run.attempts > 4:
        raise agents.AgentError("试了几次都中断了，请重新开始")
    prompt = (workdir / "BRIEF.md").read_text(encoding="utf-8")
    if run.thread:
        prompt = "刚才中断了。先看一眼 work/ 和 out/ 现在的样子，从停下的地方接着做完。" + (f"要做的还是这些：\n\n{run.request}" if run.request else "")
    return build.work(task, run, keeper, prompt, pictures if not run.thread else [], f"AI 正在排「{target.label}」"), run, keeper


# ---------------------------------------------------------------- 流程
def run(task: Task) -> None:
    try:
        out, record, keeper = make(task)
        target, face = keeper.target, json.loads((task.folder / "target.json").read_text(encoding="utf-8"))["face"]
        out, report, left = build.polish(task, record, keeper, out, build.check(task, out, face, target), face)
        task.say("做完了，正在整理", percent=97)
        if not left:
            (task.folder / "flaws.png").unlink(missing_ok=True)
        report.update(images=build.publish(task, task.folder / "flaws.png"), flaws=[flaw.line() for flaw in left])
        report["facts"].append(build.flaw_fact(record, left))
        agent = task.job["options"].get("agent")
        report.update(minutes=round(record.minutes), **({"stalled": round(record.stalled)} if record.stalled >= 1 else {}), credits=round(record.credits, 1), agent=agent, week=round(record.week), window=round(record.window),
                      **({"model": agents.agy_model(task.job["options"])} if agent == "agy" else {"effort": agents.effort_of(task.job["options"])}), summary=record.reply[:4000], **({"cut_short": record.cut_short} if record.cut_short else {}))
        task.say("正在加进工程", percent=99)
        base, _ = load_base(task.folder / "base")
        task.backend.deliver_action(task.id, package(out, base, target.name, target.label), report)
    except Stopped:
        task.backend.release(task.id, error="已停止")
    except (agents.AgentError, RuntimeError) as problem:
        if task.lost:
            raise
        task.backend.release(task.id, error=str(problem)[:600])
    (task.folder / "run.json").unlink(missing_ok=True)
    for name in ("check/frames", "before"):
        shutil.rmtree(task.folder / name, ignore_errors=True)
    build.tidy(task.folder / "build/work")
