import assert from 'node:assert/strict';
import test from 'node:test';
import { addAction, adjustOf, clampChain, duplicateAction, freeActionId, freeExpressionId, moveChainPoint, movePartLayer, placePart, removeAction, removeExpression, restorePart, saveExpression, setActionId, setControlRange, setPartAdjust, setPartAlpha, setPartTexture, setTravel, updateAction } from '../src/features/live2d/edits.ts';
import { addEvent, copyKey, easeOf, moveColumn, moveKey, removeColumn, removeEvent, removeKey, retime, setEase, setKey, setKeyValue, toggleEase, updateEvent, wavesToRows } from '../src/features/live2d/timeline.ts';
import { absorbAction } from '../src/features/live2d/absorb.ts';
import '../src/features/live2d/engine/engine.js';
import type { MeshPlayerApi } from '../src/features/live2d/engine/engine.js';
import type { Action, Part, StudioDocument } from '../src/features/live2d/types.ts';

const part = (id: string, z: number, more: Partial<Part> = {}): Part => ({ id, label: id, z, texture: `textures/${id}.png`, rect: [0, 0, 8, 8], mesh: [4, 4], bind: 'head', ...more });
const action = (): Action => ({ id: 'idle', label: '待机', fps: 24, frames: 48, loop: true, channels: { faceX: [[0, 1], [12, 5], [30, -2], [48, 1]] } });
const studio = (): StudioDocument => ({
  character: {
    stage: [0, 0, 100, 100], controls: {}, bones: [{ id: 'head', at: [0, 0] }],
    parts: [part('a', 1), part('b', 2), part('c', 3, { spring: 'rope' })],
    physics: { hz: 120, warmup: 1, chains: { rope: { line: [[0, 0], [0, 10], [0, 20]], hz: 2, damping: .5, follow: .5, inertia: [1, 1], wind: [1, 1], limit: [5, 5], phase: 0, air: 1, gravity: 1 } } },
  },
  actions: [action()], active: 'idle',
});
const rows = (value: Action, channel = 'faceX') => value.channels[channel] as number[][];

test('a new key lands in order and a nearby one is replaced', () => {
  const added = setKey(action(), 'faceX', 20.004, [3]);
  assert.deepEqual(rows(added), [[0, 1], [12, 5], [20, 3], [30, -2], [48, 1]]);
  assert.deepEqual(rows(setKey(action(), 'faceX', 12.2, [9]))[1], [12, 9]);
});

test('both ends of a loop stay equal', () => {
  assert.deepEqual(rows(setKey(action(), 'faceX', 0, [7])).filter(row => row[0] === 0 || row[0] === 48), [[0, 7], [48, 7]]);
  assert.deepEqual(rows(setKey(action(), 'faceX', 48, [4]))[0], [0, 4]);
  const once = { ...action(), loop: false };
  assert.deepEqual(rows(setKey(once, 'faceX', 48, [4]))[0], [0, 1]);
});

test('a channel without motion starts flat everywhere else', () => {
  assert.deepEqual(rows(setKey(action(), 'gaze', 10, [3, 2]), 'gaze'), [[0, 0, 0], [10, 3, 2], [48, 0, 0]]);
  assert.deepEqual(rows(setKey(action(), 'faceX', 20, [1, 2]))[0], [0, 1, 0]);
});

test('end keys cannot be removed or moved, and an emptied channel disappears', () => {
  const same = action();
  assert.equal(removeKey(same, 'faceX', 0), same);
  assert.deepEqual(rows(removeKey(action(), 'faceX', 12)).map(row => row[0]), [0, 30, 48]);
  const single = setKey({ ...action(), channels: {} }, 'hip', 10, [4]);
  assert.deepEqual(removeKey(single, 'hip', 10).channels, {});
  const fixed = action();
  assert.equal(moveKey(fixed, 'faceX', 0, 5), fixed);
  assert.equal(moveKey(fixed, 'faceX', 48, 40), fixed);
});

