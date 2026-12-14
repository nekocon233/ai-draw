#!/usr/bin/env bash
# 安装 Live2D 制作服务：依赖放进 /opt/live2d-worker，登录信息只做链接，装成 systemd 服务 live2d-worker。
#
#   sudo HOME=/home/<登录过 aidraw、Codex 的用户> install.sh [--example 目录] [--no-service]
#   sudo install.sh --uninstall        停掉并删除服务，保留 /opt/live2d-worker
#
# --example 是给 AI 参考的成品，里面要有 README.md；只需要装一次。重复运行会更新依赖并重启服务。
# 可以用环境变量改：LIVE2D_DATA、COMFYUI_URL、COMFYUI_OUTPUT、LIVE2D_CODEX_SOURCE、LIVE2D_AGY_SOURCE。
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA="${LIVE2D_DATA:-/opt/live2d-worker}"
UNIT=live2d-worker.service
CODEX_SOURCE="${LIVE2D_CODEX_SOURCE:-$HOME/.npm-global/lib/node_modules/@openai/codex}"
AGY_SOURCE="${LIVE2D_AGY_SOURCE:-$HOME/.local/bin/agy}"
COMFYUI_OUTPUT="${COMFYUI_OUTPUT:-/opt/comfyui/storage-user/output}"
if [ -z "${COMFYUI_URL:-}" ]; then
  published="$(docker port comfyui 8188/tcp 2>/dev/null | head -1 || true)"
  COMFYUI_URL="http://${published:-127.0.0.1:8188}"
  COMFYUI_URL="${COMFYUI_URL/0.0.0.0/127.0.0.1}"
fi

example= service=1
while [ $# -gt 0 ]; do
  case "$1" in
    --example) example="$2"; shift 2 ;;
    --no-service) service=; shift ;;
    --uninstall)
      systemctl disable --now "$UNIT" 2>/dev/null || true
      rm -f "/etc/systemd/system/$UNIT"
      systemctl daemon-reload
      echo "已停掉并删除服务，$DATA 还在"
      exit 0 ;;
    *) echo "用法: install.sh [--example 目录] [--no-service] | --uninstall" >&2; exit 1 ;;
  esac
done

mkdir -p "$DATA/jobs" "$DATA/codex"
chmod 755 "$DATA" "$DATA/codex"

[ -x "$DATA/venv/bin/python" ] || python3 -m venv "$DATA/venv"
"$DATA/venv/bin/pip" install --quiet --disable-pip-version-check -r "$HERE/requirements.txt"

cp "$HERE/package.json" "$DATA/package.json"
npm install --prefix "$DATA" --no-audit --no-fund --silent
if [ ! -x "$DATA/chrome/chrome-headless-shell" ]; then
  PLAYWRIGHT_BROWSERS_PATH="$DATA/browsers" node "$DATA/node_modules/playwright-core/cli.js" install chromium-headless-shell
  ln -sfn "$(dirname "$(ls -d "$DATA"/browsers/chromium_headless_shell-*/*/chrome-headless-shell | tail -1)")" "$DATA/chrome"
fi

# AI 的沙箱读不到家目录，所以命令行要复制出来；登录文件只链接，刷新登录时会写回原处
if [ -d "$CODEX_SOURCE" ] && ! cmp -s "$CODEX_SOURCE/package.json" "$DATA/codex-cli/package.json"; then
  rm -rf "$DATA/codex-cli.new"
  cp -a "$CODEX_SOURCE" "$DATA/codex-cli.new"
  chown -R root:root "$DATA/codex-cli.new"
  chmod -R a+rX "$DATA/codex-cli.new"
  rm -rf "$DATA/codex-cli"
  mv "$DATA/codex-cli.new" "$DATA/codex-cli"
fi
if [ -f "$HOME/.codex/auth.json" ]; then ln -sfn "$HOME/.codex/auth.json" "$DATA/codex/auth.json"; fi
if [ -f "$AGY_SOURCE" ] && ! cmp -s "$AGY_SOURCE" "$DATA/agy"; then install -m 755 "$AGY_SOURCE" "$DATA/agy"; fi

if [ -n "$example" ]; then
  [ -f "$example/README.md" ] || { echo "$example 里没有 README.md" >&2; exit 1; }
  rm -rf "$DATA/example.new"
  cp -a "$example" "$DATA/example.new"
  chmod -R a+rX "$DATA/example.new"
  rm -rf "$DATA/example"
  mv "$DATA/example.new" "$DATA/example"
fi
[ -f "$DATA/example/README.md" ] || echo "提醒：还没有参考成品，AI 会没有例子可看。用 --example 指定" >&2

export LIVE2D_DATA="$DATA" COMFYUI_URL COMFYUI_OUTPUT
"$DATA/venv/bin/python" -B "$HERE/worker.py" --check

[ -n "$service" ] || exit 0
cat > "/etc/systemd/system/$UNIT" <<UNIT_FILE
[Unit]
Description=ai-draw Live2D 制作服务（拆层、重画部件、AI 剪件绑骨）
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=simple
Environment=HOME=$HOME LANG=C.UTF-8 PYTHONUNBUFFERED=1 LIVE2D_UNIT=$UNIT
Environment=LIVE2D_DATA=$DATA COMFYUI_URL=$COMFYUI_URL COMFYUI_OUTPUT=$COMFYUI_OUTPUT
ExecStart=$DATA/venv/bin/python -B $HERE/worker.py
Restart=always
RestartSec=10
# AI 进程在自己的 scope 里，靠 BindsTo 跟着停；其余子进程在这个单元里
KillMode=control-group
TimeoutStopSec=30

[Install]
WantedBy=multi-user.target
UNIT_FILE
systemctl daemon-reload
systemctl enable --quiet "$UNIT"
systemctl restart "$UNIT"
echo "服务已启动。看日志：journalctl -u $UNIT -f"
