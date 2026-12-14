# Live2D 工程数据格式

Live2D Studio 的工程、导出的网页包和 AI 制作任务用同一种格式。播放引擎是 `frontend/src/features/live2d/engine/engine.js`，检查规则是 `server/live2d/schema.py`：

```bash
python3 server/live2d/schema.py <工程目录>
```

```text
character.json        角色：部件、骨架、弹簧、滑块
actions/idle.json     动作：关键帧，可以有多个
textures/*.png        每个部件一张透明 PNG，不预乘
```

## 约定

- 坐标是原图的像素，左上角为 (0, 0)，x 向右、y 向下。角度单位是度，顺时针为正。
- 左右按画面算，不按角色自己的左右手。
- **所有通道为 0、没有风时，画面必须等于原图。** 通道的数值都是相对原图的偏移。
- 动作按帧号记，播放时按真实时间求值，所以 24 fps 的动作在 60 Hz 屏幕上也是顺的。

## 绑定表达式

很多字段要读通道的数值，写法统一：

| 写法 | 意思 |
|---|---|
| `3` | 固定数字 |
| `"faceX"` | 通道 faceX 的第 1 个分量 |
| `["hip", 2]` | 通道 hip 的第 3 个分量 |
| `["breath", 0, -6]` | breath 的第 1 个分量乘 −6 |
| `[["chest", 1], ["breath", 0, -6]]` | 几个表达式相加 |

## character.json

| 字段 | 内容 |
|---|---|
| `version` | 固定为 1 |
| `name` | 角色名 |
| `stage` | 画布范围 `[左, 上, 宽, 高]`。四周要给动作留余量，768×1024 的图一般用 `[-96, -96, 960, 1120]` |
| `source` | 原图大小 `{width, height}`，导出 PSD 时用来对齐 |
| `atlas` | 图集边长，默认 2048 |
| `controls` | 通道（滑块）定义 |
| `responses` | 由一个通道带动的曲线 |
| `bones` | 骨架 |
| `volumes` | 伪 3D 的体积 |
| `parts` | 部件 |
| `eyes`、`mouth` | 眼皮和口型 |
| `physics` | 弹簧 |
| `groups`、`panels`、`handles` | 编辑器用：部件分组、滑块面板、画布上的拖动把手。播放时不读 |

### controls

```json
"hip": {"label": "胯部", "fields": [
  {"label": "横移", "min": -10, "max": 10, "unit": "px", "default": 0},
  {"label": "纵移", "min": -14, "max": 14, "unit": "px", "default": 0},
  {"label": "顺时针", "min": -4, "max": 4, "unit": "°", "default": 0}]}
```

- 单位用 `°`、`px` 或 `比例`。范围写成“推到头画面仍然好看”的值。
- 只在动态里有意义的瞬时推力（例如气浪）加 `"dynamicOnly": true`，它不会出现在姿势面板里。
- 名字沿用 Live2D 的习惯：`faceX faceY faceZ bodyX bodyY bodyZ breath eyeL eyeR eyeSmile gaze pupil browL browR mouthOpen mouthForm blush`。角色特有的自己起名，例如 `earL`、`tail`。

### bones

按顺序求解，父骨头要写在前面。`at` 是关节在原图里的位置，`control` 是最多 5 个表达式：横移、纵移、转角、宽度增量、高度增量。

| `kind` | 行为 |
|---|---|
| `pin`（默认） | 位置跟着 `parent` 走，**角度不继承**，只由自己的 control 决定 |
| `local` | 完全跟着 `parent`，再叠加自己的 control |
| `orient` | 位置和角度跟着 `parent`，不继承它的伸缩 |
| `span` | 从 `at` 到 `to` 的一段，起点跟着 `parent`，末端跟着 `end`，中间伸缩 |
| `ik` | 两段肢体：`at` 肩、`hinge` 肘、`to` 腕。肩跟 `parent`，腕跟 `end`，自动算出肘的位置。上段用 `id`，下段用 `second` 取用。control 的第 1 项让肘多弯一点 |

常用骨架：胯是根，`chest` 挂在 `hip` 上，`head` 挂在 `chest` 上；脚用 `pin` 钉在地上，小腿 `pin` 挂在脚上，大腿用 `span` 从胯连到小腿，这样身体怎么动脚都不滑。

