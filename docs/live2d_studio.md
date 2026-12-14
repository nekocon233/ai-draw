# Live2D Studio

在 ai-draw 里把一张角色图做成会动的角色，再调部件、参数和动作，最后导出。

入口：侧栏的「Live2D Studio」；结果图上的「Live2D」（在「编辑」旁边）；链接 `?live2d=<工程编号或任务编号>`。

做法：原画像素直接当贴图，部件沿墨线剪开，放在三角网格上变形；头发和衣服由弹簧带动。不是官方 Live2D，不产出 `.moc3`。

## 组成

| 部分 | 位置 |
|---|---|
| 播放引擎 | `frontend/src/features/live2d/engine/engine.js` |
| 数据格式 | `docs/live2d_format.md`，检查规则在 `server/live2d/schema.py` |
| 界面 | `frontend/src/features/live2d/` |
| 工程接口 | `server/api/live2d.py`（`/api/live2d`），文件在 `server/live2d/store.py`，导出在 `server/live2d/export.py` |
| 自动制作 | 界面在 `frontend/src/features/live2d/create/`，接口在 `server/api/live2d_jobs.py`，状态流转在 `server/live2d/jobs.py`，看图列清单在 `server/live2d/planner.py` |
| 制作服务 | `tools/live2d_worker/`，跑在主机上，不进镜像 |
| 数据表 | `live2d_projects`（工程）、`live2d_jobs`（制作任务） |

### 引擎

- 只有一份，是不带模块语法的脚本，挂在 `globalThis.MeshPlayer`。Studio 通过 `engine/index.ts` 使用它，导出的网页和 AI 制作任务直接用这个文件。
- 有 WebGL2 时用显卡画；没有时自动改用软件绘制，变形计算是同一套。软件绘制播放时用半尺寸，暂停后恢复。
- 改部件的显隐、透明度、次序和微调立即生效；改网格、骨架或贴图会重建（约 10 毫秒）；弹簧重算约 85 毫秒，所以编辑时先沿用旧结果（`stale`），停手 0.16 秒后由画布控制器调 `refresh()`。
- 改引擎以后，要确认旧数据画出来逐像素不变。

### 界面

- `store.ts`：工程、撤销历史、选中和播放设置。`clock.ts`：播放头，每帧都变，所以不进 React 状态，滑块和时间轴自己订阅并直接改 DOM。
- `stageController.ts`：画布的播放、缩放、点选、拖动和叠加层，不经过 React。
- `document.ts`、`timeline.ts`、`edits.ts`、`history.ts`、`view.ts`、`outline.ts`、`rigDrag.ts`、`textures.ts`、`psd.ts`：纯函数或可以脱离界面的逻辑，测试在 `frontend/tests/live2d*.test.ts`。
- 修改数据只通过 `edit(说明, 改法, 合并标记)`。没变的部分沿用原来的引用，引擎据此决定要不要重建。一次拖动用 `newGesture()` 的标记，从按下到松开只算一步撤销。
- 停止修改 1.2 秒后自动保存。保存带版本号，别处改过就返回 409，界面提示载入最新。

### 编辑

| 功能 | 做法 |
|---|---|
| 参数 | 拖滑块是临时顶替（`overrides`），点「添加关键帧」或按 K 才写进动作。波形通道第一次加关键帧时转成关键帧 |
| 骨骼模式 | 圆圈碰到的部件属于哪个 `handles`，就拖哪几个滑块。`rigDrag.ts` 用差分和最小二乘把“抓住的点跟着鼠标走”换算成数值，到了滑块范围就停 |
| 选择模式 | 只有已经选中的部件能拖、转、缩放，写进 `adjust`；可以让同组一起动 |
| 网格模式 | 画面回到原图姿势，拖弹簧折线上的点 |
| 换贴图 | 单张 PNG：和部件一样大、和原图一样大，或它们的整数倍缩放；网页画板：复用图片编辑器，垫着原图；分层 PSD：图层名末尾的 `[编号]` 用来对上部件，只替换像素变了的层 |
| 恢复 | 单件或整个工程回到 `original`，都能撤销 |

快捷键：空格播放，V 选择，R 骨骼，M 网格，H 抓手，G 骨架，K 添加关键帧，Delete 删除播放头处的关键帧，0 适应窗口，1 实际大小，方向键逐帧。

PSD 用 ag-psd（MIT，锁定 34.2.3），用到时才加载。PSD 里相邻又同组的部件放进一个文件夹，叠放次序不变。

### 存储

