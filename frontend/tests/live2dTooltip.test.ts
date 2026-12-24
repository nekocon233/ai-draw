import assert from 'node:assert/strict';
import test, { type TestContext } from 'node:test';
import { createTooltipGesture } from '../src/features/live2d/tooltipGesture.ts';

const touch = { pointerType: 'touch', pointerId: 1, isPrimary: true, clientX: 20, clientY: 40 };

function setup(t: TestContext) {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const host = new EventTarget(), visibility: boolean[] = [];
  const gesture = createTooltipGesture(open => visibility.push(open), host);
  const fire = (type: string, data = {}) => host.dispatchEvent(Object.assign(new Event(type), touch, data));
  t.after(gesture.dispose);
  return { gesture, fire, visibility, tick: (ms: number) => t.mock.timers.tick(ms) };
}

test('a tap leaves the native click alone and never shows a tooltip', t => {
  const { gesture, fire, visibility, tick } = setup(t);
  gesture.enter('touch', .1);
  gesture.down(touch);
  tick(200);
  fire('pointerup');
  tick(600);
  assert.ok(!visibility.includes(true));
  assert.equal(gesture.blockClick(1), false);
});

test('holding shows a hint until release, without consuming keyboard input or the next tap', t => {
  const { gesture, fire, visibility, tick } = setup(t);
  gesture.down(touch);
  fire('pointermove', { clientX: 23 });
  tick(499);
  assert.ok(!visibility.includes(true));
  tick(1);
  assert.equal(visibility.at(-1), true);
  assert.equal(gesture.blockContextMenu(), true);
  fire('pointerup');
  assert.equal(visibility.at(-1), false);
  assert.equal(gesture.blockClick(1), true);
  assert.equal(gesture.blockClick(0), false);
  gesture.down(touch);
  fire('pointerup');
  assert.equal(gesture.blockClick(1), false);
});

test('scrolling, multitouch, cancellation and focus loss interrupt a hold', t => {
  const { gesture, fire, visibility, tick } = setup(t);
  for (const type of ['pointermove', 'pointerdown', 'pointercancel', 'blur']) {
    gesture.down(touch);
    tick(300);
    fire(type, type === 'pointerdown' ? { pointerId: 2 } : { clientY: 64 });
    tick(300);
    assert.ok(!visibility.includes(true), type);
    assert.equal(gesture.blockClick(1), true, type);
  }
  gesture.down({ ...touch, isPrimary: false });
  tick(600);
  assert.ok(!visibility.includes(true));
});

test('mouse hover respects the configured delay and unmount cancels pending work', t => {
  const { gesture, fire, visibility, tick } = setup(t);
  gesture.enter('mouse', .4);
  tick(399);
  assert.deepEqual(visibility, []);
  tick(1);
  assert.equal(visibility.at(-1), true);
  gesture.leave();
  assert.equal(visibility.at(-1), false);
  gesture.down(touch);
  gesture.dispose();
  visibility.length = 0;
  fire('pointerup');
  tick(600);
  assert.deepEqual(visibility, []);
});
