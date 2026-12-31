#!/usr/bin/env python3
"""Idempotent, resumable LAN model sync from local ComfyUI models to nekocon-4090.

Starts an ephemeral, token-authenticated HTTP receiver on the 4090 (port 18190, Windows firewall
restricted to this server's LAN IP) and streams files directly from Linux -> 4090 at full gigabit
speed (~110 MB/s), avoiding SSH cipher overhead and requiring zero UFW changes on this host.

Supports resume (.part files) and fast size + head/tail SHA-256 verification so repeated runs
(e.g. after adding a new LoRA) skip already-synced weights in a couple of seconds.

Usage:
  python3 scripts/sync_comfyui_models_to_4090.py               # sync active core models (~78 GB)
  python3 scripts/sync_comfyui_models_to_4090.py --loras-only  # fast sync active Qwen LoRAs only
  python3 scripts/sync_comfyui_models_to_4090.py --dry-run     # inspect plan without transferring
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import json
import re
import secrets
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

DEFAULT_LOCAL_MODELS_DIR = Path("/opt/comfyui/storage-models/models")
DEFAULT_REMOTE_HOST = "nekocon-4090"
DEFAULT_REMOTE_IP = "192.168.100.236"
DEFAULT_REMOTE_PORT = 18190
DEFAULT_REMOTE_MODELS_DIR = r"D:\ComfyUI-aidraw\models"

CORE_MODEL_RELPATHS = [
    # Qwen-Image-2.1
    "diffusion_models/qwen_image_2.1_int8_convrot.safetensors",
    "text_encoders/qwen3vl_8b_int8_convrot.safetensors",
    "vae/qwen_image_2.1_vae_bf16.safetensors",
    # MiniMax H3 + SAM3
    "diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors",
    "diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors",
    "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
    "vae/minimax_h3_video_vae_fp16.safetensors",
    "vae/minimax_h3_audio_vae_fp32.safetensors",
    "checkpoints/sam3.1_multiplex_fp16.safetensors",
    # Standard upscalers
    "upscale_models/RealESRGAN_x4plus.pth",
    "upscale_models/RealESRGAN_x4plus_anime_6B.pth",
    "upscale_models/RealESRGAN_x2plus.pth",
    "upscale_models/2x_APISR_RRDB_GAN_generator.pth",
    "upscale_models/4x_APISR_DAT_GAN_generator.pth",
    "upscale_models/pro-no-denoise-up2x.pth",
    "upscale_models/up4x-latest-conservative.pth",
]


def load_active_lora_relpaths(repo_root: Path) -> list[str]:
    cfg_path = repo_root / "configs" / "app_config.yaml"
    relpaths: list[str] = []
    if cfg_path.is_file():
        text = cfg_path.read_text(encoding="utf-8")
        for match in re.finditer(r'name:\s*"([^"]+\.safetensors)"', text):
            rel = f"loras/{match.group(1)}"
            if rel not in relpaths:
                relpaths.append(rel)
    if not relpaths:
        relpaths = [
            "loras/Ameniwa.safetensors",
            "loras/Sen.safetensors",
            "loras/Daikei.safetensors",
        ]
    return relpaths


def fast_fingerprint(path: Path) -> str:
    size = path.stat().st_size
    h = hashlib.sha256()
    h.update(str(size).encode("ascii"))
    chunk = 1024 * 1024
    with path.open("rb") as f:
        h.update(f.read(chunk))
        if size > chunk:
            f.seek(max(0, size - chunk))
            h.update(f.read(chunk))
    return h.hexdigest()


REMOTE_RECEIVER_PY = r'''
import hashlib
import hmac
import http.server
import json
import os
import sys
import threading
import urllib.parse
from pathlib import Path

cfg = json.loads(sys.stdin.read())
dest_root = Path(cfg["dest_root"]).resolve()
token = cfg["token"]
port = int(cfg["port"])
dest_root.mkdir(parents=True, exist_ok=True)


def safe_target(rel: str) -> Path:
    rel_clean = rel.lstrip("/\\")
    target = (dest_root / Path(rel_clean)).resolve()
    if not target.is_relative_to(dest_root):
        raise ValueError("Path traversal rejected")
    return target


def fast_fp(path: Path) -> str:
    size = path.stat().st_size
    h = hashlib.sha256()
    h.update(str(size).encode("ascii"))
    chunk = 1024 * 1024
    with path.open("rb") as f:
        h.update(f.read(chunk))
        if size > chunk:
            f.seek(max(0, size - chunk))
            h.update(f.read(chunk))
    return h.hexdigest()


class Receiver(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    def _authed(self) -> bool:
        got = self.headers.get("X-Sync-Token", "")
        if hmac.compare_digest(got, token):
            return True
        self._json(403, {"error": "forbidden"})
        return False

    def _json(self, code: int, payload: dict) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if not self._authed():
            return
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/ping":
            self._json(200, {"ok": True})
            return
        if parsed.path == "/stat":
            qs = urllib.parse.parse_qs(parsed.query)
            rel = (qs.get("rel") or [""])[0]
            try:
                target = safe_target(rel)
            except Exception as exc:
                self._json(400, {"error": str(exc)})
                return
            part = target.with_suffix(target.suffix + ".part")
            info = {
                "exists": target.is_file(),
                "size": target.stat().st_size if target.is_file() else 0,
                "fp": fast_fp(target) if target.is_file() else "",
                "part_size": part.stat().st_size if part.is_file() else 0,
            }
            self._json(200, info)
            return
        self._json(404, {"error": "not found"})

    def do_POST(self):
        if not self._authed():
            return
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/shutdown":
            self._json(200, {"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        self._json(404, {"error": "not found"})

    def do_PUT(self):
        if not self._authed():
            return
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path != "/upload":
            self._json(404, {"error": "not found"})
            return
        qs = urllib.parse.parse_qs(parsed.query)
        rel = (qs.get("rel") or [""])[0]
        offset = int((qs.get("offset") or ["0"])[0])
        total_size = int((qs.get("total_size") or ["0"])[0])
        expected_fp = (qs.get("fp") or [""])[0]
        length = int(self.headers.get("Content-Length") or "0")
        try:
            target = safe_target(rel)
        except Exception as exc:
            self._json(400, {"error": str(exc)})
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_suffix(target.suffix + ".part")
        if offset == 0:
            mode = "wb"
        else:
            if not part.is_file() or part.stat().st_size != offset:
                self._json(409, {"error": "part offset mismatch"})
                return
            mode = "ab"
        remaining = length
        with part.open(mode) as out:
            while remaining > 0:
                chunk = self.rfile.read(min(4 * 1024 * 1024, remaining))
                if not chunk:
                    self._json(400, {"error": "unexpected EOF"})
                    return
                out.write(chunk)
                remaining -= len(chunk)
        if part.stat().st_size != total_size:
            self._json(400, {"error": f"size mismatch {part.stat().st_size} != {total_size}"})
            return
        actual_fp = fast_fp(part)
        if expected_fp and actual_fp != expected_fp:
            part.unlink(missing_ok=True)
            self._json(422, {"error": "fingerprint mismatch"})
            return
        os.replace(part, target)
        self._json(200, {"ok": True, "size": total_size})


server = http.server.ThreadingHTTPServer(("0.0.0.0", port), Receiver)
print(f"READY {port}", flush=True)
try:
    server.serve_forever()
finally:
    server.server_close()
'''


def _http_json(ip: str, port: int, token: str, method: str, path: str, timeout: float = 30.0) -> tuple[int, dict]:
    conn = http.client.HTTPConnection(ip, port, timeout=timeout)
    try:
        conn.request(method, path, headers={"X-Sync-Token": token})
        resp = conn.getresponse()
        body = resp.read().decode("utf-8", errors="replace")
        return resp.status, (json.loads(body) if body else {})
    finally:
        conn.close()


def _stream_file(
    ip: str,
    port: int,
    token: str,
    file_path: Path,
    rel: str,
    offset: int,
    total_size: int,
    fp: str,
) -> None:
    to_send = total_size - offset
    query = urllib.parse.urlencode({"rel": rel, "offset": offset, "total_size": total_size, "fp": fp})
    conn = http.client.HTTPConnection(ip, port, timeout=600)
    try:
        conn.putrequest("PUT", f"/upload?{query}")
        conn.putheader("X-Sync-Token", token)
        conn.putheader("Content-Length", str(to_send))
        conn.putheader("Content-Type", "application/octet-stream")
        conn.endheaders()
        with file_path.open("rb") as f:
            if offset > 0:
                f.seek(offset)
            remaining = to_send
            while remaining > 0:
                buf = f.read(min(4 * 1024 * 1024, remaining))
                if not buf:
                    break
                conn.send(buf)
                remaining -= len(buf)
        resp = conn.getresponse()
        body = resp.read().decode("utf-8", errors="replace")
        if resp.status != 200:
            raise RuntimeError(f"Upload failed HTTP {resp.status}: {body}")
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="将本机活跃 ComfyUI 模型同步到局域网 4090")
    parser.add_argument("--source", type=Path, default=DEFAULT_LOCAL_MODELS_DIR, help="本机模型根目录")
    parser.add_argument("--host", default=DEFAULT_REMOTE_HOST, help="SSH 主机别名")
    parser.add_argument("--remote-ip", default=DEFAULT_REMOTE_IP, help="4090 局域网 IP")
    parser.add_argument("--remote-port", type=int, default=DEFAULT_REMOTE_PORT, help="4090 临时同步端口")
    parser.add_argument("--dest", default=DEFAULT_REMOTE_MODELS_DIR, help="远端模型根目录")
    parser.add_argument("--loras-only", action="store_true", help="仅同步活跃 Qwen LoRA")
    parser.add_argument("--dry-run", action="store_true", help="仅打印计划，不传输")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    loras = load_active_lora_relpaths(repo_root)
    relpaths = loras if args.loras_only else [*loras, *CORE_MODEL_RELPATHS]

    items = []
    missing = []
    for rel in relpaths:
        full = args.source / rel
        if not full.is_file():
            missing.append(str(full))
            continue
        items.append({"rel": rel, "path": full, "size": full.stat().st_size, "fp": fast_fingerprint(full)})

    if missing:
        print("以下本机模型不存在，中止同步:", file=sys.stderr)
        for m in missing:
            print(f"  - {m}", file=sys.stderr)
        return 1

    total_bytes = sum(item["size"] for item in items)
    print(
        f"计划同步 {len(items)} 个模型文件，共 {total_bytes / (1024**3):.2f} GB → {args.host} ({args.remote_ip}:{args.remote_port}) {args.dest}",
        flush=True,
    )
    if args.dry_run:
        for item in items:
            print(f"  - {item['rel']} ({item['size'] / (1024**2):.1f} MB)")
        return 0

    token = secrets.token_hex(24)
    code_b64 = base64.b64encode(REMOTE_RECEIVER_PY.encode("utf-8")).decode("ascii")
    remote_cmd = (
        "$p = [System.IO.Path]::Combine([System.IO.Path]::GetTempPath(), 'aidraw_sync_' + [guid]::NewGuid().ToString('N') + '.py'); "
        f"[System.IO.File]::WriteAllBytes($p, [System.Convert]::FromBase64String('{code_b64}')); "
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "try { $input | py -3.12 -u $p } finally { Remove-Item -Force -ErrorAction SilentlyContinue $p }"
    )
    remote_cfg = json.dumps({"dest_root": args.dest, "token": token, "port": args.remote_port})

    proc = subprocess.Popen(
        ["ssh", "-o", "BatchMode=yes", args.host, remote_cmd],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write(remote_cfg)
    proc.stdin.close()

    ready_line = proc.stdout.readline().strip()
    if not ready_line.startswith("READY"):
        err = proc.stderr.read() if proc.stderr else ""
        proc.terminate()
        print(f"远端接收服务启动失败: stdout={ready_line!r} stderr={err!r}", file=sys.stderr)
        return 1

    t0 = time.time()
    done_bytes = 0
    try:
        for idx, item in enumerate(items, 1):
            rel = item["rel"]
            size = item["size"]
            fp = item["fp"]
            qs = urllib.parse.urlencode({"rel": rel})
            status, stat = _http_json(args.remote_ip, args.remote_port, token, "GET", f"/stat?{qs}")
            if status != 200:
                raise RuntimeError(f"Stat failed for {rel}: {status} {stat}")
            if stat.get("exists") and stat.get("size") == size and stat.get("fp") == fp:
                done_bytes += size
                print(f"[{idx}/{len(items)}] SKIP {rel} ({size / (1024**2):.1f} MB)", flush=True)
                continue
            part_size = int(stat.get("part_size") or 0)
            offset = part_size if 0 < part_size < size else 0
            file_t0 = time.time()
            _stream_file(args.remote_ip, args.remote_port, token, item["path"], rel, offset, size, fp)
            dt = max(0.01, time.time() - file_t0)
            mb_s = (size - offset) / (1024 * 1024) / dt
            done_bytes += size
            resume_note = f" (resumed from {offset / (1024**2):.1f} MB)" if offset else ""
            print(
                f"[{idx}/{len(items)}] DONE {rel} ({size / (1024**2):.1f} MB, {mb_s:.1f} MB/s){resume_note} "
                f"[total {done_bytes / (1024**3):.2f}/{total_bytes / (1024**3):.2f} GB]",
                flush=True,
            )
        print(f"全部同步完成，耗时 {time.time() - t0:.1f}s（共 {total_bytes / (1024**3):.2f} GB）", flush=True)
        return 0
    finally:
        try:
            _http_json(args.remote_ip, args.remote_port, token, "POST", "/shutdown", timeout=5.0)
        except Exception:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
