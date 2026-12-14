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
}

/** 关键帧表，每行 [帧, 分量 1, 分量 2, …]。 */
export type KeyRows = number[][];
export type Channel = KeyRows | { waves: number[][][] };

export interface Action {
  id: string;
  label: string;
  fps: number;
  frames: number;
  loop: boolean;
  channels: Record<string, Channel>;
  wind?: number[][];
  effects?: Record<string, unknown>[];
}

export interface StudioDocument {
  character: Character;
  actions: Action[];
  active: string;
}

export interface ProjectSummary {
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