test('a moved key stops at its neighbours', () => {
  assert.deepEqual(rows(moveKey(action(), 'faceX', 12, 20.3))[1], [20.5, 5]);
  assert.equal(rows(moveKey(action(), 'faceX', 12, 99))[1][0], 29.5);
  assert.equal(rows(moveKey(action(), 'faceX', 30, -5))[2][0], 12.5);
});

test('keys can be copied and edited one component at a time', () => {
  assert.deepEqual(rows(copyKey(action(), 'faceX', 12, 40))[3], [40, 5]);
  const edited = setKeyValue(setKey(action(), 'gaze', 10, [3, 2]), 'gaze', 10, 1, 8);
  assert.deepEqual(rows(edited, 'gaze')[1], [10, 3, 8]);
});

test('waves become keys that still close the loop', () => {
  const wavy: Action = { ...action(), channels: { breath: { waves: [[[1, 2, 0]]] } } };
  const keys = wavesToRows(wavy, 'breath', 1, frame => [Math.sin(frame / 48 * 4 * Math.PI)]);
  assert.equal(keys.length, 17);
  assert.deepEqual([keys[0], keys.at(-1)], [[0, 0], [48, 0]]);
  assert.equal(keys[2][1], 1);
});

test('adjusting a part back to rest removes the field and leaves the rest of the document alone', () => {
  const before = studio(), moved = setPartAdjust(before, ['a'], ([x, ...more]) => [x + 3, ...more]);
  assert.deepEqual(adjustOf(moved.character.parts[0]), [3, 0, 0, 1, 1]);
  assert.equal(moved.character.parts[1], before.character.parts[1]);
  assert.equal(moved.actions, before.actions);
  assert.deepEqual(setPartAdjust(moved, ['a'], () => [0, 0, 0, 1, 1]), before);
  assert.deepEqual(setPartAlpha(setPartAlpha(before, 'a', .4), 'a', 1), before);
});

test('layers move past exactly one neighbour and can be dropped next to any part', () => {
  const order = (value: StudioDocument) => [...value.character.parts].sort((a, b) => a.z - b.z).map(item => item.id).join('');
  assert.equal(order(movePartLayer(studio(), 'a', 1)), 'bac');
  assert.equal(order(movePartLayer(studio(), 'b', 1)), 'acb');
  assert.equal(order(movePartLayer(studio(), 'c', 1)), 'abc');
  assert.equal(order(placePart(studio(), 'c', 'a', 'front')), 'acb');
  assert.equal(order(placePart(studio(), 'c', 'a', 'back')), 'cab');
  assert.equal(order(placePart(studio(), 'a', 'c', 'front')), 'bca');
});

test('restoring a part brings back its texture and spring but keeps its name', () => {
  const original = studio();
  let edited = setPartTexture(original, 'c', 'textures/new.png', [1, 1, 9, 9]);
  edited = moveChainPoint(edited, 'rope', 2, [4, 22]);
  edited = { ...edited, character: { ...edited.character, parts: edited.character.parts.map(item => item.id === 'c' ? { ...item, label: '新名字' } : item) } };
  const back = restorePart(edited, original, 'c'), restored = back.character.parts[2];
  assert.equal(restored.texture, 'textures/c.png');
  assert.equal(restored.label, '新名字');
  assert.deepEqual(back.character.physics?.chains.rope.line, original.character.physics?.chains.rope.line);
  assert.equal(moveChainPoint(original, 'rope', 1, [0, 19.6]), original);
});

test('actions can be duplicated and removed, but never all of them', () => {
  const two = duplicateAction(studio(), 'idle');
  assert.deepEqual([two.actions.map(item => item.id), two.active], [['idle', 'idle-2'], 'idle-2']);
  assert.equal(removeAction(two, 'idle-2').active, 'idle');
  const one = studio();
  assert.equal(removeAction(one, 'idle'), one);
  assert.equal(updateAction(one, 'idle', item => item), one);
});

