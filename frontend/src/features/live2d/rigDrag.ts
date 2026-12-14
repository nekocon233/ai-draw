/** 在画布上按住身体拖动：把“抓住的点要跟着鼠标走”换算成几个滑块的数值。 */
import { channelValues, clampTo } from './document.ts';
import { MeshPlayer } from './engine/index.ts';
import type { Character, ControlField, FieldRef, Point, Values } from './types';

interface Unknown {
  channel: string;
  index: number;
  field: ControlField;
}

/** 解 (JᵀJ + λI) s = Jᵀd，未知数最多 4 个。 */
function leastSquares(columns: Point[], delta: Point, damping: number): number[] {
  const n = columns.length;
  const rows = columns.map((a, i) => [...columns.map((b, j) => a[0] * b[0] + a[1] * b[1] + (i === j ? damping : 0)), a[0] * delta[0] + a[1] * delta[1]]);
  for (let i = 0; i < n; i++) {
    const pivot = rows.slice(i).reduce((best, row, k) => Math.abs(row[i]) > Math.abs(rows[best][i]) ? i + k : best, i);
    [rows[i], rows[pivot]] = [rows[pivot], rows[i]];
    if (Math.abs(rows[i][i]) < 1e-12) return columns.map(() => 0);
    for (let k = i + 1; k < n; k++) {
      const factor = rows[k][i] / rows[i][i];
      for (let j = i; j <= n; j++) rows[k][j] -= factor * rows[i][j];
    }
  }
  const result = Array(n).fill(0);
  for (let i = n - 1; i >= 0; i--) result[i] = (rows[i][n] - rows[i].slice(i + 1, n).reduce((sum, value, k) => sum + value * result[i + 1 + k], 0)) / rows[i][i];
  return result;
}

export interface DragStart {
  character: Character;
  part: string;
  /** 抓住的点，静止坐标。 */
  point: Point;
  /** 开始拖动时各通道的数值。 */
  values: Values;
  fields: FieldRef[];
}

const STEP = .02;

/** delta 是鼠标移动的距离（角色像素）。返回被改动的通道的完整数值。 */
export function dragValues({ character, part, point, values, fields }: DragStart, delta: Point): Values {
  const unknowns: Unknown[] = fields.flatMap(([channel, index]) => {
    const field = character.controls[channel]?.fields[index];
    return field ? [{ channel, index, field }] : [];
  });
  const now: Values = { ...values };
  for (const { channel } of unknowns) now[channel] = channelValues(character, values, channel);
  const put = (source: Values, { channel, index, field }: Unknown, value: number): Values =>
    ({ ...source, [channel]: source[channel].map((old, position) => position === index ? clampTo(value, field) : old) });
  const locate = (source: Values) => MeshPlayer.locate(character, part, point, source);
  const start = locate(now), goal: Point = [start[0] + delta[0], start[1] + delta[1]];
  let state = now, moved = false;

  for (let round = 0; round < 5; round++) {
    const at = locate(state), left: Point = [goal[0] - at[0], goal[1] - at[1]];
    if (Math.hypot(...left) < .05) { moved = true; break; }
    // 每个滑块推动全程的 2%，看抓住的点挪多少
    const columns = unknowns.map(unknown => {
      const span = unknown.field.max - unknown.field.min, value = state[unknown.channel][unknown.index], push = value + span * STEP > unknown.field.max ? -STEP : STEP;
      const next = locate(put(state, unknown, value + span * push));
      return [(next[0] - at[0]) / push, (next[1] - at[1]) / push] as Point;
    });
    const strength = Math.max(...columns.map(column => column[0] ** 2 + column[1] ** 2));
    if (strength < 1) break;
    moved = true;
    const steps = leastSquares(columns, left, strength * .002);
    unknowns.forEach((unknown, i) => { state = put(state, unknown, state[unknown.channel][unknown.index] + steps[i] * (unknown.field.max - unknown.field.min)); });
  }
  // 有的滑块不挪动抓住的点（例如瞳孔放大），就按拖动距离直接推：第一个看左右，第二个看上下
  if (!moved) unknowns.forEach((unknown, i) => {
    const travel = unknowns.length === 1 ? (Math.abs(delta[0]) > Math.abs(delta[1]) ? delta[0] : -delta[1]) : i % 2 ? delta[1] : delta[0];
    state = put(state, unknown, now[unknown.channel][unknown.index] + travel / 160 * (unknown.field.max - unknown.field.min));
  });
  return Object.fromEntries([...new Set(unknowns.map(({ channel }) => channel))].map(channel => [channel, state[channel].map(value => Math.round(value * 1e3) / 1e3)]));
}

/** 屏幕上的位移换回部件自己的静止坐标：头歪着的时候，往右拖也应该是往右走。 */
export function toRestDelta(character: Character, partId: string, values: Values, [dx, dy]: Point): Point {
  const part = character.parts.find(item => item.id === partId);
  if (!part) return [dx, dy];
  const bone = typeof part.bind === 'string' ? part.bind : part.bind.keys[Math.floor(part.bind.keys.length / 2)][1];
  const m = MeshPlayer.solve(character, values)[bone], det = m ? m[0] * m[3] - m[1] * m[2] : 0;
  return Math.abs(det) < 1e-6 ? [dx, dy] : [(m[3] * dx - m[2] * dy) / det, (m[0] * dy - m[1] * dx) / det];
}
