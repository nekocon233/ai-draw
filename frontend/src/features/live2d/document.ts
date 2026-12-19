/** 工程数据的只读视图：部件分组、滑块面板、查找。都是纯函数，可以单独测试。 */
import type { Action, Character, ControlField, FieldRef, Handle, Part, PartGroup, Values } from './types';

export interface FieldModel extends ControlField {
  channel: string;
  index: number;
  /** 完整名称，例如“视线·向右”。 */
  title: string;
}

export interface PanelModel {
  id: string;
  label: string;
  fields: FieldModel[];
}

export const fieldKey = (channel: string, index: number) => `${channel}.${index}`;

export function fieldModel(character: Character, [channel, index]: FieldRef): FieldModel | null {
  const control = character.controls[channel];
  const field = control?.fields[index];
  if (!field) return null;
  const title = control.fields.length === 1 || control.label === field.label ? control.label : `${control.label}·${field.label}`;
  return { ...field, channel, index, title };
}

/** 右栏的滑块分组。没写进 panels 的归到“更多”，瞬时推力不出现。 */
export function panelModels(character: Character): PanelModel[] {
  const used = new Set<string>();
  const panels = (character.panels ?? []).map(panel => ({
    id: panel.id,
    label: panel.label,
    fields: panel.fields.flatMap(ref => {
      const model = fieldModel(character, ref);
      if (!model) return [];
      used.add(fieldKey(...ref));
      return [model];
    }),
  }));
  const rest = Object.entries(character.controls).flatMap(([channel, control]) =>
    control.dynamicOnly ? [] : control.fields.flatMap((_, index) => {
      const model = used.has(fieldKey(channel, index)) ? null : fieldModel(character, [channel, index]);
      return model ? [model] : [];
    }));
  return [...panels, { id: 'more', label: '更多', fields: rest }].filter(panel => panel.fields.length > 0);
}

/** 左栏的部件树：按数据里的分组，没写进去的归到“其他”。组内从前到后排。 */
export function partTree(character: Character): (Omit<PartGroup, 'parts'> & { parts: Part[] })[] {
  const byId = new Map(character.parts.map(part => [part.id, part]));
  const placed = new Set<string>();
  const groups = (character.groups ?? []).map(group => ({
    id: group.id,
    label: group.label,
    parts: group.parts.flatMap(id => {
      const part = byId.get(id);
      if (!part || placed.has(id)) return [];
      placed.add(id);
      return [part];
    }),
  }));
  const rest = character.parts.filter(part => !placed.has(part.id));
  if (rest.length) groups.push({ id: 'other', label: groups.length ? '其他' : '全部部件', parts: rest });
  return groups.filter(group => group.parts.length > 0).map(group => ({ ...group, parts: [...group.parts].sort((a, b) => b.z - a.z) }));
}

export function matchesPart(part: Part, query: string): boolean {
  const text = query.trim().toLowerCase();
  return !text || part.label.toLowerCase().includes(text) || part.id.toLowerCase().includes(text);
}

export const findPart = (character: Character, id: string | null) => id === null ? undefined : character.parts.find(part => part.id === id);
export const findHandle = (character: Character, partId: string): Handle | undefined => character.handles?.find(handle => handle.parts.includes(partId));
export const findAction = (actions: Action[], id: string) => actions.find(action => action.id === id) ?? actions[0];

/** 一个通道现在的全部分量，缺的补 0。 */
export function channelValues(character: Character, values: Values, channel: string): number[] {
  return character.controls[channel].fields.map((_, index) => values[channel]?.[index] ?? 0);
}

export const decimalsOf = (field: ControlField) => field.max - field.min > 4 ? 1 : 2;
export const stepOf = (field: ControlField) => field.max - field.min > 40 ? .5 : field.max - field.min > 4 ? .1 : .01;
/** 固定小数位。四舍五入成零的负数不显示负号。 */
export const fixed = (value: number, digits: number) => { const text = value.toFixed(digits); return Number(text) === 0 ? (0).toFixed(digits) : text; };
export const clampTo = (value: number, field: ControlField) => Math.min(field.max, Math.max(field.min, value));

/** 各个动作里这个分量实际取到的最小值和最大值，逐帧取样，波形也算。没有动作写到这个通道时返回 null。 */
export function usedRange(actions: Action[], channel: string, index: number, evaluate: (action: Action, frame: number) => Values): [number, number] | null {
  let low = Infinity, high = -Infinity;
  for (const action of actions) {
    if (!(channel in action.channels)) continue;
    for (let frame = 0; frame <= action.frames; frame++) {
      const value = evaluate(action, Math.min(frame, action.frames - 1e-4))[channel]?.[index] ?? 0;
      low = Math.min(low, value);
      high = Math.max(high, value);
    }
  }
  return low <= high ? [low, high] : null;
}

/** 新范围有什么不对，没问题时返回 null。要包含静止时的数值，也不能比动作里用到的窄。 */
export function rangeProblem(min: number, max: number, field: ControlField, used: [number, number] | null): string | null {
  if (!Number.isFinite(min) || !Number.isFinite(max)) return '请填写最小值和最大值';
  if (min >= max) return '最小值要小于最大值';
  const rest = field.default ?? 0, digits = decimalsOf(field);
  if (min > rest || max < rest) return `范围要包含静止时的数值 ${fixed(rest, digits)}`;
  if (used && (min > used[0] + 1e-6 || max < used[1] - 1e-6)) return `动作里用到了 ${fixed(used[0], digits)}～${fixed(used[1], digits)}，范围不能比这还窄`;
  return null;
}

/** 范围是不是超出了制作时验过的范围。 */
export const widerThan = (field: ControlField, verified: [number, number] | undefined) =>
  Boolean(verified) && (field.min < verified![0] - 1e-9 || field.max > verified![1] + 1e-9);

/** 和这一件同组的全部部件；没有分组时只有它自己。 */
export const groupOf = (character: Character, partId: string): string[] => character.groups?.find(group => group.parts.includes(partId))?.parts.filter(id => character.parts.some(part => part.id === id)) ?? [partId];
