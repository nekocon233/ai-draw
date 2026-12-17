import assert from 'node:assert/strict';
import test from 'node:test';
import { readStyleLink, styleLink } from '../src/features/style/deepLink.ts';
import {
  batches, choiceOf, durationText, estimateSeconds, exportPlan, matches, postOf, problemsOf, progressText, rawOf, refiningText, relativePath, reportCsv,
  scopeTargets, sortTargets, stateOf,
} from '../src/features/style/logic.ts';
import type { Candidate, Group, Queue, Target } from '../src/features/style/types.ts';

const candidate = (id: string, change: Partial<Candidate> = {}): Candidate => ({
  candidate_id: id, status: 'done', file: `cands/${id}.png`, thumbnail: null,
  metrics: { iou: 0.98, line_shift: 0.8, kept: 0.97, shift: [0, 0], ink: '#6d120e', line_width: 5.2, cut_ink: 0, extra_area: 0, area: 1000, ink_to_new: 4, ink_to_old: 50, examples_gap: 48 },
  flags: [], request: {}, error: null, retry_at: null, created_at: null, finished_at: null, ...change,
});
const target = (name: string, change: Partial<Target> = {}): Target => ({
  target_id: `stt_${name}`, name, file: `targets/${name}`, thumbnail: null, lines: null, width: 100, height: 80, has_alpha: true,
  group_id: 'stg_1', picked_id: null, auto_id: null, manual: null, position: 0, scale: 1.25, candidates: [], ...change,
});
const queue: Queue = { parallel: 2, seconds: 45, paused: false, reason: '', resume_in: 0, ahead: 0 };

test('链接里的工程编号只认格式对的', () => {
  assert.deepEqual(readStyleLink('https://a.cn/?style=stp_0123456789abcdef01234567'), { open: true, projectId: 'stp_0123456789abcdef01234567' });
  assert.deepEqual(readStyleLink('https://a.cn/?style='), { open: true, projectId: null });
  assert.deepEqual(readStyleLink('https://a.cn/?style=../x'), { open: true, projectId: null });
  assert.deepEqual(readStyleLink('https://a.cn/?session=1'), { open: false, projectId: null });
  assert.equal(styleLink('https://a.cn/?session=1', 'stp_x', true), '/?session=1&style=stp_x');
  assert.equal(styleLink('https://a.cn/?session=1&style=stp_x#k', null, false), '/?session=1#k');
});

test('导出用的结果：手修版优先，其次人工选的，最后自动挑的', () => {
  const both = target('a.png', { candidates: [candidate('c1'), candidate('c2')], auto_id: 'c1', picked_id: 'c2' });
  assert.equal(choiceOf(both).file, 'cands/c2.png');
  assert.equal(choiceOf({ ...both, picked_id: null }).kind, 'auto');
  assert.equal(choiceOf({ ...both, manual: 'manual/a.png' }).kind, 'manual');
  assert.equal(choiceOf({ ...both, picked_id: 'gone', auto_id: null }).kind, 'none');
  const failedPick = target('b.png', { candidates: [candidate('c1', { status: 'failed', file: null })], picked_id: 'c1' });
  assert.equal(choiceOf(failedPick).kind, 'none');
});

test('状态、问题和过滤', () => {
  const problem = target('p.png', { candidates: [candidate('c1', { flags: [{ code: 'cut', text: '切口补了线' }, { code: 'large', text: '目标太大' }] })], auto_id: 'c1' });
  assert.deepEqual(problemsOf(problem).map(flag => flag.code), ['cut']);
  assert.equal(stateOf(problem), 'problem');
  assert.equal(stateOf({ ...problem, picked_id: 'c1' }), 'picked');  // 人工选过就不再算问题
  const onlyLarge = target('l.png', { candidates: [candidate('c1', { flags: [{ code: 'large', text: '目标太大' }] })], auto_id: 'c1' });
  assert.equal(stateOf(onlyLarge), 'auto');
  const running = target('r.png', { candidates: [candidate('c1', { status: 'failed', file: null }), candidate('c2', { status: 'running', file: null })] });
  assert.equal(stateOf(running), 'running');
  assert.equal(stateOf(target('f.png', { candidates: [candidate('c1', { status: 'failed', file: null })] })), 'failed');
  assert.equal(stateOf(target('i.png')), 'idle');
  assert.ok(matches(problem, 'problems') && matches(problem, 'unpicked') && !matches(problem, 'picked'));
  assert.ok(matches(target('i.png'), 'todo'));
});

test('问题优先的排序，同一类保持上传顺序', () => {
  const idle = target('1.png');
  const ok = target('2.png', { candidates: [candidate('c')], auto_id: 'c' });
  const bad = target('3.png', { candidates: [candidate('c', { flags: [{ code: 'shifted', text: '偏了' }] })], auto_id: 'c' });
  const failed = target('4.png', { candidates: [candidate('c', { status: 'failed', file: null })] });
  const ok2 = target('5.png', { candidates: [candidate('c')], auto_id: 'c' });
  assert.deepEqual(sortTargets([idle, ok, bad, failed, ok2], 'problems').map(item => item.name), ['3.png', '4.png', '2.png', '5.png', '1.png']);
  assert.deepEqual(sortTargets([idle, ok], 'order').map(item => item.name), ['1.png', '2.png']);
});