### responses

一个通道带动一组曲线，用来写“手翻过来时腕部先往里收再放开”这类联动：

```json
{"id": "inside", "driver": "free", "keys": [[0, -9, -2], [0.22, -5, -1], [1, 0, 0]]}
```

`keys` 每行是 `[driver 的值, 输出 1, 输出 2, …]`。之后可以像通道一样引用 `inside`。

### volumes 和 depth：伪 3D 转头

```json
"volumes": {"turn": {"center": [443, 302, 150, 163], "yaw": "faceX", "pitch": "faceY"}}
```

`center` 是 `[中心 x, 中心 y, 横向半径, 纵向半径]`。部件写 `"volume": "turn"` 和 `depth`：

- `depth: [基准, 隆起]`：点的深度 = 基准 + 隆起 × √(1 − 0.77 × 到中心的归一化距离²)。越大越靠前，转头时移动越多；负数在转轴后面，会反向移动。
- `depth: [基准, 隆起, y1, y2, 根部深度]`：y1 以上用根部深度，到 y2 平滑过渡成前面的值。给长发、鬓发用，发根贴着头皮。
- 参考值（小法师，头宽约 300 像素，写成“基准+隆起”）：鼻 73+44、嘴 76+42、眉 59+54、眼睛 49+52、脸底和腮红 −6+52、发顶 0+27、耳朵 −25～−48+14、后脑 −16+8、发结 −22+7、马尾 −42+10。刘海 `[34, 87, 179, 323, 18]`，鬓发 `[27, 71, 188, 336, 14]`。身体体积：胸结 19+33、斗篷 7+32、马甲 7+24、裙褶 6+26、后衬 −15+8。转 12° 时，鼻和嘴相对脸颊轮廓约移动 16 像素，眼睛约 12～14 像素。
- `pitch`：抬头低头时的移动倍率，默认 1。
- `wrap: [方向 ±1, 包裹量, y1, y2]`：转到远侧时，薄片（鬓发）绕到脸的侧面，方向 1 表示向右转时包裹。

### parts

| 字段 | 内容 |
|---|---|
| `id` | 编号，字母开头，只用字母、数字和下划线 |
| `label` | 中文名 |
| `texture` | `textures/名字.png` |
| `rect` | 贴图在原图里的位置 `[x, y, 宽, 高]`，宽高等于 PNG 的尺寸。四周留 2 像素以上透明边 |
| `z` | 前后次序，大的在前 |
| `bind` | 骨头编号；或沿一个方向在几根骨头之间过渡，见下 |
| `mesh` | 网格大小 `[横向, 纵向]` 像素。会弯的用 6～8，硬的用 20～40，睫毛用 `[1.8, 5]` |
| `volume`、`depth`、`pitch`、`wrap` | 伪 3D，见上 |
| `spring` | 弹簧链编号 |
| `opacity` | `[通道, a, b]`：通道为 a 时全透明，为 b 时全显示。两件互换时写成 `["free", 0.5499, 0.55]` 和 `["free", 0.55, 0.5499]`，在同一刻切换 |
| `eye`、`role`、`mask`、`fit`、`highlight`、`probe` | 眼睛部件，见下 |
| `mouth` | `true` 表示口型贴图，同一时刻只显示一张 |
| `adjust` | 手工微调 `[右移, 下移, 顺时针角度, 横向缩放, 纵向缩放]`，绕部件中心，默认 `[0, 0, 0, 1, 1]` |
| `alpha`、`hidden` | 手工设置的透明度（0～1）和隐藏 |

过渡绑定：`{"axis": [0, 1], "keys": [[385, "head"], [426, "chest"]], "ease": 0.3}`。沿 `axis` 投影后，385 处完全跟头，426 处完全跟胸，中间渐变。脖子、腰、胳膊和腿的弯曲都靠它。`ease` 为 0 是线性，1 是平滑，默认 1。

### eyes

每只眼睛一项。`x` 是一排从左到右的横坐标，下面四条曲线都在这些位置取值：