test('parts still move when their neighbours share a layer number', () => {
  const tied = (): StudioDocument => { const document = studio(); return { ...document, character: { ...document.character, parts: [part('a', 5), part('b', 6), part('c', 6), part('d', 9)] } }; };
  const order = (document: StudioDocument) => [...document.character.parts].sort((a, b) => a.z - b.z).map(item => item.id).join('');
  const once = movePartLayer(tied(), 'a', 1), twice = movePartLayer(once, 'a', 1);
  assert.deepEqual([order(tied()), order(once), order(twice), order(movePartLayer(twice, 'a', 1))], ['abcd', 'bacd', 'bcad', 'bcda']);
  assert.equal(order(movePartLayer(tied(), 'c', -1)), 'acbd');
  assert.equal(order(placePart(tied(), 'd', 'b', 'front')), 'abdc');
  assert.equal(movePartLayer(tied(), 'd', 1).character.parts[3].z, 9); // 已经在最前面
});

test('editing one end of a full turn keeps the turn', () => {
  const spin: Action = { ...action(), channels: { staff: [[0, 0, 2], [24, 180, 5], [48, 360, 2]] } };
  assert.deepEqual(rows(setKey(spin, 'staff', 0, [5, 3]), 'staff'), [[0, 5, 3], [24, 180, 5], [48, 365, 3]]);
  assert.deepEqual(rows(setKey(spin, 'staff', 48, [350, 1]), 'staff'), [[0, -10, 1], [24, 180, 5], [48, 350, 1]]);
});

test('an action without a loop field is treated as a loop, and keys never pass the last frame', () => {
  const plain = { ...action(), channels: { faceX: [[0, 1], [12, 5], [48, 1]] } } as Action;
  delete (plain as Partial<Action>).loop;
  assert.deepEqual(rows(setKey(plain, 'faceX', 0, [7])), [[0, 7], [12, 5], [48, 7]]);
  const once: Action = { ...action(), loop: false, channels: { faceX: [[0, 1], [40, 5]] } };
  assert.deepEqual(rows(moveKey(once, 'faceX', 40, 60)), [[0, 1], [48, 5]]);
});

test('spring settings stay inside what the server accepts', () => {
  const chain = studio().character.physics!.chains.rope;
  assert.deepEqual(clampChain({ ...chain, hz: 25, damping: -1, limit: [1, .033] }), { ...chain, hz: 20, damping: 0, limit: [1, .1] });
  assert.deepEqual(clampChain(chain), chain);
});

test('a slider range changes only that field and refuses empty or reversed ranges', () => {
  const base = studio();
  base.character.controls = { arm: { label: '左臂', fields: [{ label: '肩角', min: -6, max: 8, unit: '°' }, { label: '肘角', min: -12, max: 8, unit: '°' }] } };
  const wider = setControlRange(base, 'arm', 0, -30, 60.00049);
  assert.deepEqual(wider.character.controls.arm.fields, [{ label: '肩角', min: -30, max: 60, unit: '°' }, { label: '肘角', min: -12, max: 8, unit: '°' }]);
  assert.equal(wider.character.parts, base.character.parts);
  assert.equal(wider.actions, base.actions);
  assert.equal(setControlRange(base, 'arm', 0, -6, 8), base);
  assert.equal(setControlRange(base, 'arm', 0, 5, 5), base);
  assert.equal(setControlRange(base, 'arm', 0, 9, 2), base);
  assert.equal(setControlRange(base, 'arm', 0, Number.NaN, 2), base);
  assert.equal(setControlRange(base, 'arm', 4, -1, 1), base);
  assert.equal(setControlRange(base, 'leg', 0, -1, 1), base);
});

