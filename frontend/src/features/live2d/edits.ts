/** 对工程数据的修改。都返回新对象，没变的部分沿用原来的引用，引擎据此判断要不要重建网格。 */
import type { Action, Chain, Character, Part, Point, StudioDocument, Values } from './types';

export function updateParts(document: StudioDocument, ids: Iterable<string>, change: (part: Part) => Part): StudioDocument {
  const wanted = new Set(ids);
  let touched = false;
  const parts = document.character.parts.map(part => {
    if (!wanted.has(part.id)) return part;
    const next = change(part);
    if (next !== part) touched = true;
    return next;
  });
  return touched ? { ...document, character: { ...document.character, parts } } : document;
}

/** 去掉等于默认值的字段，存下来的数据保持干净。 */
function without<T extends object>(value: T, key: keyof T): T {
  if (!(key in value)) return value;
  const copy = { ...value };
  delete copy[key];
  return copy;
}

export const setPartsHidden = (document: StudioDocument, ids: Iterable<string>, hidden: boolean) =>
  updateParts(document, ids, part => Boolean(part.hidden) === hidden ? part : hidden ? { ...part, hidden: true } : without(part, 'hidden'));

// ---------------------------------------------------------------- 部件
const REST_ADJUST = [0, 0, 0, 1, 1];
export const adjustOf = (part: Part): number[] => REST_ADJUST.map((rest, index) => part.adjust?.[index] ?? rest);

/** 微调部件：[右移, 下移, 顺时针角度, 横向缩放, 纵向缩放]。回到默认值时去掉这个字段。 */
export const setPartAdjust = (document: StudioDocument, ids: Iterable<string>, change: (adjust: number[]) => number[]) =>
  updateParts(document, ids, part => {
    const next = change(adjustOf(part)).map(value => Math.round(value * 1e3) / 1e3);
    if (next.every((value, index) => value === adjustOf(part)[index])) return part;
    return next.every((value, index) => value === REST_ADJUST[index]) ? without(part, 'adjust') : { ...part, adjust: next };
  });

/** 缩放和旋转绕哪里：眼睛部件绕眼球中心，其余绕外框中心。和引擎的规则一致。 */
export function pivotOf(character: Character, part: Part): Point {
  const eye = part.eye ? character.eyes?.find(item => item.key === part.eye) : undefined;
  return eye ? eye.origin : [part.rect[0] + part.rect[2] / 2, part.rect[1] + part.rect[3] / 2];
}

export interface Transform {
  dx?: number;
  dy?: number;
  /** 顺时针角度。 */
  turn?: number;
  scale?: number;
}

/** 几件一起移动、旋转、缩放，绕同一个中心，相对位置不散开。 */
export function transformParts(document: StudioDocument, ids: Iterable<string>, { dx = 0, dy = 0, turn = 0, scale = 1 }: Transform, center: Point): StudioDocument {
  const cos = Math.cos(turn * Math.PI / 180) * scale, sin = Math.sin(turn * Math.PI / 180) * scale;
  return updateParts(document, ids, part => {
    const [x, y, deg, sx, sy] = adjustOf(part), pivot = pivotOf(document.character, part), ox = pivot[0] + x - center[0], oy = pivot[1] + y - center[1];
    const next = [center[0] + cos * ox - sin * oy + dx - pivot[0], center[1] + sin * ox + cos * oy + dy - pivot[1], deg + turn, sx * scale, sy * scale].map(value => Math.round(value * 1e3) / 1e3);
    return next.every((value, index) => value === [x, y, deg, sx, sy][index]) ? part : next.every((value, index) => value === REST_ADJUST[index]) ? without(part, 'adjust') : { ...part, adjust: next };
  });
}

export const setPartAlpha = (document: StudioDocument, id: string, alpha: number) =>
  updateParts(document, [id], part => (part.alpha ?? 1) === alpha ? part : alpha >= 1 ? without(part, 'alpha') : { ...part, alpha: Math.max(0, alpha) });

export const renamePart = (document: StudioDocument, id: string, label: string) =>
  updateParts(document, [id], part => label.trim() && label.trim() !== part.label ? { ...part, label: label.trim().slice(0, 60) } : part);

export const setPartFields = (document: StudioDocument, id: string, fields: Partial<Part>) =>
  updateParts(document, [id], part => Object.entries(fields).every(([key, value]) => part[key as keyof Part] === value) ? part : { ...part, ...fields });

/** 往前或往后挪一层：插到相邻部件的另一边，数值取中间，别的部件不动。 */
export function movePartLayer(document: StudioDocument, id: string, direction: 1 | -1): StudioDocument {
  const order = byLayer(document.character.parts), index = order.findIndex(part => part.id === id);
  return index < 0 || !order[index + direction] ? document : insertAt(document, id, index + direction);
}

const byLayer = (parts: Part[]) => [...parts].sort((a, b) => a.z - b.z);

