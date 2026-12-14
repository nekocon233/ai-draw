"""制作：把图层交给 AI，剪件、绑骨架、调弹簧、排待机，检查过后交成工程。"""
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
from pathlib import Path

import numpy as np
from PIL import Image

import agents
import images
import settings
from task import Stopped, Task

sys.path.insert(0, str(settings.SCHEMA.parent))
import schema  # noqa: E402

KIT = settings.DATA / "kit"  # 验收用这一份，AI 碰不到；给 AI 用的是它的副本
USUAL_MINUTES = 55
ROUNDS = 3
PICTURES = ("compare", "lines", "sheet", "face", "turn")
NOTES = {".py", ".js", ".cjs", ".mjs", ".sh", ".json", ".txt", ".md"}


def install_kit() -> None:
    """引擎、格式说明和检查规则只有仓库里那一份，这里和工具脚本拼成一个文件夹。"""
    shutil.rmtree(KIT, ignore_errors=True)
    shutil.copytree(settings.HERE / "kit", KIT, ignore=shutil.ignore_patterns("__pycache__"))
    for source, name in ((settings.ENGINE, "engine.js"), (settings.FORMAT, "FORMAT.md"), (settings.SCHEMA, "schema.py")):
        shutil.copyfile(source, KIT / name)


# ---------------------------------------------------------------- 任务书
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
    asks = {item["id"]: item["ask"] for key in ("hints", "expressions") for item in plan[key]}
    extras = [info for info in job["layers"].get("extras") or [] if info.get("file")]
    warn = lambda info: "" if info["check"]["ok"] else f"（检查没过：{info['check']['why']}，只当参考）"
    wish = (job["options"].get("wish") or "").strip()
    values = {
        "name": job["name"], "width": size[0], "height": size[1], "seconds": seconds, "frames": seconds * 24, "example": settings.EXAMPLE, "minutes": USUAL_MINUTES, "face": face_box(layers, size),
        "character": "\n".join(f"- {text}" for text in plan["character"]) or "- 看原图。",
        "layers": "\n".join(f"- `layers/{names[info['name']]}`：{info['label']}{'，' + info['note'] if info.get('note') else ''}{warn(info)}" for info, _ in layers),
        "extras": "\n".join(f"- `{info['id']}.png`：{info['title']}。{asks.get(info['id'], '')}{warn(info)}" for info in extras) or "- 这次没有，被挡住的地方照图层补。",
        "parts": "\n".join(f"- {text}" for text in plan["parts"]) or "- 按画面上看得见的部位分。",
        "story": "\n".join(f"{index}. **{beat['time']}**：{beat['text']}" for index, beat in enumerate(plan["story"], 1)) or "1. 安静站着：呼吸、眨眼，头发和衣服轻轻飘，中间加一个符合性格的小动作。",
        "wish": f"用户特别交代，和上面不一致时以这句为准：{wish}" if wish else "",
    }
    text = (settings.HERE / "brief.md").read_text(encoding="utf-8")
    return re.sub(r"\{(\w+)\}", lambda found: str(values.get(found[1], found[0])), text)


