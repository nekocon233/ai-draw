"""用 Nano Banana（经 ai-draw 的 Antigravity 订阅生图）画一张图。

逐张排队，占用 ai-draw 的生成位；两张之间 aidraw 会让出 20 秒，用户自己要生成时插得进来。
结果留在用户的一个聊天会话里，用户看得到每张图是怎么来的。
"""
import json
import subprocess
import time
from pathlib import Path
from typing import Callable

import settings

KEEP = "其余部分都和原图完全一样。位置、大小、颜色和线条与原图完全一致，画布和构图不变，纯白色背景，无阴影，无文字。"
LAYER = "原本被其它部分挡住的地方按原画风补画完整。位置、大小、颜色和线条与原图完全一致，不要改变设计，不要超出原图的轮廓，画布和构图不变。纯白色背景，无阴影，无文字。"
# 没过检查时，把原因说给画图模型听
AGAIN = (
    ("轮廓外面", "上一次画到了原图轮廓的外面，这一次严格对着原图的轮廓，一点都不要超出。"),
    ("不一样", "上一次改了原图的设计和线条，这一次把原图里看得见的部分照原样描下来，粗细、形状、数量都不要改。"),
    ("偏了", "上一次位置有偏移，这一次和原图完全重合。"),
    ("错开", "上一次和原图没有对齐，这一次除了要改的地方，其余逐像素保持不动。"),
    ("比要求的多", "上一次改动的地方太多，这一次只改要求的那一处。"),
    ("没有改动", "上一次没有按要求改动，这一次一定要改。"),
)
ATTEMPTS = 3
HOPELESS = ("登录", "没有配置", "未知工作流", "访问令牌")  # 再试也没用，后面的也不用画了
LIMITED = "额度"  # 生图有自己的限额，用完后十几分钟就恢复，所以先等一等再试
EMPTY = "未返回有效图片"  # 限流时生图服务也会这样说，连着两次就当作限流
WAITS = (60, 180, 420, 900)


class NanoError(RuntimeError):
    """这一张没有画出来。"""


class SessionGone(NanoError):
    """用来存图的聊天会话被用户删掉了，换一个新的就能接着画。"""


class NanoUnavailable(NanoError):
    """Nano Banana 现在用不了，后面的也画不了。"""


def _again(why: str) -> str:
    return "".join(text for key, text in AGAIN if key in why)


def _note(note: str) -> str:
    return f"特别注意：{note.rstrip('。')}。" if note else ""


def layer_prompt(item: dict, why: str = "", note: str = "") -> str:
    skip = f"；不画{item['skip'].rstrip('。')}" if item.get("skip") else ""
    return f"<image1> 把这个角色做成换装纸娃娃素材里的「{item['title']}」图层：只画{item['draw'].rstrip('。')}{skip}。{_note(note)}{_again(why)}{LAYER}"


def extra_prompt(item: dict, why: str = "", note: str = "") -> str:
    return f"<image1> {item['ask'].rstrip('。')}。{_note(note)}{_again(why)}{KEEP}"


def available() -> bool:
    try:
        done = subprocess.run([settings.AIDRAW, "workflows"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0 and '"agy_image"' in done.stdout


def new_session(title: str) -> str:
    done = subprocess.run([settings.AIDRAW, "session", "new", "--title", title[:100]], capture_output=True, text=True, timeout=60)
    if done.returncode:
        raise NanoUnavailable(f"没有建成聊天会话：{_problem(done.stdout, done.stderr)}")
    return json.loads(done.stdout)["session_id"]


def _problem(output: str, error: str) -> str:
    """aidraw 出错时在 stdout 输出 JSON，里面的 error 是给人看的话。"""
    try:
        return str(json.loads(output)["error"])[:200]
    except (ValueError, KeyError, TypeError):
        return (error or output).strip().splitlines()[-1][:200] if (error or output).strip() else "没有说明原因"


def _records(log: Path) -> list[dict]:
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()] if log.is_file() else []


def _cancel(log: Path, known: int) -> None:
    """只停自己这一次提交的生成，不碰用户正在跑的。"""
    fresh = _records(log)[known:]
    if fresh and fresh[-1].get("event") == "gen_submitted":
        subprocess.run([settings.AIDRAW, "stop", "--task", fresh[-1]["task_id"]], capture_output=True, timeout=60)


def _unfinished(log: Path, prompt: str) -> list[str]:
    """上次提交以后制作服务就中断了：那张图多半还在画或已经画好，接着等就行。返回 aidraw wait 的参数。"""
    last = next(iter(_records(log)[-1:]), {})
    if last.get("event") != "gen_submitted" or (last.get("request") or {}).get("prompt") != prompt:
        return []
    return ["wait", last["task_id"], "--session", last["session_id"], "--message", last["reply_id"]]


def _rest(seconds: int, stopped: Callable[[], bool], say: Callable[[str], None]) -> None:
    until = time.monotonic() + seconds
    say(f"Nano Banana 暂时不让画了（太频繁或额度用完），{time.strftime('%H:%M', time.localtime(time.time() + seconds))} 再试")
    while time.monotonic() < until:
        if stopped():
            raise NanoError("已停止")
        time.sleep(1)


def draw(prompt: str, references: list[Path], folder: Path, session: str, stopped: Callable[[], bool], say: Callable[[str], None] = lambda text: None) -> Path:
    """画一张，失败自动再试，返回下载好的图片。say 用来说明为什么在等。"""
    folder.mkdir(parents=True, exist_ok=True)
    log = folder.parent / "nano.jsonl"
    base = [settings.AIDRAW, "--quiet"]
    again = ["gen", "--session", session, "--workflow", "agy_image", "--slot-wait", "21600", "--prompt", prompt]
    for path in references:
        again += ["--ref", str(path)]
    record = ["--out", str(folder), "--job", str(log), "--step", folder.name]
    waiting, problem, attempt, waits, emptied = _unfinished(log, prompt), "", 0, list(WAITS), False
    while attempt < ATTEMPTS:
        known = len(_records(log)) - (1 if waiting else 0)
        command, waiting = [*base, *(waiting or again), *record], []
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        while True:
            try:
                output, error = process.communicate(timeout=1)
                break
            except subprocess.TimeoutExpired:
                if stopped():
                    process.terminate()
                    _cancel(log, known)
                    process.communicate()
                    raise NanoError("已停止") from None
        if process.returncode == 0:
            paths = [Path(image["file"]) for image in json.loads(output).get("images", []) if image.get("file")]
            if paths:
                return paths[-1]
            problem = "没有下载到图片"
        else:
            problem = _problem(output, error)
        if "会话不存在" in problem:
            raise SessionGone(problem)
        if any(word in problem for word in HOPELESS) or LIMITED in problem and not waits:
            raise NanoUnavailable(problem)
        limited, emptied = LIMITED in problem or EMPTY in problem and emptied, EMPTY in problem
        if limited:
            if not waits:
                break
            _rest(waits.pop(0), stopped, say)
            continue
        attempt += 1
        time.sleep(3 * attempt)
    raise NanoError(problem)
