/** 从图片新建：任务的数据类型，和不依赖界面的判断、估算。后端规则在 server/live2d/{jobs,planner}.py。 */

export type Engine = 'seethrough' | 'nanobanana';
export type Mode = 'mixed' | Engine;
/** Astra 的思考强度。 */
export type Effort = 'max' | 'xhigh' | 'high';
export type JobStatus = 'planning' | 'review' | 'queued' | 'running' | 'done' | 'failed';

export interface PlanImage { id: string; title: string; draw: string; skip: string; split: 'none' | 'pair' | 'face'; labels: string[]; hair: boolean; seethrough: string[]; engine: Engine; z: number; use: boolean }
export interface PlanExtra { id: string; title: string; ask: string; use: boolean }
/** 在原图上只改一处的图：补画、表情、动作姿势。 */
export type ExtraKey = 'hints' | 'expressions' | 'poses';
export interface Beat { time: string; text: string }
export interface Plan {
  suitable: boolean;
  problems: string[];
  name: string;
  character: string[];
  images: PlanImage[];
  hints: PlanExtra[];
  expressions: PlanExtra[];
  poses: PlanExtra[];
  parts: string[];
  story: Beat[];
}

export interface Check { ok: boolean; why?: string }
export interface Layer { name: string; item: string; label: string; z: number; engine: Engine | 'manual'; file: string | null; check: Check; note?: string; box?: [number, number, number, number]; size?: [number, number] }
export interface Extra { id: string; kind: 'hint' | 'expression' | 'pose'; title: string; file: string | null; check: Check }
export interface Layers { layers: Layer[]; extras: Extra[]; score?: { different: number; missing: number } | null; missing?: string | null; preview?: string | null }

export interface Quota { used: number; resets_at: number | null; week: number; week_resets_at: number | null; balance: number | null }
export interface WorkerState { online: boolean; worker: string | null; abilities: { seethrough?: boolean; nanobanana?: boolean; astra?: boolean; agy?: boolean; quota?: Quota | null } }
/** 网页上「让 AI 接着改」的一次请求，制作服务接上原来的对话把 prompt 交给它。 */
export interface ReviseRequest { id: string; prompt: string; minutes?: number; stalled?: number; credits?: number }
export interface Options { mode: Mode; agent: 'astra' | 'agy'; effort?: Effort; credits: number; wish: string; chat_session?: string; only?: string[] | null; part?: string; label?: string; note?: string; revise?: ReviseRequest; /** side：横版游戏用的正侧面角色 */ view?: 'front' | 'side' }
export interface Progress { text?: string; percent?: number; notes?: string[]; usage?: { minutes?: number; credits?: number } }

export interface Fact { id: string; label: string; value: string; level: 'ok' | 'look' | 'bad'; hint?: string }
export interface Report { facts?: Fact[]; parts?: number; chains?: number; seconds?: number; minutes?: number; stalled?: number; week?: number; window?: number; credits?: number; agent?: string; effort?: string; model?: string; summary?: string; cut_short?: string; flaws?: string[]; images?: Record<string, string>; action?: string; revision?: [number, number] }

export interface JobSummary {
  job_id: string;
  kind: 'create' | 'redraw' | 'action';
  name: string;
  status: JobStatus;
  stage: 'plan' | 'split' | 'build' | 'redraw';
  project_id: string | null;
  error: string | null;
  progress: Progress;
  stopping: boolean;
  source_image: string;
  started_at: number | null;
  created_at: number;
  updated_at: number;
  part?: string;
  /** 加动作的任务做好以后，加进工程的动作编号。 */
  action?: string | null;
}
export interface JobDetail extends JobSummary { base_url: string; plan: Plan | null; options: Options; layers: Layers | null; report: Report | null; worker?: WorkerState }

