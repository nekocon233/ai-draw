"""Lightweight GPU coordinator & lease broker for a shared Windows/Linux GPU host.

Zero third-party dependencies (Python 3.10+ stdlib only). Keeps memory overhead minimal
(<30 MB) while exposing:
  - GET  /health               -> liveness check
  - GET  /status               -> real-time NVSMI + ComfyUI VRAM split, game/load detection, leases
  - POST /leases               -> acquire an exclusive lease (optionally frees ComfyUI VRAM)
  - POST /leases/{id}/heartbeat-> extend an active lease TTL
  - DELETE /leases/{id}        -> release a lease
  - POST /comfyui/free         -> ask local ComfyUI to unload models & free VRAM
  - POST /pause                -> pause/resume broker schedulability (persisted to state.json)
"""
from __future__ import annotations

import ctypes
import hmac
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("gpu-broker")

DEFAULT_GAME_PATH_HINTS = (
    r"\mihoyo launcher\games\\",
    r"\steamapps\common\\",
    r"\epic games\\",
    r"\riot games\\",
    r"\blizzard\\",
    r"\ubisoft\\",
    r"\ea games\\",
    r"\xboxgames\\",
    r"\wegameapps\\",
    r"\wuthering waves\\",
)

DEFAULT_GAME_EXACT_NAMES = frozenset({
    "zenlesszonezero.exe",
    "yuanshen.exe",
    "genshinimpact.exe",
    "starrail.exe",
    "client-win64-shipping.exe",
    "cyberpunk2077.exe",
    "eldenring.exe",
    "b1-win64-shipping.exe",
    "bg3.exe",
    "bg3_dx11.exe",
    "valorant-win64-shipping.exe",
    "cs2.exe",
    "dota2.exe",
    "league of legends.exe",
    "narakabladepoint.exe",
    "monsterhunterwilds.exe",
    "monsterhunterworld.exe",
    "gta5.exe",
    "rdr2.exe",
    "palworld-win64-shipping.exe",
    "helldivers2.exe",
    "unrealeditor.exe",
})

DEFAULT_IGNORED_PROCESS_NAMES = frozenset({
    "wallpaper64.exe",
    "wallpaper32.exe",
    "steamwebhelper.exe",
    "steam.exe",
    "gameoverlayui.exe",
    "zfgamebrowser.exe",
    "dwm.exe",
    "explorer.exe",
    "chrome.exe",
    "msedge.exe",
    "msedgewebview2.exe",
    "firefox.exe",
    "feishu.exe",
    "weixin.exe",
    "wechatappex.exe",
    "qq.exe",
    "cloudmusic.exe",
    "snipaste.exe",
    "eagle.exe",
    "nvidia overlay.exe",
    "nvcontainer.exe",
    "lghub_system_tray.exe",
    "hipsdaemon.exe",
    "baidunetdiskunite.exe",
    "edgegameassist.exe",
    "python.exe",
    "pythonw.exe",
    "python3.exe",
})

DEFAULT_IGNORED_PATH_HINTS = (
    r"\wallpaper_engine\\",
    r"\lossless scaling\\",
)


def _load_json_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        logger.warning("Failed to read %s: %s", path, exc)
        return {}


def _save_json_file(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _run_nvidia_smi(args: list[str], timeout: float = 4.0) -> str:
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "timeout": timeout,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    proc = subprocess.run(["nvidia-smi", *args], **kwargs)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"nvidia-smi exited with {proc.returncode}")
    return proc.stdout


def query_gpu_metrics() -> dict[str, Any]:
    out = _run_nvidia_smi([
        "--query-gpu=name,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu",
        "--format=csv,noheader,nounits",
    ])
    first = next((line.strip() for line in out.splitlines() if line.strip()), "")
    parts = [part.strip() for part in first.split(",")]
    if len(parts) < 6:
        raise RuntimeError(f"Unexpected nvidia-smi output: {first!r}")
    return {
        "gpu_name": parts[0],
        "vram_total_mb": int(float(parts[1])),
        "vram_used_mb": int(float(parts[2])),
        "vram_free_mb": int(float(parts[3])),
        "gpu_util_pct": int(float(parts[4])),
        "temperature_c": int(float(parts[5])),
    }


