#!/usr/bin/env python3
"""Universal CLI for querying and leasing the LAN RTX 4090 gpu-broker.

Examples:
  python3 scripts/gpu4090.py status
  python3 scripts/gpu4090.py free
  python3 scripts/gpu4090.py pause --free
  python3 scripts/gpu4090.py resume
  python3 scripts/gpu4090.py lease --owner qwen4-35b --purpose "serve LLM" --ttl 3600
  python3 scripts/gpu4090.py release <lease_id>
  python3 scripts/gpu4090.py with-lease --owner ai-toolkit --purpose "train LoRA" -- <cmd...>
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional


def _load_broker_from_env() -> tuple[str, str]:
    broker_url = os.environ.get("GPU4090_BROKER_URL", "").strip()
    broker_token = os.environ.get("GPU4090_BROKER_TOKEN", "").strip()
    if broker_url:
        return broker_url.rstrip("/"), broker_token

    env_path = Path(__file__).resolve().parent.parent / ".env"
    if env_path.is_file():
        for raw_line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            if key.strip() != "COMFYUI_EXTRA_NODES":
                continue
            val = val.strip().strip("'\"")
            try:
                nodes = json.loads(val)
            except Exception:
                continue
            if isinstance(nodes, list):
                for node in nodes:
                    if isinstance(node, dict) and node.get("broker_url"):
                        return str(node["broker_url"]).rstrip("/"), str(node.get("broker_token") or "")
    return "http://192.168.100.236:18189", ""


def _req(
    base_url: str,
    token: str,
    method: str,
    path: str,
    body: Optional[dict[str, Any]] = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers: dict[str, str] = {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise SystemExit(f"HTTP {exc.code}: {detail}")
    except Exception as exc:
        raise SystemExit(f"请求 gpu-broker 失败 ({base_url}{path}): {exc}")


def cmd_status(base_url: str, token: str, args) -> int:
    data = _req(base_url, token, "GET", "/status?fresh=1")
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    gpu = data.get("gpu", {})
    vram = data.get("vram", {})
    comfy = data.get("comfyui", {})
    leases = data.get("leases", [])
    print(f"GPU:      {gpu.get('gpu_name')} ({gpu.get('temperature_c')}°C, 利用率 {gpu.get('gpu_util_pct')}%)")
    print(
        f"显存:     总计 {vram.get('total_mb')} MB | 已用 {vram.get('used_mb')} MB "
        f"(ComfyUI 缓存 {vram.get('comfyui_torch_mb')} MB / 外部 {vram.get('external_used_mb')} MB) "
        f"| ComfyUI 可支配 {vram.get('comfyui_usable_mb')} MB"
    )
    print(
        f"ComfyUI:  {'在线' if comfy.get('online') else '离线'} "
        f"(运行中 {comfy.get('running_count', 0)} / 排队 {comfy.get('pending_count', 0)})"
    )
    print(
        f"避让状态: 暂停={data.get('paused')} | 游戏={data.get('game_processes') or '无'} "
        f"| 外部高负载={data.get('external_gpu_busy')}"
    )
    if leases:
        print("活跃租约:")
        for item in leases:
            print(
                f"  - {item['lease_id']} | owner={item['owner']} | purpose={item['purpose']} "
                f"| 剩余 {item['remaining_seconds']}s"
            )
    else:
        print("活跃租约: 无")
    return 0


def cmd_with_lease(base_url: str, token: str, args) -> int:
    cmd = list(args.command)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        raise SystemExit("请提供要执行的命令，例如: with-lease --owner demo -- python3 train.py")

    ttl = max(60, int(args.ttl))
    lease = _req(
        base_url,
        token,
        "POST",
        "/leases",
        {
            "owner": args.owner,
            "purpose": args.purpose,
            "ttl_seconds": ttl,
            "preempt_comfyui": not args.no_preempt,
            "wait_idle_seconds": args.wait_idle,
        },
        timeout=max(20.0, args.wait_idle + 15.0),
    )
    lease_id = lease["lease_id"]
    print(
        f"[gpu4090] 已获得租约 {lease_id} (owner={args.owner}, comfyui_freed={lease.get('comfyui_freed')})",
        file=sys.stderr,
    )

    stop_hb = threading.Event()

    def heartbeat_loop() -> None:
        interval = max(15.0, ttl * 0.4)
        while not stop_hb.wait(interval):
            try:
                _req(base_url, token, "POST", f"/leases/{lease_id}/heartbeat", {"ttl_seconds": ttl}, timeout=10.0)
            except SystemExit as exc:
                print(f"[gpu4090] 续约警告: {exc}", file=sys.stderr)

    hb_thread = threading.Thread(target=heartbeat_loop, daemon=True)
    hb_thread.start()
    try:
        return subprocess.call(cmd)
    finally:
        stop_hb.set()
        hb_thread.join(timeout=2.0)
        try:
            _req(base_url, token, "DELETE", f"/leases/{lease_id}", timeout=10.0)
            print(f"[gpu4090] 已释放租约 {lease_id}", file=sys.stderr)
        except SystemExit as exc:
            print(f"[gpu4090] 释放租约失败: {exc}", file=sys.stderr)


def main() -> int:
    default_url, default_token = _load_broker_from_env()
    parser = argparse.ArgumentParser(description="局域网 RTX 4090 gpu-broker 客户端")
    parser.add_argument("--url", default=default_url, help="gpu-broker 地址")
    parser.add_argument("--token", default=default_token, help="Bearer Token")
    sub = parser.add_subparsers(dest="action", required=True)

    p_status = sub.add_parser("status", help="查看 4090 状态与租约")
    p_status.add_argument("--json", action="store_true", help="输出原始 JSON")

    sub.add_parser("free", help="立即释放 4090 上 ComfyUI 占用的显存缓存")

    p_pause = sub.add_parser("pause", help="暂停 4090 接收 ComfyUI 派单")
    p_pause.add_argument("--free", action="store_true", help="同时释放 ComfyUI 显存")

    sub.add_parser("resume", help="恢复 4090 接收 ComfyUI 派单")

    p_lease = sub.add_parser("lease", help="手动申请独占租约")
    p_lease.add_argument("--owner", required=True, help="占用方名称，如 qwen4-35b / ai-toolkit")
    p_lease.add_argument("--purpose", default="manual", help="用途说明")
    p_lease.add_argument("--ttl", type=int, default=300, help="有效期（秒）")
    p_lease.add_argument("--no-preempt", action="store_true", help="不自动释放 ComfyUI 显存")
    p_lease.add_argument("--wait-idle", type=float, default=0.0, help="若 ComfyUI 忙碌最多等待多少秒")

    p_rel = sub.add_parser("release", help="释放指定租约")
    p_rel.add_argument("lease_id", help="租约 ID")

    p_with = sub.add_parser("with-lease", help="持有租约期间运行命令，自动续约并在结束时归还")
    p_with.add_argument("--owner", required=True, help="占用方名称")
    p_with.add_argument("--purpose", default="command", help="用途说明")
    p_with.add_argument("--ttl", type=int, default=300, help="单次续约窗口（秒）")
    p_with.add_argument("--no-preempt", action="store_true", help="不自动释放 ComfyUI 显存")
    p_with.add_argument("--wait-idle", type=float, default=15.0, help="若 ComfyUI 忙碌最多等待多少秒")
    p_with.add_argument("command", nargs=argparse.REMAINDER, help="要执行的命令")

    args = parser.parse_args()
    if args.action == "status":
        return cmd_status(args.url, args.token, args)
    if args.action == "free":
        print(json.dumps(_req(args.url, args.token, "POST", "/comfyui/free", {}), ensure_ascii=False, indent=2))
        return 0
    if args.action == "pause":
        print(
            json.dumps(
                _req(args.url, args.token, "POST", "/pause", {"paused": True, "free_comfyui": args.free}),
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if args.action == "resume":
        print(json.dumps(_req(args.url, args.token, "POST", "/pause", {"paused": False}), ensure_ascii=False, indent=2))
        return 0
    if args.action == "lease":
        res = _req(
            args.url,
            args.token,
            "POST",
            "/leases",
            {
                "owner": args.owner,
                "purpose": args.purpose,
                "ttl_seconds": args.ttl,
                "preempt_comfyui": not args.no_preempt,
                "wait_idle_seconds": args.wait_idle,
            },
            timeout=max(20.0, args.wait_idle + 15.0),
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.action == "release":
        res = _req(args.url, args.token, "DELETE", f"/leases/{args.lease_id}")
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.action == "with-lease":
        return cmd_with_lease(args.url, args.token, args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
