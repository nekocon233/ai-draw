import assert from 'node:assert/strict';
import test from 'node:test';
import { adjustOf, clampChain, duplicateAction, moveChainPoint, movePartLayer, placePart, removeAction, restorePart, setPartAdjust, setPartAlpha, setPartTexture, updateAction } from '../src/features/live2d/edits.ts';
import { copyKey, moveKey, removeKey, setKey, setKeyValue, wavesToRows } from '../src/features/live2d/timeline.ts';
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
