/** 时间轴上的纯计算：关键帧读写、曲线取样。改动都返回新对象，原数据不动。 */
import type { Action, ActionEvent, Channel, EaseMode, KeyRows, Values } from './types';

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

// ---------------------------------------------------------------- 缓动
/** 这个通道里某一帧的缓动，没标是 null。 */
export const easeOf = (action: Action, name: string, frame: number): EaseMode | null => action.ease?.[name]?.find(([at]) => at === frame)?.[1] ?? null;

/** 换掉一个通道的缓动标记。空了就去掉这个通道，全空了去掉 ease 字段，存下来的数据保持干净。 */
function withEase(action: Action, name: string, marks: [number, EaseMode][]): Action {
  const ease = { ...action.ease };
  if (marks.length) ease[name] = [...marks].sort((a, b) => a[0] - b[0]);
  else delete ease[name];
  if (Object.keys(ease).length) return { ...action, ease };
  if (!action.ease) return action;
  const copy = { ...action };
  delete copy.ease;
  return copy;
}

/** 标上或去掉某个关键帧的缓动。帧上没有关键帧时不改。 */
export function setEase(action: Action, name: string, frame: number, mode: EaseMode | null): Action {
  const channel = action.channels[name];
  if (!isRows(channel) || !channel.some(row => row[0] === frame) || easeOf(action, name, frame) === mode) return action;
  const others = (action.ease?.[name] ?? []).filter(([at]) => at !== frame);
  return withEase(action, name, mode ? [...others, [frame, mode]] : others);
}

/** 切换一侧：缓入和缓出可以都开（两头都缓）。 */
export function toggleEase(action: Action, name: string, frame: number, side: 'in' | 'out'): Action {
  const now = easeOf(action, name, frame), other = side === 'in' ? 'out' : 'in';
  const has = now === side || now === 'both', keeps = now === other || now === 'both';
  return setEase(action, name, frame, has ? (keeps ? other : null) : (keeps ? 'both' : side));
}

/** 关键帧挪了、删了以后，缓动标记跟着挪、跟着删。map 返回新帧号，null 表示这一帧没了。 */
function followEase(action: Action, name: string, map: (frame: number) => number | null): Action {
  const marks = action.ease?.[name];
  if (!marks) return action;
  const kept = marks.flatMap(([at, mode]) => { const next = map(at); return next === null ? [] : [[next, mode] as [number, EaseMode]]; });
  return withEase(action, name, kept);
}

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
    return followEase({ ...action, channels }, name, () => null);
  }
  return followEase(withChannel(action, name, rows), name, at => at === frame ? null : at);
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
  return followEase(withChannel(action, name, channel.map((row, position) => position === index ? [at, ...row.slice(1)] : row)), name, value => value === frame ? at : value);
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

// ---------------------------------------------------------------- 所有通道一起
/** 有关键帧表的通道，按动作里的顺序。波形通道没有关键帧，不在这里。 */
export const keyedChannels = (action: Action): string[] => Object.keys(action.channels).filter(name => isRows(action.channels[name]));

/** 把各通道在 frame 处的关键帧一起挪到 target：不越过任何一个通道里的前后关键帧，首尾不动。 */
export function moveColumn(action: Action, frame: number, target: number): Action {
  if (frame === 0 || frame === action.frames) return action;
  const names = keyedChannels(action).filter(name => (action.channels[name] as KeyRows).some(row => row[0] === frame));
  if (!names.length) return action;
  let low = 0, high = action.frames + .5;
  for (const name of names) {
    const rows = action.channels[name] as KeyRows, index = rows.findIndex(row => row[0] === frame);
    if (index < 1 || (index >= rows.length - 1 && action.loop !== false)) return action;
    low = Math.max(low, rows[index - 1][0]);
    high = Math.min(high, rows[index + 1]?.[0] ?? action.frames + .5);
  }
  const at = Math.min(high - .5, Math.max(low + .5, Math.round(target * 2) / 2));
  if (at === frame || at <= low || at >= high) return action;
  return names.reduce((next, name) => moveKey(next, name, frame, at), action);
}

/** 删掉各通道在 frame 处的关键帧（首尾不删）。 */
export const removeColumn = (action: Action, frame: number): Action =>
  keyedChannels(action).reduce((next, name) => removeKey(next, name, frame), action);