- 工程数据（角色和动作）存在 `live2d_projects.document`，导入时的样子另存在 `original`。
- 贴图按内容命名，放在 `uploads/live2d/{用户}/{工程}/textures/`。原图和缩略图在同一目录。
- 这个目录不在 `USER_SCOPED_ROOTS` 里，删聊天记录不会碰到它。保存时会清掉一周前、两个版本都不再用的贴图；删除工程时整个目录一起删。

## 工程包

ZIP 里是 `character.json`、`actions/*.json`、`textures/*.png`，可以带一张 `source.png`（原图）和 `project.json`（动作的顺序和当前动作）。导入时只认这些文件，其余忽略；外面可以套一层文件夹。

## 导出

| 格式 | 在哪里做 |
|---|---|
| PNG、PSD、网页包 | 浏览器 |
| MP4、GIF、APNG、精灵图 | 浏览器逐帧画好，分批上传（`/projects/{id}/renders`），后端合成后放进现有的 `video`、`gif`、`apng`、`spritesheet` 目录 |

- 画面另开一个播放器画，不影响编辑。没有 WebGL2 时用软件绘制，结果一样，慢一些。
- 网页包解开就能播放（`index.html`），带 Phaser 示例和引擎，也能原样导回来。
- 从聊天结果新建的工程，导出后可以放回那一轮聊天（`/projects/{id}/attach`）。

## 从图片新建

1. **列清单**（约 2 分钟，后端）。不是白底的图先抠背景，再由 Codex 视觉模型写出要拆的图层、补画图、表情和待机动作。用户和模型写的清单都过 `normalize_plan`。
2. **拆层**（制作服务）。每张图层可以用本地的 See-through，也可以用 Nano Banana；默认混合：眼睛、眉毛、嘴用本地模型，其余用 Nano Banana，本地模型拆得不好的自动改画。
3. **看图层**。没过检查的排在最前面，可以带说明重画、换一种画法，或传自己画的（和原图一样大的透明 PNG）。
4. **制作**（制作服务，约 55 分钟）。Astra 的思考强度可选 max（默认）、xhigh、high，记在任务选项的 `effort` 里；没选时用制作服务的 `LIVE2D_CODEX_EFFORT`。AI 沿墨线剪件、绑骨架、接弹簧、排动作，做完后用同一份工具重新验收，存成工程。

实测（小法师、狐耳忍者、橙发小工匠三个角色）：See-through 一次约 2.5 分钟；Nano Banana 每张图层约 2.2 分钟，补画和表情约 1.4 分钟；Astra 做一个角色用掉 5 小时额度的 70%～90%，每周额度的 15% 左右（强度 max）。xhigh 和 high 各实测过一个角色，用量跟 max 一样：思考只占一小部分，大头是复查时反复重读前文。high 那次第一版完整的角色 15 分钟就有了，只用了每周额度的 3%，后面的复查用了 13%。

拆层检查（`tools/live2d_worker/images.py`）按前后次序叠起来和原图比：

| 检查 | 意思 |
|---|---|
| 画到轮廓外面 | 被挡住的东西不可能出现在白底上，超过 3% 就是画错了 |
| 和原图不一样 | 这件露在最上面的地方，超过 30% 不同就是漏画或改了设计 |
| 整体偏了 | 多数小块指向同一个方向的错位 |

只和看得见的部分有关。上衣把裙子一起画进来这类粘连检查不出来，要靠眼睛看。

露出来的地方和原图差很多时，先试着换前后位置，明显更像原图就采用（清单偶尔会把身后的东西排到前面），还不行才重画。

### 任务

`live2d_jobs.status`：`planning` 列清单 → `review` 等用户 → `queued` 等制作服务 → `running` → `review` / `done` / `failed`。`stage` 是 `plan`、`split`、`build` 或 `redraw`。每次变化都推送 `live2d_job` 事件，只带概要；清单和图层由前端另取。

- 任务的图放在 `uploads/live2d/{用户}/{任务编号}/`。做完 30 天后连图一起删，工程不受影响。
- 不要的任务可以在列表卡片的“…”里删，任务页名字旁边也有，图一起删掉。正在拆层或制作的要先停下来；列清单和排队时可以直接删。
- 重画单个部件（`/projects/{id}/redraw`）也是一个任务：`hidden` 只补被挡住的地方，`whole` 整件换。结果先给用户比较，点了才换进工程。
- 接口里的 `enabled` 表示这个账号有自己的制作服务。其他账号看不到新建和重画的按钮。

### 制作服务

跑在主机上，用 `aidraw` 命令行保存的访问令牌登录，只领得到那个账号的任务。三条线分别做拆层、重画和制作，互不等待。