test('expressions keep only known channels, round their values, and go away when the last one is removed', () => {
  const base = studio();
  base.character.controls = { mouthForm: { label: '嘴角', fields: [{ label: '嘴角', min: 0, max: 1 }] }, brow: { label: '眉', fields: [{ label: '上抬', min: -6, max: 6 }, { label: '转', min: -9, max: 9 }] } };
  assert.equal(freeExpressionId(base.character), 'face1');
  const saved = saveExpression(base, 'smile', '  微笑 ', { mouthForm: [0.83333], brow: [2], ghost: [1] });
  assert.deepEqual(saved.character.expressions, { smile: { label: '微笑', values: { mouthForm: [0.833], brow: [2, 0] } } });
  assert.equal(saved.character.parts, base.character.parts);
  assert.equal(saveExpression(base, '1smile', '微笑', { mouthForm: [1] }), base);
  assert.equal(saveExpression(base, 'smile', '   ', { mouthForm: [1] }), base);
  assert.equal(saveExpression(base, 'smile', '微笑', { ghost: [1] }), base);
  const both = saveExpression(saved, 'face1', '眨眼', { mouthForm: [0] });
  assert.equal(freeExpressionId(both.character), 'face2');
  const one = removeExpression(both, 'smile');
  assert.deepEqual(Object.keys(one.character.expressions!), ['face1']);
  assert.equal(removeExpression(one, 'nothing'), one);
  assert.ok(!('expressions' in removeExpression(one, 'face1').character));
});

const engine = (globalThis as unknown as { MeshPlayer: MeshPlayerApi }).MeshPlayer;

test('ease marks toggle per side, follow moved keys and vanish with them', () => {
  let next = toggleEase(action(), 'faceX', 12, 'in');
  assert.deepEqual(next.ease, { faceX: [[12, 'in']] });
  next = toggleEase(next, 'faceX', 12, 'out');
  assert.equal(easeOf(next, 'faceX', 12), 'both');
  next = toggleEase(next, 'faceX', 12, 'in');
  assert.equal(easeOf(next, 'faceX', 12), 'out');
  assert.equal(setEase(next, 'faceX', 13, 'in'), next, '没有关键帧的帧不能标');
  const moved = moveKey(next, 'faceX', 12, 20);
  assert.deepEqual(moved.ease, { faceX: [[20, 'out']] });
  assert.equal('ease' in removeKey(moved, 'faceX', 20), false, '删掉关键帧，标记也去掉，ease 字段不留空壳');
  const kept = setKeyValue(moved, 'faceX', 20, 0, 4);
  assert.equal(easeOf(kept, 'faceX', 20), 'out', '改数值不影响缓动');
  assert.equal('ease' in toggleEase(toggleEase(action(), 'faceX', 30, 'out'), 'faceX', 30, 'out'), false);
});

test('events are whole frames inside the action and can be renamed, moved and removed', () => {
  let next = addEvent(action(), 12.4, ' hit ');
  assert.deepEqual(next.events, [[12, 'hit']]);
  assert.equal(addEvent(next, 12, 'hit'), next, '同一帧同名的不重复加');
  next = addEvent(next, 99, 'end');
  assert.deepEqual(next.events, [[12, 'hit'], [48, 'end']]);
  next = updateEvent(next, 0, { frame: 30.6, name: '' });
  assert.deepEqual(next.events?.[0], [31, 'hit']);
  next = updateEvent(next, 1, { name: '收招' });
  assert.deepEqual(next.events?.[1], [48, '收招']);
  assert.equal('events' in removeEvent(removeEvent(next, 0), 0), false);
});

