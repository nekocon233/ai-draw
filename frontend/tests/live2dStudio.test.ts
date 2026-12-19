import assert from 'node:assert/strict';
import test from 'node:test';
import { readStudioLink, studioLink } from '../src/features/live2d/deepLink.ts';
import { channelValues, fieldModel, fixed, matchesPart, panelModels, partTree, rangeProblem, usedRange, widerThan } from '../src/features/live2d/document.ts';
import { setPartsHidden } from '../src/features/live2d/edits.ts';
import { HISTORY_LIMIT, record, redo, startHistory, undo } from '../src/features/live2d/history.ts';
import { traceOutline, warpPoints } from '../src/features/live2d/outline.ts';
import { advance, frameAt, keyFrames, neighbourKey, rulerStep, sampleFrame } from '../src/features/live2d/timeline.ts';
import { characterBox, fitBox, toScreen, toStage, zoomAt } from '../src/features/live2d/view.ts';
import type { Action, Character, StudioDocument } from '../src/features/live2d/types.ts';

const part = (id: string, label: string, z: number) => ({ id, label, z, texture: `textures/${id}.png`, rect: [10 * z, 0, 8, 6] as [number, number, number, number], mesh: [4, 3] as [number, number], bind: 'head' });

const character = (): Character => ({
  stage: [-10, -10, 120, 140],
  controls: {
    faceX: { label: '脸转向右', fields: [{ label: '脸转向右', min: -12, max: 12, unit: '°' }] },
    gaze: { label: '视线', fields: [{ label: '向右', min: -12, max: 8 }, { label: '向下', min: -10, max: 5 }] },
    gust: { label: '气浪', fields: [{ label: '气浪', min: -1, max: 1 }], dynamicOnly: true },
    hip: { label: '胯部', fields: [{ label: '横移', min: -10, max: 10 }] },
  },
  bones: [{ id: 'head', at: [5, 5] }],
  parts: [part('face', '脸', 1), part('bang', '刘海', 3), part('ear', '耳朵', 2), part('tail', '尾巴', 0)],
  groups: [{ id: 'head', label: '头', parts: ['face', 'bang', 'missing', 'ear', 'face'] }],
  panels: [{ id: 'pose', label: '姿势', fields: [['faceX', 0], ['nothing', 0], ['gaze', 1]] }],
});

const action = (): Action => ({
  id: 'idle', label: '待机', fps: 24, frames: 48, loop: true,
  channels: { faceX: [[0, 0], [12, 5], [48, 0]], gaze: [[0, 0, 0], [30, 1, 2], [48, 0, 0]], hip: { waves: [[[1, 2]]] } },
});

test('parts follow the groups in the data and leftovers get their own group', () => {
  const tree = partTree(character());
  assert.deepEqual(tree.map(group => [group.label, group.parts.map(item => item.id)]), [['头', ['bang', 'ear', 'face']], ['其他', ['tail']]]);
  assert.equal(partTree({ ...character(), groups: undefined })[0].label, '全部部件');
  assert.ok(matchesPart(tree[0].parts[0], ' 刘 ') && matchesPart(tree[0].parts[0], 'BANG') && !matchesPart(tree[0].parts[0], '脚'));
});

test('sliders keep the panel order, unlisted ones go to 更多 and impulses stay hidden', () => {
  const panels = panelModels(character());
  assert.deepEqual(panels.map(panel => [panel.label, panel.fields.map(field => field.title)]), [['姿势', ['脸转向右', '视线·向下']], ['更多', ['视线·向右', '胯部']]]);
  assert.equal(fieldModel(character(), ['gaze', 5]), null);
  assert.deepEqual(channelValues(character(), { gaze: [3] }, 'gaze'), [3, 0]);
});

test('hiding a part only touches that part, and showing it again removes the field', () => {
  const document: StudioDocument = { character: character(), actions: [action()], active: 'idle' };
  const hidden = setPartsHidden(document, ['bang'], true);
  assert.equal(hidden.character.parts[1].hidden, true);
  assert.equal(hidden.character.parts[0], document.character.parts[0]);
  assert.equal(hidden.character.bones, document.character.bones);
  assert.equal(setPartsHidden(hidden, ['bang'], true), hidden);
  assert.deepEqual(setPartsHidden(hidden, ['bang'], false), document);
});

