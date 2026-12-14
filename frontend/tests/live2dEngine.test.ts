import assert from 'node:assert/strict';
import test from 'node:test';
import '../src/features/live2d/engine/engine.js';
import type { MeshPlayerApi } from '../src/features/live2d/engine/engine.js';
import type { Action, Character, Values } from '../src/features/live2d/types.ts';

const engine = (globalThis as unknown as { MeshPlayer: MeshPlayerApi }).MeshPlayer;

const character = (): Character => ({
  stage: [0, 0, 200, 300],
  controls: {},
  bones: [
    { id: 'hip', at: [100, 200], control: 'hip' },
    { id: 'head', kind: 'local', at: [100, 100], parent: 'hip', control: [0, 0, 'faceZ'] },
    { id: 'wrist', at: [40, 180], control: 'grip' },
    { id: 'upper', kind: 'ik', at: [100, 140], hinge: [80, 195], to: [40, 180], parent: 'hip', end: 'wrist', second: 'lower' },
  ],
  volumes: { turn: { center: [100, 80, 40, 40], yaw: 'faceX', pitch: 0 } },
  physics: { hz: 120, warmup: 2, chains: {
    tail: { line: [[120, 90], [124, 120], [126, 150]], hz: 2, damping: .5, follow: .5, inertia: [1, 1], wind: [4, 1], limit: [30, 20], phase: 0, air: 1, gravity: 12, sway: [['swayTail', 0, 20], 0] },
  } },
  parts: [
    { id: 'nose', label: '鼻', texture: 'textures/a.png', rect: [95, 85, 10, 10], z: 2, mesh: [5, 5], bind: 'head', volume: 'turn', depth: [70, 40] },
    { id: 'face', label: '脸', texture: 'textures/b.png', rect: [60, 40, 80, 80], z: 1, mesh: [8, 8], bind: 'head', volume: 'turn', depth: [-6, 52] },
    { id: 'tail', label: '马尾', texture: 'textures/c.png', rect: [115, 85, 20, 70], z: 0, mesh: [5, 5], bind: 'head', spring: 'tail' },
    { id: 'fore', label: '前臂', texture: 'textures/d.png', rect: [35, 170, 40, 15], z: 3, mesh: [5, 5], bind: 'lower' },
  ],
});
const action = (channels: Action['channels'], wind: number[][] = []): Action => ({ id: 'idle', label: '待机', fps: 24, frames: 48, loop: true, channels, wind });
const near = (a: number, b: number, tolerance = 1e-6) => assert.ok(Math.abs(a - b) <= tolerance, `${a} 不接近 ${b}`);
const at = (part: string, point: [number, number], values: Values) => engine.locate(character(), part, point, values);

test('at rest every point stays where the drawing has it', () => {
  for (const [part, point] of [['nose', [100, 90]], ['face', [70, 60]], ['tail', [126, 150]], ['fore', [50, 184]]] as const) {
    const moved = at(part, [...point], {});
    near(moved[0], point[0]); near(moved[1], point[1]);
  }
});

test('turning the head moves near features further than the face behind them', () => {
  const nose = at('nose', [100, 90], { faceX: [12] })[0] - 100, face = at('face', [100, 90], { faceX: [12] })[0] - 100;
  assert.ok(nose > face && face > 0);
  near(at('nose', [100, 90], { faceX: [-12] })[0] - 100, -nose, .5);
});

test('the forearm ends at the wrist wherever the wrist goes', () => {
  const moved = at('fore', [40, 180], { grip: [12, -20] });
  near(moved[0], 52); near(moved[1], 160);
});

test('keyframes hold flat stretches and never overshoot', () => {
  const rows = [[0, 0], [10, 5], [20, 5], [30, -3], [48, 0]];
  for (let frame = 10; frame <= 20; frame += .5) near(engine.sample(rows, frame)[0], 5);
  for (let frame = 0; frame <= 48; frame += .25) { const [value] = engine.sample(rows, frame); assert.ok(value <= 5 + 1e-9 && value >= -3 - 1e-9); }
  near(engine.sample(rows, 10)[0], 5);
});

test('waves start at zero and repeat every loop', () => {
  const clip = action({ hip: { waves: [[[3, 2, 40]], [[1, 1, 10, 5]]] } });
  near(engine.evaluate(clip, 0).hip[0], 0); near(engine.evaluate(clip, 0).hip[1], 0);
  near(engine.evaluate(clip, 48).hip[0], 0, 1e-9);
});

test('springs settle into a loop: the last frame leads back to the first', () => {
  const baked = engine.bake(character(), action({ hip: [[0, 0, 0], [8, 10, 6], [30, -6, 0], [48, 0, 0]] }, [[1, 2, 0]])) as { chains: Record<string, { xy: Float32Array }>; sample: (frame: number) => void };
  const read = (frame: number) => { baked.sample(frame); return [...baked.chains.tail.xy]; };
  const first = read(0), last = read(47.999), middle = read(12), again = read(0);
  first.forEach((value, index) => near(value, last[index], .05));
  assert.deepEqual(first, again);
  assert.ok(Math.hypot(middle[4], middle[5]) > .5);
  assert.deepEqual([middle[0], middle[1]], [0, 0]);
});

test('a sway slider bends the hair even in a still pose, and the root stays put', () => {
  const tip = at('tail', [126, 150], { swayTail: [1] }), root = at('tail', [120, 90], { swayTail: [1] });
  assert.ok(tip[0] > 126 + 10);
  near(root[0], 120); near(root[1], 90);
});

test('expressions add up channels and scale them', () => {
  assert.equal(engine.read({ a: [2, 3] }, [['a', 1, 2], 4, 'a']), 12);
  assert.equal(engine.read({}, ['missing', 0, 5]), 0);
});