def prepare(task: Task) -> tuple[Path, agents.Run, list[Path]]:
    """摆好工作目录。同一份材料做到一半断了就接着用，否则从头来。"""
    job, workdir = task.job, task.folder / "build"
    # 只算真正用到的材料：制作途中上传的预览图也记在 layers 里，不能因为它变了就从头来
    materials = [job["plan"], job["layers"]["layers"], job["layers"].get("extras"), job["options"].get("agent"), job["options"].get("wish"), *([job["options"]["model"]] if job["options"].get("model") else [])]
    stamp = hashlib.sha256(json.dumps(materials, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    mark, run = workdir / "stamp.txt", agents.Run.load(task.folder / "run.json")
    pictures = [workdir / "inputs/ref.png", workdir / "inputs/layers/sheet.png"]
    if mark.is_file() and mark.read_text(encoding="utf-8") == stamp and run.attempts:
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


# ---------------------------------------------------------------- 成品
def problems_of(folder: Path) -> list[str]:
    if any(path.is_symlink() for path in folder.rglob("*")):
        return ["成品里不能有符号链接"]
    return schema.check_folder(folder)[0]


class Keeper:
    """成品目录每次更新、稳定下来而且格式正确，就存一份，并画一张预览给用户看。中途出事时交最近的这一份。"""

    def __init__(self, task: Task, out: Path) -> None:
        self.task, self.out, self.good = task, out, task.folder / "good"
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
        if not settled or state == self.kept or not (self.out / "character.json").is_file() or not (self.out / "actions/idle.json").is_file():
            return
        self.kept = state
        fresh = self.good.with_name("good.new")
        shutil.rmtree(fresh, ignore_errors=True)
        try:
            shutil.copytree(self.out, fresh, symlinks=True, ignore=shutil.ignore_patterns("*.html"))
            if problems_of(fresh):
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
            tool(["python", KIT / "pack.py", self.good], 60)
            tool(["node", KIT / "poses.mjs", self.good, picture, "[0]", "--cols", "1", "--cell", "560", "--bg", "#ffffff"], 90)
            with Image.open(picture) as image:
                self.task.show(layers={"preview": self.task.upload("checks/preview", np.array(image.convert("RGB").crop((0, 22, 560, image.height - 4))))})
        except (OSError, subprocess.SubprocessError, RuntimeError) as error:
            print(f"[{self.task.id}] 预览没有画出来：{error}", flush=True)


def tool(command: list, limit: int) -> str:
    """跑一个自己的工具脚本。"""
    program = str(settings.PYTHON / "bin/python") if command[0] == "python" else command[0]
    environment = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp", "LANG": "C.UTF-8", "CHROME": str(settings.CHROME), "LIVE2D_MODULES": str(settings.NODE_MODULES), "PYTHONDONTWRITEBYTECODE": "1"}
    done = subprocess.run([program, *map(str, command[1:])], capture_output=True, text=True, timeout=limit, env=environment)
    if done.returncode:
        raise RuntimeError((done.stdout + done.stderr)[-600:])
    return done.stdout


def describe(minutes: float, steps: int) -> tuple[str, float]:
    percent = 92 * (1 - math.exp(-1.6 * minutes / USUAL_MINUTES)) / (1 - math.exp(-1.6))
    return "AI 正在剪件、绑骨架、排动作", round(min(96, percent))


def make(task: Task) -> tuple[Path, agents.Run]:
    """返回（格式正确的成品目录，运行记录）。"""
    workdir, run, pictures = prepare(task)
    run.attempts += 1
    run.save()
    out, keeper = workdir / "out", Keeper(task, workdir / "out")
    prompt = (workdir / "BRIEF.md").read_text(encoding="utf-8")
    if run.thread:
        prompt = run.prompt or "刚才中断了。先看一眼 work/ 和 out/ 现在的样子，从停下的地方接着做完。"
    if run.prompt:
        keeper.skip()
        run.prompt = ""  # 过十几秒跟着进度一起存盘；在那之前制作服务断了，重启后会再说一遍
    if run.attempts > 4:
        raise agents.AgentError("试了几次都中断了，请重新开始")
    for _ in range(ROUNDS):
        session = agents.Session(task, workdir, run, describe)
        watch = session.watch
        session.watch = lambda: (watch(), keeper.look())
        try:
            if task.job["options"].get("agent") == "agy":
                agents.run_agy(session, prompt)
            else:
                agents.run_codex(session, prompt, pictures if not run.thread else [], float(task.job["options"].get("credits") or 0))
        except agents.AgentError as problem:
            if not (keeper.good / "character.json").is_file():
                raise
            run.cut_short = str(problem)
            return keeper.good, run
        problems = problems_of(out)
        if not problems:
            return out, run
        prompt = "成品还有这些问题，播放器打不开。改好以后再跑一遍 kit/check.py：\n" + "\n".join(f"- {text}" for text in problems[:30])
    if (keeper.good / "character.json").is_file():
        run.cut_short = "最后一版的数据有问题"
        return keeper.good, run
    raise agents.AgentError("做出来的数据有问题，播放器打不开，请重新制作")


def check(task: Task, out: Path, face: str) -> dict:
    """用自己那份工具重新验收，不看 AI 报的数。"""
    work = task.folder / "check"
    shutil.rmtree(work, ignore_errors=True)
    task.say("做完了，正在检查", percent=97)
    print(tool(["python", KIT / "check.py", out, "--ref", task.folder / "build/inputs/ref.png", "--work", work, "--face", face], 900), flush=True)
    report = json.loads((work / "report.json").read_text(encoding="utf-8"))
    shots = {}
    for name in PICTURES:
        with Image.open(work / f"{name}.png") as image:
            image = image.convert("RGB")
            image.thumbnail((2600, 4000), Image.LANCZOS)
            shots[name] = task.upload(f"checks/{name}", np.array(image))
    return {**report, "images": shots}


def bundle(out: Path, source: Path) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in [out / "character.json", *sorted((out / "actions").glob("*.json")), *sorted((out / "textures").glob("*.png"))]:
            archive.write(path, path.relative_to(out))
        archive.write(source, "source.png")
    return data.getvalue()


def run(task: Task) -> None:
    try:
        out, record = make(task)
        face = re.search(r"--face ([\d,]+)", (task.folder / "build/BRIEF.md").read_text(encoding="utf-8"))[1]
        report = check(task, out, face)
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
    shutil.rmtree(task.folder / "check/frames", ignore_errors=True)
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
