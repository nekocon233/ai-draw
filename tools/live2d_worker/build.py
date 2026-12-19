"""制作：把图层交给 AI，剪件、绑骨架、调弹簧、排待机；做完放大挑毛病，交回去改，检查过后交成工程。"""
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Optional

import numpy as np
from PIL import Image

import agents
import critic
import images
import settings
from split import EXTRAS
from task import Stopped, Task

sys.path.insert(0, str(settings.SCHEMA.parent))
import schema  # noqa: E402

KIT = settings.DATA / "kit"  # 验收用这一份，AI 碰不到；给 AI 用的是它的副本
USUAL_MINUTES = 55
FIRST_MINUTES, FIX_MINUTES = 25, (12, 8)  # 第一次交之前做多久；照单子改，每一轮多久
ROUNDS = 3
POSE_RULES = """**手照姿势图剪，不要自己编，也不要把原来的手转过去凑。** 抬起来的手、袖口和前臂直接从姿势图里剪，手指之间的墨线一起带上，另成一套，放在该挡住的东西前面。姿势图和原图逐像素对齐，所以给这一套单独的骨头、以姿势图里的位置为转角 0，动作做到头时就正好在该在的地方。去的路上用原来的手臂，在手动得最快的那一帧换成这一套，回来时再换回去。手臂抬起后露出来的衣服侧面和头发，也照姿势图补。"""
PICTURES = ("compare", "spots", "lines", "sheet", "face", "turn")  # 没查出具体位置时没有 spots


@dataclass
class Target:
    """这次要做出来的是哪段动作。做整个角色时是待机（默认值）；给做好的角色加动作时，name 是新动作的编号，
    guard 查有没有改到已有的东西，controls 列出新加的滑块（推到头只查它们）。"""
    name: str = "idle"
    label: str = "待机"
    guard: Optional[Callable[[Path], list[str]]] = None
    controls: Optional[Callable[[Path], list[str]]] = None
    usual: float = USUAL_MINUTES  # 一般做多久，算进度用
    fixes: tuple = FIX_MINUTES

    @property
    def whole(self) -> bool:
        return self.guard is None

    def problems(self, out: Path) -> list[str]:
        if not (out / f"actions/{self.name}.json").is_file():
            return [f"还没有 actions/{self.name}.json"]
        return self.guard(out) if self.guard else []


WHOLE = Target()
NOTES = {".py", ".js", ".cjs", ".mjs", ".sh", ".json", ".txt", ".md"}


def install_kit() -> None:
    """引擎、格式说明和检查规则只有仓库里那一份，这里和工具脚本拼成一个文件夹。"""
    shutil.rmtree(KIT, ignore_errors=True)
    shutil.copytree(settings.HERE / "kit", KIT, ignore=shutil.ignore_patterns("__pycache__"))
    for source, name in ((settings.ENGINE, "engine.js"), (settings.FORMAT, "FORMAT.md"), (settings.SCHEMA, "schema.py")):
        shutil.copyfile(source, KIT / name)


# ---------------------------------------------------------------- 任务书
def view_of(job: dict) -> str:
    """side：横版游戏用的正侧面角色（朝右），之后加走、跑、跳；其余是正面或四分之三侧面。"""
    return "side" if (job.get("options") or {}).get("view") == "side" else "front"


def for_view(text: str, view: str) -> str:
    """任务书里 <!--front-->…<!--/front--> 和 <!--side-->…<!--/side--> 只留这个角色用得上的那一种。"""
    drop = "front" if view == "side" else "side"
    text = re.sub(rf"<!--{drop}-->.*?<!--/{drop}-->\n?", "", text, flags=re.S)
    return re.sub(rf"<!--/?{'side' if view == 'side' else 'front'}-->\n?", "", text)


def seconds_of(plan: dict) -> int:
    """按最后一拍写到第几秒定时长。"""
    numbers = [float(value) for beat in plan["story"][-1:] for value in re.findall(r"\d+(?:\.\d+)?", beat["time"])]
    return round(min(16, max(6, max(numbers)))) if numbers else 10


