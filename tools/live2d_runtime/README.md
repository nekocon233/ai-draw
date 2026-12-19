# Live2D Studio 的 Phaser 4 运行时

`live2d.ts` 让游戏实时播放 Live2D Studio 做好的角色。它不单独发布：`aidraw live2d export` 把它和播放引擎
（`frontend/src/features/live2d/engine/engine.js`、`engine.d.ts`、`types.ts`）一起拷进游戏的 `src/vendor/live2d/`，
并写一个 `VERSION.json`（运行时版本、引擎指纹）。phaser-studio 的游戏模板也带一份。

- 用法：`skills/aidraw/references/live2d.md`；数据格式：`docs/live2d_format.md`。
- 改了这里或引擎，要在游戏里重新导出，并更新 `/opt/phaser-studio/templates/game/src/vendor/live2d/`：
  `python3 -B -c "from aidraw_cli.live2d import runtime_files"`（在 `tools/aidraw` 下）给出要写的全部文件。
- 改了接口要把 `LIVE2D_RUNTIME_VERSION` 加一，并照顾已经交付出去的游戏：数据格式只能加可选字段。
- 验证：用 `phaser-new` 建一个临时游戏，导出一个角色，跑 `npm run check` 和 `npm test`，再用浏览器看动作、表情、说话。

## 侧面角色

版本 2 增加了 `face("left")`、`face("right")`、`facing` 和 `speedOf(action?)`。未声明 `character.facing` 的老角色仍按原方式播放。

- 导出时用腿部 IK 目标骨骼上鞋子的不透明底边对齐地面。没有这样的部件时沿用原图下边缘，也可以在创建角色时用 `origin` 指定。
- 走、跑时，每帧按 `方向符号 * 角色.speedOf() * delta / 1000` 更新横坐标。游戏和动作要用同一份时间步长。一圈的位移是 `travel`，跑步要把腾空的时间也计入。
- 跳跃时，从动作事件读取 `takeoff` 和 `land` 所在的帧，除以 `fps` 得到两个时刻。在动作播放时间 `t` 位于两者之间时，用 `y = 地面 - 4 * 跳高 * u * (1 - u)`，其中 `u = (t - 起跳时刻) / (落地时刻 - 起跳时刻)`。只读播放头就能对齐动作，变速、暂停和掉帧都不累积误差。