/** 插到其余部件从后往前数的第 index 个位置。一般只改它自己的 z；前后两件的 z 挤在一起、插不进去时，把它前面的依次往前推一格。 */
function insertAt(document: StudioDocument, id: string, index: number): StudioDocument {
  const others = byLayer(document.character.parts.filter(part => part.id !== id)), behind = others[index - 1], front = others[index];
  const z = Math.round((behind && front ? (behind.z + front.z) / 2 : behind ? behind.z + 1 : front.z - 1) * 1e4) / 1e4;
  if ((!behind || behind.z < z) && (!front || z < front.z)) return setPartFields(document, id, { z });
  const pushed = updateParts(document, others.slice(index).map(part => part.id), part => ({ ...part, z: Math.round((part.z + 1) * 1e4) / 1e4 }));
  return setPartFields(pushed, id, { z: Math.round((behind.z + .5) * 1e4) / 1e4 });
}

/** 把一件放到另一件的前面或后面（左栏拖动）。 */
export function placePart(document: StudioDocument, id: string, target: string, side: 'front' | 'back'): StudioDocument {
  const index = byLayer(document.character.parts.filter(part => part.id !== id)).findIndex(part => part.id === target);
  return index < 0 || id === target ? document : insertAt(document, id, side === 'front' ? index + 1 : index);
}

/** 换贴图。尺寸变了就连外框一起换。 */
export const setPartTexture = (document: StudioDocument, id: string, texture: string, rect: Part['rect']) =>
  updateParts(document, [id], part => part.texture === texture && part.rect.every((value, index) => value === rect[index]) ? part : { ...part, texture, rect });

// ---------------------------------------------------------------- 弹簧
const within = (value: number, low: number, high: number) => Math.min(high, Math.max(low, value));
/** 手输的数字先收进一个宽松的范围，免得多打一位就存不了。 */
export const sane = (value: number) => within(value, -9999, 9999);

/** 收进 server/live2d/schema.py 允许的范围，否则整个工程都存不了。 */
export const clampChain = (chain: Chain): Chain => ({
  ...chain, hz: within(chain.hz, .2, 20), damping: within(chain.damping, 0, 4), limit: [within(chain.limit[0], .1, 1000), within(chain.limit[1], .1, 1000)],
  inertia: [sane(chain.inertia[0]), sane(chain.inertia[1])], wind: [sane(chain.wind[0]), sane(chain.wind[1])],
});

export function updateChain(document: StudioDocument, id: string, change: (chain: Chain) => Chain): StudioDocument {
  const physics = document.character.physics, chain = physics?.chains[id];
  if (!physics || !chain) return document;
  const next = change(chain);
  if (next === chain) return document;
  return { ...document, character: { ...document.character, physics: { ...physics, chains: { ...physics.chains, [id]: next } } } };
}

export const moveChainPoint = (document: StudioDocument, id: string, index: number, [x, y]: Point) =>
  updateChain(document, id, chain => {
    const spot: Point = [Math.round(x * 10) / 10, Math.round(y * 10) / 10], near = [chain.line[index - 1], chain.line[index + 1]];
    if (near.some(point => point && Math.hypot(point[0] - spot[0], point[1] - spot[1]) < 1)) return chain;
    return { ...chain, line: chain.line.map((point, position) => position === index ? spot : point) };
  });

// ---------------------------------------------------------------- 滑块范围
/** 改一个滑块的范围，数值收到三位小数。最小值不小于最大值或没有变化时原样返回。引擎不读范围，画面不变。 */
export function setControlRange(document: StudioDocument, channel: string, index: number, min: number, max: number): StudioDocument {
  const control = document.character.controls[channel], field = control?.fields[index];
  const low = Math.round(min * 1e3) / 1e3, high = Math.round(max * 1e3) / 1e3;
  if (!field || !Number.isFinite(low) || !Number.isFinite(high) || low >= high || (field.min === low && field.max === high)) return document;
  const fields = control.fields.map((item, position) => position === index ? { ...item, min: low, max: high } : item);
  return { ...document, character: { ...document.character, controls: { ...document.character.controls, [channel]: { ...control, fields } } } };
}

// ---------------------------------------------------------------- 表情预设
const EXPRESSION_ID = /^[A-Za-z][A-Za-z0-9_]{0,39}$/;

/** 没被占用的表情编号：face1、face2…… */
export function freeExpressionId(character: Character): string {
  let index = 1;
  while (character.expressions?.[`face${index}`]) index += 1;
  return `face${index}`;
}