def face_box(layers: list[tuple[dict, np.ndarray]], size: tuple[int, int]) -> str:
    """脸的范围，给放大检查用。没有脸底时取画面中上部。"""
    width, height = size
    solid = next((picture[..., 3] > 60 for info, picture in layers if info.get("face")), None)
    if solid is None or not solid.any():
        return f"{width // 4},{height // 10},{width * 3 // 4},{height // 2}"
    ys, xs = np.nonzero(solid)
    margin_x, margin_y = (xs.max() - xs.min()) * .12, (ys.max() - ys.min()) * .12
    return ",".join(str(round(value)) for value in (max(0, xs.min() - margin_x), max(0, ys.min() - margin_y), min(width, xs.max() + margin_x), min(height, ys.max() + margin_y)))


def write_brief(job: dict, layers: list[tuple[dict, np.ndarray]], names: dict[str, str], size: tuple[int, int]) -> str:
    plan, seconds = job["plan"], seconds_of(job["plan"])
    asks = {item["id"]: item["ask"] for key in EXTRAS for item in plan.get(key) or []}
    extras = [info for info in job["layers"].get("extras") or [] if info.get("file")]
    poses = [info for info in extras if info["kind"] == "pose"]
    warn = lambda info: "" if info["check"]["ok"] else f"（检查没过：{info['check']['why']}，只当参考）"
    listed = lambda infos: "\n".join(f"- `{info['id']}.png`：{info['title']}。{asks.get(info['id'], '')}{warn(info)}" for info in infos)
    wish = (job["options"].get("wish") or "").strip()
    values = {
        "name": job["name"], "width": size[0], "height": size[1], "seconds": seconds, "frames": seconds * 24, "example": settings.EXAMPLE, "minutes": FIRST_MINUTES, "face": face_box(layers, size),
        "character": "\n".join(f"- {text}" for text in plan["character"]) or "- 看原图。",
        "layers": "\n".join(f"- `layers/{names[info['name']]}`：{info['label']}{'，' + info['note'] if info.get('note') else ''}{warn(info)}" for info, _ in layers),
        "extras": listed([info for info in extras if info not in poses]) or "- 这次没有，被挡住的地方照图层补。",
        "poses": f"动作姿势图，画的是动作做到头的那一刻，手和手臂的样子：\n\n{listed(poses)}\n\n{POSE_RULES}" if poses else "",
        "parts": "\n".join(f"- {text}" for text in plan["parts"]) or "- 按画面上看得见的部位分。",
        "story": "\n".join(f"{index}. **{beat['time']}**：{beat['text']}" for index, beat in enumerate(plan["story"], 1)) or "1. 安静站着：呼吸、眨眼，头发和衣服轻轻飘，中间加一个符合性格的小动作。",
        "wish": f"用户特别交代，和上面不一致时以这句为准：{wish}" if wish else "",
        "view": " --view side" if view_of(job) == "side" else "",
    }
    text = for_view((settings.HERE / "brief.md").read_text(encoding="utf-8"), view_of(job))
    return re.sub(r"\{(\w+)\}", lambda found: str(values.get(found[1], found[0])), text)


