/**
 * AI 做好的新动作已经并进服务器上的工程。编辑器里打开着同一个工程时，把服务器版里新加的东西并进正在改的这一版，
 * 没保存的改动不丢。规则和 server/live2d/additions.py 一致：只加新的（动作、部件、骨头、联动、把手、滑块、弹簧、
 * 面板和分组里的新项），已有部件只会多一个由新滑块控制的显隐，已有滑块只放宽范围，画布取并集。
 */
import type { Character, StudioDocument } from './types';

type Keyed = { id?: string };

function appendNew<T extends Keyed>(mine: T[] | undefined, theirs: T[] | undefined): T[] | undefined {
  if (!theirs?.length) return mine;
  const taken = new Set((mine ?? []).map(item => item.id)), fresh = theirs.filter(item => !taken.has(item.id));
  return fresh.length ? [...(mine ?? []), ...fresh] : mine;
}

function appendItems<T extends Keyed>(mine: T[] | undefined, theirs: T[] | undefined, field: keyof T): T[] | undefined {
  if (!theirs?.length) return mine;
  let changed = false;
  const result = [...(mine ?? [])];
  for (const item of theirs) {
    const index = result.findIndex(old => old.id === item.id);
    if (index < 0) { result.push(item); changed = true; continue; }
    const old = result[index][field] as unknown[] ?? [], extra = (item[field] as unknown[] ?? []).filter(value => !old.some(existing => JSON.stringify(existing) === JSON.stringify(value)));
    if (extra.length) { result[index] = { ...result[index], [field]: [...old, ...extra] }; changed = true; }
  }
  return changed ? result : mine;
}

/** 把 server 里有、local 里没有的东西并进 local，并切到 actionId 这个动作。local 里已经有这个动作时不再加。 */
export function absorbAction(local: StudioDocument, server: StudioDocument, actionId: string): StudioDocument {
  const action = server.actions.find(item => item.id === actionId);
  if (!action) return local;
  const mine = local.character, theirs = server.character;
  const character: Character = { ...mine };
  const put = <K extends keyof Character>(key: K, value: Character[K] | undefined) => { if (value !== undefined && value !== mine[key]) character[key] = value; };
  // 已有部件新加的显隐：由这次新加的滑块控制，滑块为 0 时全显示，本地这件还没有显隐时才加
  const fresh = new Set(Object.keys(theirs.controls).filter(name => !(name in mine.controls)));
  const hidden = new Map(theirs.parts.filter(part => part.opacity && fresh.has(String(part.opacity[0]))).map(part => [part.id, part.opacity!]));
  const patched = hidden.size ? mine.parts.map(part => hidden.has(part.id) && !part.opacity ? { ...part, opacity: hidden.get(part.id)! } : part) : mine.parts;
  put('parts', appendNew(patched, theirs.parts));
  put('bones', appendNew(mine.bones, theirs.bones));
  put('responses', appendNew(mine.responses, theirs.responses));
  const handles = (theirs.handles ?? []).filter(handle => !(mine.handles ?? []).some(old => JSON.stringify(old) === JSON.stringify(handle)));
  if (handles.length) character.handles = [...(mine.handles ?? []), ...handles];
  put('panels', appendItems(mine.panels, theirs.panels, 'fields'));
  put('groups', appendItems(mine.groups, theirs.groups, 'parts'));

  let controls = mine.controls;
  for (const [name, control] of Object.entries(theirs.controls)) {
    const old = controls[name];
    if (!old) { controls = { ...controls, [name]: control }; continue; }
    const fields = old.fields.map((field, index) => {
      const wide = control.fields[index];
      return wide && (wide.min < field.min || wide.max > field.max) ? { ...field, min: Math.min(field.min, wide.min), max: Math.max(field.max, wide.max) } : field;
    });
    if (fields.some((field, index) => field !== old.fields[index])) controls = { ...controls, [name]: { ...old, fields } };
  }
  put('controls', controls);

  const chains = Object.entries(theirs.physics?.chains ?? {}).filter(([name]) => !(name in (mine.physics?.chains ?? {})));
  if (chains.length) character.physics = { hz: 120, warmup: 2, ...mine.physics, chains: { ...(mine.physics?.chains ?? {}), ...Object.fromEntries(chains) } };

  const [left, top, width, height] = mine.stage, [x, y, w, h] = theirs.stage;
  const x0 = Math.min(left, x), y0 = Math.min(top, y), stage: Character['stage'] = [x0, y0, Math.max(left + width, x + w) - x0, Math.max(top + height, y + h) - y0];
  if (stage.some((value, index) => value !== mine.stage[index])) character.stage = stage;

  const actions = local.actions.some(item => item.id === actionId) ? local.actions : [...local.actions, action];
  return { ...local, character: Object.keys(character).every(key => character[key as keyof Character] === mine[key as keyof Character]) ? mine : character, actions, active: actionId };
}