// ---------------------------------------------------------------- 给做好的角色加动作
/** 加动作的分镜。images、hints 永远是空的，和清单同一个结构，画姿势图那一步照常能用。 */
export interface ActionPlan {
  suitable: boolean;
  problems: string[];
  name: string;
  id: string;
  loop: boolean;
  seconds: number;
  story: Beat[];
  events: { time: number; name: string }[];
  images: never[];
  hints: never[];
  expressions: PlanExtra[];
  poses: PlanExtra[];
}
export type ActionJob = Omit<JobDetail, 'plan'> & { plan: ActionPlan | null };

/** 常用的动作：写进要求里交给写分镜的人。和 server/live2d/planner.py 的参考时长一致。 */
export const ACTION_PRESETS: { label: string; wish: string }[] = [
  { label: '攻击', wish: '攻击：先蓄力往后收，再快速出手（挥拳、挥武器或推掌，看角色拿着什么），命中的那一刻停一下，然后收回。' },
  { label: '受击', wish: '受击：被正面打中，身体和头猛地往后仰，眼睛一闭、表情吃痛，头发衣服往前甩，再慢慢站稳。' },
  { label: '胜利', wish: '胜利：赢了以后开心地举手欢呼或比个手势，笑出来，头发衣服跟着弹，最后停在得意的样子附近。' },
  { label: '施法', wish: '施法：手抬起来聚力，身体微微前倾、表情专注，在最用力的那一刻把法术放出去，然后收手。' },
  { label: '倒下', wish: '倒下：受到致命一击，膝盖一软、身体往下沉、头垂下，眼睛闭上，停在倒下的样子，不再回来。' },
  { label: '点头', wish: '点头：轻轻点两下头，眼睛跟着眨一下，带一点微笑。' },
  { label: '摇头', wish: '摇头：左右摇两下头表示不同意，眉头微皱，头发跟着甩。' },
];

/** 横版游戏的侧面角色常用的动作：原地走、跑，跳的高度由游戏给。和 server/live2d/planner.py 的 SIDE_ACTION_NOTE 一致。 */
export const SIDE_ACTION_PRESETS: { label: string; wish: string }[] = [
  { label: '走路', wish: '走路：原地循环，一圈两步约 1 秒，支撑脚匀速往后挪，身体轻轻起伏，手臂和同侧的腿反向摆，头发衣服跟着晃。' },
  { label: '跑步', wish: '跑步：原地循环，一圈两步约 0.6 秒，有两脚离地的一瞬，身体前倾，弯肘大幅摆臂，头发和裙摆往后飘。' },
  { label: '跳跃', wish: '跳跃：下蹲蓄力，蹬地起跳（takeoff），空中收腿、头发衣服往下拖，落地缓冲（land）再站回原样，身体不整体升高。' },
  { label: '攻击', wish: '攻击：朝前方出手（挥拳、挥武器或推掌，看角色拿着什么），先往后收一下蓄力，命中的那一刻停一下，然后收回。' },
  { label: '受击', wish: '受击：被正面打中，身体和头往后仰，眼睛一闭、表情吃痛，头发衣服往前甩，再站稳。' },
];

/** 分镜里要画、还没画出来的姿势图和表情图。 */
export const actionRemaining = (plan: ActionPlan, layers: Layers | null): PlanExtra[] => {
  const drawn = new Set((layers?.extras ?? []).filter(extra => extra.file).map(extra => extra.id));
  return [...plan.poses, ...plan.expressions].filter(item => item.use && !drawn.has(item.id));
};

/** 开始前要补的内容。 */
export function actionProblem(plan: ActionPlan): string | null {
  if (!plan.story.some(beat => beat.text.trim())) return '分镜至少要有一拍';
  const blank = [...plan.poses, ...plan.expressions].find(item => item.use && (!item.title.trim() || !item.ask.trim()));
  return blank ? `“${blank.title.trim() || '没有名字的一张'}”还没写要画什么` : null;
}

