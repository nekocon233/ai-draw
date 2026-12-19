"""在隔离环境里跑 AI 命令行：Codex（Astra）或 Antigravity（agy）。

文件上只看得到自己的任务目录、工具和参考成品；网络上碰不到本机和内网的服务。
"""
import contextlib
import glob
import json
import os
import signal
import socket
import ssl
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import settings
from task import Task

LOCAL_NETWORKS = "127.0.0.0/8 ::1/128 169.254.0.0/16 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 fc00::/7 fe80::/10"
WINDOW_LIMIT = 92.0  # 不花余额时，5 小时额度用到这里就停下等恢复，给用户自己留一点
WEEK_LIMIT = 97.0
QUIET_SECONDS = 150  # 没有命令在跑，又这么久没有动静，就当作线路断了。写一大段代码最多也只要一百来秒
ANSWER_SECONDS = 30  # 平常等一次回答的时间。断线那一段里，这么多仍算在制作里
OFFLINE = "线路断了，正在等它恢复。干等的时间不算在制作里"
AGY_HOST, CODEX_HOST = "daily-cloudcode-pa.googleapis.com", "chatgpt.com"  # 连的地址，用来看线路通不通
AGY_QUIET = 330  # agy 想得久，一次回答见过 171 秒；它自己等满 5 分钟才当作断了
AGY_RESUMES = 8  # agy 断线时只重试两分多钟就放弃。停下以后，最多接着原来的对话再来几次
AGY_EMPTY = (99.0, 99.0)  # agy 停下来以后，5 小时或每周额度用到这里就算用完，等恢复再接着做
AGY_COUNT = 600  # 隔多少秒记一次 agy 用掉的额度
LIVE_SECONDS = 20  # 问实时额度最多等多久
LINE_SECONDS, RETRY_SECONDS = 5, 15  # 断线时隔多久看一次通了没有；线路通着却出错时，第一次隔多久再试
MAX_WAITS = 6
ASK_EFFORT, ASK_TRIES = "high", 3
ASK_SECONDS = 900  # 另开对话问一次最多等多久。看二十张图、想一阵，平常两三分钟
READABLE = (settings.DATA / "codex-cli", settings.CHROME.parent, settings.PYTHON, settings.NODE_MODULES, settings.EXAMPLE)


class AgentError(RuntimeError):
    """AI 这一步没有做完，文字直接给用户看。"""


def scoped(command: list[str], name: str) -> list[str]:
    """放进单独的 systemd scope：挡住本机和内网地址（只留域名解析），限制内存，制作服务停了它也停。"""
    unit = ["-p", f"BindsTo={settings.UNIT}", "-p", f"After={settings.UNIT}"] if settings.UNIT else []
    return [
        "systemd-run", "--scope", "--quiet", "--collect", f"--unit={name}", "-p", "IPAddressAllow=127.0.0.53/32", "-p", f"IPAddressDeny={LOCAL_NETWORKS}",
        "-p", "MemoryMax=16G", "-p", "CPUWeight=50", *unit, *map(str, command),
    ]


def sweep_scope(name: str) -> None:
    """AI 可能留了后台进程，连同 scope 一起停掉。已经没有了也没关系。"""
    subprocess.run(["systemctl", "stop", f"{name}.scope"], capture_output=True, timeout=60)


def environment(workdir: Path) -> dict:
    """不带制作服务自己的环境变量，里面可能有令牌。"""
    temporary = workdir / "tmp"
    temporary.mkdir(parents=True, exist_ok=True)
    return {
        "HOME": str(temporary), "TMPDIR": str(temporary), "PATH": f"{settings.PYTHON}/bin:/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1", "CHROME": str(settings.CHROME), "LIVE2D_MODULES": str(settings.NODE_MODULES),
    }


def kill(process: subprocess.Popen) -> None:
    for sign, wait in ((signal.SIGINT, 12), (signal.SIGTERM, 5), (signal.SIGKILL, 5)):
        if process.poll() is not None:
            return
        try:
            os.killpg(process.pid, sign)
            process.wait(timeout=wait)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            continue


class Tail:
    """跟着读一个还在写的文件，每次只给新写完的行。会话记录有一百多兆，不能每次从头读。"""

    def __init__(self, path: Path, position: int = 0) -> None:
        self.path, self.position, self.rest = path, position, b""

    def lines(self) -> list[str]:
        try:
            with open(self.path, "rb") as file:
                file.seek(self.position)
                data = file.read()
        except FileNotFoundError:
            return []
        self.position += len(data)
        *complete, self.rest = (self.rest + data).split(b"\n")
        return [line.decode("utf-8", "replace") for line in complete if line.strip()]


