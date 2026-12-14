/** 时间轴上的纯计算：关键帧读写、曲线取样。改动都返回新对象，原数据不动。 */
import type { Action, Channel, KeyRows } from './types';

export const isRows = (channel: Channel | undefined): channel is KeyRows => Array.isArray(channel);
/** 取值用的帧号：循环动作绕回开头，不循环的停在最后一刻。和引擎的规则一致。 */
export const sampleFrame = (action: Pick<Action, 'frames' | 'loop'>, frame: number) =>
  action.loop === false ? Math.min(action.frames * (1 - 1e-9), Math.max(0, frame)) : ((frame % action.frames) + action.frames) % action.frames;
export const durationOf = (action: Pick<Action, 'frames' | 'fps'>) => action.frames / action.fps;
export const frameAt = (action: Pick<Action, 'frames' | 'fps'>, seconds: number) => Math.min(action.frames, Math.max(0, seconds * action.fps));

/** 播放了 delta 秒以后的时间；循环时绕回开头，不循环时停在末尾。 */
export function advance(seconds: number, delta: number, duration: number, loop: boolean): { time: number; ended: boolean } {
  const next = seconds + delta;
  if (next < duration) return { time: Math.max(0, next), ended: false };
  return loop ? { time: duration > 0 ? next % duration : 0, ended: false } : { time: duration, ended: true };
}

/** 动作里所有关键帧所在的帧号，去重并排序。 */
export function keyFrames(action: Action, channels?: string[]): number[] {
  const frames = new Set<number>();
  for (const [name, channel] of Object.entries(action.channels)) {
    if (channels && !channels.includes(name)) continue;
    if (isRows(channel)) channel.forEach(row => frames.add(row[0]));
  }
  return [...frames].sort((a, b) => a - b);
}

/** 离当前帧最近的上一个或下一个关键帧；到头了就绕到另一端。 */
export function neighbourKey(frames: number[], current: number, direction: 1 | -1): number | null {
  if (!frames.length) return null;
  const tolerance = .01;
  if (direction === 1) return frames.find(frame => frame > current + tolerance) ?? frames[0];
  return [...frames].reverse().find(frame => frame < current - tolerance) ?? frames[frames.length - 1];
}

/** 时间轴刻度：按宽度选一个不拥挤的间隔（秒）。 */
export function rulerStep(duration: number, width: number): number {
  const steps = [.1, .25, .5, 1, 2, 5, 10, 20, 30, 60];
  return steps.find(step => width / (duration / step) >= 52) ?? steps[steps.length - 1];
}

export const formatSeconds = (seconds: number) => seconds.toFixed(2).padStart(5, '0');

// ---------------------------------------------------------------- 编辑
const round = (value: number) => Math.round(value * 1e4) / 1e4;
/** 帧号取整到 0.01 帧；离已有关键帧不到 0.25 帧就算同一帧，免得点出两个挤在一起的。 */
const snap = (rows: KeyRows, frame: number) => rows.find(row => Math.abs(row[0] - frame) < .25)?.[0] ?? Math.round(frame * 100) / 100;

/** 循环动作的第 0 帧和最后一帧是同一刻，改一头另一头跟着变。整圈旋转（差 360 的倍数）保持原来的圈数。 */
function tieEnds(rows: KeyRows, before: KeyRows, frames: number, changed: number): KeyRows {
  const first = rows.findIndex(row => row[0] === 0), last = rows.findIndex(row => row[0] === frames);
  if (first < 0 || last < 0 || (changed !== 0 && changed !== frames)) return rows;
  const start = before.find(row => row[0] === 0), end = before.find(row => row[0] === frames);
  const turns = (index: number) => { const gap = (end?.[index] ?? 0) - (start?.[index] ?? 0); return gap % 360 === 0 ? gap : 0; };
  const [from, to, sign] = changed === 0 ? [first, last, 1] : [last, first, -1];
  return rows.map((row, index) => index === to ? [row[0], ...rows[from].slice(1).map((value, field) => round(value + sign * turns(field + 1)))] : row);
}

