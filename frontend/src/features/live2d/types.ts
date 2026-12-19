/** Live2D 工程的数据类型，字段说明见 docs/live2d_format.md。 */

export type Point = [number, number];
export type Matrix = [number, number, number, number, number, number];
export type Values = Record<string, number[]>;
export type Expression = number | string | null | undefined | (string | number)[] | Expression[];
/** [通道, 分量] */
export type FieldRef = [string, number];

export interface ControlField {
  label: string;
  min: number;
  max: number;
  unit?: string;
  default?: number;
}

export interface Control {
  label: string;
  fields: ControlField[];
  /** 只在动态里有意义的瞬时推力，不放进姿势滑块。 */
  dynamicOnly?: boolean;
}

export interface Bone {
  id: string;
  kind?: 'pin' | 'span' | 'ik' | 'orient' | 'local';
  at: Point;
  parent?: string;
  end?: string;
  second?: string;
  to?: Point;
  hinge?: Point;
  control?: Expression;
}

export type Binding = string | { axis: Point; keys: [number, string][]; ease?: number };

export interface Part {
  id: string;
  label: string;
  texture: string;
  rect: [number, number, number, number];
  z: number;
  mesh: Point;
  bind: Binding;
  volume?: string;
  depth?: number[];
  pitch?: number;
  wrap?: number[];
  spring?: string;
  opacity?: [string, number, number];
  eye?: string;
  role?: 'window' | 'upper' | 'lower' | 'joy';
  mask?: string;
  fit?: number[];
  highlight?: boolean;
  probe?: Point;
  mouth?: boolean;
  /** 手工微调：[右移, 下移, 顺时针角度, 横向缩放, 纵向缩放] */
  adjust?: number[];
  alpha?: number;
  hidden?: boolean;
}

export interface Chain {
  line: Point[];
  hz: number;
  damping: number;
  follow: number;
  inertia: Point;
  wind: Point;
  limit: Point;
  phase: number;
  air: number;
  gravity: number;
  coupling?: number;
  falloff?: number;
  arc?: number;
  rigid?: boolean;
  force?: [Expression, Expression];
  sway?: [Expression, Expression];
}

export interface PartGroup {
  id: string;
  label: string;
  parts: string[];
}

export interface Panel {
  id: string;
  label: string;
  fields: FieldRef[];
}

export interface Handle {
  label: string;
  parts: string[];
  drag: FieldRef[];
  shift?: FieldRef[];
}

/** 表情预设：一组滑块的数值，游戏里 setExpression 时盖过动作里这几个通道。 */
export interface ExpressionPreset {
  label: string;
  values: Values;
}

export interface Character {
  version?: number;
  name?: string;
  stage: [number, number, number, number];
  source?: { width: number; height: number };
  atlas?: number;
  controls: Record<string, Control>;
  responses?: { id: string; driver: Expression; keys: number[][] }[];
  bones: Bone[];
  volumes?: Record<string, { center: number[]; yaw: Expression; pitch: Expression }>;
  eyes?: ({ key: string; origin: Point } & Record<string, unknown>)[];
  mouth?: Record<string, unknown>;
  physics?: { hz: number; warmup: number; chains: Record<string, Chain> };
  parts: Part[];
  groups?: PartGroup[];
  panels?: Panel[];
  handles?: Handle[];
  /** 表情预设，按编号存；编辑器里把滑块存成表情，游戏里 setExpression(编号) */
  expressions?: Record<string, ExpressionPreset>;
  /** 侧面角色画的是朝哪边（横版游戏用）；正面、四分之三侧面的不写 */
  facing?: 'right' | 'left';
}

/** 关键帧表，每行 [帧, 分量 1, 分量 2, …]。 */
export type KeyRows = number[][];
export type Channel = KeyRows | { waves: number[][][] };

/** 关键帧的缓动：in 缓入（到这一帧时慢下来），out 缓出（从这一帧慢慢起步），both 两头都缓。 */
export type EaseMode = 'in' | 'out' | 'both';
/** 动作事件：[帧号, 名字]，游戏运行时播到那一帧发出 event。 */
export type ActionEvent = [number, string];

export interface Action {
  id: string;
  label: string;
  fps: number;
  frames: number;
  loop: boolean;
  channels: Record<string, Channel>;
  /** 每个通道里标了缓动的关键帧：[[帧号, 缓动], …]。没写的照常平滑。 */
  ease?: Record<string, [number, EaseMode][]>;
  /** 走、跑这类原地循环：一圈下来往前走了多少像素（角色坐标）。游戏按 travel ÷ 时长 移动角色，支撑脚才不打滑 */
  travel?: number;
  events?: ActionEvent[];
  wind?: number[][];
  effects?: Record<string, unknown>[];
}

export interface StudioDocument {
  character: Character;
  actions: Action[];
  active: string;
}

export type ViewName = 'front' | 'side';
export interface ViewSettings {
  default_view: ViewName;
  /** 游戏中缩放为 1 时从头顶到脚底的像素数，null 表示按正面测量。 */
  height: number | null;
}
export interface ProjectViews extends ViewSettings {
  front: string;
  side: string;
}

export interface ProjectSummary {
  view: ViewName;
  views: ProjectViews | null;
  side_thumbnail?: string | null;
  project_id: string;
  name: string;
  revision: number;
  part_count: number;
  thumbnail: string | null;
  source_image: string | null;
  created_at: number;
  updated_at: number;
}

export interface ProjectDetail extends ProjectSummary {
  base_url: string;
  document: StudioDocument;
  /** 新建时用的那一轮聊天，导出可以回填；那一轮删了就是 null。 */
  origin: { session_id: string; message_id: string } | null;
}