test('开跑的范围', () => {
  const idle = target('1.png');
  const queued = target('2.png', { candidates: [candidate('c', { status: 'queued', file: null })] });
  const failed = target('3.png', { candidates: [candidate('c', { status: 'failed', file: null })] });
  const done = target('4.png', { candidates: [candidate('c')] });
  const fixed = target('5.png', { manual: 'manual/5.png' });
  const fixedAfterFailing = target('6.png', { manual: 'manual/6.png', candidates: [candidate('c', { status: 'failed', file: null })] });
  const all = [idle, queued, failed, done, fixed, fixedAfterFailing];
  assert.deepEqual(scopeTargets(all, 'missing').map(item => item.name), ['1.png', '3.png']);
  assert.deepEqual(scopeTargets(all, 'failed').map(item => item.name), ['3.png']);
  assert.deepEqual(scopeTargets(all, 'selected', ['stt_4.png']).map(item => item.name), ['4.png']);
});

test('估时间：按同时几张和别人排在前面的算', () => {
  assert.equal(estimateSeconds(4, queue), 90);
  assert.equal(estimateSeconds(4, { ...queue, ahead: 2 }), 135);
  assert.equal(estimateSeconds(1, { ...queue, paused: true, resume_in: 60 }), 105);
  assert.equal(durationText(40), '约 1 分钟');
  assert.equal(durationText(600), '约 10 分钟');
  assert.equal(durationText(3 * 3600 + 20 * 60), '约 3 小时 20 分钟');
  assert.equal(progressText({ queued: 3, running: 1, done: 0, failed: 0, targets: 2, converted: 0 }, queue), '还剩 4 张 · 约 2 分钟');
  assert.equal(progressText({ queued: 0, running: 0, done: 4, failed: 0, targets: 2, converted: 2 }, queue), null);
});

test('导出清单和 report.csv', () => {
  const picked = target('角色/a.png', {
    candidates: [candidate('c1'), candidate('c2', { flags: [{ code: 'cut', text: '切口补了线' }], request: { post_info: { mode: 'compose', restored: 0.031 } } })],
    picked_id: 'c2', auto_id: 'c1',
  });
  const manual = target('角色/b.png', { manual: 'manual/b.png' });
  const empty = target('道具/"桌子",大.png');
  const plain = exportPlan([picked, manual, empty], false);
  assert.deepEqual(plain.entries.map(entry => [entry.name, entry.file, entry.kind]), [['角色/a.png', 'cands/c2.png', 'picked'], ['角色/b.png', 'manual/b.png', 'manual']]);
  assert.deepEqual(plain.missing.map(item => item.name), ['道具/"桌子",大.png']);
  const withOriginals = exportPlan([picked, manual, empty], true);
  assert.equal(withOriginals.entries[2].kind, 'original');
  assert.equal(withOriginals.counts.original, 1);
  const groups: Group[] = [{ id: 'stg_1', name: '角色', notes: '', examples: [], scale: 1.25, usable: 1 }];
  const csv = reportCsv([picked, manual, empty], groups, false);
  assert.ok(csv.startsWith('﻿文件,用的是,'));
  const lines = csv.trim().split('\r\n');
  assert.equal(lines.length, 4);
  assert.ok(lines[1].startsWith('角色/a.png,人工选的,c2,角色,0.98,0.8,'));
  assert.ok(lines[1].endsWith(',0.031,切口补了线'));
  assert.ok(lines[3].startsWith('"道具/""桌子"",大.png",没有结果，未导出'));
});

test('上传分批，ZIP 单独一批', () => {
  const file = (name: string, size = 1) => ({ name, size });
  const files = [file('a.png'), file('b.png'), file('pack.zip'), file('c.png'), file('d.png', 50), file('e.png')];
  assert.deepEqual(batches(files, 2, 40).map(batch => batch.map(item => item.name)), [['a.png', 'b.png'], ['pack.zip'], ['c.png'], ['d.png'], ['e.png']]);
  assert.equal(relativePath({ name: 'a.png', webkitRelativePath: 'x/a.png' } as File & { webkitRelativePath: string }), 'x/a.png');
  assert.equal(relativePath({ name: 'a.png', webkitRelativePath: '' } as File & { webkitRelativePath: string }, '角色'), '角色/a.png');
});

test('成品处理：默认设置、模型原图和重新处理的进度', () => {
  assert.deepEqual(postOf({ count: 2, scale: null }), { mode: 'compose', colors: 'examples', texture: 0, restore: true });
  assert.equal(postOf({ count: 2, scale: null, post: { mode: 'raw', colors: 'original', texture: 0.5, restore: false } }).mode, 'raw');
  assert.equal(rawOf(candidate('c1', { request: { raw: 'cands/c1_raw.png' } })), 'cands/c1_raw.png');
  assert.equal(rawOf(candidate('c1', { request: { raw: 'cands/c1.png' } })), null);  // 和成品是同一张
  assert.equal(rawOf(candidate('c1')), null);
  assert.equal(rawOf(null), null);
  const counts = { queued: 0, running: 0, done: 4, failed: 0, targets: 2, converted: 2 };
  assert.equal(refiningText({ ...counts, refining: 3 }), '按新设置处理中 · 还剩 3 张');
  assert.equal(refiningText(counts), null);
});
