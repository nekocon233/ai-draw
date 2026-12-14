"""手上的一个任务：工作目录、进度、停止信号、图层文件。"""
import io
import threading
import time
from pathlib import Path
from typing import Optional

import numpy as np
from PIL import Image

import settings
from backend import Backend, BackendError, NotMine

BEAT_SECONDS = 10


class Stopped(Exception):
    """用户按了停止，或者任务已经不归这里做。"""


def to_png(picture: np.ndarray) -> bytes:
    data = io.BytesIO()
    Image.fromarray(picture).save(data, format="PNG")
    return data.getvalue()


class Task:
    """进度在单独的线程里报，画图和 AI 制作时不会因为忙而被当成断线。"""

    def __init__(self, backend: Backend, job: dict, pulse: Optional[Backend] = None) -> None:
        self.backend, self.job, self.id = backend, job, job["job_id"]
        self.folder: Path = settings.JOBS / self.id
        self.folder.mkdir(parents=True, exist_ok=True)
        self.lost = False
        self._pulse, self._state, self._lock = pulse or Backend(), {}, threading.Lock()
        self._changed, self._stop, self._closed = threading.Event(), threading.Event(), threading.Event()
        self._thread = threading.Thread(target=self._beat, daemon=True, name=f"beat-{self.id[-6:]}")
        self._thread.start()

    # ---------------------------------------------------------------- 进度
    def say(self, text: Optional[str] = None, percent: Optional[float] = None, notes: Optional[list] = None, usage: Optional[dict] = None) -> None:
        fresh = {key: value for key, value in (("text", text), ("percent", percent), ("notes", notes), ("usage", usage)) if value is not None}
        with self._lock:
            if all(self._state.get(key) == value for key, value in fresh.items()):
                return
            self._state.update(fresh)
        self._changed.set()

    def _beat(self) -> None:
        while not self._closed.is_set():
            self._changed.wait(BEAT_SECONDS)
            self._changed.clear()
            if self._closed.is_set():
                return
            with self._lock:
                state = dict(self._state)
            try:
                if self._pulse.progress(self.id, **state):
                    self._stop.set()
            except NotMine:
                self.lost = True
                self._stop.set()
                return
            except BackendError as error:
                print(f"[{self.id}] 报进度失败：{error}", flush=True)
            time.sleep(1)  # 连着的几次更新合成一次

    def show(self, *, layers: Optional[dict] = None, options: Optional[dict] = None) -> None:
        """马上让用户看到新画好的图层。"""
        with self._lock:
            state = dict(self._state)
        if self.backend.progress(self.id, **state, **({"layers": layers} if layers else {}), **({"options": options} if options else {})):
            self._stop.set()

    def stopped(self) -> bool:
        return self._stop.is_set()

    def check(self) -> None:
        if self._stop.is_set():
            raise Stopped

    def close(self) -> None:
        self._closed.set()
        self._changed.set()
        self._thread.join(timeout=40)

    # ---------------------------------------------------------------- 文件
    def source(self) -> Path:
        """原图。用文件名里的内容编码区分，重新抠过背景就是另一个文件。"""
        path = self.folder / Path(self.job["source_image"]).name
        if not path.is_file():
            self._save(path, self.backend.download(self.job["source_image"]))
        return path

    def upload(self, name: str, picture: np.ndarray) -> str:
        """name 例如 layers/tail。返回写进图层记录的路径，本地也留一份。"""
        data = to_png(picture)
        path = self.backend.upload(self.id, f"{name}.png", data)
        self._save(self.folder / path, data)
        return path

    def picture(self, file: str) -> np.ndarray:
        """读一张图层。用户上传的、或换了机器的，本地没有就下载。"""
        path = self.folder / file
        if not path.is_file():
            self._save(path, self.backend.download(self.job["base_url"] + file))
        with Image.open(path) as image:
            return np.array(image.convert("RGBA"))

    @staticmethod
    def _save(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(f".{path.name}.part")
        partial.write_bytes(data)
        partial.replace(path)