/** 加动作的任务在列表、时间轴上的一行状态。 */
export function actionStatusText(job: JobSummary): string {
  if (job.stopping) return '正在停下';
  if (job.status === 'planning') return '正在写分镜';
  if (job.status === 'queued') return job.progress.text || '排队中';
  if (job.status === 'running') return job.progress.text || '正在做';
  if (job.status === 'failed') return job.error || '没有做成';
  if (job.status === 'done') return job.action ? `已加进工程（${job.action}）` : '已做好';
  if (job.error) return `等你看：${job.error}`;
  return job.stage === 'split' ? '姿势图画好了，等你看' : '分镜写好了，等你看';
}

/** 时间轴上要不要提醒用户去看：在做，或者等用户。 */
export const actionOpen = (job: JobSummary) => job.status !== 'done' && !(job.status === 'review' && job.error === '已停止');

export const MODES: { id: Mode; label: string; hint: string }[] = [
  { id: 'mixed', label: '混合', hint: '简单的用本地模型拆，其余和没拆好的用 Nano Banana 画' },
  { id: 'nanobanana', label: '全部 Nano Banana', hint: '最干净，也最慢' },
  { id: 'seethrough', label: '全部本地模型', hint: '最快。动物耳朵、武器柄常会漏掉，衣服容易粘在一起' },
];
export const ENGINE_LABEL: Record<Layer['engine'], string> = { seethrough: '本地模型', nanobanana: 'Nano Banana', manual: '自己画的' };

/** 每一步大约多少分钟。按小法师和狐狸忍者两次实测取的平均。 */
const MINUTES = { model: 2.5, layer: 2.2, extra: 1.4 };
export const BUILD_MINUTES = 55;

export const EFFORTS: { id: Effort; hint: string }[] = [
  { id: 'max', hint: `推荐。实测约 ${BUILD_MINUTES} 分钟，几乎用满 5 小时额度，约占每周额度的 18%；全扣余额约 500 点` },
  { id: 'xhigh', hint: '实测过一次，时间和用量跟 max 差不多' },
  { id: 'high', hint: '实测过一次，用量跟 max 差不多，没有省' },
];

/** 制作服务记下的是模型的完整编号，给人看时换成名字。 */
export const agyName = (model?: string) => (model?.startsWith('claude-opus-5-5') ? 'agy 里的 Opus 5.5' : 'agy');

export const working = (job: Pick<JobSummary, 'status'>) => job.status === 'planning' || job.status === 'queued' || job.status === 'running';

/** 这张图实际用哪种方法画。整体选了一种时，各张自己的设置先不管用。 */
export const engineOf = (image: PlanImage, mode: Mode): Engine => mode === 'mixed' ? image.engine : mode;

const EXTRAS: Record<ExtraKey, { id: string; title: string }> = { hints: { id: 'hint', title: '去掉……' }, expressions: { id: 'expression', title: '新表情' }, poses: { id: 'pose', title: '新姿势' } };
export const extrasOf = (plan: Plan): PlanExtra[] => [...plan.hints, ...plan.expressions, ...plan.poses];
export const EXTRA_LABEL: Record<Extra['kind'], string> = { hint: '补画', expression: '表情', pose: '姿势' };

/** 清单里要画、但还没有画出来的。 */
export function remaining(plan: Plan, layers: Layers | null): { images: PlanImage[]; extras: PlanExtra[] } {
  const drawn = new Set([...(layers?.layers ?? []).filter(layer => layer.file).map(layer => layer.item), ...(layers?.extras ?? []).filter(extra => extra.file).map(extra => extra.id)]);
  return { images: plan.images.filter(item => item.use && !drawn.has(item.id)), extras: extrasOf(plan).filter(item => item.use && !drawn.has(item.id)) };
}

export function estimateSplit(plan: Plan, mode: Mode, layers: Layers | null): { local: number; remote: number; minutes: number } {
  const { images, extras } = remaining(plan, layers), local = images.filter(image => engineOf(image, mode) === 'seethrough').length, remote = images.length - local;
  return { local, remote: remote + extras.length, minutes: Math.ceil((local ? MINUTES.model : 0) + remote * MINUTES.layer + extras.length * MINUTES.extra) };
}

