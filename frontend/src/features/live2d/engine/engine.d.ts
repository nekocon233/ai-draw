import type { Action, Character, Matrix, Part, Point, Values } from '../types';

export type TextureSource = string | HTMLImageElement | HTMLCanvasElement | ImageBitmap;

export interface PlayerOptions {
  pixelRatio?: number;
  autoplay?: boolean;
  /** 不写时优先 WebGL2，没有就用软件绘制。 */
  renderer?: 'webgl2' | 'software';
}

export interface SkeletonBone {
  id: string;
  parent: string | null;
  at: Point;
  to: Point | null;
}

export interface Player {
  readonly renderer: 'webgl2' | 'software';
  /** 弹簧结果还停在改动之前，停手后要调 refresh()。 */
  readonly stale: boolean;
  /** 正在从上一个动作过渡过来。 */
  readonly fading: boolean;
  seek(seconds: number, overrides?: Values | null): void;
  pose(values?: Values, options?: { springs?: boolean }): void;
  probe(seconds: number): Record<string, Point>;
  redraw(): void;
  refresh(): void;
  /** fade：过渡秒数，上一个动作接着播并混到新动作，从下一次 seek 起算。算过或 prepare 过的动作不再重算弹簧。 */
  setAction(action: Partial<Action>, options?: { springs?: boolean; fade?: number }): void;
  /** 预先算好这些动作的弹簧，之后换过去不卡。按对象记，角色数据改了要重新调用。 */
  prepare(actions: Partial<Action>[]): void;
  setCharacter(character: Character, options?: { springs?: boolean }): Promise<void>;
  setPixelRatio(ratio: number): void;
  /** 点中的部件，从最上面的往下排；at 是点中的静止坐标。 */
  pick(x: number, y: number, threshold?: number): { id: string; at: Point }[];
  geometry(id: string): { xy: Float32Array; indices: Uint32Array; columns: number; rows: number; rect: [number, number, number, number] } | null;
  chain(id: string): Point[] | null;
  skeleton(): SkeletonBone[];
  destroy(): void;
}

export interface MeshPlayerApi {
  create(canvas: HTMLCanvasElement, character: Character, action: Partial<Action>, sources: Record<string, TextureSource> | ((path: string) => TextureSource), options?: PlayerOptions): Promise<Player>;
  evaluate(action: Pick<Action, 'frames' | 'channels'> & Partial<Pick<Action, 'ease'>>, frame: number): Values;
  sample(rows: number[][], frame: number): number[];
  read(values: Values, expression: unknown): number;
  solve(character: Character, values: Values): Record<string, Matrix>;
  locate(character: Character, part: string | Part, point: Point, values: Values): Point;
  settle(character: Character, values: Values): Record<string, { xy: Float64Array; axes?: Float64Array }>;
  bake(character: Character, action: Partial<Action>): { chains: Record<string, { xy: Float32Array; axes?: Float32Array }>; sample(frame: number): void } | null;
}
