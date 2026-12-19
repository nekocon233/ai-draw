# Live2D 角色交付到 Phaser 游戏

Live2D Studio（ai-draw 里的「Live2D Studio」）做好的角色，可以整个交付到 Phaser 4 + TypeScript 的游戏里实时播放：动作、过渡、表情、说话、眨眼、看向都由游戏控制，不是录好的视频或精灵图。角色做法和编辑见 ai-draw 仓库的 `docs/live2d_studio.md`。

## 交付

```bash
aidraw live2d list                                                      # 自己的工程：编号、名字、版本
aidraw live2d export <工程编号或名字> --to <游戏目录> --key heroine [--job art/jobs/heroine.jsonl]
```

一条命令做完这些事：

| 写到 | 内容 |
|---|---|
| `public/assets/live2d/<key>/<key>.json` | 角色数据和全部动作、表情预设，以及图集里每张部件贴图的位置 |
| `public/assets/live2d/<key>/<key>.png` | 部件贴图拼成的图集 |
| `public/assets/live2d/<key>/<key>.thumb.png` | 缩略图，工作室的项目面板用 |
| `src/vendor/live2d/` | 运行时 `live2d.ts`、播放引擎 `engine.js` 和类型；`VERSION.json` 记版本。不要手改，重新导出会覆盖 |
| `public/assets/asset-pack.json` | 登记 `{ "type": "live2d", "key": …, "url": … }`（默认在 `live2d` 一节） |
| `art/spec.json` | 文件存在时写入 `kind: live2d`、来源工程和版本、ai-draw 链接，状态回到 `generated` |

- 工程在 Studio 里改过（动作、表情、范围），重新导出同一个 key 就会更新；内容没变的文件不动。
- 交付以后照 [phaser-delivery.md](phaser-delivery.md) 自检（`npm run check`），并请用户在游戏里看。用户验收以后再把规格状态改成 `final`。
- `asset_pack.py check` 认得 `kind: live2d` 的规格：检查图集、缩略图是否齐全，图集装不装得下，asset pack 里的类型对不对。

## 游戏里用

```ts
import "./vendor/live2d/live2d";                          // 在 main.ts 里，游戏创建之前；注册加载类型和 this.add.live2d
// asset pack 里的 live2d 条目会自动加载；单独加载：this.load.live2d("heroine", "assets/live2d/heroine/heroine.json")
const heroine = this.add.live2d(640, 700, "heroine", { action: "idle" }).setScale(0.5);
heroine.play("attack", { then: "idle" });                 // 默认 0.2 秒过渡；不循环的动作播完接着播 then
heroine.on("event", (name: string) => { /* 动作事件，比如 hit */ });
heroine.on("complete", (action: string) => { /* 不循环的动作播完 */ });
heroine.setExpression("smile").talk(true);                // 表情预设、说话时嘴一张一合；talk(false) 停下
heroine.lookAt(pointer.worldX, pointer.worldY);           // 转头加转眼珠；lookAt(null) 回到动作本来的朝向
heroine.anchor("hand_r");                                 // 部件现在的世界坐标，用来挂特效、道具、对话框
heroine.partAt(x, y);                                     // 点中了哪个部件（按贴图的透明度），没点中是 null
```