export const minutesText = (minutes: number) => minutes < 10 ? `${Math.max(1, Math.round(minutes))} 分钟` : `${Math.round(minutes / 5) * 5} 分钟`;

/** 打开任务时先看哪一页。 */
export function pageOf(job: Pick<JobDetail, 'status' | 'stage' | 'layers'>): 'run' | 'done' | 'plan' | 'layers' {
  if (job.status === 'done') return 'done';
  if (working(job)) return 'run';
  return job.layers?.layers.length ? 'layers' : 'plan';
}

/** 没过检查的图层和补画图。 */
export const unsettled = (layers: Layers | null) => [...(layers?.layers ?? []), ...(layers?.extras ?? [])].filter(item => !item.check.ok);

/** 放大看缺了什么：比例换成人话。 */
export function scoreText(score: Layers['score']): { level: 'ok' | 'look' | 'bad'; text: string } | null {
  if (!score) return null;
  const percent = (value: number) => `${(value * 100).toFixed(value < .1 ? 1 : 0)}%`, level = score.missing > .03 ? 'bad' : score.missing > .012 || score.different > .13 ? 'look' : 'ok';
  return { level, text: `叠回去和原图比：${percent(score.different)} 的地方有明显差别，漏掉 ${percent(score.missing)}` };
}

const clock = (time: number) => new Date(time).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' });
const day = (time: number) => new Date(time).toLocaleDateString('zh-CN', { month: 'numeric', day: 'numeric' });

export function quotaText(quota: Quota | null | undefined): string {
  if (!quota) return '还没有查到 Codex 额度';
  const window = quota.resets_at ? `5 小时额度已用 ${quota.used}%，${clock(quota.resets_at)} 恢复` : '5 小时额度还没用';
  const week = quota.week_resets_at ? `；本周已用 ${quota.week}%，${day(quota.week_resets_at)} 恢复` : '';
  return `${window}${week}${quota.balance === null ? '' : `；余额 ${Math.round(quota.balance)} 点`}`;
}

/** 改清单里的一张。清单都是不可变数据，没动到的保持原引用。 */
export const patchImage = (plan: Plan, id: string, change: Partial<PlanImage>): Plan => ({ ...plan, images: plan.images.map(item => item.id === id ? { ...item, ...change } : item) });
export function patchExtra(plan: Plan, key: ExtraKey, id: string, change: Partial<PlanExtra>): Plan {
  return { ...plan, [key]: plan[key].map(item => item.id === id ? { ...item, ...change } : item) };
}

/** 左右成对的要有两个名字。 */
export function withSplit(image: PlanImage, split: PlanImage['split']): PlanImage {
  if (split === image.split) return image;
  return { ...image, split, labels: split === 'pair' ? [`左${image.title}`, `右${image.title}`] : [image.title] };
}

export function freshId(plan: Plan, prefix: string): string {
  const taken = new Set([...plan.images, ...extrasOf(plan)].map(item => item.id));
  for (let index = 1; ; index++) if (!taken.has(`${prefix}_${index}`)) return `${prefix}_${index}`;
}

export function addImage(plan: Plan): { plan: Plan; id: string } {
  const id = freshId(plan, 'part');
  return { id, plan: { ...plan, images: [...plan.images, { id, title: '新图层', draw: '', skip: '', split: 'none', labels: ['新图层'], hair: false, seethrough: [], engine: 'nanobanana', z: 5, use: true }] } };
}

export function addExtra(plan: Plan, key: ExtraKey): { plan: Plan; id: string } {
  const id = freshId(plan, EXTRAS[key].id);
  return { id, plan: { ...plan, [key]: [...plan[key], { id, title: EXTRAS[key].title, ask: '', use: true }] } };
}