def query_gpu_processes() -> list[dict[str, Any]]:
    try:
        out = _run_nvidia_smi([
            "--query-compute-apps=pid,process_name,used_memory",
            "--format=csv,noheader,nounits",
        ])
    except Exception:
        return []
    items: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 2:
            continue
        try:
            pid = int(parts[0])
        except ValueError:
            continue
        full_path = parts[1]
        name = Path(full_path.replace("\\", "/")).name
        mem_mb: Optional[int] = None
        if len(parts) >= 3 and re.fullmatch(r"\d+(\.\d+)?", parts[2]):
            mem_mb = int(float(parts[2]))
        key = (pid, full_path.lower())
        if key in seen:
            continue
        seen.add(key)
        items.append({"pid": pid, "name": name, "path": full_path, "used_vram_mb": mem_mb})
    return items


def find_listening_pid(port: int) -> Optional[int]:
    """Return the OS PID listening on local TCP `port` (Windows netstat fast path)."""
    if os.name != "nt":
        return None
    try:
        proc = subprocess.run(
            ["netstat", "-ano", "-p", "tcp"],
            capture_output=True,
            text=True,
            timeout=3.0,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        )
        if proc.returncode != 0:
            return None
        suffix = f":{port}"
        for raw in proc.stdout.splitlines():
            parts = raw.split()
            if len(parts) >= 5 and parts[0].upper() == "TCP" and parts[3].upper() == "LISTENING":
                if parts[1].endswith(suffix):
                    return int(parts[4])
    except Exception:
        return None
    return None


def query_windows_pid_dedicated_vram_mb(pid: int) -> Optional[int]:
    """Query exact per-process Dedicated GPU Memory via Windows PDH (captures comfy-aimdo & cudaMallocAsync)."""
    if os.name != "nt" or not pid:
        return None
    try:
        pdh = ctypes.windll.pdh
        PDH_HQUERY = ctypes.c_void_p
        PDH_HCOUNTER = ctypes.c_void_p
        PDH_STATUS = ctypes.c_uint32
        PDH_FMT_DOUBLE = 0x00000200
        PDH_MORE_DATA = 0x800007D2

        pdh.PdhOpenQueryW.argtypes = [ctypes.c_wchar_p, ctypes.c_size_t, ctypes.POINTER(PDH_HQUERY)]
        pdh.PdhOpenQueryW.restype = PDH_STATUS
        pdh.PdhAddEnglishCounterW.argtypes = [
            PDH_HQUERY, ctypes.c_wchar_p, ctypes.c_size_t, ctypes.POINTER(PDH_HCOUNTER),
        ]
        pdh.PdhAddEnglishCounterW.restype = PDH_STATUS
        pdh.PdhCollectQueryData.argtypes = [PDH_HQUERY]
        pdh.PdhCollectQueryData.restype = PDH_STATUS
        pdh.PdhGetFormattedCounterArrayW.argtypes = [
            PDH_HCOUNTER, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_ulong), ctypes.c_void_p,
        ]
        pdh.PdhGetFormattedCounterArrayW.restype = PDH_STATUS
        pdh.PdhCloseQuery.argtypes = [PDH_HQUERY]
        pdh.PdhCloseQuery.restype = PDH_STATUS

        class PDH_FMT_COUNTERVALUE(ctypes.Structure):
            _fields_ = [("CStatus", ctypes.c_ulong), ("doubleValue", ctypes.c_double)]

        class PDH_FMT_COUNTERVALUE_ITEM_W(ctypes.Structure):
            _fields_ = [("szName", ctypes.c_wchar_p), ("FmtValue", PDH_FMT_COUNTERVALUE)]

        query = PDH_HQUERY()
        if pdh.PdhOpenQueryW(None, 0, ctypes.byref(query)) != 0:
            return None
        try:
            counter = PDH_HCOUNTER()
            path = f"\\GPU Process Memory(pid_{pid}_*)\\Dedicated Usage"
            if pdh.PdhAddEnglishCounterW(query, path, 0, ctypes.byref(counter)) != 0:
                return 0
            if pdh.PdhCollectQueryData(query) != 0:
                return None
            buf_size = ctypes.c_ulong(0)
            item_count = ctypes.c_ulong(0)
            status = pdh.PdhGetFormattedCounterArrayW(
                counter, PDH_FMT_DOUBLE, ctypes.byref(buf_size), ctypes.byref(item_count), None
            )
            if status == 0 and item_count.value == 0:
                return 0
            if status != PDH_MORE_DATA or buf_size.value == 0:
                return 0
            raw_buf = ctypes.create_string_buffer(buf_size.value)
            status = pdh.PdhGetFormattedCounterArrayW(
                counter, PDH_FMT_DOUBLE, ctypes.byref(buf_size), ctypes.byref(item_count), raw_buf
            )
            if status != 0:
                return None
            items = ctypes.cast(raw_buf, ctypes.POINTER(PDH_FMT_COUNTERVALUE_ITEM_W))
            total_bytes = 0.0
            for idx in range(item_count.value):
                item = items[idx]
                if item.FmtValue.CStatus == 0 and item.FmtValue.doubleValue > 0:
                    total_bytes += item.FmtValue.doubleValue
            return int(round(total_bytes / (1024 * 1024)))
        finally:
            pdh.PdhCloseQuery(query)
    except Exception:
        return None