```bash
sudo HOME=/home/<用户> tools/live2d_worker/install.sh --example <参考成品目录>   # 第一次安装
sudo HOME=/home/<用户> tools/live2d_worker/install.sh                          # 更新代码或依赖后
journalctl -u live2d-worker -f                                                  # 看日志
/opt/live2d-worker/venv/bin/python -B tools/live2d_worker/worker.py --check     # 查各项能力
```

| 文件 | 内容 |
|---|---|
| `worker.py` | 领任务、分派、重启后接着做 |
| `split.py`、`seethrough.py`、`nano.py`、`images.py` | 拆层和检查 |
| `redraw.py` | 重画单个部件 |
| `build.py`、`brief.md`、`kit/` | 制作：任务书模板，给 AI 的剪件、打包、渲染、验收工具 |
| `agents.py` | 跑 Codex 和 agy：隔离、额度、进度 |

- **依赖和任务目录在 `/opt/live2d-worker`**，不在仓库里。任务目录两周没动过就删；AI 的中间图和验收用的逐帧图有一两 GB，做完就删，脚本和笔记留着。引擎、格式说明和检查规则用仓库里那一份，服务启动时拷过去。
- **隔离**：AI 只看得到自己的任务目录、工具和参考成品（Codex 用自带的权限配置，agy 用 bwrap），碰不到本机和内网的服务（systemd 的地址过滤）。Codex 的登录文件只做链接，AI 的命令读不到。**agy 没有这一层**：它要用登录才能跑，`~/.gemini` 整个挂进了沙箱，命令读得到登录文件和别的 Antigravity 对话。
- **额度**：开工前、等额度时和闲着时都用 `codex app-server` 的 `account/rateLimits/read` 查实时额度（不跑模型），所以用户在 ChatGPT 里重置以后马上能用。每次制作用掉的每周额度记在报告的 `week`。不花余额时，5 小时额度用到 92% 就停下，恢复后接着做。设了余额上限时，额度用完继续做，花到上限再等。agy 停下来时用 `agy usage --json` 看是不是额度用完了：5 小时的用完就等恢复，再用原来的对话接着做；每周的用完就交最近一次完整的版本。
- **断线**：Codex 连不上时会等网络恢复再自己接上；agy 重试两分多钟就放弃，制作服务等线路恢复后用原来的对话接着做。干等的时间不算在制作时间里：单独记在报告的 `stalled`，页面会写“线路断了，正在等它恢复”，AI 看 `work/clock.txt` 里的净用时，不会以为超时就提前收尾。
- **接着改**：已经交过的版本可以让同一个对话接着改，另存成新工程。在任务目录的 `run.json` 里写好 `thread`、`attempts` 和 `prompt`（要对它说的话），再重新开始制作；材料没变才接得上。
- **中断**：后端重启不影响手上的活。制作服务重启后任务回到队列：拆层接着画剩下的，正在生成的那张接着等；制作用原来的对话接着做。
- **生成位**：Nano Banana 走 ai-draw 的 `agy_image`，逐张排队，两张之间空出 20 秒。See-through 直接用 ComfyUI，有别的任务时等着。
- **生图限流**：Nano Banana 有自己的限额，几小时里画三十张左右会报额度不足，十几分钟后恢复。制作服务会自己等（1、3、7、15 分钟），都不行才停下，画好的都留着。
- **AI 没做完就停了**（额度、超时或出错）：有过完整版本的，交最近那一版，并在结果里说明原因；没有的算失败。
- **agy 制作是实验功能**：任务选项 `model` 决定由哪个模型做，`neon`（Gemini 4 Neon，默认）或 `opus`（Claude Opus 5.5，页面上没有放出来，只能用接口选）。用同一套图层各完整做过一个角色，自动检查都全过，但放大看，动起来都比 Astra 粗：
  - Gemini：45 分钟。有断线、碎块和没有描线的边。约占每周额度的 2%～3%。
  - Opus：32 分钟。静止画面最接近原图，抬手的路线也自然；但把脖子旁的背景当成衣服留了一块白底，额头和耳朵有碎线，揉眼的手像在捂脸。Claude 的额度和 Gemini 分开算，一个角色约占每周的 32%、5 小时的 63%。

页面上显示“制作服务没有在线”时，先看日志。访问令牌失效就重新运行 `aidraw auth setup --user <账号>`，再 `systemctl restart live2d-worker`。

改了 `tools/live2d_worker/` 以后要重新运行 `install.sh`（或 `systemctl restart live2d-worker`）。部署网页不会更新它。
