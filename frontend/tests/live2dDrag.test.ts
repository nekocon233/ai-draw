import assert from 'node:assert/strict';
import test from 'node:test';
import { MeshPlayer } from '../src/features/live2d/engine/index.ts';
import { dragValues, toRestDelta } from '../src/features/live2d/rigDrag.ts';
import type { Character, FieldRef, Point, Values } from '../src/features/live2d/types.ts';

const field = (label: string, min: number, max: number) => ({ label, min, max });
const character: Character = {
  stage: [0, 0, 200, 300],
  controls: {
    faceX: { label: '转头', fields: [field('右', -12, 12)] }, faceY: { label: '抬头', fields: [field('上', -10, 10)] }, faceZ: { label: '歪头', fields: [field('右', -30, 30)] },
    hip: { label: '胯', fields: [field('横移', -10, 10), field('纵移', -14, 14)] }, grip: { label: '握点', fields: [field('横移', -40, 40), field('纵移', -40, 40)] },
    pupil: { label: '瞳孔', fields: [field('放大', 0, 1)] },
  },
  bones: [
    { id: 'hip', at: [100, 200], control: 'hip' }, { id: 'head', kind: 'local', at: [100, 100], parent: 'hip', control: [0, 0, 'faceZ'] },
    { id: 'wrist', at: [40, 180], control: 'grip' }, { id: 'upper', kind: 'ik', at: [100, 140], hinge: [80, 195], to: [40, 180], parent: 'hip', end: 'wrist', second: 'lower' },
  ],
  volumes: { turn: { center: [100, 80, 40, 40], yaw: 'faceX', pitch: 'faceY' } },
  parts: [
    { id: 'face', label: '脸', texture: 'textures/b.png', rect: [60, 40, 80, 80], z: 1, mesh: [8, 8], bind: 'head', volume: 'turn', depth: [40, 52] },
    { id: 'fist', label: '拳头', texture: 'textures/d.png', rect: [30, 170, 20, 20], z: 3, mesh: [5, 5], bind: 'lower' },
  ],
};
const drag = (part: string, point: Point, fields: FieldRef[], delta: Point, values: Values = {}) => {
  const start = MeshPlayer.locate(character, part, point, values), changed = dragValues({ character, part, point, values, fields }, delta);
  const end = MeshPlayer.locate(character, part, point, { ...values, ...changed });
  return { changed, moved: [end[0] - start[0], end[1] - start[1]] as Point };
};
const near = (a: number, b: number, tolerance: number) => assert.ok(Math.abs(a - b) <= tolerance, `${a} 不接近 ${b}`);

test('the grabbed point follows the pointer when the sliders can reach it', () => {
  const hand = drag('fist', [40, 180], [['grip', 0], ['grip', 1]], [18, -12]);
  near(hand.moved[0], 18, .3); near(hand.moved[1], -12, .3);
  const face = drag('face', [100, 80], [['faceX', 0], ['faceY', 0]], [9, -7]);
  near(face.moved[0], 9, .5); near(face.moved[1], -7, .5);
  assert.ok(face.changed.faceX[0] > 0 && face.changed.faceY[0] > 0);
});

test('sliders stop at their limits instead of running away', () => {
  const { changed } = drag('face', [100, 80], [['faceX', 0]], [500, 0]);
  assert.equal(changed.faceX[0], 12);
});

test('only the channels of the handle change, and other components keep their values', () => {
  const { changed } = drag('face', [100, 60], [['hip', 0]], [5, 30], { hip: [2, 6], faceZ: [4] });
  assert.deepEqual(Object.keys(changed), ['hip']);
  assert.equal(changed.hip[1], 6);
  near(changed.hip[0], 7, .2);
});

test('a slider that does not move the point still answers to the drag', () => {
  const { changed } = drag('face', [100, 80], [['pupil', 0]], [0, -40]);
  near(changed.pupil[0], .25, .01);
});

test('part offsets follow the screen even when the head is tilted', () => {
  const values = { faceZ: [30] }, [x, y] = toRestDelta(character, 'face', values, [10, 0]), angle = 30 * Math.PI / 180;
  near(x, 10 * Math.cos(angle), 1e-6); near(y, -10 * Math.sin(angle), 1e-6);
});