def detect_game_processes(
    processes: list[dict[str, Any]],
    *,
    extra_game_names: set[str] | None = None,
    extra_ignored_names: set[str] | None = None,
) -> list[str]:
    game_names = DEFAULT_GAME_EXACT_NAMES | {n.lower() for n in (extra_game_names or set())}
    ignored_names = DEFAULT_IGNORED_PROCESS_NAMES | {n.lower() for n in (extra_ignored_names or set())}
    found: list[str] = []
    seen: set[str] = set()
    for item in processes:
        name = str(item.get("name", ""))
        lower_name = name.lower()
        lower_path = str(item.get("path", "")).lower().replace("/", "\\")
        if lower_name in ignored_names:
            continue
        if any(hint in lower_path for hint in DEFAULT_IGNORED_PATH_HINTS):
            continue
        is_game = lower_name in game_names or any(hint in lower_path for hint in DEFAULT_GAME_PATH_HINTS)
        if is_game and lower_name not in seen:
            seen.add(lower_name)
            found.append(name)
    return found


def http_json(url: str, *, method: str = "GET", body: Optional[dict[str, Any]] = None, timeout: float = 3.0) -> Any:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8", errors="replace"))


class BrokerState:
    def __init__(self, config: dict[str, Any], state_path: Path):
        self.config = config
        self.state_path = state_path
        self.token: str = str(config.get("token") or os.environ.get("BROKER_TOKEN") or "")
        self.comfyui_url: str = str(config.get("comfyui_url") or "http://127.0.0.1:8188").rstrip("/")
        self.idle_free_seconds: float = float(config.get("idle_free_seconds", 180))
        self.idle_free_min_vram_mb: int = int(config.get("idle_free_min_vram_mb", 1024))
        self.high_util_pct: int = int(config.get("high_util_pct", 35))
        self.poll_interval: float = float(config.get("poll_interval_seconds", 2.0))
        self.extra_game_names: set[str] = set(config.get("game_processes", []))
        self.extra_ignored_names: set[str] = set(config.get("ignored_processes", []))

        self._lock = threading.RLock()
        persisted = _load_json_file(state_path)
        self.paused: bool = bool(persisted.get("paused", False))
        self.leases: dict[str, dict[str, Any]] = {}
        self._util_window: deque[tuple[float, int, bool]] = deque(maxlen=5)
        self._last_comfyui_busy_at: float = time.time()
        self._idle_freed_for_cycle: bool = False
        self._comfyui_pid: Optional[int] = None
        self._comfyui_pid_checked_at: float = 0.0
        self._cached_snapshot: Optional[dict[str, Any]] = None
        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._monitor_loop, daemon=True)

    def start(self) -> None:
        self.refresh_snapshot()
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._thread.join(timeout=3.0)

    def _persist_state(self) -> None:
        try:
            _save_json_file(self.state_path, {"paused": self.paused})
        except Exception as exc:
            logger.warning("Failed to persist broker state: %s", exc)

    def _prune_leases_locked(self, now: float) -> None:
        expired = [lid for lid, item in self.leases.items() if item["expires_at"] <= now]
        for lid in expired:
            removed = self.leases.pop(lid)
            logger.info("Lease expired: %s owner=%s purpose=%s", lid, removed["owner"], removed["purpose"])

    def _probe_comfyui(self) -> dict[str, Any]:
        info: dict[str, Any] = {
            "online": False,
            "running_count": 0,
            "pending_count": 0,
            "torch_vram_total_mb": 0,
            "torch_vram_free_mb": 0,
            "comfy_vram_free_mb": 0,
        }
        try:
            stats = http_json(f"{self.comfyui_url}/system_stats", timeout=2.5)
            devices = stats.get("devices") or []
            if devices:
                dev = devices[0]
                info["torch_vram_total_mb"] = int(round(float(dev.get("torch_vram_total", 0)) / (1024 * 1024)))
                info["torch_vram_free_mb"] = int(round(float(dev.get("torch_vram_free", 0)) / (1024 * 1024)))
                info["comfy_vram_free_mb"] = int(round(float(dev.get("vram_free", 0)) / (1024 * 1024)))
            info["online"] = True
        except Exception:
            return info

        try:
            queue = http_json(f"{self.comfyui_url}/queue", timeout=2.5)
            info["running_count"] = len(queue.get("queue_running") or [])
            info["pending_count"] = len(queue.get("queue_pending") or [])
        except Exception:
            pass

        # On Windows with cudaMallocAsync + comfy-aimdo, torch_vram_total misses aimdo allocations.
        # Query exact per-process Dedicated GPU Memory via PDH using the PID bound to ComfyUI's port.
        now = time.time()
        if os.name == "nt":
            parsed = urllib.parse.urlsplit(self.comfyui_url)
            port = parsed.port or 8188
            if self._comfyui_pid is None or (now - self._comfyui_pid_checked_at) >= 15.0:
                self._comfyui_pid = find_listening_pid(port)
                self._comfyui_pid_checked_at = now
            if self._comfyui_pid:
                pdh_mb = query_windows_pid_dedicated_vram_mb(self._comfyui_pid)
                if pdh_mb is not None:
                    info["process_vram_mb"] = pdh_mb
                    info["torch_vram_total_mb"] = max(info["torch_vram_total_mb"], pdh_mb)
        return info

    def free_comfyui_vram(self, *, unload_models: bool = True, free_memory: bool = True) -> dict[str, Any]:
        try:
            http_json(
                f"{self.comfyui_url}/free",
                method="POST",
                body={"unload_models": unload_models, "free_memory": free_memory},
                timeout=10.0,
            )
            logger.info("Triggered ComfyUI /free (unload_models=%s, free_memory=%s)", unload_models, free_memory)
            return {"ok": True, "freed": True}
        except Exception as exc:
            logger.warning("ComfyUI /free failed: %s", exc)
            return {"ok": False, "freed": False, "error": str(exc)}

    def refresh_snapshot(self) -> dict[str, Any]:
        now = time.time()
        try:
            gpu = query_gpu_metrics()
            gpu_ok = True
            gpu_error = None
        except Exception as exc:
            gpu = {
                "gpu_name": "unknown",
                "vram_total_mb": 0,
                "vram_used_mb": 0,
                "vram_free_mb": 0,
                "gpu_util_pct": 0,
                "temperature_c": 0,
            }
            gpu_ok = False
            gpu_error = str(exc)

        processes = query_gpu_processes() if gpu_ok else []
        game_processes = detect_game_processes(
            processes,
            extra_game_names=self.extra_game_names,
            extra_ignored_names=self.extra_ignored_names,
        )
        comfy = self._probe_comfyui()
        comfy_busy = comfy["running_count"] > 0 or comfy["pending_count"] > 0

        with self._lock:
            self._prune_leases_locked(now)
            if comfy_busy:
                self._last_comfyui_busy_at = now
                self._idle_freed_for_cycle = False

            self._util_window.append((now, gpu["gpu_util_pct"], comfy_busy))
            # External GPU is considered busy if >=2 recent non-ComfyUI samples exceed threshold.
            recent_external_high = [
                util for ts, util, was_comfy_busy in self._util_window
                if now - ts <= 12.0 and not was_comfy_busy and util >= self.high_util_pct
            ]
            external_gpu_busy = len(recent_external_high) >= 2

            comfy_torch_mb = comfy["torch_vram_total_mb"] if comfy["online"] else 0
            external_used_mb = max(0, gpu["vram_used_mb"] - comfy_torch_mb)
            usable_vram_mb = max(0, gpu["vram_total_mb"] - external_used_mb) if gpu_ok else 0

            leases_view = [
                {
                    "lease_id": item["lease_id"],
                    "owner": item["owner"],
                    "purpose": item["purpose"],
                    "created_at": item["created_at"],
                    "expires_at": item["expires_at"],
                    "remaining_seconds": max(0, int(round(item["expires_at"] - now))),
                }
                for item in self.leases.values()
            ]

            snapshot = {
                "ok": gpu_ok,
                "error": gpu_error,
                "timestamp": now,
                "paused": self.paused,
                "gpu": gpu,
                "comfyui": comfy,
                "vram": {
                    "total_mb": gpu["vram_total_mb"],
                    "used_mb": gpu["vram_used_mb"],
                    "free_mb": gpu["vram_free_mb"],
                    "comfyui_torch_mb": comfy_torch_mb,
                    "external_used_mb": external_used_mb,
                    "comfyui_usable_mb": usable_vram_mb,
                },
                "game_detected": bool(game_processes),
                "game_processes": game_processes,
                "external_gpu_busy": external_gpu_busy,
                "high_util_pct_threshold": self.high_util_pct,
                "leases": leases_view,
                "idle_seconds": 0 if comfy_busy else int(max(0, now - self._last_comfyui_busy_at)),
                "idle_free_seconds": int(self.idle_free_seconds),
            }
            self._cached_snapshot = snapshot

            should_idle_free = (
                self.idle_free_seconds > 0
                and comfy["online"]
                and not comfy_busy
                and comfy_torch_mb >= self.idle_free_min_vram_mb
                and not self._idle_freed_for_cycle
                and (now - self._last_comfyui_busy_at) >= self.idle_free_seconds
            )
            if should_idle_free:
                self._idle_freed_for_cycle = True

        if should_idle_free:
            logger.info(
                "ComfyUI idle for %.0fs with %d MB VRAM cached; releasing VRAM",
                now - self._last_comfyui_busy_at,
                comfy_torch_mb,
            )
            self.free_comfyui_vram()

        return snapshot

    def get_snapshot(self, *, fresh: bool = False) -> dict[str, Any]:
        with self._lock:
            cached = self._cached_snapshot
        if fresh or cached is None or (time.time() - cached["timestamp"]) > (self.poll_interval * 2.5):
            return self.refresh_snapshot()
        return cached

    def _monitor_loop(self) -> None:
        while not self._stop_event.wait(self.poll_interval):
            try:
                self.refresh_snapshot()
            except Exception as exc:
                logger.warning("Monitor refresh failed: %s", exc)

    def acquire_lease(
        self,
        *,
        owner: str,
        purpose: str,
        ttl_seconds: int = 300,
        preempt_comfyui: bool = True,
        wait_idle_seconds: float = 0.0,
    ) -> dict[str, Any]:
        ttl = max(10, min(int(ttl_seconds), 86400))
        now = time.time()
        lease_id = uuid.uuid4().hex[:12]
        entry = {
            "lease_id": lease_id,
            "owner": owner.strip()[:64] or "external",
            "purpose": purpose.strip()[:200] or "gpu-workload",
            "created_at": now,
            "expires_at": now + ttl,
            "ttl_seconds": ttl,
        }
        with self._lock:
            self._prune_leases_locked(now)
            self.leases[lease_id] = entry
        logger.info("Lease acquired: %s owner=%s purpose=%s ttl=%ds", lease_id, entry["owner"], entry["purpose"], ttl)

        comfy_freed = False
        comfy_busy = False
        if preempt_comfyui:
            deadline = time.time() + max(0.0, min(float(wait_idle_seconds), 60.0))
            while True:
                comfy = self._probe_comfyui()
                comfy_busy = comfy["running_count"] > 0 or comfy["pending_count"] > 0
                if not comfy["online"]:
                    break
                if not comfy_busy:
                    # /free is idempotent and also unloads comfy-aimdo weights even if torch_vram reads low.
                    res = self.free_comfyui_vram()
                    comfy_freed = bool(res.get("freed"))
                    break
                if time.time() >= deadline:
                    break
                time.sleep(1.0)

        self.refresh_snapshot()
        return {
            **entry,
            "remaining_seconds": ttl,
            "comfyui_freed": comfy_freed,
            "comfyui_busy": comfy_busy,
        }

    def heartbeat_lease(self, lease_id: str, ttl_seconds: Optional[int] = None) -> Optional[dict[str, Any]]:
        now = time.time()
        with self._lock:
            self._prune_leases_locked(now)
            entry = self.leases.get(lease_id)
            if entry is None:
                return None
            ttl = max(10, min(int(ttl_seconds if ttl_seconds is not None else entry["ttl_seconds"]), 86400))
            entry["ttl_seconds"] = ttl
            entry["expires_at"] = now + ttl
            return {**entry, "remaining_seconds": ttl}

    def release_lease(self, lease_id: str) -> bool:
        with self._lock:
            removed = self.leases.pop(lease_id, None)
        if removed is not None:
            logger.info("Lease released: %s owner=%s", lease_id, removed["owner"])
            self.refresh_snapshot()
            return True
        return False

    def set_paused(self, paused: bool, *, free_comfyui: bool = False) -> dict[str, Any]:
        with self._lock:
            self.paused = bool(paused)
            self._persist_state()
        logger.info("Broker paused=%s", self.paused)
        freed = False
        if paused and free_comfyui:
            comfy = self._probe_comfyui()
            if comfy["online"] and comfy["running_count"] == 0:
                freed = bool(self.free_comfyui_vram().get("freed"))
        snap = self.refresh_snapshot()
        return {"paused": self.paused, "comfyui_freed": freed, "status": snap}