const withChannel = (action: Action, name: string, rows: KeyRows): Action => ({ ...action, channels: { ...action.channels, [name]: rows } });

/** 波形通道转成关键帧：每圈取 24 个点以内，够还原原来的起伏。 */
export function wavesToRows(action: Action, name: string, fields: number, sample: (frame: number) => number[]): KeyRows {
  const channel = action.channels[name];
  if (isRows(channel)) return channel;
  const cycles = channel ? Math.max(1, ...channel.waves.flat().map(([, turns]) => turns)) : 1;
  const count = channel ? Math.min(120, Math.max(8, cycles * 8)) : 1;
  return Array.from({ length: count + 1 }, (_, index) => {
    const frame = round(action.frames * index / count), values = sample(index === count ? 0 : frame);
    return [frame, ...Array.from({ length: fields }, (_, field) => round(values[field] ?? 0))];
  });
}

/** 在某一帧写入关键帧。通道原来没有动作时，先在首尾放上原来的数值，别处才不会跟着变。 */
export function setKey(action: Action, name: string, frame: number, values: number[], rest: number[] = values.map(() => 0)): Action {
  const channel = action.channels[name];
  if (channel && !isRows(channel)) throw new Error('波形要先转成关键帧');
  const base: KeyRows = channel?.length ? channel : [[0, ...rest], [action.frames, ...rest]], width = Math.max(values.length, base[0].length - 1);
  const at = Math.min(action.frames, Math.max(0, snap(base, frame))), row = [at, ...Array.from({ length: width }, (_, index) => round(values[index] ?? 0))];
  const padded = base.map(old => old.length - 1 === width ? old : [...old, ...Array(width - old.length + 1).fill(0)]);
  const rows = [...padded.filter(old => old[0] !== at), row].sort((a, b) => a[0] - b[0]);
  return withChannel(action, name, action.loop !== false ? tieEnds(rows, padded, action.frames, at) : rows);
}

/** 删一个关键帧。首尾两帧删不掉，最后剩一条直线时整个通道去掉。 */
export function removeKey(action: Action, name: string, frame: number): Action {
  const channel = action.channels[name];
  if (!isRows(channel)) return action;
  if (frame === 0 || frame === action.frames) return action;
  const rows = channel.filter(row => row[0] !== frame);
  if (rows.length === channel.length) return action;
  if (rows.every(row => row.slice(1).every(value => value === 0))) {
    const channels = { ...action.channels };
    delete channels[name];
    return { ...action, channels };
  }
  return withChannel(action, name, rows);
}

/** 把一个关键帧挪到别的时间，不能越过前后两个，首尾不动。 */
export function moveKey(action: Action, name: string, frame: number, target: number): Action {
  const channel = action.channels[name];
  if (!isRows(channel) || frame === 0 || frame === action.frames) return action;
  const index = channel.findIndex(row => row[0] === frame);
  if (index < 1 || index >= channel.length - 1 && action.loop !== false) return action;
  const before = channel[index - 1][0], after = channel[index + 1]?.[0] ?? action.frames + .5; // 后面没有了也不能超过总帧数，否则存不了
  const at = Math.min(after - .5, Math.max(before + .5, Math.round(target * 2) / 2));
  if (at === frame || at <= before || at >= after) return action;
  return withChannel(action, name, channel.map((row, position) => position === index ? [at, ...row.slice(1)] : row));
}

/** 把一个关键帧复制到另一帧。 */
export function copyKey(action: Action, name: string, frame: number, target: number): Action {
  const channel = action.channels[name], row = isRows(channel) ? channel.find(item => item[0] === frame) : undefined;
  return row ? setKey(action, name, target, row.slice(1)) : action;
}

/** 改一个关键帧的一个分量。 */
export function setKeyValue(action: Action, name: string, frame: number, index: number, value: number): Action {
  const channel = action.channels[name], row = isRows(channel) ? channel.find(item => item[0] === frame) : undefined;
  if (!row) return action;
  const values = row.slice(1);
  while (values.length <= index) values.push(0);
  values[index] = value;
  return setKey(action, name, frame, values);
}
