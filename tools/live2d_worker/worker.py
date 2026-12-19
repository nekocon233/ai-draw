"""Live2D 制作服务：在主机上领任务，拆层、重画部件、让 AI 制作，再把结果交回 ai-draw。

  python worker.py            一直运行（由 systemd 启动，见 install.sh）
  python worker.py --check    只检查各项能力，不领任务

用 aidraw 命令行保存的访问令牌登录，只领得到那个账号的任务。后端重启时自己等着，手上的活不断；
自己重启时，没做完的任务回到队列，接着上次停下的地方做。
"""
import argparse
import json
import shutil
import signal
import sys
import threading
import time
import traceback
from typing import Callable, Optional

import action
import agents
import build
import nano
import redraw
import seethrough
import settings
import split
from backend import Backend, BackendError, NotMine
from task import Task

ABILITY_SECONDS = 120
HANDLERS: dict[str, Callable[[Task], None]] = {
    "split": split.run, "redraw": redraw.run,
    "build": lambda task: (action.run if task.job.get("kind") == "action" else build.run)(task),  # 给做好的角色加动作，也在制作这条线上
}


def look_around() -> dict:
    quota = agents.quota_now()
    return {"seethrough": seethrough.available(), "nanobanana": nano.available(), "astra": agents.codex_ready(), "agy": agents.agy_ready(), "quota": quota.summary() if quota else None}


class Worker:
    def __init__(self) -> None:
        self.abilities: dict = {}
        self.busy: dict[str, str] = {}

    def refresh(self) -> None:
        while True:
            try:
                self.abilities = look_around()
                self.sweep()
            except Exception:  # 查不到能力不影响手上的活
                traceback.print_exc()
            time.sleep(ABILITY_SECONDS)

    def sweep(self) -> None:
        """清掉两周没动过的任务目录和 AI 会话记录（一次一百多兆）。做好的图和工程都在 ai-draw 里。"""
        old = lambda path: time.time() - path.stat().st_mtime > settings.KEEP_DAYS * 86400
        for folder in settings.JOBS.iterdir():
            if folder.name not in self.busy.values() and old(folder):
                shutil.rmtree(folder, ignore_errors=True)
        for record in settings.CODEX_HOME.glob("sessions/*/*/*/*.jsonl"):
            if old(record):
                record.unlink(missing_ok=True)

    def work(self, stage: str, first: Optional[dict] = None) -> None:
        """三种活各一条线：画图和制作互不等待，重画单件能插在拆层的两张图之间。"""
        backend, job, quiet = Backend(), first, False
        while True:
            try:
                job = job or backend.claim([stage], self.abilities)
                quiet = False
            except Exception as error:  # 包括回答只收到一半、解析不了；这条线停了就再也领不到这类任务
                if not quiet:
                    print(f"[{stage}] 连不上 ai-draw，等它恢复：{error}", flush=True)
                quiet = True
                time.sleep(5)
                continue
            if job:
                self.handle(backend, stage, job)
                job = None

    def handle(self, backend: Backend, stage: str, job: dict) -> None:
        started, name = time.monotonic(), job["job_id"]
        self.busy[stage] = name
        print(f"[{name}] 开始 {stage}：{job['name']}", flush=True)
        task = None
        try:
            task = Task(backend, job)
            HANDLERS[stage](task)
        except NotMine:
            print(f"[{name}] 任务已经不归这里做", flush=True)
        except Exception as error:
            traceback.print_exc()
            try:
                backend.release(name, error=f"制作服务出错了：{str(error)[:300] or type(error).__name__}")
            except BackendError as problem:
                print(f"[{name}] 没能交回：{problem}", flush=True)
        finally:
            if task:
                task.close()
            self.busy.pop(stage, None)
            print(f"[{name}] 结束 {stage}，用了 {(time.monotonic() - started) / 60:.1f} 分钟", flush=True)

    def run(self) -> None:
        settings.JOBS.mkdir(parents=True, exist_ok=True)
        build.install_kit()
        agents.prepare_codex()
        self.abilities = look_around()
        print(f"制作服务已启动：{settings.NAME}，能力 {json.dumps(self.abilities, ensure_ascii=False)}", flush=True)
        backend, first = Backend(), None
        while True:
            try:
                first = backend.claim(["split"], self.abilities, restarted=True, wait=0)
                break
            except BackendError as error:
                print(f"连不上 ai-draw，等它恢复：{error}", flush=True)
                time.sleep(5)
        threading.Thread(target=self.refresh, daemon=True, name="abilities").start()
        for stage in HANDLERS:
            threading.Thread(target=self.work, args=(stage, first if stage == "split" else None), daemon=True, name=stage).start()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.check:
        found = look_around()
        print(json.dumps(found, ensure_ascii=False, indent=2))
        return 0 if found["seethrough"] or found["nanobanana"] else 1
    Worker().run()
    ending = threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: ending.set())
    ending.wait()
    print("收到停止信号，没做完的任务下次启动后接着做", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