| 字段 | 内容 |
|---|---|
| `key` | 例如 `"L"`，部件用 `"eye": "L"` 引用 |
| `origin` | 眼球中心，瞳孔缩放和微调绕这里 |
| `x` | 横坐标，要盖住整条上睫毛 |
| `top`、`bottom` | 睁眼时上、下眼皮的边缘 |
| `closed`、`happy` | 闭眼弧线、笑眼弧线 |
| `look`、`lid`、`smile`、`pupil` | 视线、闭合、笑眼、瞳孔放大用哪个通道 |
| `catchlight` | 瞳孔放大时高光的 `[右移, 下移, 放大倍数]` |
| `scale` | 瞳孔放大到 1 时虹膜变大多少，例如 0.09 |
| `edge` | 可选。`{part, sign, points}`：脸部轮廓上的几个点，转头时眼睛不会画到脸外面。左边的轮廓 `sign` 为 1，右边为 −1 |
| `stroke` | 可选。上睫毛变成笑眼时的配准：`pair` 是笑眼部件；`x` 是一排横坐标；`middle` 是上睫毛笔画中线，`target` 是对应的笑眼中线，`width` 是粗细比例，`dest` 是笑眼的左右端 |

眼睛部件的 `role`：

- `window`：眼白、虹膜、高光。按上下眼皮裁剪，闭眼时被遮住而不是压扁。虹膜和高光要写 `"mask": "眼白部件"`，它们只在眼白里面显示，并跟着视线移动。
- `upper`：上睫毛，沿弧线往下移。
- `lower`：下眼线，闭眼时淡出。
- `joy`：笑眼的弧线贴图，只作 `stroke` 的素材，不单独显示。

其它：`fit: [a, b, 高度倍数, 下移]` 让虹膜随瞳孔放大改变高矮；`highlight: true` 的高光按 `catchlight` 移动，要用 `probe` 写出中心点。没有笑眼时 `happy` 可以和 `closed` 相同，并省略 `stroke`。

### mouth

```json
"mouth": {"open": "mouthOpen", "form": "mouthForm", "center": [452.5, 405.5], "rise": 15, "shift": 2.7, "arc": 5,
  "shapes": [["mouth_line", 452.5, 405.5], ["mouth_smile", 453, 401], ["mouth_round", 456, 398], ["mouth_laugh", 455, 391]]}
```

四张口型依次是：闭、闭且微笑、张、张且微笑，后面两个数是贴图自己的中心。`open` 超过 0.07 换成张嘴的两张，`form` 决定笑不笑（闭嘴时以 0.14 为界，张嘴时以 0.48 为界）。`rise` 是张嘴时嘴上移多少，`arc` 是微笑时嘴角上移多少。角色不需要某种口型时，可以换成别的表情（例如波浪嘴），名字随意，位置的含义不变。

### physics

```json
"physics": {"hz": 120, "warmup": 2, "chains": {"tailL": {
  "line": [[320, 238], [321, 279], [324, 333], [330, 377]],
  "hz": 2.26, "damping": 0.57, "follow": 0.57, "inertia": [1.36, 0.99], "coupling": 1.06,
  "wind": [7, 2.4], "phase": 66, "air": 1, "gravity": 14, "limit": [41, 28], "falloff": 19,
  "force": [["gust", 0, -34], ["gust", 0, -8]], "sway": [["swayTailL", 0, -34], ["swayTailL", 0, 5]]}}}
```

`line` 是沿着软部件的折线（3～16 个点），第一点是根，固定不动；形状就是静止时的样子。整圈的位移在载入时按固定步长算好，播放时查表。

