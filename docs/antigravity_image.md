# Antigravity 订阅生图

「Antigravity · 订阅生图」通过官方 `agy` 的 ACP 接口运行个人图片素材任务。每次生成一张图，最多可附三张有序参考图。生成与历史记录使用 ai-draw 当前会话，模型由 Antigravity 内置生图工具提供。 [官方 ACP 文档](https://antigravity.google/docs/cli/acp/) · [Antigravity 条款](https://antigravity.google/terms/)

参考图长边超过 2048 像素时，会在传给 CLI 前等比缩小。

ACP 只会对当前任务的参考图，以及该次生图工具产出的图片授予单次读取权限。

## 首次启用

从部署工作树构建运行器，再用当前订阅的 Google 账号完成官方登录。

```bash
export DOCKER_HOST=ssh://nekocon-server
docker compose --profile agy-image build agy-image
docker compose --profile agy-image run --rm --no-deps --entrypoint agy agy-image acp --login
```

在浏览器完成 Google 授权，并把一次性授权码填回启动登录的终端。CLI 将登录状态保存到 `agy-image-state`。默认关闭使用额外的 AI 积分。

在 `.env` 中为 `COMPOSE_PROFILES` 加入 `agy-image`，保留原有的 profile。将 `AGY_IMAGE_OWNER_ID` 设为订阅持有人在 ai-draw 的账号 ID，可通过已登录的 `GET /api/agent/me` 确认。运行 `deploy: remote` 后用该账号进入「生图」设置。 [CLI 额度文档](https://antigravity.google/docs/cli/credits/)

## 重新登录与停用

登录过期后，等待当前生成结束，再运行上面的 `agy acp --login` 命令。额度耗尽后等订阅额度恢复再重试。

停用时清空 `AGY_IMAGE_OWNER_ID`，从 `COMPOSE_PROFILES` 移除 `agy-image`，按项目部署流程更新服务。保留 `agy-image-state` 可以沿用授权，下次启用时保留已有会话和图片。