test('retiming stretches keys, eases and events, or keeps their time and trims the end', () => {
  const base: Action = { ...action(), loop: false, channels: { faceX: [[0, 0], [12, 6], [24, 10], [48, 0]] }, ease: { faceX: [[12, 'in']] }, events: [[24, 'hit']] };
  const sample = (frame: number) => engine.evaluate(base, frame);
  const slower = retime(base, { seconds: 3, fps: 24, loop: false, stretch: true }, sample);
  assert.deepEqual([slower.frames, (slower.channels.faceX as number[][]).map(row => row[0]), slower.ease, slower.events], [72, [0, 18, 36, 72], { faceX: [[18, 'in']] }, [[36, 'hit']]]);
  const shorter = retime(base, { seconds: 1.5, fps: 24, loop: false, stretch: false }, sample);
  const cut = shorter.channels.faceX as number[][];
  assert.deepEqual(cut.map(row => row[0]), [0, 12, 24, 36]);
  assert.ok(Math.abs(cut[3][1] - engine.evaluate(base, 36).faceX[0]) < 1e-3, '剪短的末尾补上原来那一刻的数值');
  assert.deepEqual(shorter.events, [[24, 'hit']]);
  const doubled = retime(base, { seconds: 2, fps: 48, loop: false, stretch: false }, sample);
  assert.deepEqual([doubled.frames, (doubled.channels.faceX as number[][]).map(row => row[0]), doubled.events], [96, [0, 24, 48, 96], [[48, 'hit']]], '换帧率时时刻不变');
  const loop = action();
  const longer = retime(loop, { seconds: 3, fps: 24, loop: true, stretch: false }, frame => engine.evaluate(loop, frame));
  assert.deepEqual((longer.channels.faceX as number[][]).map(row => row[0]), [0, 12, 30, 72], '循环动作的最后一帧挪到新的末尾');
  const trimmed = retime(loop, { seconds: 1, fps: 24, loop: true, stretch: false }, frame => engine.evaluate(loop, frame));
  assert.deepEqual(trimmed.channels.faceX, [[0, 1], [12, 5], [24, 1]], '循环动作剪短后末尾回到第 0 帧，好接上');
  assert.equal(retime(loop, { seconds: 2, fps: 24, loop: true, stretch: true }, () => ({})), loop);
  assert.equal(retime(loop, { seconds: 2, fps: 24, loop: false, stretch: true }, () => ({})).loop, false);
});

test('a column of keys moves together and stops at the nearest neighbour of any channel', () => {
  const both: Action = { ...action(), channels: { faceX: [[0, 1], [12, 5], [30, -2], [48, 1]], faceY: [[0, 0], [12, 3], [20, 1], [48, 0]] }, ease: { faceY: [[12, 'both']] } };
  const moved = moveColumn(both, 12, 40);
  assert.deepEqual([(moved.channels.faceX as number[][])[1][0], (moved.channels.faceY as number[][])[1][0], moved.ease], [19.5, 19.5, { faceY: [[19.5, 'both']] }]);
  assert.equal(moveColumn(both, 0, 5), both, '首尾不动');
  const removed = removeColumn(both, 12);
  assert.deepEqual([(removed.channels.faceX as number[][]).length, (removed.channels.faceY as number[][]).length, 'ease' in removed], [3, 3, false]);
});

test('new empty actions get a free id, and ids can be changed when the new one is free', () => {
  assert.equal(freeActionId(studio(), 'idle'), 'idle-2');
  assert.equal(freeActionId(studio(), '攻击 1'), '1');
  assert.equal(freeActionId(studio(), '攻击'), 'action');
  const added = addAction(studio(), { id: 'attack', label: ' 攻击 ', fps: 24, frames: 30.4, loop: false });
  assert.deepEqual([added.active, added.actions[1]], ['attack', { id: 'attack', label: '攻击', fps: 24, frames: 30, loop: false, channels: {} }]);
  assert.equal(addAction(added, { id: 'attack', label: 'x', fps: 24, frames: 10, loop: true }), added, '编号重复不加');
  assert.equal(addAction(added, { id: '攻击', label: 'x', fps: 24, frames: 10, loop: true }), added, '编号不合规不加');
  const renamed = setActionId(added, 'attack', 'punch');
  assert.deepEqual([renamed.active, renamed.actions.map(item => item.id)], ['punch', ['idle', 'punch']]);
  assert.equal(setActionId(renamed, 'punch', 'idle'), renamed);
});