| 字段 | 内容 | 参考 |
|---|---|---|
| `hz` | 多快弹回来 | 马尾 2～2.3，斗篷 2.7，裙褶 3.2，鬓发 3.4，硬的小件 5～6，高光 8 |
| `damping` | 越小回弹越多 | 呆毛 0.3，布 0.5～0.7 |
| `follow` | 相邻节的牵连，越大越像一整根 | 0.35～0.65 |
| `inertia` | 横、纵向惯性，根部突然动时甩多远 | 马尾 1.4，裙 0.5，硬件 0.15 |
| `coupling` | 竖直的加速度有多少变成横甩 | 0；马尾 ±1 |
| `wind`、`phase` | 横、纵向受风幅度（像素）和错开的相位 | 马尾 7，鬓发 4，刘海 2 |
| `air`、`gravity` | 空气阻力、把偏离的部分往下拉 | 1～2、10～30 |
| `limit` | 末端最多偏多少像素，柔性限幅 | |
| `falloff` | 可选，粗而卷的发束用，让同一截面一起动 | 10～25 |
| `arc` | 可选，卷成圈的呆毛用：绕根部转动，单位像素 | 约等于根到弧顶的距离 |
| `rigid` | 可选，整件跟着末端走，用于发夹、小包 | |
| `force` | 可选，`[横, 纵]` 两个表达式，瞬时推力。只在播放时生效 | |
| `sway` | 可选，`[横, 纵]` 两个表达式，手动摆动。静态姿势也生效，编辑器的“头发·衣服”滑块用它 | |

几个部件可以共用一条链，骨头和深度取第一个用到它的部件。

### groups、panels、handles

```json
"groups": [{"id": "hair", "label": "头发", "parts": ["tuft", "bangC"]}],
"panels": [{"id": "pose", "label": "姿势", "fields": [["bodyZ", 0], ["faceZ", 0], ["breath", 0]]}],
"handles": [{"label": "头", "parts": ["face", "crown"], "drag": [["faceX", 0], ["faceY", 0]], "shift": [["faceZ", 0]]}]
```

- `groups`：左栏的分组，按从上到下的身体顺序写。每件只进一组，没写的归到“其他”。
- `panels`：右栏的滑块分组。建议四组：`pose` 姿势、`face` 表情、`cloth` 头发·衣服、`hand` 手和道具。没写进去的通道归到“更多”。
- `handles`：在画布上按住这些部件拖动时改哪些通道，`shift` 是按住 Shift 时改的。编辑器按“抓住的点跟着鼠标走”换算数值。

## actions/*.json

```json
{"label": "待机", "fps": 24, "frames": 240, "loop": true,
 "channels": {"faceX": [[0, 0], [20, 6], [60, -4], [240, 0]], "breath": {"waves": [[[1, 4, 0]]]}},
 "wind": [[0.72, 5, 0], [0.45, 8, -76]],
 "effects": []}
```

- `channels`：没写的通道为 0。关键帧表每行 `[帧, 分量 1, 分量 2, …]`，帧号递增，第一行是第 0 帧；行里少写的分量为 0，同一通道各行长度一致。
- 关键帧之间用单调曲线插值，不会过冲；要过冲就自己写出过冲的那一帧。
- 循环动作的最后一行放在第 `frames` 帧，数值和第 0 帧相同（整圈旋转可以停在 360）。
- `loop` 写 `false` 时只播一遍，到头停在最后一刻；不写按循环处理。
- `waves`：每个分量一组 `[幅度, 每圈次数（整数）, 相位度数, 延迟帧数]`，相加后减去起点，保证第 0 帧为 0。
- `wind`：`[幅度, 每圈次数（整数）, 相位度数]` 相加，各条链再乘自己的 `wind`。
- `effects`：硬边碎片，见小法师的例子。`origin` 写死位置，或用 `bone` 加 `point` 取那一刻的骨头位置。`marks` 每片 `[dx, dy, 半径, 转角, 角数, 颜色, 延迟]`。

## 引擎接口

```js
const player = await MeshPlayer.create(canvas, character, action, sources, { pixelRatio: 2, autoplay: false });
player.seek(1.5);                                   // 停在 1.5 秒
player.seek(1.5, { faceX: [8] });                   // 同一刻，临时顶替一个通道
player.pose({ faceX: [12] }, { springs: true });    // 静止骨架上摆姿势，头发落到静止位置
player.probe(1.5);                                  // { 部件: [x, y] }，有弹簧的取末梢
player.setAction(next); player.setCharacter(next); player.destroy();
```

- `sources` 是 `{贴图路径: 网址、图片或画布}`，也可以是函数。
- 没有 WebGL2 时自动改用软件绘制，`player.renderer` 会是 `software`，默认半尺寸。
- `MeshPlayer.evaluate / solve / locate / bake / settle` 是不依赖浏览器的纯计算，Node 里也能用。