// ---------------------------------------------------------------- 事件
/** 加一个事件，帧号取整、收在动作里；同一帧已有同名的就不加。 */
export function addEvent(action: Action, frame: number, name: string): Action {
  const at = Math.min(action.frames, Math.max(0, Math.round(frame))), label = name.trim().slice(0, 40), events = action.events ?? [];
  if (!label || events.some(([when, what]) => when === at && what === label)) return action;
  return { ...action, events: [...events, [at, label]] };
}

/** 改第 index 个事件；name 为空字符串时不改名字。 */
export function updateEvent(action: Action, index: number, change: { frame?: number; name?: string }): Action {
  const events = action.events ?? [], event = events[index];
  if (!event) return action;
  const at = change.frame === undefined ? event[0] : Math.min(action.frames, Math.max(0, Math.round(change.frame)));
  const label = change.name?.trim().slice(0, 40) || event[1];
  if (at === event[0] && label === event[1]) return action;
  return { ...action, events: events.map((item, position): ActionEvent => position === index ? [at, label] : item) };
}

export function removeEvent(action: Action, index: number): Action {
  const events = action.events ?? [];
  if (!events[index]) return action;
  const rest = events.filter((_, position) => position !== index);
  if (rest.length) return { ...action, events: rest };
  const copy = { ...action };
  delete copy.events;
  return copy;
}

// ---------------------------------------------------------------- 时长和帧率
export interface Timing { seconds: number; fps: number; loop: boolean; stretch: boolean }

/**
 * 改时长、帧率、循环。stretch 时关键帧、缓动、事件和特效按时间等比拉伸，整段动作变快或变慢；
 * 否则保留原来的时刻：加长时末尾多出一段，循环动作把最后一帧挪到新的末尾；剪短时剪掉后面，在新的末尾补一个关键帧（循环动作补成和第 0 帧一样，好接上）。
 * sample 是原动作在某一帧的数值，剪短时用。波形和风是按整圈写的，不用改。
 */
export function retime(action: Action, { seconds, fps, loop, stretch }: Timing, sample: (frame: number) => Values): Action {
  const frames = Math.max(1, Math.round(seconds * fps)), old = action.frames;
  if (frames === old && fps === action.fps && loop === (action.loop !== false)) return action;
  const scale = stretch ? frames / old : fps / action.fps;
  const place = (frame: number) => frame === old ? (stretch ? frames : round(old * scale)) : round(frame * scale);
  const channels: Action['channels'] = {};
  let next: Action = { ...action, fps, frames, loop };
  const eases: [string, [number, EaseMode][]][] = [];
  for (const [name, channel] of Object.entries(action.channels)) {
    if (!isRows(channel)) { channels[name] = channel; continue; }
    let rows = channel.map(row => [place(row[0]), ...row.slice(1)]);
    const ends = rows.length ? rows[rows.length - 1][0] : 0;
    if (!stretch && loop && action.loop !== false && ends < frames && channel[channel.length - 1][0] === old) rows[rows.length - 1] = [frames, ...rows[rows.length - 1].slice(1)];
    if (rows.some(row => row[0] > frames)) {
      const kept = rows.filter(row => row[0] < frames), width = channel[0].length - 1;
      const values = loop ? rows[0].slice(1) : Array.from({ length: width }, (_, index) => round(sample(frames / scale)[name]?.[index] ?? 0));
      rows = [...kept, [frames, ...values]];
    }
    rows = rows.filter((row, index) => index === rows.length - 1 || row[0] !== rows[index + 1][0]);  // 拉得太短时挤到一起的只留后一个
    channels[name] = rows;
    const marks = action.ease?.[name];
    if (marks) eases.push([name, marks.map(([at, mode]) => [place(at), mode] as [number, EaseMode]).filter(([at]) => rows.some(row => row[0] === at))]);
  }
  next = { ...next, channels };
  delete next.ease;
  for (const [name, marks] of eases) next = withEase(next, name, marks);
  if (action.events) {
    const events = action.events.map(([at, name]): ActionEvent => [Math.round(at * scale * 100) / 100, name]).filter(([at]) => at <= frames);
    if (events.length) next.events = events;
    else delete next.events;
  }
  if (action.effects) {
    next.effects = action.effects.flatMap(effect => {
      const start = Number(effect.start) * scale, end = Math.min(frames, Number(effect.end) * scale);
      if (!(start < frames && end > start)) return [];
      const marks = stretch && Array.isArray(effect.marks) ? (effect.marks as unknown[][]).map(mark => mark.map((value, index) => index === 6 && typeof value === 'number' ? round(value * scale) : value)) : effect.marks;
      return [{ ...effect, start: round(start), end: round(end), ...(marks ? { marks } : {}) }];
    });
  }
  return next;
}