def make_handler(broker: BrokerState):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args) -> None:
            logger.debug("%s - " + fmt, self.address_string(), *args)

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                return {}
            if length > 1024 * 1024:
                raise ValueError("Payload too large")
            raw = self.rfile.read(length)
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("Expected JSON object")
            return data

        def _require_auth(self) -> bool:
            if not broker.token:
                return True
            auth = self.headers.get("Authorization") or ""
            expected = f"Bearer {broker.token}"
            if hmac.compare_digest(auth, expected):
                return True
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized"})
            return False

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/health":
                self._send_json(HTTPStatus.OK, {"status": "ok"})
                return
            if path == "/status":
                fresh = "fresh=1" in self.path or "fresh=true" in self.path.lower()
                self._send_json(HTTPStatus.OK, broker.get_snapshot(fresh=fresh))
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_POST(self) -> None:
            if not self._require_auth():
                return
            path = self.path.split("?", 1)[0]
            try:
                body = self._read_json()
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/leases":
                owner = str(body.get("owner") or "external")
                purpose = str(body.get("purpose") or "gpu-workload")
                ttl_seconds = int(body.get("ttl_seconds") or 300)
                preempt = bool(body.get("preempt_comfyui", True))
                wait_idle = float(body.get("wait_idle_seconds") or 0.0)
                lease = broker.acquire_lease(
                    owner=owner,
                    purpose=purpose,
                    ttl_seconds=ttl_seconds,
                    preempt_comfyui=preempt,
                    wait_idle_seconds=wait_idle,
                )
                self._send_json(HTTPStatus.OK, lease)
                return

            match = re.fullmatch(r"/leases/([a-zA-Z0-9_-]+)/heartbeat", path)
            if match:
                ttl = body.get("ttl_seconds")
                updated = broker.heartbeat_lease(match.group(1), int(ttl) if ttl is not None else None)
                if updated is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Lease not found or expired"})
                    return
                self._send_json(HTTPStatus.OK, updated)
                return

            if path == "/comfyui/free":
                result = broker.free_comfyui_vram(
                    unload_models=bool(body.get("unload_models", True)),
                    free_memory=bool(body.get("free_memory", True)),
                )
                broker.refresh_snapshot()
                self._send_json(HTTPStatus.OK if result.get("ok") else HTTPStatus.BAD_GATEWAY, result)
                return

            if path == "/pause":
                if "paused" not in body:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Missing 'paused' boolean"})
                    return
                result = broker.set_paused(
                    bool(body["paused"]),
                    free_comfyui=bool(body.get("free_comfyui", False)),
                )
                self._send_json(HTTPStatus.OK, result)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_DELETE(self) -> None:
            if not self._require_auth():
                return
            path = self.path.split("?", 1)[0]
            match = re.fullmatch(r"/leases/([a-zA-Z0-9_-]+)", path)
            if match:
                released = broker.release_lease(match.group(1))
                self._send_json(HTTPStatus.OK, {"released": released, "lease_id": match.group(1)})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    return Handler


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [gpu-broker] %(levelname)s %(message)s",
    )
    base_dir = Path(os.environ.get("GPU_BROKER_DIR") or Path(__file__).resolve().parent)
    config_path = Path(os.environ.get("GPU_BROKER_CONFIG") or (base_dir / "config.json"))
    state_path = Path(os.environ.get("GPU_BROKER_STATE") or (base_dir / "state.json"))
    config = _load_json_file(config_path)

    host = str(os.environ.get("BROKER_HOST") or config.get("host") or "0.0.0.0")
    port = int(os.environ.get("BROKER_PORT") or config.get("port") or 18189)

    broker = BrokerState(config, state_path)
    broker.start()
    server = ThreadingHTTPServer((host, port), make_handler(broker))
    logger.info("Listening on http://%s:%d (comfyui=%s)", host, port, broker.comfyui_url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        broker.stop()
        server.server_close()


if __name__ == "__main__":
    main()