test('side cycles keep their stride when retimed and copied, and can be set back to stationary', () => {
  const doc = addAction(studio(), { id: 'walk', label: '走路', fps: 24, frames: 24, loop: true, travel: 540 });
  const walk = doc.actions[1];
  assert.equal(walk.travel, 540);
  assert.equal(duplicateAction(doc, 'walk').actions.at(-1)?.travel, 540);
  assert.equal(retime(walk, { seconds: 2, fps: 30, loop: true, stretch: true }, () => ({})).travel, 540);
  assert.equal(setTravel(walk, 540), walk);
  assert.equal(setTravel(walk, 22000).travel, 20000);
  assert.equal(setTravel({ ...walk, loop: false }, 540).travel, undefined);
  assert.equal(setTravel(walk, null).travel, undefined);
  assert.equal(setTravel(walk, 0).travel, undefined);
  assert.equal(walk.travel, 540);
});

test('an action the AI added on the server joins the open document without losing unsaved edits', () => {
  const local = { ...studio(), character: { ...studio().character, parts: studio().character.parts.map(item => item.id === 'a' ? { ...item, label: '改过的名字' } : item) } };
  const field = { label: '换拳头', min: 0, max: 1, unit: '比例', default: 0 };
  const server: StudioDocument = {
    ...studio(),
    character: {
      ...studio().character, stage: [-10, 0, 120, 100],
      controls: { punch: { label: '换拳头', fields: [field] } },
      parts: [...studio().character.parts, part('fist', 4, { opacity: ['punch', .5, .51] })],
      physics: { ...studio().character.physics!, chains: { ...studio().character.physics!.chains, tassel: studio().character.physics!.chains.rope } },
      panels: [{ id: 'hand', label: '手', fields: [['punch', 0]] }],
    },
    actions: [action(), { id: 'attack', label: '攻击', fps: 24, frames: 26, loop: false, channels: { punch: [[0, 0], [8, 1], [26, 0]] }, events: [[9, 'hit']] }],
    active: 'attack',
  };
  const merged = absorbAction(local, server, 'attack');
  assert.deepEqual([merged.active, merged.actions.map(item => item.id)], ['attack', ['idle', 'attack']]);
  assert.deepEqual(merged.character.parts.map(item => [item.id, item.label]), [['a', '改过的名字'], ['b', 'b'], ['c', 'c'], ['fist', 'fist']]);
  assert.deepEqual([Object.keys(merged.character.controls), Object.keys(merged.character.physics!.chains), merged.character.stage, merged.character.panels], [['punch'], ['rope', 'tassel'], [-10, 0, 120, 100], [{ id: 'hand', label: '手', fields: [['punch', 0]] }]]);
  assert.equal(merged.character.bones, local.character.bones, '没变的部分沿用原来的引用');
  assert.equal(absorbAction(merged, server, 'attack').actions.length, 2, '再并一次不会多出一份');
  const switched = { ...server, character: { ...server.character, parts: server.character.parts.map(item => item.id === 'b' ? { ...item, opacity: ['punch', .51, .5] as [string, number, number] } : item) } };
  assert.deepEqual(absorbAction(local, switched, 'attack').character.parts.find(item => item.id === 'b')?.opacity, ['punch', .51, .5], '已有部件加上由新滑块控制的显隐');
  const old = { ...server, character: { ...server.character, parts: server.character.parts.map(item => item.id === 'b' ? { ...item, opacity: ['faceX', .51, .5] as [string, number, number] } : item) } };
  assert.equal(absorbAction(local, old, 'attack').character.parts.find(item => item.id === 'b')?.opacity, undefined, '旧滑块控制的显隐不是这次加的，不跟着改');
  assert.equal(absorbAction(local, server, 'nothing'), local);
});