- 是普通的 Phaser 图片：位置、缩放、翻转、深度、透明度、相机、容器照常用。锚点默认是原图底边中点，侧面角色有绑在腿部 IK 目标骨头上的鞋子时，导出会把锚点高度对齐鞋底。
- 角色在 `ready` 事件以后才画出第一帧（一般零点几秒）。
- 每个朝向用一块 WebGL2 画布，每帧只更新当前朝向。桌面浏览器上同屏一两个角色没问题，实测每个角色每帧约 1 毫秒；浏览器对 WebGL 上下文有上限（一般 16 个），角色多了要换做法。
- 表情预设在 Studio 的参数面板里做：拖好滑块，点「存成表情」，填名字和编号（游戏里用编号）。
- 动作在 Studio 的时间轴里做：“…”菜单新建空动作、改时长帧率和循环（编号就是 `play()` 用的名字）；旗子按钮加事件（`hit`、`step` 之类），关键帧面板里设缓入缓出，表格按钮打开所有参数的关键帧总表。
- 攻击、受击、胜利这类动作也可以在时间轴“…”菜单里「让 AI 做新动作」：AI 先写分镜（你看、改），需要时画姿势图，再用现有的部件排出动作，做好后直接加进工程，命中的那一刻会带 `hit` 事件。加进工程以后重新 `aidraw live2d export` 一次，游戏里就有了。
- 连着播战斗动作：`play("attack", { then: "idle" })`，在 `event` 里等 `hit` 扣血、出特效；同一个动作连续播两次用 `play("attack", { restart: true })`。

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

## 横版移动（侧面角色）

侧面角色在 Studio 新建向导里勾「横版游戏用的正侧面角色（朝右）」来做，原图要是朝右的正侧面（可以先在 ai-draw 里拿正面图当参考生成）。做好的工程 `character.facing` 是 `right`；走、跑、跳再用「让 AI 做新动作」一个一个加，侧面角色的预设里就有。

```ts
hero.face(dir);                                           // "left" / "right"：和画的朝向不一样时自动 setFlipX
hero.play(running ? "run" : "walk");                      // 原地循环的走、跑
hero.x += (dir === "right" ? 1 : -1) * hero.speedOf() * dt;  // dt 用秒
hero.facing;                                              // 现在朝哪边；正面角色是 null
```

- 走、跑在原地循环，动作里的 `travel` 记一圈前进多少原图像素。可以在 Studio 的「动作设置」里改「每圈前进」。`speedOf()` 把它换算成世界坐标的像素每秒，已经乘上缩放、`resolution` 和 `timeScale`；按它移动，支撑脚才不会在地上打滑。想走快一点就调 `timeScale`，不要只加移动速度。放进缩放过的容器里时，再乘容器的缩放。
- 跳只播一遍，身体本身不升高，带 `takeoff`（蹬离地面）和 `land`（脚碰到地面）两个事件：`takeoff` 时给角色向上的速度，让它在 `land` 那一刻回到地面。两个事件相隔 T 秒、重力是 g 时，起跳速度取 g·T/2（`timeScale` 不是 1 时，T 要除以它）。跳多高、能不能二段跳都由游戏定。
- 转身就是水平翻转，没有转身动作；空中、受击这些姿势按需要另外加动作。

## 用游戏模板和工作室（phaser-studio）

`phaser-new` 建的新游戏已经接好：

- 关卡数据里有 `actors` 列表（字段：角色、位置、缩放、左右翻转、动作、表情、台词），`Game` 场景按它摆角色；主角走近时角色会看过来，按 E 让有台词的角色开口说话。
- 工作室的项目面板显示 Live2D 角色的缩略图，拖进场景或双击就新建一个角色物件；检查器里「动作」「表情」的下拉按所选角色列出（下拉来源 `live2d:actions@character`、`live2d:expressions@character`）。

旧游戏要自己接：在 `main.ts` 引入运行时；关卡里加一个列表，用 `{ type: "ref", source: "live2d" }` 字段选角色、`sprite` 形状的 `texture` 指向这个字段；场景里用 `this.add.live2d` 摆出来；适配器写 `live2dList` 和 `objectOf`。照模板的 `levelSchema.ts`、`Game.ts`、`studio-adapter.ts` 抄。

## 注意

- 角色数据和图集都在游戏仓库里（`public/`），工程编号和版本保存在角色数据的 `source` 中，工程链接记在 `art/spec.json`。
- 不是官方 Live2D（`.moc3`），Cubism SDK 和 VTube Studio 都读不了。
