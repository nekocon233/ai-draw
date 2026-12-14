/** 导出前的计算：取哪些时刻、画面多大、精灵图怎么排。 */
import type { Action } from './types';
import type { Box } from './view';

export type RenderFormat = 'mp4' | 'gif' | 'apng' | 'sheet';

/** 要画的时刻（秒）。循环动作不画最后一帧，因为它就是第一帧；时长除不尽时把间隔匀开，首尾才接得上。 */
export function frameTimes(action: Pick<Action, 'frames' | 'fps' | 'loop'>, fps: number): number[] {
  const duration = action.frames / action.fps, count = Math.max(1, Math.round(duration * fps));
  return action.loop !== false
    ? Array.from({ length: count }, (_, index) => index * duration / count)
    : Array.from({ length: count + 1 }, (_, index) => index * duration / count);
}

export interface SheetLayout {
  columns: number;
  rows: number;
  width: number;
  height: number;
  blanks: number;
}

/** 精灵图的行列：先保证单边不太长（4096，再 8192），再尽量不留空格子，最后尽量接近方形。 */
export function sheetLayout(frames: number, width: number, height: number): SheetLayout {
  const size = (edge: number) => edge <= 4096 ? 0 : edge <= 8192 ? 1 : edge <= 16384 ? 2 : 3;
  let best: SheetLayout | null = null, score: number[] = [];
  for (let rows = 1; rows <= frames; rows++) {
    const columns = Math.ceil(frames / rows);
    if (Math.ceil(frames / columns) !== rows) continue;
    const layout = { columns, rows, width: columns * width, height: rows * height, blanks: columns * rows - frames }, edge = Math.max(layout.width, layout.height);
    const next = [size(edge), layout.blanks, edge], better = !best || next.some((value, index) => value < score[index] && next.slice(0, index).every((before, k) => before === score[k]));
    if (better) { best = layout; score = next; }
  }
  return best!;
}

/** 把裁切范围放大到导出尺寸，宽高取偶数（视频编码要求）。 */
export function outputSize([, , width, height]: Box, scale: number): { width: number; height: number } {
  const even = (value: number) => Math.max(16, Math.round(value * scale / 2) * 2);
  return { width: even(width), height: even(height) };
}

export interface RenderLimit {
  frames: number;
  pixels: number;
}

/** 和 server/live2d/export.py 的上限一致。 */
export const LIMITS: Record<RenderFormat, RenderLimit> = {
  mp4: { frames: 900, pixels: 3_000_000_000 }, gif: { frames: 900, pixels: 420_000_000 }, apng: { frames: 900, pixels: 420_000_000 }, sheet: { frames: 900, pixels: 180_000_000 },
};

/** 超出上限时说明原因，没超就返回 null。 */
export function overLimit(format: RenderFormat, frames: number, size: { width: number; height: number }, sheet?: SheetLayout): string | null {
  if (frames > LIMITS[format].frames) return `一共 ${frames} 帧，最多 ${LIMITS[format].frames} 帧，请降低帧率`;
  if (frames * size.width * size.height > LIMITS[format].pixels) return '画面太大或帧数太多，请缩小尺寸或降低帧率';
  if (sheet && Math.max(sheet.width, sheet.height) > 16384) return `精灵图会有 ${sheet.width}×${sheet.height}，单边不能超过 16384`;
  return null;
}