# ------------------------------------------------------------------ Codex 的额度
@dataclass
class Quota:
    used: float = 0.0  # 5 小时窗口用掉的百分比
    resets_at: float = 0.0
    week: float = 0.0
    week_resets_at: float = 0.0
    balance: Optional[float] = None
    at: float = 0.0  # 什么时候的数字

    def read(self, line: str) -> bool:
        """会话记录里的一行。"""
        if '"rate_limits"' not in line:
            return False
        try:
            self.take((json.loads(line).get("payload") or {}).get("rate_limits") or {}, "used_percent", "resets_at")
        except (ValueError, AttributeError):
            return False
        return True

    def take(self, limits: dict, percent: str, resets: str) -> None:
        """没写百分比的窗口不动原来的数：账户刚重置、或等额度时会有这样的一行，当成 0 的话，下一次读数会整段算成新用掉的。"""
        primary, secondary, credits = (limits.get(key) or {} for key in ("primary", "secondary", "credits"))
        if primary.get(percent) is not None:
            self.used, self.resets_at = float(primary[percent]), float(primary.get(resets) or 0)
        if secondary.get(percent) is not None:
            self.week, self.week_resets_at = float(secondary[percent]), float(secondary.get(resets) or 0)
        self.balance = float(credits["balance"]) if credits.get("balance") is not None else self.balance

    def spending(self) -> bool:
        """订阅的额度用完了，这时才花余额。余额在额度没用完时变少，是账户里别的事（例如重置了额度），不算这次花的。"""
        return self.used >= 100 or self.week >= 100

    def used_up(self, window: float = WINDOW_LIMIT, week: float = WEEK_LIMIT) -> bool:
        now = self.now()
        return now.used >= window or now.week >= week

    def now(self) -> "Quota":
        """过了恢复时间的窗口按没用过算。"""
        fresh, clock = Quota(**vars(self)), time.time()
        if fresh.resets_at and fresh.resets_at <= clock:
            fresh.used, fresh.resets_at = 0.0, 0.0
        if fresh.week_resets_at and fresh.week_resets_at <= clock:
            fresh.week, fresh.week_resets_at = 0.0, 0.0
        return fresh

    def summary(self) -> dict:
        now = self.now()
        return {"used": round(now.used), "resets_at": int(now.resets_at * 1000) or None, "week": round(now.week), "week_resets_at": int(now.week_resets_at * 1000) or None, "balance": round(now.balance) if now.balance is not None else None}


def last_quota() -> Optional[Quota]:
    """最近一次对话里记下的额度。用户自己用 Codex 也会消耗同一份，所以两边的记录都看。"""
    homes = (settings.CODEX_HOME, (settings.CODEX_HOME / "auth.json").resolve().parent)
    files = [path for home in homes for path in glob.glob(f"{home}/sessions/*/*/*/*.jsonl")]
    for path in sorted(files, key=os.path.getmtime, reverse=True)[:6]:
        size, quota = os.path.getsize(path), Quota()
        found = [quota.read(line) for line in Tail(Path(path), max(0, size - 8_000_000)).lines()]
        if any(found):
            quota.at = os.path.getmtime(path)
            return quota
    return None


def live_quota() -> Optional[Quota]:
    """问 Codex 现在的额度，不跑模型，一两秒。会话记录只有跑过才更新：用户在 ChatGPT 里重置过额度，或在别处用掉了，从记录里看不出来。"""
    if not codex_ready():
        return None
    home = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp", "LANG": "C.UTF-8", "CODEX_HOME": str(settings.CODEX_HOME)}
    try:
        process = subprocess.Popen(["node", str(settings.CODEX), "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=home, text=True, encoding="utf-8")
    except OSError:
        return None
    timer = threading.Timer(LIVE_SECONDS, process.kill)
    timer.start()
    try:
        for message in ({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "live2d_worker", "title": "live2d worker", "version": "1.0.0"}}}, {"method": "initialized"}, {"id": 2, "method": "account/rateLimits/read"}):
            process.stdin.write(json.dumps(message) + "\n")
        process.stdin.flush()
        for line in process.stdout:
            reply = json.loads(line) if line.startswith("{") else {}
            if reply.get("id") == 2:
                quota = Quota(at=time.time())
                quota.take(reply["result"]["rateLimits"], "usedPercent", "resetsAt")
                return quota
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass  # 没登录、断线或者接口变了，就用会话记录里的
    finally:
        timer.cancel()
        process.kill()
        process.wait()
        for pipe in (process.stdin, process.stdout):
            with contextlib.suppress(OSError):
                pipe.close()
    return None