/** 存一个表情（同编号覆盖）。只留角色里有的通道，数值收到三位小数；编号不合法或没有通道时原样返回。 */
export function saveExpression(document: StudioDocument, id: string, label: string, values: Values): StudioDocument {
  const controls = document.character.controls, name = label.trim().slice(0, 30);
  const kept = Object.fromEntries(Object.entries(values).filter(([channel]) => controls[channel])
    .map(([channel, list]) => [channel, controls[channel].fields.map((_, index) => Math.round((list[index] ?? 0) * 1e3) / 1e3)]));
  if (!EXPRESSION_ID.test(id) || !name || !Object.keys(kept).length) return document;
  return { ...document, character: { ...document.character, expressions: { ...document.character.expressions, [id]: { label: name, values: kept } } } };
}

export function removeExpression(document: StudioDocument, id: string): StudioDocument {
  const all = document.character.expressions;
  if (!all?.[id]) return document;
  const rest = { ...all };
  delete rest[id];
  const character: Character = { ...document.character, expressions: rest };
  if (!Object.keys(rest).length) delete character.expressions;
  return { ...document, character };
}

// ---------------------------------------------------------------- 动作
export function updateAction(document: StudioDocument, id: string, change: (action: Action) => Action): StudioDocument {
  let touched = false;
  const actions = document.actions.map(action => {
    if (action.id !== id) return action;
    const next = change(action);
    touched = next !== action;
    return next;
  });
  return touched ? { ...document, actions } : document;
}

export function duplicateAction(document: StudioDocument, id: string): StudioDocument {
  const source = document.actions.find(action => action.id === id);
  if (!source) return document;
  const taken = new Set(document.actions.map(action => action.id));
  let index = 2;
  while (taken.has(`${id.slice(0, 50)}-${index}`)) index += 1;
  const copy = { ...source, id: `${id.slice(0, 50)}-${index}`, label: `${source.label.slice(0, 34)} ${index}` };
  return { ...document, actions: [...document.actions, copy], active: copy.id };
}

/** 动作编号：游戏里 play(编号) 用，和服务器的规则一致。 */
export const ACTION_ID = /^[A-Za-z0-9_-]{1,60}$/;

/** 没被占用的动作编号：base 本身，或 base-2、base-3…… */
export function freeActionId(document: StudioDocument, base: string): string {
  const stem = (base.replace(/[^A-Za-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '') || 'action').slice(0, 50), taken = new Set(document.actions.map(action => action.id));
  if (!taken.has(stem)) return stem;
  let index = 2;
  while (taken.has(`${stem}-${index}`)) index += 1;
  return `${stem}-${index}`;
}

/** 清空位移或关闭循环时取消步幅。正面角色和原本没有位移的待机不增加字段。 */
export function setTravel(action: Action, travel: number | null): Action {
  const distance = action.loop !== false && travel && travel > 0 ? Math.min(travel, 20000) : undefined;
  if (distance === action.travel) return action;
  const next = { ...action };
  if (distance === undefined) delete next.travel;
  else next.travel = distance;
  return next;
}

/** 新建一个空动作（所有通道为 0，也就是原图的样子），并切换过去。 */
export function addAction(document: StudioDocument, { id, label, fps, frames, loop, travel }: Pick<Action, 'id' | 'label' | 'fps' | 'frames' | 'loop' | 'travel'>): StudioDocument {
  if (!ACTION_ID.test(id) || document.actions.some(action => action.id === id)) return document;
  const action: Action = { id, label: label.trim().slice(0, 40) || id, fps, frames: Math.max(1, Math.round(frames)), loop, channels: {} };
  return { ...document, actions: [...document.actions, setTravel(action, travel ?? null)], active: id };
}

/** 改动作编号。新编号不合规或已被占用时不改。 */
export function setActionId(document: StudioDocument, id: string, next: string): StudioDocument {
  if (id === next || !ACTION_ID.test(next) || document.actions.some(action => action.id === next) || !document.actions.some(action => action.id === id)) return document;
  return { ...document, actions: document.actions.map(action => action.id === id ? { ...action, id: next } : action), active: document.active === id ? next : document.active };
}

export function removeAction(document: StudioDocument, id: string): StudioDocument {
  const actions = document.actions.filter(action => action.id !== id);
  if (!actions.length || actions.length === document.actions.length) return document;
  return { ...document, actions, active: document.active === id ? actions[0].id : document.active };
}

// ---------------------------------------------------------------- 恢复原样
/** 把一个部件连同它用的弹簧换回最初版本，显隐和名字保留现在的。 */
export function restorePart(document: StudioDocument, original: StudioDocument, id: string): StudioDocument {
  const first = original.character.parts.find(part => part.id === id);
  if (!first) return document;
  let next = updateParts(document, [id], part => {
    const back: Part = { ...first, label: part.label, ...(part.hidden ? { hidden: true } : {}) };
    return JSON.stringify(back) === JSON.stringify(part) ? part : back;
  });
  const chain = first.spring && original.character.physics?.chains[first.spring];
  if (first.spring && chain) next = updateChain(next, first.spring, now => JSON.stringify(now) === JSON.stringify(chain) ? now : chain);
  return next;
}