def prepare(task: Task) -> tuple[Path, agents.Run, list[Path]]:
    """摆好工作目录。同一份材料做到一半断了就接着用，否则从头来。"""
    job, workdir = task.job, task.folder / "build"
    # 只算真正用到的材料：制作途中上传的预览图也记在 layers 里，不能因为它变了就从头来
    plan = {key: value for key, value in job["plan"].items() if key != "poses" or value}  # 以前的清单没有姿势图，读出来是空的，不算变了
    materials = [plan, job["layers"]["layers"], job["layers"].get("extras"), job["options"].get("agent"), job["options"].get("wish"), *([job["options"]["model"]] if job["options"].get("model") else [])]
    if view_of(job) == "side":  # 正面任务的旧指纹不能变，否则已做好的工程无法接着改
        materials.append({"view": "side"})
    stamp = hashlib.sha256(json.dumps(materials, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    mark, run = workdir / "stamp.txt", agents.Run.load(task.folder / "run.json")
    pictures = [workdir / "inputs/ref.png", workdir / "inputs/layers/sheet.png"]
    same = mark.is_file() and mark.read_text(encoding="utf-8") == stamp
    revise = job["options"].get("revise")
    if revise:
        if not same:
            raise agents.AgentError("清单或图层改过，或者任务目录已经清理，接不上原来的对话。要改的话请重新制作")
        if run.revise != revise["id"]:
            run = continued(task, revise)
    if same and run.attempts:
        return workdir, run, pictures
    shutil.rmtree(workdir, ignore_errors=True)
    for path in ("good", "agent"):
        shutil.rmtree(task.folder / path, ignore_errors=True)
    for path in ("inputs/layers", "work", "out/actions", "out/textures"):
        (workdir / path).mkdir(parents=True)
    shutil.copytree(KIT, workdir / "kit", ignore=shutil.ignore_patterns("__pycache__"))
    with Image.open(task.source()) as image:
        size = image.size
        image.convert("RGB").save(workdir / "inputs/ref.png")
    ordered = sorted((info for info in job["layers"]["layers"] if info.get("file")), key=lambda info: info["z"])
    layers = [(info, task.picture(info["file"])) for info in ordered]
    names = {}
    for index, (info, picture) in enumerate(layers):
        names[info["name"]] = f"{index:02d}_{info['name']}.png"
        Image.fromarray(picture).save(workdir / "inputs/layers" / names[info["name"]])
    book = [{"file": names[info["name"]], "label": info["label"], "z": info["z"], "engine": info["engine"], "check": info["check"], **({"note": info["note"]} if info.get("note") else {})} for info, _ in layers]
    (workdir / "inputs/layers/layers.json").write_text(json.dumps(book, ensure_ascii=False, indent=1), encoding="utf-8")
    images.contact_sheet(layers).save(workdir / "inputs/layers/sheet.png")
    for info in job["layers"].get("extras") or []:
        if info.get("file"):
            Image.fromarray(task.picture(info["file"])).convert("RGB").save(workdir / f"inputs/{info['id']}.png")
    (workdir / "BRIEF.md").write_text(write_brief(job, layers, names, size), encoding="utf-8")
    mark.write_text(stamp, encoding="utf-8")
    run = agents.Run(task.folder / "run.json")
    run.save()
    return workdir, run, pictures


def continued(task: Task, revise: dict) -> agents.Run:
    """网页上的「让 AI 接着改」：找到做过这个角色的对话，把要改的话交给它。净用时和已花的余额接着原来的算。"""
    if task.job["options"].get("agent") == "agy":
        raise agents.AgentError("agy 做的角色暂时不能接着改")
    events = task.folder / "agent/events.jsonl"
    threads = [json.loads(line)["thread_id"] for line in events.read_text(encoding="utf-8").splitlines() if line.startswith('{"type":"thread.started"')] if events.is_file() else []
    if not threads:
        raise agents.AgentError("找不到原来的对话，要改的话请重新制作")
    run = agents.Run(task.folder / "run.json", thread=threads[-1], attempts=1, prompt=revise["prompt"], revise=revise["id"],
                     minutes=float(revise.get("minutes") or 0), stalled=float(revise.get("stalled") or 0), credits=float(revise.get("credits") or 0))
    run.save()
    return run


# ---------------------------------------------------------------- 成品
def problems_of(folder: Path) -> list[str]:
    if any(path.is_symlink() for path in folder.rglob("*")):
        return ["成品里不能有符号链接"]
    return schema.check_folder(folder)[0]


class Keeper:
    """成品目录每次更新、稳定下来而且格式正确，就存一份，并画一张预览给用户看。中途出事时交最近的这一份。"""

    def __init__(self, task: Task, out: Path, target: Target = WHOLE) -> None:
        self.task, self.out, self.good, self.target = task, out, task.folder / "good", target
        self.before = self.kept = None

    def state(self) -> tuple:
        return tuple(sorted((str(path.relative_to(self.out)), path.stat().st_mtime_ns, path.stat().st_size) for path in self.out.rglob("*") if path.is_file() and path.suffix in (".json", ".png")))

    def skip(self) -> None:
        """现在这一版已经交过了：没有改动就不用再存，也不能当成新的交出去。"""
        shutil.rmtree(self.good, ignore_errors=True)
        self.kept = self.state()

    def look(self, preview: bool = True) -> None:
        state = self.state()
        settled, self.before = state == self.before, state
        if not settled or state == self.kept or not (self.out / "character.json").is_file() or not (self.out / f"actions/{self.target.name}.json").is_file():
            return
        self.kept = state
        fresh = self.good.with_name("good.new")
        shutil.rmtree(fresh, ignore_errors=True)
        try:
            shutil.copytree(self.out, fresh, symlinks=True, ignore=shutil.ignore_patterns("*.html"))
            if problems_of(fresh) or self.target.problems(fresh):
                return
        except (OSError, shutil.Error):
            return  # 正写到一半
        shutil.rmtree(self.good, ignore_errors=True)
        fresh.replace(self.good)
        if preview:
            self.show()

    def show(self) -> None:
        picture = self.task.folder / "preview.png"
        try:
            tool(["python", KIT / "pack.py", self.good, "--action", self.target.name], 60)
            tool(["node", KIT / "poses.mjs", self.good, picture, json.dumps([self.moment()]), "--cols", "1", "--cell", "560", "--bg", "#ffffff"], 90)
            with Image.open(picture) as image:
                self.task.show(layers={"preview": self.task.upload("checks/preview", np.array(image.convert("RGB").crop((0, 22, 560, image.height - 4))))})
        except (OSError, subprocess.SubprocessError, RuntimeError, ValueError) as error:
            print(f"[{self.task.id}] 预览没有画出来：{error}", flush=True)

    def moment(self) -> float:
        """预览取哪一刻：待机取开头；新动作取第一个事件（命中那一刻），没有事件取 40% 处。"""
        if self.target.whole:
            return 0
        action = json.loads((self.good / f"actions/{self.target.name}.json").read_text(encoding="utf-8"))
        events = [frame for frame, _ in action.get("events") or []]
        return round((min(events) if events else action["frames"] * .4) / action["fps"], 3)


def tool(command: list, limit: int) -> str:
    """跑一个自己的工具脚本。"""
    program = str(settings.PYTHON / "bin/python") if command[0] == "python" else command[0]
    environment = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp", "LANG": "C.UTF-8", "CHROME": str(settings.CHROME), "LIVE2D_MODULES": str(settings.NODE_MODULES), "PYTHONDONTWRITEBYTECODE": "1"}
    done = subprocess.run([program, *map(str, command[1:])], capture_output=True, text=True, timeout=limit, env=environment)
    if done.returncode:
        raise RuntimeError((done.stdout + done.stderr)[-600:])
    return done.stdout


def describe(minutes: float, steps: int, text: str = "AI 正在剪件、绑骨架、排动作", usual: float = USUAL_MINUTES) -> tuple[str, float]:
    percent = 92 * (1 - math.exp(-1.6 * minutes / usual)) / (1 - math.exp(-1.6))
    return text, round(min(96, percent))


def work(task: Task, run: agents.Run, keeper: Keeper, prompt: str, pictures: list[Path], text: str = "AI 正在剪件、绑骨架、排动作") -> Path:
    """在同一个对话里做到数据没有问题，返回成品目录。中途出事时返回最近一次完整的版本，原因写在 run.cut_short。"""
    for _ in range(ROUNDS):
        session = agents.Session(task, keeper.out.parent, run, lambda minutes, steps: describe(minutes, steps, text, keeper.target.usual))
        watch = session.watch
        session.watch = lambda: (watch(), keeper.look())
        try:
            if task.job["options"].get("agent") == "agy":
                agents.run_agy(session, prompt)
            else:
                agents.run_codex(session, prompt, pictures, float(task.job["options"].get("credits") or 0))
        except agents.AgentError as problem:
            if not (keeper.good / "character.json").is_file():
                raise
            run.cut_short = str(problem)
            return keeper.good
        broken = problems_of(keeper.out)
        problems = broken or keeper.target.problems(keeper.out)
        if not problems:
            run.made, run.request = True, ""
            run.save()
            return keeper.out
        heading = "成品还有这些问题，播放器打不开。" if broken else "成品还有这些问题，要改好才能交。"
        prompt, pictures = heading + "改好以后再跑一遍 kit/check.py：\n" + "\n".join(f"- {text}" for text in problems[:30]), []
    if (keeper.good / "character.json").is_file():
        run.cut_short = "最后一版的数据有问题"
        return keeper.good
    raise agents.AgentError("做出来的数据有问题，播放器打不开，请重新制作")


def make(task: Task) -> tuple[Path, agents.Run, Keeper]:
    """返回（格式正确的成品目录，运行记录，留底的人）。"""
    workdir, run, pictures = prepare(task)
    run.attempts += 1
    run.save()
    keeper = Keeper(task, workdir / "out")
    if run.made and not problems_of(keeper.out):  # 上次断在检查或挑毛病的时候，AI 这一轮已经做完了
        return keeper.out, run, keeper
    prompt = (workdir / "BRIEF.md").read_text(encoding="utf-8")
    if run.thread:
        prompt = run.prompt or "刚才中断了。先看一眼 work/ 和 out/ 现在的样子，从停下的地方接着做完。" + (f"要做的还是这些：\n\n{run.request}" if run.request else "")
    if run.prompt:
        keeper.skip()
        run.prompt = ""  # 过十几秒跟着进度一起存盘；在那之前制作服务断了，重启后会再说一遍
    if run.attempts > 4:
        raise agents.AgentError("试了几次都中断了，请重新开始")
    text = "AI 正在接着改" if task.job["options"].get("revise") else "AI 正在剪件、绑骨架、排动作"
    return work(task, run, keeper, prompt, pictures if not run.thread else [], text), run, keeper


# ---------------------------------------------------------------- 验收
def check(task: Task, out: Path, face: str, target: Target = WHOLE) -> dict:
    """用自己那份工具重新验收，不看 AI 报的数。逐帧图留着，挑毛病时还要用。"""
    folder, inputs = task.folder / "check", task.folder / "build/inputs"
    shutil.rmtree(folder, ignore_errors=True)
    task.say("正在检查这一版")
    which = ["--layers", inputs / "layers"] if target.whole else ["--action", target.name, "--controls", ",".join(target.controls(out) if target.controls else [])]
    view = ["--view", "side"] if target.whole and view_of(task.job) == "side" else []  # 加动作时按角色自己写的 facing 判断
    print(tool(["python", KIT / "check.py", out, "--ref", inputs / "ref.png", *which, *view, "--work", folder, "--face", face], 900), flush=True)
    return json.loads((folder / "report.json").read_text(encoding="utf-8"))


def publish(task: Task, left: Path) -> dict:
    """检查图传上去给用户看。left 是还没改好的毛病的放大图，没有就不传。"""
    shots = {}
    for name, path in [*((name, task.folder / f"check/{name}.png") for name in PICTURES), ("flaws", left)]:
        if path.is_file():
            with Image.open(path) as image:
                image = image.convert("RGB")
            image.thumbnail((2600, 4000), Image.LANCZOS)
            shots[name] = task.upload(f"checks/{name}", np.array(image))
    return shots


def stack(paths: list[Path], output: Path) -> None:
    """几张放大图上下接成一张，给用户看。"""
    pictures = [Image.open(path).convert("RGB") for path in paths]
    board, top = Image.new("RGB", (max(picture.width for picture in pictures), sum(picture.height + 10 for picture in pictures) - 10), "#5a5d68"), 0
    for picture in pictures:
        board.paste(picture, (0, top))
        top += picture.height + 10
    board.save(output)


def worse(after: dict, before: dict) -> bool:
    """改完以后不合格的项目比改之前多。"""
    bad = lambda report: sum(fact["level"] == "bad" for fact in report["facts"])
    return bad(after) > bad(before)


# ---------------------------------------------------------------- 挑毛病
def look_for_flaws(task: Task, run: agents.Run, out: Path, report: dict, face: str, target: Target = WHOLE) -> tuple[critic.Show, list[critic.Flaw]]:
    """放大看一遍。上一轮交回去的逐处看改好没有；还要再改的话，顺便从头找一遍新的。"""
    task.say("正在放大挑毛病")
    character, action = (json.loads((out / name).read_text(encoding="utf-8")) for name in ("character.json", f"actions/{target.name}.json"))
    show = critic.Show(task.folder / "check/frames", task.folder / "build/inputs/ref.png", character["stage"], action["frames"] / action["fps"], [float(value) for value in face.split(",")],
                       side=bool(character.get("facing")))
    folder = task.folder / f"critic/{run.rounds}"
    shutil.rmtree(folder, ignore_errors=True)
    ask = lambda where, prompt, pictures, shape: agents.ask(task, run, where, prompt, pictures, shape)
    known = [critic.Flaw(spot["time"], spot["x"], spot["y"], spot["what"], spot["should"]) for spot in report.get("spots") or []]
    before = [critic.Flaw(**value) for value in run.flaws]
    if run.rounds < len(target.fixes):
        fresh = critic.find(show, task.job["plan"], folder, ask, known, "一段待机动画" if target.whole else f"一段「{target.label}」动作（{'循环' if action.get('loop') is not False else '只播一遍'}）")
        again = [old for old in before if not any(critic.same(flaw, old) for flaw in fresh)]
        left = critic.together(critic.judge(show, again, folder / "again", ask), fresh)
    else:
        left = critic.judge(show, critic.together(known, before), folder / "again", ask)
    run.found += sum(not any(critic.same(flaw, old) for old in before) for flaw in left)
    return show, left


def fix_request(flaws: list[critic.Flaw], sheets: list[Path], workdir: Path, again: bool, now: float, minutes: int, target: Target = WHOLE) -> str:
    """交回原来的对话时说的话。now 是已经做了多少分钟。"""
    heavy = {3: "一眼就看得见", 2: "停下来看得见", 1: "放大才看得见"}
    listed = "\n".join(f"{index}. （{heavy[flaw.weight]}）{flaw.line()}" for index, flaw in enumerate(flaws, 1))
    return f"""有人放大看了你交的这一版，和原图逐处对过，{"还有这些地方没改好，或者是新看到的" if again else "挑出下面这些毛病"}，一共 {len(flaws)} 处。时间是动作里的第几秒，坐标是角色坐标，左右按画面说：

{listed}

放大图在 {"、".join(f"`{path.relative_to(workdir)}`" for path in sheets)}，序号和上面一致：左边是你的成品，右边是原图同一处；姿势类的右边是前后八格。

怎么改：

{"- 直接在现在的 `out/` 上改，哪件有毛病就改哪件的贴图、网格或关键帧，不要重新剪整个角色。姿势类的可以改手臂的路线和换手的时刻；除此以外不改表演的内容和节奏，不改部件编号、中文名和滑块。" if target.whole else f"- 只改 `out/actions/{target.name}.json` 和你这次新加的部件、贴图、滑块；角色原来就有的部件、骨架、弹簧和别的动作一律不动。姿势类的可以改手臂的路线和换手的时刻；除此以外不改动作的内容和节奏。"}
- 一处一处对着放大图改。改完在同一刻、同一位置再放大看，确认真的好了，旁边没有带出新的毛病；同类的问题在别的地方也有，就一起改掉。
- 挑的人只看了图，不知道你是怎么做的。你看过放大图，确认某一处不是毛病，可以不改，回复里写明理由。
- 每改好几处就更新 `out/`，往 `work/progress.txt` 追加一行，写给没看过任务书的人看。
- 现在是第 {now:.0f} 分钟，做到第 {now + minutes:.0f} 分钟左右收尾，时间看 `work/clock.txt`。最后跑一遍完整的 `kit/check.py`（不带 `--quick`），各项不能比现在差。

最后用简体中文回复，不超过 25 行：{"整个角色拆了多少件、骨架弹簧和表演怎么安排的" if target.whole else "这段动作怎么排的、新加了哪些部件和滑块"}，这些毛病逐条说改好没有，验收数字，还不满意的地方。如实说，不要夸大。"""


def polish(task: Task, run: agents.Run, keeper: Keeper, out: Path, report: dict, face: str) -> tuple[Path, dict, list[critic.Flaw]]:
    """放大挑毛病，交回原来的对话改，最多两轮。返回（要交的版本，它的检查结果，还没改好的）。这一步出了什么事，都照样交已经做好的那一版。"""
    workdir, safe, target = task.folder / "build", task.folder / "before", keeper.target
    while not run.cut_short:
        try:
            show, left = look_for_flaws(task, run, out, report, face, target)
            (task.folder / "flaws.png").unlink(missing_ok=True)
            if left:
                stack(critic.sheets(show, left, task.folder / "critic/left"), task.folder / "flaws.png")
        except Stopped:
            raise
        except Exception as problem:  # 角色已经做好了，看不成也要交
            print(f"[{task.id}] 没有挑成毛病：{problem!r}", flush=True)
            run.unseen = str(problem)
            return out, report, []
        run.looked, run.flaws = True, [asdict(flaw) for flaw in left]
        if run.rounds >= len(target.fixes) or not any(flaw.weight > 1 for flaw in left) and len(left) < 4:
            run.save()
            return out, report, left
        minutes, again = target.fixes[run.rounds], run.rounds > 0
        run.rounds += 1
        run.made = run.looked = False
        run.notes.append(f"{run.minutes:.0f} 分　放大挑出 {len(left)} 处毛病，交回去改：" + "；".join(flaw.what.rstrip("。") for flaw in left[:3]) + ("……" if len(left) > 3 else ""))
        shutil.rmtree(safe, ignore_errors=True)
        shutil.copytree(out, safe, ignore=shutil.ignore_patterns("*.html"))
        pictures = critic.sheets(show, left, workdir / f"work/flaws_{run.rounds}")
        run.request = fix_request(left, pictures, workdir, again, run.minutes, minutes, target)
        run.save()
        try:
            fresh = work(task, run, keeper, run.request, pictures, f"AI 正在照单子改毛病（第 {run.rounds} 轮，{len(left)} 处）")
            checked = check(task, fresh, face, target)
        except (agents.AgentError, RuntimeError, OSError, ValueError, subprocess.SubprocessError) as problem:
            print(f"[{task.id}] 改过的这一版不能用：{problem!r}", flush=True)
            fresh = checked = None
        if run.cut_short:
            run.cut_short = f"毛病改到一半，{run.cut_short}"
        if checked is None or worse(checked, report):  # 越改越差，退回改之前那一版
            run.notes.append(f"{run.minutes:.0f} 分　改过以后有项目不合格了，用回改之前的那一版")
            run.looked = True
            return safe, check(task, safe, face, target), left
        out, report = fresh, checked
    return out, report, []


def flaw_fact(run: agents.Run, left: list[critic.Flaw]) -> dict:
    """结果页上的一行。"""
    fact = {"id": "flaws", "label": "放大挑毛病"}
    if not run.looked:
        return {**fact, "value": f"挑出 {run.found} 处，改过以后没有再看" if run.found else "这次没有做", "level": "look", "hint": run.cut_short or run.unseen}
    if not run.found:
        return {**fact, "value": "没有挑出毛病", "level": "ok"}
    fixed = max(0, run.found - len(left))
    return {**fact, "value": f"挑出 {run.found} 处，改好 {fixed} 处" + (f"，还剩 {len(left)} 处" if left else ""), "level": "look" if left else "ok", **({"hint": "剩下的列在下面，可以在编辑器里改"} if left else {})}


def bundle(out: Path, source: Path) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in [out / "character.json", *sorted((out / "actions").glob("*.json")), *sorted((out / "textures").glob("*.png"))]:
            archive.write(path, path.relative_to(out))
        archive.write(source, "source.png")
    return data.getvalue()


def run(task: Task) -> None:
    try:
        out, record, keeper = make(task)
        face = re.search(r"--face ([\d,]+)", (task.folder / "build/BRIEF.md").read_text(encoding="utf-8"))[1]
        out, report, left = polish(task, record, keeper, out, check(task, out, face), face)
        task.say("做完了，正在整理", percent=97)
        if not left:
            (task.folder / "flaws.png").unlink(missing_ok=True)
        report.update(images=publish(task, task.folder / "flaws.png"), flaws=[flaw.line() for flaw in left])
        report["facts"].append(flaw_fact(record, left))
        agent = task.job["options"].get("agent")
        report.update(minutes=round(record.minutes), **({"stalled": round(record.stalled)} if record.stalled >= 1 else {}), credits=round(record.credits, 1), agent=agent, week=round(record.week), window=round(record.window), **({"model": agents.agy_model(task.job["options"])} if agent == "agy" else {"effort": agents.effort_of(task.job["options"])}), summary=record.reply[:4000], **({"cut_short": record.cut_short} if record.cut_short else {}))
        task.say("正在存成工程", percent=99)
        task.backend.deliver(task.id, bundle(out, task.source()), report)
    except Stopped:
        task.backend.release(task.id, error="已停止")
    except (agents.AgentError, RuntimeError) as problem:
        if task.lost:
            raise
        task.backend.release(task.id, error=str(problem)[:600])
    (task.folder / "run.json").unlink(missing_ok=True)  # 只有制作服务自己中断时才留着，下次接着做
    for name in ("check/frames", "before"):
        shutil.rmtree(task.folder / name, ignore_errors=True)
    tidy(task.folder / "build/work")


def tidy(folder: Path) -> None:
    """AI 的中间图和逐帧图有一两 GB，做完就删；脚本和笔记留着，以后还能让它接着改。不跟着链接走。"""
    for root, folders, files in os.walk(folder, topdown=False):
        for path in (Path(root, name) for name in files + folders):
            try:
                if path.is_symlink() or (path.is_file() and (path.suffix not in NOTES or path.stat().st_size > 1_000_000)):
                    path.unlink()
                elif path.is_dir():
                    path.rmdir()  # 空的才删得掉
            except OSError:
                pass