def agy_quota(model: str) -> Optional[Quota]:
    """问 Antigravity 现在的额度，不跑模型，三四秒。Gemini 和 Claude 各算各的，都有 5 小时和每周两个窗口。"""
    family = "gemini" if model.startswith("gemini") else "3p"
    try:
        answer = subprocess.run([str(settings.AGY), "usage", "--json"], env={"PATH": "/usr/bin:/bin", "HOME": str(settings.AGY_HOME.parent), "LANG": "C.UTF-8"}, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", timeout=LIVE_SECONDS)
        buckets = {bucket["id"]: bucket for group in json.loads(answer.stdout)["command"]["data"]["groups"] for bucket in group["buckets"]}
        numbers = []
        for name in ("5h", "weekly"):
            bucket = buckets[f"{family}-{name}"]
            back = bucket.get("reset_time")  # 还没用过的窗口没有恢复时间；用光时剩余是 0，可能干脆不写
            numbers += [100 * (1 - float(bucket.get("remaining_fraction", 0 if back else 1))), datetime.fromisoformat(back.replace("Z", "+00:00")).timestamp() if back else 0.0]
        return Quota(*numbers, at=time.time())
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        return None


_asked: list = [0.0, None]  # 上次问实时额度的时间和结果


def quota_now() -> Optional[Quota]:
    """给页面看的额度。正在用 Codex 时会话记录就是新的；闲着时隔一阵问一次实时的，说用完了的话问得勤一些。"""
    newest = max(filter(None, (last_quota(), _asked[1])), key=lambda quota: quota.at, default=None)
    patience = 300 if newest is None or newest.used_up() else 1800
    if time.time() - max(newest.at if newest else 0, _asked[0]) > patience:
        _asked[0] = time.time()
        _asked[1] = live_quota() or _asked[1]
        newest = max(filter(None, (newest, _asked[1])), key=lambda quota: quota.at, default=None)
    return newest


# ------------------------------------------------------------------ 运行
@dataclass
class Run:
    """一次制作的记录，存在任务目录里。制作服务重启以后接着这里做。"""
    path: Path
    thread: str = ""
    minutes: float = 0.0  # 净用时，断线干等的时间不算
    stalled: float = 0.0  # 断线干等了多少分钟
    credits: float = 0.0
    window: float = 0.0  # 用掉 5 小时额度的百分之多少；别处同时在用的也会算进来
    week: float = 0.0  # 用掉每周额度的百分之多少
    attempts: int = 0
    reply: str = ""
    cut_short: str = ""  # 没有做完就停了的原因；交出去的是最近一次完整的版本
    prompt: str = ""  # 让它接着改已经交过的那一版时，要对它说的话；说过就清掉
    revise: str = ""  # 网页上「让 AI 接着改」那次请求的编号；同一次请求在制作服务重启后不再说一遍
    made: bool = False  # 这一轮 AI 已经说做完了，等着检查和挑毛病
    request: str = ""  # 正在照着改的那张单子；中途断了要再说一遍
    rounds: int = 0  # 交回去改过几轮
    flaws: list = field(default_factory=list)  # 最近一次挑出来的毛病
    found: int = 0  # 一共挑出过多少处
    looked: bool = False  # flaws 说的是不是现在这一版：改过以后、还没有再看时不是
    unseen: str = ""  # 没有看成的原因
    notes: list = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> "Run":
        try:
            return cls(path, **json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            return cls(path)

    def save(self) -> None:
        data = {key: value for key, value in vars(self).items() if key != "path"}
        self.path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def prepare_codex() -> None:
    """写好 Codex 的权限设置。登录文件只是链接：刷新登录时 Codex 会写回原来的位置，两边不会各用各的。"""
    readable = "\n".join(f'"{path}" = "read"' for path in READABLE)
    text = f"""# 由制作服务生成，每次启动都会重写
default_permissions = "live2d"

[permissions.live2d.filesystem]
":minimal" = "read"
":workspace_roots" = {{ "." = "write" }}
{readable}

# 无头浏览器要能建套接字；能连到哪里由 systemd 的地址过滤管
[permissions.live2d.network]
enabled = true
"""
    settings.CODEX_HOME.mkdir(parents=True, exist_ok=True)
    (settings.CODEX_HOME / "config.toml").write_text(text, encoding="utf-8")


def codex_ready() -> bool:
    return settings.CODEX.is_file() and (settings.CODEX_HOME / "auth.json").is_file()


def agy_ready() -> bool:
    return settings.AGY.is_file() and settings.AGY_HOME.is_dir()


class Clock:
    """算净用时。断线时 Codex 会等到恢复再自己接上，干等的时间另外记，不算在制作里。"""

    def __init__(self, run: Run, quiet: float = QUIET_SECONDS) -> None:
        self.run, self.quiet, self.worked, self.waited = run, quiet, run.minutes * 60, run.stalled * 60
        self.heard_at = time.monotonic()  # 最近一次有动静的时候
        self.busy = self.offline = False  # 有命令在跑；报过断线，还没有恢复

    def since(self) -> tuple[float, float]:
        """上次有动静到现在，（制作，干等）各多少秒。"""
        span = time.monotonic() - self.heard_at
        waiting = self.offline or (not self.busy and span > self.quiet)
        return (ANSWER_SECONDS, span - ANSWER_SECONDS) if waiting and span > ANSWER_SECONDS else (span, 0.0)

    def heard(self) -> None:
        worked, waited = self.since()
        self.worked, self.waited = self.worked + worked, self.waited + waited
        self.heard_at, self.offline = time.monotonic(), False

    def tick(self) -> None:
        worked, waited = self.since()
        self.run.minutes, self.run.stalled = (self.worked + worked) / 60, (self.waited + waited) / 60


def put(folder: Path, name: str, text: str) -> None:
    """往 AI 能改的目录里放一个小文件。目录或文件可能被换成指向别处的链接，所以不跟着链接走。"""
    try:
        home = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return
    partial = f".{uuid.uuid4().hex}"
    try:
        with os.fdopen(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=home), "w", encoding="utf-8") as file:
            file.write(text)
        os.replace(partial, name, src_dir_fd=home, dst_dir_fd=home)
    except OSError:
        pass
    finally:
        os.close(home)


class Session:
    """跑一轮 AI，同时报进度、看额度、听用户的停止。"""

    def __init__(self, task: Task, workdir: Path, run: Run, describe: Callable[[float, int], tuple[str, float]]) -> None:
        self.task, self.workdir, self.run, self.describe = task, workdir, run, describe
        self.log = task.folder / "agent"
        self.log.mkdir(exist_ok=True)
        self.progress = Tail(workdir / "work/progress.txt")
        self.messages: list[str] = []
        self.steps = 0
        self.quiet = QUIET_SECONDS
        self.clock, self.told, self.budget = Clock(run), "", 0.0  # budget：余额上限，没在花余额时是 0

    def tell_time(self) -> None:
        """AI 靠这个文件看自己做了多久、花了多少。它用 date 算会把断线的时间也算进去，以为超时就草草收尾。"""
        self.clock.tick()
        text = f"已经做了 {self.run.minutes:.0f} 分钟" + (f"（另外断线干等了 {self.run.stalled:.0f} 分钟，不算）" if self.run.stalled >= 1 else "") + "\n"
        if self.budget:  # 花到上限会被直接中断，让它自己留出收尾的余地
            text += f"余额花了 {self.run.credits // 10 * 10:.0f} 点，花到 {self.budget:.0f} 点会被中断，剩 40 点时就收尾\n"
        if text != self.told:
            put(self.workdir / "work", "clock.txt", text)
            self.told = text

    def watch(self) -> None:
        """AI 写进 work/progress.txt 的话原样给用户看；没写时用它自己的说明。"""
        stamp = f"{self.run.minutes:.0f} 分"
        written = self.progress.lines()
        said, self.messages = self.messages, []
        for text in written or ([] if self.run.notes and not said else said):
            self.run.notes.append(f"{stamp}　{' '.join(text.split())[:260]}")
        self.run.notes = self.run.notes[-40:]
        text, percent = self.describe(self.run.minutes, self.steps)
        if self.clock.offline:
            text = OFFLINE
        self.task.say(text, percent=percent, notes=list(self.run.notes), usage={"minutes": round(self.run.minutes), "credits": round(self.run.credits, 1)})

    def loop(self, command: list[str], env: dict, stdin: str, each: Callable[[], bool]) -> tuple[int, bool]:
        """跑到结束。each 每秒调用一次，返回 True 就中断。返回（退出码，是不是自己中断的）。"""
        events, errors = open(self.log / "events.jsonl", "ab"), open(self.log / "errors.txt", "ab")
        scope = f"live2d-agent-{uuid.uuid4().hex[:12]}"
        with events, errors:
            process = subprocess.Popen(scoped(command, scope), cwd=self.workdir, env=env, stdin=subprocess.PIPE, stdout=events, stderr=errors, start_new_session=True)
            process.stdin.write(stdin.encode("utf-8"))
            process.stdin.close()
            self.clock, last, interrupted = Clock(self.run, self.quiet), time.monotonic(), False
            try:
                while process.poll() is None:
                    time.sleep(1)
                    self.tell_time()
                    if self.task.stopped() or each():
                        interrupted = True
                        break
                    if time.monotonic() - last > 12:
                        last = time.monotonic()
                        self.watch()
                        self.run.save()
            finally:
                kill(process)
                sweep_scope(scope)
                each()
                self.clock.tick()
                self.watch()
                self.run.save()
        self.task.check()
        return process.returncode, interrupted


def effort_of(options: dict) -> str:
    """这一次用哪一档思考强度。"""
    return options["effort"] if options.get("effort") in settings.CODEX_EFFORTS else settings.CODEX_EFFORT


def run_codex(session: Session, prompt: str, pictures: list[Path], allowance: float) -> None:
    """跑到 AI 说做完为止。额度用完就等恢复再接着做；allowance 是这一次最多花多少余额。"""
    task, run = session.task, session.run
    events = Tail(session.log / "events.jsonl", os.path.getsize(session.log / "events.jsonl") if (session.log / "events.jsonl").is_file() else 0)
    live = live_quota()
    quota, opening, spent = live or last_quota() or Quota(), live and live.balance, run.credits
    balance = opening  # 上一次读到的余额
    seen = (quota.used, quota.week) if live else None
    resumed = bool(run.thread)  # 接着原来的对话做时，记录里前面那些是以前的
    record: Optional[Tail] = None
    problem, waits, commands = "", 0, set()

    def exhausted() -> bool:
        return quota.used_up() and run.credits >= allowance

    def each() -> bool:
        nonlocal record, opening, problem, seen, balance
        for line in events.lines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            item = event.get("item") or {}
            if event.get("type") == "error" and "Reconnecting" in str(event.get("message")):
                session.clock.offline = True
            elif event.get("type") != "error" and item.get("type") != "error":
                session.clock.heard()
            if item.get("type") == "command_execution":
                (commands.add if event.get("type") == "item.started" else commands.discard)(item.get("id"))
                session.clock.busy = bool(commands)
            if event.get("type") == "thread.started":
                run.thread = event["thread_id"]
            elif event.get("type") == "item.completed" and item.get("type") == "agent_message":
                run.reply = item.get("text") or ""
                session.messages.append(run.reply)
            elif event.get("type") == "item.completed":
                session.steps += 1
            elif event.get("type") in ("turn.failed", "error"):  # 断线重连也会报 error，之后还能接着做，所以成不成看退出码
                problem = str((event.get("error") or {}).get("message") or event.get("message") or "")[:300]
            elif event.get("type") == "turn.completed":
                problem = ""
        if record is None and run.thread:
            found = glob.glob(f"{settings.CODEX_HOME}/sessions/*/*/*/*{run.thread}.jsonl")
            record = Tail(Path(found[0]), os.path.getsize(found[0]) if resumed else 0) if found else None
        for line in record.lines() if record else []:
            if '"type":"response_item"' in line[:160]:
                session.clock.heard()
            if not quota.read(line):
                continue
            if quota.balance is not None:
                if balance is not None and opening is not None and quota.balance < balance and not quota.spending():
                    opening -= balance - quota.balance  # 额度没用完时余额变少，不是这次花的
                opening = quota.balance if opening is None else max(opening, quota.balance)
                run.credits = spent + opening - quota.balance
                balance = quota.balance
            if seen:  # 中途恢复或重置时数字会变小，只累计涨的部分
                run.window, run.week = run.window + max(0, quota.used - seen[0]), run.week + max(0, quota.week - seen[1])
            seen = (quota.used, quota.week)
        session.budget = allowance if quota.used_up() else 0.0
        return exhausted()

    while True:
        if exhausted():
            waits += 1
            if waits > MAX_WAITS:
                raise AgentError("额度恢复了几次都不够用，先停下。图层都留着，可以换个时间重新制作")
            wait_for_quota(task, quota, allowance if 0 < allowance <= run.credits else 0)
        problem = ""
        options = ["-m", settings.CODEX_MODEL, "-c", f'model_reasoning_effort="{effort_of(task.job["options"])}"', "-c", 'approval_policy="never"', "--skip-git-repo-check", "--disable", "image_generation", "--disable", "hooks", "--disable", "apps", "--json"]
        for path in pictures:
            options += ["-i", str(path)]
        command = ["node", settings.CODEX, "exec", *(["resume", run.thread] if run.thread else []), *options, "-"]
        code, interrupted = session.loop(command, {**environment(session.workdir), "CODEX_HOME": str(settings.CODEX_HOME)}, prompt, each)
        refused = code != 0 and "usage limit" in problem.lower()
        if interrupted or refused:
            if refused:  # 账号真的用完了，余额也没有了：剩下的余额上限不再有意义，只能等恢复
                quota.used, allowance = 100.0, 0.0
                if quota.resets_at <= time.time():  # 记下的恢复时间已经过了，说明是旧的，按不知道处理
                    quota.resets_at = 0.0
            pictures, prompt = [], "额度恢复了。先看一眼 work/ 和 out/ 现在的样子，从停下的地方接着做完。"
            continue
        if code == 0:
            return
        raise AgentError(f"Astra 中断了：{problem or f'退出码 {code}'}")


def wait_for_quota(task: Task, quota: Quota, spent: float = 0.0, ask: Optional[Callable[[], Optional[Quota]]] = None, limits: tuple[float, float] = (WINDOW_LIMIT, WEEK_LIMIT)) -> None:
    """spent 是已经花到的余额上限，没有到上限就是 0。用户随时可能在 ChatGPT 里重置额度，所以先问一次实时的，等的时候也隔一会儿问一次。
    等 Antigravity 的额度时，ask 是查它的办法。"""
    def recovered() -> bool:
        fresh = (ask or live_quota)()
        if fresh:
            vars(quota).update(vars(fresh))
        return bool(fresh) and not fresh.used_up(*limits)

    if recovered():
        return
    now = quota.now()
    if now.week >= limits[1]:
        back = time.strftime("%m 月 %d 日 %H:%M", time.localtime(now.week_resets_at))
        if ask:
            raise AgentError(f"这一周的 Antigravity 额度用完了，{back} 恢复")
        raise AgentError(f"余额花到了上限 {spent:.0f} 点，每周的 Codex 额度要到 {back} 才恢复" if spent else f"这一周的 Codex 额度用完了，{back} 恢复。也可以设一个余额上限接着做")
    until, asked = now.resets_at or time.time() + 1800, time.time()
    while time.time() < until + 45:
        task.check()
        if time.time() - asked > 300:
            asked = time.time()
            if recovered():
                return
        task.say(f"5 小时额度用完了，{time.strftime('%H:%M', time.localtime(until))} 恢复后自动接着做")
        time.sleep(3)
    quota.used, quota.resets_at = 0.0, 0.0


def reachable(host: str) -> bool:
    """能不能连上并完成加密握手。断线时域名照样解析得出来，要握手才看得出通不通。"""
    try:
        with socket.create_connection((host, 443), timeout=8) as plain, ssl.create_default_context().wrap_socket(plain, server_hostname=host):
            return True
    except OSError:
        return False


def wait_for_line(task: Task, run: Run, host: str) -> None:
    """等线路恢复。干等的时间另外记，不算在制作里。"""
    began, before = time.monotonic(), run.stalled
    while not reachable(host):
        task.check()
        task.say(OFFLINE)
        time.sleep(LINE_SECONDS)
        run.stalled = before + (time.monotonic() - began) / 60
        run.save()


def agy_model(options: dict) -> str:
    """这一次由哪个模型来做。"""
    return settings.AGY_MODELS.get(options.get("model"), settings.AGY_MODEL)


def looking_model(model: str) -> str:
    """看图挑毛病用同一个模型的 medium 档：实测和 xhigh 找到的一样多，十五分钟变四分钟。"""
    name, _, effort = model.rpartition("-")
    return f"{name}-medium" if effort in ("low", "high", "xhigh", "max") else model


def agy_command(run: Run, workdir: Path, prompt: str, model: str) -> list[str]:
    """Antigravity 命令行没有自己的沙箱，用 bwrap 包起来。"""
    home = "/home/agent"
    command = ["bwrap", "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--die-with-parent", "--ro-bind", "/usr", "/usr"]
    for name in ("bin", "lib", "lib64", "sbin"):
        command += ["--symlink", f"usr/{name}", f"/{name}"]
    command += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/home", "--dir", home, "--tmpfs", "/etc", "--tmpfs", "/opt"]
    for name in ("resolv.conf", "ssl", "fonts", "hosts", "nsswitch.conf", "ld.so.cache", "alternatives", "ca-certificates", "localtime"):
        if Path("/etc", name).exists():
            command += ["--ro-bind", str(Path("/etc", name).resolve()), f"/etc/{name}"]
    for path in (settings.CHROME.parent, settings.PYTHON, settings.NODE_MODULES, settings.EXAMPLE):
        command += ["--ro-bind", str(path), str(path)]
    command += ["--bind", str(workdir), str(workdir), "--bind", str(settings.AGY_HOME), f"{home}/.gemini", "--ro-bind", str(settings.AGY.resolve()), f"{home}/agy", "--chdir", str(workdir)]
    for key, value in {**environment(workdir), "HOME": home}.items():
        command += ["--setenv", key, value]
    return command + [f"{home}/agy", "--model", model, "--dangerously-skip-permissions", "--output-format", "stream-json", *(["--resume", run.thread] if run.thread else []), "--print", prompt]


def run_agy(session: Session, prompt: str) -> None:
    """跑到 AI 说做完为止。断线时它自己会重试一阵；放弃了就等线路恢复，额度用完就等额度恢复，再接着原来的对话做。"""
    run, log, model = session.run, session.log / "events.jsonl", agy_model(session.task.job["options"])
    events = Tail(log, os.path.getsize(log) if log.is_file() else 0)
    started, session.quiet = run.minutes, AGY_QUIET
    result, running, speaking, words = {}, set(), None, ""
    quota, asked = agy_quota(model), time.monotonic()

    def count() -> None:
        """记下又用掉了多少额度。中途恢复过的话数字会变小，只累计涨的部分。"""
        nonlocal quota, asked
        now, asked = agy_quota(model), time.monotonic()
        if now and quota:
            run.window, run.week = run.window + max(0, now.used - quota.used), run.week + max(0, now.week - quota.week)
        quota = now or quota

    def each() -> bool:
        nonlocal result, speaking, words
        if time.monotonic() - asked > AGY_COUNT:
            count()
        for line in events.lines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            step = event.get("step_update") or {}
            run.thread = event.get("conversation_id") or run.thread
            if step.get("step_type") == "error_message":
                session.clock.offline = True  # 连接出错，它自己会再试；有了下一步就算恢复
            else:
                session.clock.heard()
            if step.get("step_type") == "tool":
                (running.add if step.get("state") == "ACTIVE" else running.discard)(step.get("step_index"))
                session.clock.busy = bool(running)
                session.steps += step.get("state") == "DONE"
            if step.get("step_type") == "agent_response" and step.get("text_delta"):
                words = step["text_delta"] if step.get("step_index") != speaking else words + step["text_delta"]
                speaking = step.get("step_index")
            if event.get("event") == "result":
                result = event.get("result") or {}
                run.reply = words.strip() or result.get("response") or run.reply  # 结果里的回复把中途说的话也连在一起，只要最后一段
        return run.minutes - started > settings.AGY_MINUTES

    failures = waits = 0
    while True:
        result = {}
        running.clear()
        code, interrupted = session.loop(agy_command(run, session.workdir, prompt, model), {"PATH": "/usr/bin:/bin"}, "", each)
        count()
        if interrupted:
            raise AgentError(f"agy 做了 {settings.AGY_MINUTES} 分钟还没有做完，已经停下")
        if code == 0 and result.get("status") in (None, "", "SUCCESS"):
            return
        problem = " ".join(str(result.get("error") or result.get("response") or result.get("status") or f"退出码 {code}").split())[:300]
        print(f"[{session.task.id}] agy 停下了：{problem}", flush=True)
        if run.thread and quota and quota.used_up(*AGY_EMPTY):
            waits += 1
            if waits > MAX_WAITS:
                raise AgentError("额度恢复了几次都不够用，先停下。图层都留着，可以换个时间重新制作")
            wait_for_quota(session.task, quota, ask=lambda: agy_quota(model), limits=AGY_EMPTY)
            prompt = "额度恢复了。先看一眼 work/ 和 out/ 现在的样子，从停下的地方接着做完。"
            continue
        if not run.thread or failures == AGY_RESUMES:
            raise AgentError(f"agy 中断了：{problem}")
        if reachable(AGY_HOST):  # 线路是通的，多半是对方一时忙，隔一会儿再试
            pause(session.task, min(300, RETRY_SECONDS * 2 ** failures))
        else:
            wait_for_line(session.task, run, AGY_HOST)
        failures += 1
        prompt = "刚才断线了。先看一眼 work/ 和 out/ 现在的样子，从停下的地方接着做完。"


def ask(task: Task, run: Run, folder: Path, prompt: str, pictures: list[Path], shape: dict) -> dict:
    """另开一个对话问一次：只看得到给它的图，不知道成品是怎么做出来的。回答是照 shape 填好的 JSON。
    由谁制作就问谁，用的是同一份额度，也一起记账：没有余额可花时先等额度恢复，断线了等线路恢复再问。"""
    options, by_agy = task.job["options"], task.job["options"].get("agent") == "agy"
    allowance = float(options.get("credits") or 0)
    meter = (lambda: agy_quota(agy_model(options))) if by_agy else live_quota
    before = meter() or (None if by_agy else last_quota())
    if before and not by_agy and before.used_up() and run.credits >= allowance:
        wait_for_quota(task, before, allowance if 0 < allowance <= run.credits else 0)
        before = meter()
    if before and by_agy and before.used_up(*AGY_EMPTY):
        wait_for_quota(task, before, ask=meter, limits=AGY_EMPTY)
        before = meter()
    began, waited = time.monotonic(), run.stalled
    try:
        for attempt in range(ASK_TRIES):
            try:
                return ask_once(options, folder, prompt, pictures, shape, task.stopped)
            except AgentError as problem:
                task.check()
                print(f"[{task.id}] 看图的人没有回答：{problem}", flush=True)
                if attempt == ASK_TRIES - 1:
                    raise
                if reachable(AGY_HOST if by_agy else CODEX_HOST):
                    pause(task, RETRY_SECONDS * (attempt + 1))
                else:
                    wait_for_line(task, run, AGY_HOST if by_agy else CODEX_HOST)
    finally:
        run.minutes += max(0.0, (time.monotonic() - began) / 60 - (run.stalled - waited))
        after = meter()
        if before and after:
            run.window, run.week = run.window + max(0, after.used - before.used), run.week + max(0, after.week - before.week)
            if before.balance is not None and after.balance is not None and after.spending():  # 额度中途恢复或在账户里重置时，余额的变化不是这次问话花的
                run.credits += max(0.0, before.balance - after.balance)
        run.save()


def ask_once(options: dict, folder: Path, prompt: str, pictures: list[Path], shape: dict, stopped: Callable[[], bool] = lambda: False) -> dict:
    folder.mkdir(parents=True, exist_ok=True)
    answer, log, by_agy = folder / "answer.json", folder / "ask.jsonl", options.get("agent") == "agy"
    answer.unlink(missing_ok=True)
    if by_agy:
        listed = "\n".join(f"{index}. {path.relative_to(folder)}" for index, path in enumerate(pictures, 1))
        prompt += f"\n\n图都在当前目录，按次序一张张打开看：\n{listed}\n\n只回复一个 JSON 对象，不要代码块标记，不要别的话，格式照这个 JSON Schema：\n{json.dumps(shape, ensure_ascii=False)}"
        command, variables = agy_command(Run(folder / "run.json"), folder, prompt, looking_model(agy_model(options))), {"PATH": "/usr/bin:/bin"}
    else:
        (folder / "shape.json").write_text(json.dumps(shape, ensure_ascii=False), encoding="utf-8")
        command = ["node", settings.CODEX, "exec", "-m", settings.CODEX_MODEL, "-c", f'model_reasoning_effort="{ASK_EFFORT}"', "-c", 'approval_policy="never"', "--skip-git-repo-check", "--ephemeral", "--disable", "image_generation", "--disable", "hooks", "--disable", "apps", "--json", "--output-schema", folder / "shape.json", "--output-last-message", answer]
        for path in pictures:
            command += ["-i", str(path)]
        command, variables = [*command, "-"], {**environment(folder), "CODEX_HOME": str(settings.CODEX_HOME)}
    scope, began = f"live2d-agent-{uuid.uuid4().hex[:12]}", time.monotonic()
    with open(log, "wb") as events, open(folder / "ask_errors.txt", "wb") as errors:
        process = subprocess.Popen(scoped(command, scope), cwd=folder, env=variables, stdin=subprocess.PIPE, stdout=events, stderr=errors, start_new_session=True)
        try:
            with contextlib.suppress(BrokenPipeError):
                process.stdin.write(b"" if by_agy else prompt.encode("utf-8"))
                process.stdin.close()
            while process.poll() is None and not stopped() and time.monotonic() - began < ASK_SECONDS:
                time.sleep(.5)
        finally:
            kill(process)
            sweep_scope(scope)
    text, problem = answer.read_text(encoding="utf-8") if answer.is_file() else "", ""
    for line in Tail(log).lines():
        with contextlib.suppress(ValueError, AttributeError):
            event = json.loads(line)
            result = event.get("result") if event.get("event") == "result" else None
            if result:
                text, problem = result.get("response") or text, result.get("error") or ""
            elif event.get("type") in ("turn.failed", "error"):
                problem = str((event.get("error") or {}).get("message") or event.get("message") or "")
    found = text[text.find("{"):text.rfind("}") + 1]
    try:
        reply = json.loads(found)
    except ValueError:
        late = time.monotonic() - began >= ASK_SECONDS
        raise AgentError(" ".join((problem or ("等了太久" if late else f"没有回答，退出码 {process.returncode}")).split())[:200]) from None
    return reply


def pause(task: Task, seconds: float) -> None:
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        task.check()
        time.sleep(1)
