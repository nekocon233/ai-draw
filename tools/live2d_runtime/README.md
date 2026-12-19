# Live2D Studio 的 Phaser 4 运行时

`live2d.ts` 让游戏实时播放 Live2D Studio 做好的角色。它不单独发布：`aidraw live2d export` 把它和播放引擎
（`frontend/src/features/live2d/engine/engine.js`、`engine.d.ts`、`types.ts`）一起拷进游戏的 `src/vendor/live2d/`，
并写一个 `VERSION.json`（运行时版本、引擎指纹）。phaser-studio 的游戏模板也带一份。

- 用法：`skills/aidraw/references/live2d.md`；数据格式：`docs/live2d_format.md`。
- 改了这里或引擎，要在游戏里重新导出，并更新 `/opt/phaser-studio/templates/game/src/vendor/live2d/`：
  `python3 -B -c "from aidraw_cli.live2d import runtime_files"`（在 `tools/aidraw` 下）给出要写的全部文件。
- 改了接口要把 `LIVE2D_RUNTIME_VERSION` 加一，并照顾已经交付出去的游戏：数据格式只能加可选字段。
- 验证：用 `phaser-new` 建一个临时游戏，导出一个角色，跑 `npm run check` 和 `npm test`，再用浏览器看动作、表情、说话。

## 一个角色的正面和侧面

在 Studio 顶栏点「组合朝向」，选另一面，另存为新工程。用组合工程的名字或编号执行一次 `aidraw live2d export`。游戏只加载一个 key，运行时 v3 会准备两面。原来的单朝向工程和调用仍然有效。

```ts
const hero = this.add.live2d(600, floorY, "heroine", { view: "side" });
await hero.ready;
hero.face("left").play("run");           // 侧面朝左，按 speedOf() 移动
hero.face("front").talk(true);           // 同一个对象换到正面待机
hero.talk(false).setView("side", "run"); // 保留刚才的左右方向
```

- `hero.views` 列出可用朝向，`hero.view` 取当前值。切换时发出 `viewchange`。同名动作优先用当前朝向，动作只在另一面存在时 `play` 会自动换向。表情按各自的滑块设置，换面时清除上一面的表情。
- `hero.face("left")` 和 `hero.face("right")` 都会选择侧面并按需翻转。游戏身高是缩放为 1 时的可见高度，`speedOf()` 已包含朝向的比例补偿。需要更高清晰度时可将 `resolution` 设为 2，同时将 `setScale` 设为 0.5。
- Phaser 工作室的角色字段支持 `live2d:views@character`，动作和表情按同一物件的 `view` 选择。项目里保留 `source.revisions` 便于核对实际交付的两份版本。

## 侧面角色

版本 2 增加了 `face("left")`、`face("right")`、`facing` 和 `speedOf(action?)`。未声明 `character.facing` 的老角色仍按原方式播放。

- 导出时用腿部 IK 目标骨骼上鞋子的不透明底边对齐地面。没有这样的部件时沿用原图下边缘，也可以在创建角色时用 `origin` 指定。
- 走、跑时，每帧按 `方向符号 * 角色.speedOf() * delta / 1000` 更新横坐标。游戏和动作要用同一份时间步长。一圈的位移是 `travel`，跑步要把腾空的时间也计入。
- 跳跃时，从动作事件读取 `takeoff` 和 `land` 所在的帧，除以 `fps` 得到两个时刻。在动作播放时间 `t` 位于两者之间时，用 `y = 地面 - 4 * 跳高 * u * (1 - u)`，其中 `u = (t - 起跳时刻) / (落地时刻 - 起跳时刻)`。只读播放头就能对齐动作，变速、暂停和掉帧都不累积误差。
