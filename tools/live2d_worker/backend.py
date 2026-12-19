"""和 ai-draw 后端说话：领任务、报进度、传文件、交工程。用 aidraw 命令行保存的访问令牌登录。"""
import json
import sys
import time
from typing import Any, Optional

import requests

import settings

sys.path.insert(0, str(settings.REPO / "tools/aidraw"))
from aidraw_cli.client import Client, error_detail  # noqa: E402
from aidraw_cli.config import load_config, load_token  # noqa: E402


class BackendError(RuntimeError):
    pass


class NotMine(BackendError):
    """任务已经不归这里做：用户删了它，或后端以为这里断线了。"""


class Backend:
    """一个线程用一个，requests 的会话不能跨线程共用。"""

    def __init__(self) -> None:
        config = load_config()
        if settings.API:
            config["api_url"] = settings.API
        self.client = Client(config, load_token())

    def call(self, method: str, path: str, *, patience: float = 900, timeout: float = 120, **kwargs) -> Any:
        """后端正在重启或网络断开时一直重试，最多 patience 秒。这里的请求重复发都没有坏处。"""
        started, delay = time.monotonic(), 1.0
        while True:
            try:
                response = self.client.http.request(method, self.client.url(path), headers=self.client._headers(True), timeout=timeout, **kwargs)
                if response.status_code not in (502, 503, 504):
                    answer = response.json() if response.ok else None
                    break
                problem = f"HTTP {response.status_code}"
            except (requests.RequestException, ValueError) as error:  # 后端重启时回答可能只收到一半
                problem = str(error)
            if time.monotonic() - started > patience:
                raise BackendError(f"一直连不上 ai-draw：{problem[:200]}")
            time.sleep(delay)
            delay = min(delay * 2, 15)
        if response.status_code in (404, 409):
            raise NotMine(error_detail(response))
        if not response.ok:
            raise BackendError(f"{response.status_code} {error_detail(response)}")
        return answer

    def claim(self, accept: list[str], abilities: dict, *, restarted: bool = False, wait: float = 25) -> Optional[dict]:
        body = {"worker": settings.NAME, "accept": accept, "abilities": abilities, "restarted": restarted, "wait": wait}
        return self.call("POST", "/api/live2d/worker/claim", json=body, timeout=60, patience=0)["job"]

    def progress(self, job_id: str, **fields) -> bool:
        """返回 True 表示用户要求停下。"""
        return bool(self.call("POST", f"/api/live2d/worker/jobs/{job_id}/progress", json={"worker": settings.NAME, **fields}, timeout=30)["stop"])

    def upload(self, job_id: str, path: str, data: bytes) -> str:
        return self.call("POST", f"/api/live2d/worker/jobs/{job_id}/files", data={"path": path}, files={"file": ("image.png", data, "image/png")})["file"]

    def release(self, job_id: str, *, layers: Optional[dict] = None, error: Optional[str] = None) -> None:
        self.call("POST", f"/api/live2d/worker/jobs/{job_id}/release", json={"layers": layers, "error": error[:1000] if error else None})

    def deliver(self, job_id: str, bundle: bytes, report: dict) -> Optional[str]:
        try:
            return self.call("POST", f"/api/live2d/worker/jobs/{job_id}/project", data={"report": json.dumps(report, ensure_ascii=False)}, files={"file": ("project.zip", bundle, "application/zip")}, timeout=300)["project_id"]
        except NotMine:
            # 上一次其实收到了，只是没来得及回答
            job = self.call("GET", f"/api/live2d/jobs/{job_id}")
            if job["status"] == "done":
                return job["project_id"]
            raise

    def deliver_action(self, job_id: str, package: bytes, report: dict) -> Optional[str]:
        """交新动作，由 ai-draw 并进工程。返回加进去的动作编号。"""
        try:
            return self.call("POST", f"/api/live2d/worker/jobs/{job_id}/action", data={"report": json.dumps(report, ensure_ascii=False)}, files={"file": ("action.zip", package, "application/zip")}, timeout=300)["action"]
        except NotMine:
            # 上一次其实收到了，只是没来得及回答
            job = self.call("GET", f"/api/live2d/jobs/{job_id}")
            if job["status"] == "done":
                return job.get("action")
            raise

    def project(self, project_id: str) -> dict:
        return self.call("GET", f"/api/live2d/projects/{project_id}")

    def download(self, url: str) -> bytes:
        """/uploads 下的文件不用登录。"""
        return self.client.request("GET", url, auth=False, timeout=120, attempts=8).content
