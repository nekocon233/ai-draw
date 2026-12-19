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

test('eased keyframes slow down on the marked side only, and unmarked data stays as it was', () => {
  const rows = [[0, 0], [10, 10], [20, 20]];
  const at = (ease: Action['ease'], frame: number) => engine.evaluate({ ...action({ x: rows }), ease }, frame).x[0];
  const speed = (ease: Action['ease'], frame: number) => (at(ease, frame + 1e-3) - at(ease, frame - 1e-3)) / 2e-3;
  // 一路往上的中间那一帧本来是匀速穿过去的
  near(speed(undefined, 10), 1, 1e-3);
  near(at({}, 7.3), at(undefined, 7.3));
  // 缓入：到第 10 帧时慢下来，出去的一段照常
  near(speed({ x: [[10, 'in']] }, 9.999), 0, 2e-3);
  assert.ok(speed({ x: [[10, 'in']] }, 10.001) > .5);
  // 缓出：从第 10 帧慢慢起步，进来的一段照常
  near(speed({ x: [[10, 'out']] }, 10.001), 0, 2e-3);
  assert.ok(speed({ x: [[10, 'out']] }, 9.999) > .5);
  // 两头都缓：停一下；数值仍然经过关键帧，也不会冲过头
  near(at({ x: [[10, 'both']] }, 10), 10);
  near(speed({ x: [[10, 'both']] }, 9.999), 0, 2e-3);
  near(speed({ x: [[10, 'both']] }, 10.001), 0, 2e-3);
  for (let frame = 0; frame <= 20; frame += .25) assert.ok(at({ x: [[10, 'both']] }, frame) <= 20 + 1e-9 && at({ x: [[10, 'both']] }, frame) >= -1e-9);
  // 别的通道、别的帧上的标记不影响这一段
  near(at({ y: [[10, 'both']], x: [[20, 'out']] }, 7.3), at(undefined, 7.3));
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

test('a one-shot action starts from rest, does not depend on how it ends, and holds the last frame', () => {
  const once = (end: number) => {
    // 24～30 帧定住：单调曲线的切线只看相邻两段，所以 24 帧以前两段动作完全一样
    const clip = { ...action({ hip: [[0, 0, 0], [10, 12, 4], [24, 0, 0], [30, 0, 0], [36, end, 0], [48, end, 0]] }), loop: false };
    const baked = engine.bake(character(), clip)!;
    return (frame: number) => { baked.sample(frame); return [...baked.chains.tail.xy]; };
  };
  const calm = once(0), wild = once(-20);
  assert.ok(calm(0).every(value => Math.abs(value) < 1e-9), '第 0 帧弹簧在静止位置');
  for (const frame of [2, 9.5, 17, 23.9]) assert.deepEqual(calm(frame), wild(frame), `第 ${frame} 帧不该受后面的动作影响`);
  assert.ok(Math.hypot(calm(12)[4], calm(12)[5]) > .3, '胯动起来以后发梢在甩');
  assert.notDeepEqual(calm(47.999), wild(47.999));
  assert.deepEqual(wild(48 * (1 - 1e-9)), wild(47.99999));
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
