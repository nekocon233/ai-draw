import assert from 'node:assert/strict';
import test from 'node:test';
import {
  addExtra, addImage, engineOf, estimateSplit, finished, minutesText, pageOf, patchExtra, patchImage, planProblem, quotaText, remaining, scoreText, statusText, unsettled, withSplit,
  type JobSummary, type Layers, type Plan, type PlanImage,
} from '../src/features/live2d/create/plan.ts';

const image = (id: string, change: Partial<PlanImage> = {}): PlanImage => ({ id, title: id, draw: '画', skip: '', split: 'none', labels: [id], hair: false, seethrough: [], engine: 'nanobanana', z: 5, use: true, ...change });
const plan: Plan = {
  suitable: true, problems: [], name: '小人', character: [], parts: [], story: [],
  images: [image('torso'), image('eyes', { engine: 'seethrough', seethrough: ['irides-l'] }), image('old', { use: false })],
  hints: [{ id: 'no_bangs', title: '去掉刘海', ask: '只去掉刘海', use: true }], expressions: [{ id: 'closed', title: '闭眼', ask: '只改眼睛', use: true }], poses: [],
};
const layers: Layers = {
  layers: [{ name: 'torso', item: 'torso', label: '身体', z: 5, engine: 'nanobanana', file: 'layers/a.png', check: { ok: false, why: '偏了' } }, { name: 'eyes', item: 'eyes', label: '眼', z: 12, engine: 'nanobanana', file: null, check: { ok: false } }],
  extras: [{ id: 'closed', kind: 'expression', title: '闭眼', file: 'extras/c.png', check: { ok: true } }],
};
const job = (change: Partial<JobSummary>): JobSummary => ({ job_id: 'l2j_1', kind: 'create', name: '小人', status: 'review', stage: 'plan', project_id: null, error: null, progress: {}, stopping: false, source_image: '', started_at: null, created_at: 0, updated_at: 0, ...change });

test('整体选一种拆法时，各张自己的设置先不管用', () => {
  assert.deepEqual(plan.images.map(item => engineOf(item, 'mixed')), ['nanobanana', 'seethrough', 'nanobanana']);
  assert.equal(engineOf(plan.images[1], 'nanobanana'), 'nanobanana');
  assert.equal(engineOf(plan.images[0], 'seethrough'), 'seethrough');
});

test('只估算还没画好的：没画出来的算，去掉的不算', () => {
  assert.deepEqual(estimateSplit(plan, 'mixed', null), { local: 1, remote: 3, minutes: 8 });
  assert.deepEqual(remaining(plan, layers).images.map(item => item.id), ['eyes']);
  assert.deepEqual(estimateSplit(plan, 'nanobanana', layers), { local: 0, remote: 2, minutes: 4 });
  assert.deepEqual([minutesText(.4), minutesText(7.6), minutesText(38)], ['1 分钟', '8 分钟', '40 分钟']);
});

test('打开任务时先看该看的那一页', () => {
  const page = (status: JobSummary['status'], found: Layers | null = null) => pageOf({ status, stage: 'split', layers: found });
  assert.deepEqual([page('planning'), page('queued'), page('running', layers), page('review'), page('failed'), page('review', layers), page('done', layers)], ['run', 'run', 'run', 'plan', 'plan', 'layers', 'done']);
  assert.deepEqual(unsettled(layers).length, 2);
});

test('改清单不动原来的数据，没改的保持原引用', () => {
  const next = patchImage(plan, 'torso', { title: '上衣' });
  assert.equal(plan.images[0].title, 'torso');
  assert.equal(next.images[0].title, '上衣');
  assert.equal(next.images[1], plan.images[1]);
  assert.equal(patchExtra(plan, 'hints', 'no_bangs', { use: false }).hints[0].use, false);
  assert.deepEqual(withSplit(image('腿'), 'pair').labels, ['左腿', '右腿']);
  assert.deepEqual(withSplit(image('腿', { split: 'pair', labels: ['a', 'b'] }), 'none').labels, ['腿']);
  const twice = addImage(addImage(plan).plan);
  assert.equal(twice.id, 'part_2');
  assert.equal(addExtra(plan, 'expressions').plan.expressions.length, 2);
  const posed = addExtra(plan, 'poses');
  assert.deepEqual([posed.id, posed.plan.poses[0].title], ['pose_1', '新姿势']);
  assert.equal(addExtra(posed.plan, 'poses').id, 'pose_2');
  assert.equal(estimateSplit(posed.plan, 'nanobanana', null).remote, estimateSplit(plan, 'nanobanana', null).remote + 1);
});

test('没写完的清单不能开始', () => {
  assert.equal(planProblem(plan), null);
  assert.match(planProblem(addImage(plan).plan)!, /新图层.*还没写/);
  assert.match(planProblem({ ...plan, images: [image('a', { use: false })] })!, /至少要留一张/);
  assert.match(planProblem(addExtra(plan, 'hints').plan)!, /还没写/);
  assert.match(planProblem(addExtra(plan, 'poses').plan)!, /新姿势.*还没写/);
});

test('一步做完才提醒，用户自己停下的不提醒', () => {
  const running = job({ status: 'running', stage: 'split' });
  assert.equal(finished(undefined, job({})), null);
  assert.equal(finished(running, job({ status: 'running', stage: 'split', progress: { percent: 10 } })), null);
  assert.deepEqual(finished(running, job({ stage: 'split' })), { text: '“小人”的图层拆好了，去看看', good: true });
  assert.deepEqual(finished(job({ status: 'planning' }), job({})), { text: '“小人”的清单列好了', good: true });
  assert.equal(finished(running, job({ stage: 'split', error: '额度用完了' }))?.good, false);
  assert.equal(finished({ ...running, stopping: true }, job({ stage: 'split', error: '已停止' })), null);
  assert.match(finished(job({ status: 'running', stage: 'build' }), job({ status: 'done' }))!.text, /做好了/);
});

test('状态、检查和额度说成人话', () => {
  assert.equal(statusText(job({})), '清单列好了，等你看');
  assert.equal(statusText(job({ status: 'running', progress: { text: '第 3 张' } })), '第 3 张');
  assert.match(statusText(job({ stage: 'split', error: '已停止' })), /图层等你看：已停止/);
  assert.equal(scoreText(undefined), null);
  assert.deepEqual([scoreText({ different: .07, missing: .004 })!.level, scoreText({ different: .07, missing: .02 })!.level, scoreText({ different: .07, missing: .05 })!.level], ['ok', 'look', 'bad']);
  assert.match(scoreText({ different: .07, missing: .004 })!.text, /7\.0%.*0\.4%/);
  assert.match(quotaText({ used: 40, resets_at: Date.now(), week: 10, week_resets_at: Date.now(), balance: 900.4 }), /40%.*10%.*900 点/);
  assert.match(quotaText({ used: 0, resets_at: null, week: 0, week_resets_at: null, balance: null }), /^5 小时额度还没用$/);
  assert.match(quotaText(null), /还没有查到/);
});