test('undo and redo walk the same steps, and a drag counts once', () => {
  let history = startHistory(0);
  history = record(history, 1, '改一');
  for (const [value, at] of [[2, 1000], [3, 1500], [4, 2400]]) history = record(history, value, '拖动', 'faceX', at);
  assert.equal(history.past.length, 2);
  history = record(history, 5, '拖动', 'faceX', 9000);
  assert.equal(history.past.length, 3);
  history = undo(undo(history));
  assert.equal(history.present, 1);
  assert.equal(history.future[0].label, '拖动');
  assert.equal(redo(history).present, 4);
  assert.deepEqual(record(history, 7, '新的').future, []);
  assert.equal(undo(startHistory(0)).present, 0);
  let long = startHistory(0);
  for (let i = 1; i <= HISTORY_LIMIT + 20; i++) long = record(long, i, '步');
  assert.equal(long.past.length, HISTORY_LIMIT);
});

test('playback wraps when looping and stops at the end otherwise', () => {
  assert.deepEqual(advance(1.9, .3, 2, true), { time: 2.1999999999999997 % 2, ended: false });
  assert.deepEqual(advance(1.9, .3, 2, false), { time: 2, ended: true });
  assert.equal(frameAt(action(), 99), 48);
});

test('key navigation finds neighbours and wraps around', () => {
  assert.deepEqual(keyFrames(action()), [0, 12, 30, 48]);
  assert.deepEqual(keyFrames(action(), ['gaze']), [0, 30, 48]);
  assert.equal(neighbourKey([0, 12, 48], 12, 1), 48);
  assert.equal(neighbourKey([0, 12, 48], 12, -1), 0);
  assert.equal(neighbourKey([0, 12, 48], 48, 1), 0);
  assert.equal(neighbourKey([], 3, 1), null);
  assert.ok(800 / (10 / rulerStep(10, 800)) >= 52);
});

test('zooming keeps the point under the cursor and fitting centres the character', () => {
  const stage: [number, number, number, number] = [-10, -10, 120, 140], view = { zoom: 2, x: 30, y: -15 };
  const before = toStage(view, stage, 200, 120), zoomed = zoomAt(view, 5, 200, 120), after = toStage(zoomed, stage, 200, 120);
  assert.ok(Math.hypot(before[0] - after[0], before[1] - after[1]) < 1e-9);
  assert.deepEqual(toScreen(view, stage, ...before), [200, 120]);
  assert.equal(zoomAt(view, 1000, 0, 0).zoom, 8);
  const box = characterBox(character()), fitted = fitBox(stage, box, 800, 600);
  assert.deepEqual(box, [0, 0, 38, 6]);
  const middle = toScreen(fitted, stage, box[0] + box[2] / 2, box[1] + box[3] / 2);
  assert.ok(Math.abs(middle[0] - 400) < 1e-9 && Math.abs(middle[1] - 300) < 1e-9);
});

test('the outline is closed and follows the warped grid', () => {
  const alpha = new Uint8Array(6 * 5);
  for (let y = 1; y < 4; y++) for (let x = 1; x < 5; x++) alpha[y * 6 + x] = 255;
  const loops = traceOutline(alpha, 6, 5, 128);
  assert.equal(loops.length, 1);
  assert.deepEqual([...loops[0].slice(0, 2)], [...loops[0].slice(-2)]);
  // 中间挖个洞就多一圈；两个对角相接的像素也不会散开
  alpha[2 * 6 + 2] = 0;
  assert.equal(traceOutline(alpha, 6, 5, 128).length, 2);
  const corner = new Uint8Array(16); corner[5] = corner[10] = 255;
  traceOutline(corner, 4, 4, 128).forEach(loop => assert.deepEqual([...loop.slice(0, 2)], [...loop.slice(-2)]));
  // 2 × 1 格的网格整体右移 10、右侧再下移 4
  const grid = { columns: 2, rows: 1, rect: [0, 0, 6, 5] as const, xy: [10, 0, 13, 2, 16, 4, 10, 5, 13, 7, 16, 9] };
  const moved = warpPoints(grid, [0, 0, 3, 2.5, 6, 5]);
  [[10, 0], [13, 4.5], [16, 9]].forEach(([x, y], i) => assert.ok(Math.abs(moved[i * 2] - x) < 1e-5 && Math.abs(moved[i * 2 + 1] - y) < 1e-5));
});

