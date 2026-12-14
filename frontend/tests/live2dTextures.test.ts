import assert from 'node:assert/strict';
import test from 'node:test';
import { layerName, layerRuns, partIdOf, sameLayer } from '../src/features/live2d/psd.ts';
import { inkColor, opaqueBox, planPlacement } from '../src/features/live2d/textures.ts';
import type { Character, Part } from '../src/features/live2d/types.ts';

const part = (id: string, label: string, z: number, rect: Part['rect'] = [0, 0, 100, 50]): Part => ({ id, label, z, rect, texture: `textures/${id}.png`, mesh: [8, 8], bind: 'head' });
const page = { width: 768, height: 1024 };

test('an uploaded picture is matched to the part or to the whole page by its size', () => {
  const item = part('a', '脸', 1);
  assert.deepEqual(planPlacement({ width: 100, height: 50 }, item, page), { kind: 'part' });
  assert.deepEqual(planPlacement(page, item, page), { kind: 'page', scale: 1 });
  assert.deepEqual(planPlacement({ width: 1536, height: 2048 }, item, page), { kind: 'page', scale: .5 });
  assert.deepEqual(planPlacement({ width: 200, height: 100 }, item, page), { kind: 'scaled' });
  assert.equal(planPlacement({ width: 300, height: 100 }, item, page), null);
  assert.equal(planPlacement(page, item, undefined), null);
});

test('cropping keeps a small margin and notices empty pictures', () => {
  const alpha = new Uint8Array(100);
  alpha[23] = alpha[56] = 200;
  assert.deepEqual(opaqueBox(alpha, 10, 10), [1, 0, 8, 8]);
  assert.equal(opaqueBox(new Uint8Array(100), 10, 10), null);
});

test('layer names carry the part id and survive renaming the label', () => {
  assert.equal(partIdOf(layerName({ id: 'bangL', label: '左刘海 [旧]' })), 'bangL');
  assert.equal(partIdOf('改过的名字 [bangL] '), 'bangL');
  assert.equal(partIdOf('图层 1'), null);
  assert.equal(partIdOf(undefined), null);
});

test('folders only hold neighbours, so the stacking order never changes', () => {
  const character = {
    parts: [part('d', '丁', 4), part('a', '甲', 1), part('b', '乙', 2), part('c', '丙', 3), part('e', '戊', 5)],
    groups: [{ id: 'one', label: '一组', parts: ['a', 'b', 'd'] }, { id: 'two', label: '二组', parts: ['c'] }],
  } as unknown as Character;
  assert.deepEqual(layerRuns(character).map(run => [run.label, run.parts.map(item => item.id).join('')]), [['一组', 'ab'], [null, 'c'], [null, 'd'], [null, 'e']]);
});

test('layers are compared by what they look like, not by their bounds', () => {
  const layer = (left: number, width: number, pixel: (x: number) => number[]) => ({ left, top: 0, width, height: 1, data: Array.from({ length: width }, (_, x) => pixel(x + left)).flat() });
  const red = (x: number) => x === 5 ? [200, 10, 10, 255] : [0, 0, 0, 0];
  assert.ok(sameLayer(layer(0, 10, red), layer(5, 1, red)));
  assert.ok(sameLayer(layer(0, 10, red), layer(5, 1, () => [202, 11, 9, 254])));
  assert.ok(!sameLayer(layer(0, 10, red), layer(5, 1, () => [160, 10, 10, 255])));
  assert.ok(!sameLayer(layer(0, 10, red), layer(6, 1, () => [200, 10, 10, 255])));
  // 几乎透明的像素颜色不准，不算改动
  assert.ok(sameLayer(layer(0, 2, () => [90, 0, 0, 3]), layer(0, 2, () => [0, 0, 0, 0])));
});

test('the brush starts with the ink of the part', () => {
  const pixels = [...Array(20).fill([22, 19, 42, 255]).flat(), ...Array(40).fill([240, 200, 180, 255]).flat()];
  assert.equal(inkColor(pixels), '#16132a');
  assert.equal(inkColor([255, 255, 255, 255]), '#17151f');
});