/** 开始之前要补的内容。 */
export function planProblem(plan: Plan): string | null {
  const images = plan.images.filter(item => item.use);
  if (!images.length) return '至少要留一张图层';
  const blank = images.find(item => !item.title.trim() || !item.draw.trim()) ?? extrasOf(plan).find(item => item.use && (!item.title.trim() || !item.ask.trim()));
  return blank ? `“${blank.title.trim() || '没有名字的一张'}”还没写要画什么` : null;
}

/** 列表上的一行状态。 */
export function statusText(job: JobSummary): string {
  if (job.stopping) return '正在停下';
  if (job.status === 'planning') return '正在看图列清单';
  if (job.status === 'queued') return job.progress.text || '排队中';
  if (job.status === 'running') return job.progress.text || '正在做';
  if (job.status === 'failed') return job.error || '没有做成';
  if (job.status === 'done') return '已做好';
  return job.error ? `${job.stage === 'split' ? '图层' : '清单'}等你看：${job.error}` : job.stage === 'split' ? '图层拆好了，等你看' : '清单列好了，等你看';
}

/** 从推送判断要不要提醒：一步做完了，而用户没有在看它。 */
export function finished(before: JobSummary | undefined, after: JobSummary): { text: string; good: boolean } | null {
  if (!before || !working(before) || working(after) || before.stopping) return null;
  if (after.status === 'done') return { text: after.kind === 'action' ? `新动作“${after.name}”做好了，已经加进工程` : `“${after.name}”做好了，可以打开看`, good: true };
  if (after.status === 'failed' || after.error) return { text: `“${after.name}”停下了：${after.error ?? '没有做成'}`, good: false };
  if (after.kind === 'action') return { text: before.status === 'planning' ? `新动作“${after.name}”的分镜写好了，去看看` : `新动作“${after.name}”的姿势图画好了，去看看`, good: true };
  return { text: before.status === 'planning' ? `“${after.name}”的清单列好了` : after.kind === 'redraw' ? `“${after.name}”画好了，去看看` : `“${after.name}”的图层拆好了，去看看`, good: true };
}

/** 「让 AI 接着改」的预设：按新标准放宽骨骼幅度。和 tools/live2d_worker/brief.md 里的范围目标一致。 */
export const WIDER_RANGE_PROMPT = `把骨骼能动的幅度放大，待机动作的内容和节奏不改。

目标范围（左右按画面说，方向按身体说）：
- 脸朝左右 ±20°，抬头低头 ±15°，歪头 ±15°。
- 每条能自由活动的手臂：肩向外抬到 60°、向里收到 30°；肘顺着自然弯曲的方向弯到 45°，反方向最多 5°；腕 ±30°。
- 拿着道具的手和别的滑块不用改。身体转向放大了也看不出效果，这次不处理。

要求：
- 每个滑块推到两头都不能露底、断线、重影、变形走样，两两组合也一样（比如转头同时抬头，肩抬起同时弯肘）。
- 手臂抬起后露出来的身体侧面、腋下和袖子内侧，要有干净的底色和连续的墨线。肩头和肘弯的补画伸进相邻部件 20 像素以上，转起来像圆头关节。
- 转头到头时，远侧的脸颊和下巴轮廓跟着往里收一点，五官不能贴到脸边上。
- 静止画面必须和原图一样；部件编号、中文名和滑块编号不变。
- 用 kit/poses.mjs 放大看两头，做完跑完整的 kit/check.py，在 NOTES.md 里写清每个通道最后的范围和还不满意的地方。`;

/** 上次选的余额上限，开始制作和接着改共用。0 表示不花余额。 */
export const CREDITS_KEY = 'live2d-credits', DEFAULT_CREDITS = 500;
export const rememberedCredits = (): number => {
  const value = Number(localStorage.getItem(CREDITS_KEY) ?? DEFAULT_CREDITS);
  return Number.isFinite(value) ? Math.min(3000, Math.max(0, Math.round(value))) : DEFAULT_CREDITS;
};