test('studio links open the right project and leave other parameters alone', () => {
  const id = 'l2d_0123456789abcdef01234567';
  const side = studioLink('https://x.cn/?session=a#b', id, true, 'side');
  assert.equal(side, `/?session=a&live2d=${id}&live2dView=side#b`);
  assert.deepEqual(readStudioLink('https://x.cn' + side), { open: true, projectId: id, jobId: null, view: 'side' });
  assert.equal(studioLink('https://x.cn' + side, id, true, 'front'), `/?session=a&live2d=${id}#b`);
  assert.equal(studioLink('https://x.cn' + side, null, false), '/?session=a#b');
  assert.deepEqual(readStudioLink(`https://x.cn/?live2d=${id}`), { open: true, projectId: id, jobId: null });
  assert.deepEqual(readStudioLink('https://x.cn/?live2d=l2j_0123456789abcdef01234567'), { open: true, projectId: null, jobId: 'l2j_0123456789abcdef01234567' });
  assert.deepEqual(readStudioLink('https://x.cn/?live2d=../../etc'), { open: true, projectId: null, jobId: null });
  assert.deepEqual(readStudioLink('https://x.cn/?session=a'), { open: false, projectId: null, jobId: null });
  assert.equal(studioLink('https://x.cn/?session=a#b', id, true), `/?session=a&live2d=${id}#b`);
  assert.equal(studioLink(`https://x.cn/?session=a&live2d=${id}`, null, false), '/?session=a');
});

test('an action that plays once holds its last moment', () => {
  assert.deepEqual([sampleFrame({ frames: 48, loop: true }, 48), sampleFrame({ frames: 48, loop: true }, 60)], [0, 12]);
  const end = sampleFrame({ frames: 48, loop: false }, 60);
  assert.ok(end < 48 && end > 47.999);
});

test('tiny negative numbers are not shown as minus zero', () => {
  assert.deepEqual([fixed(-.04, 1), fixed(-.06, 1), fixed(0, 2), fixed(12.345, 1)], ['0.0', '-0.1', '0.00', '12.3']);
});

test('the range an action uses covers keys and waves, and a new range may not cut into it', () => {
  const evaluate = (clip: Action, frame: number) => {
    const rows = clip.channels.faceX as number[][];
    const at = rows.findIndex(row => row[0] >= frame);
    return { faceX: [at <= 0 ? rows[0][1] : rows[at - 1][1] + (rows[at][1] - rows[at - 1][1]) * (frame - rows[at - 1][0]) / (rows[at][0] - rows[at - 1][0])] };
  };
  assert.deepEqual(usedRange([action()], 'faceX', 0, evaluate), [0, 5]);
  assert.equal(usedRange([action()], 'blush', 0, evaluate), null);
  const field = character().controls.faceX.fields[0];
  assert.equal(rangeProblem(-20, 20, field, [0, 5]), null);
  assert.match(rangeProblem(1, 20, field, null)!, /静止时的数值 0\.0/);
  assert.match(rangeProblem(-20, 3, field, [0, 5])!, /用到了 0\.0～5\.0/);
  assert.match(rangeProblem(4, 4, field, null)!, /小于最大值/);
  assert.match(rangeProblem(Number.NaN, 4, field, null)!, /最小值和最大值/);
  assert.ok(widerThan({ ...field, min: -20 }, [-12, 12]));
  assert.ok(!widerThan(field, [-12, 12]) && !widerThan({ ...field, min: -5 }, [-12, 12]) && !widerThan({ ...field, max: 20 }, undefined));
});
