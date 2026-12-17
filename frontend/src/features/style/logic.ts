/** 风格迁移里不依赖界面的规则：用哪张结果、过滤和排序、估时间、导出清单和 report.csv。 */
import type { Candidate, Counts, Flag, Group, PostSettings, Queue, Settings, Target } from './types';

export type ChoiceKind = 'manual' | 'picked' | 'auto' | 'none';
export interface Choice { kind: ChoiceKind; file: string | null; candidate: Candidate | null }

/** 这张目标导出时用哪张：手修版 > 人工选的 > 自动挑的。 */
export function choiceOf(target: Target): Choice {
  if (target.manual) return { kind: 'manual', file: target.manual, candidate: null };
  const find = (id: string | null) => (id ? target.candidates.find(item => item.candidate_id === id && item.status === 'done') ?? null : null);
  const picked = find(target.picked_id);
  if (picked) return { kind: 'picked', file: picked.file, candidate: picked };
  const auto = find(target.auto_id);
  if (auto) return { kind: 'auto', file: auto.file, candidate: auto };
  return { kind: 'none', file: null, candidate: null };
}

export function tally(target: Target) {
  const count = (status: Candidate['status']) => target.candidates.filter(item => item.status === status).length;
  return { queued: count('queued'), running: count('running'), done: count('done'), failed: count('failed') };
}

/** 当前结果上的问题。手修版、人工选过的不再提示（用户已经看过）；「目标太大」只是提醒，不算问题。 */
export function problemsOf(target: Target): Flag[] {
  const choice = choiceOf(target);
  if (choice.kind !== 'auto' || !choice.candidate) return [];
  return choice.candidate.flags.filter(flag => flag.code !== 'large');
}

export type TargetState = 'idle' | 'queued' | 'running' | 'failed' | 'problem' | 'auto' | 'picked' | 'manual';

export function stateOf(target: Target): TargetState {
  const choice = choiceOf(target), counts = tally(target);
  if (choice.kind === 'manual' || choice.kind === 'picked') return choice.kind;
  if (choice.kind === 'auto') return problemsOf(target).length ? 'problem' : 'auto';
  if (counts.running) return 'running';
  if (counts.queued) return 'queued';
  if (counts.failed) return 'failed';
  return 'idle';
}

export const STATE_TEXT: Record<TargetState, string> = {
  idle: '没转', queued: '排队中', running: '正在转', failed: '失败', problem: '有问题', auto: '自动挑的', picked: '已选', manual: '手修版',
};

export type Filter = 'all' | 'problems' | 'todo' | 'unpicked' | 'picked' | 'failed';

export const FILTERS: { key: Filter; label: string }[] = [
  { key: 'all', label: '全部' }, { key: 'problems', label: '有问题' }, { key: 'unpicked', label: '没选' },
  { key: 'picked', label: '已选' }, { key: 'todo', label: '没转' }, { key: 'failed', label: '失败' },
];

export function matches(target: Target, filter: Filter): boolean {
  const state = stateOf(target);
  switch (filter) {
    case 'problems': return state === 'problem';
    case 'unpicked': return state === 'auto' || state === 'problem';
    case 'picked': return state === 'picked' || state === 'manual';
    case 'todo': return state === 'idle';
    case 'failed': return state === 'failed';
    default: return true;
  }
}

export type SortMode = 'problems' | 'order';
const RANK: Record<TargetState, number> = { problem: 0, failed: 1, auto: 2, picked: 3, manual: 3, running: 4, queued: 5, idle: 6 };

/** problems：有问题的排在最前，其次失败的、自动挑的，没转的在最后；同一类按上传顺序。 */
export function sortTargets(targets: Target[], mode: SortMode): Target[] {
  if (mode === 'order') return targets;
  return targets.map((target, index) => ({ target, index, rank: RANK[stateOf(target)] }))
    .sort((a, b) => a.rank - b.rank || a.index - b.index).map(item => item.target);
}

/** 网格里现在显示的那些，审核时左右翻页也按这个顺序。 */
export function visibleTargets(targets: Target[], filter: Filter, sort: SortMode): Target[] {
  return sortTargets(targets.filter(target => matches(target, filter)), sort);
}

/** 网格缩略图：有结果用结果，否则用原图。 */
export function previewOf(target: Target): string | null {
  const choice = choiceOf(target);
  if (choice.kind === 'manual') return choice.file;
  return choice.candidate?.thumbnail ?? choice.file ?? target.thumbnail ?? target.file;
}

/** 这一批要转的图：missing 所有还没转过（也没在排队）的；failed 只失败过、还没有结果的。传了手修版的都不算。 */
export function scopeTargets(targets: Target[], scope: 'missing' | 'failed' | 'selected', selected: string[] = []): Target[] {
  if (scope === 'selected') {
    const wanted = new Set(selected);
    return targets.filter(target => wanted.has(target.target_id));
  }
  return targets.filter(target => {
    if (target.manual) return false;
    const counts = tally(target);
    if (scope === 'failed') return counts.failed > 0 && counts.done === 0 && counts.queued + counts.running === 0;
    return counts.done + counts.queued + counts.running === 0;
  });
}

/** 估计要多久：排在前面的（别人的）也要等，按同时转几张和平均每张用时算。 */
export function estimateSeconds(calls: number, queue: Queue, ahead = queue.ahead ?? 0): number {
  const parallel = Math.max(1, queue.parallel || 1);
  return Math.ceil((calls + ahead) / parallel) * Math.max(1, queue.seconds || 45) + (queue.paused ? queue.resume_in : 0);
}

export function durationText(seconds: number): string {
  if (seconds < 90) return '约 1 分钟';
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `约 ${minutes} 分钟`;
  const hours = Math.floor(minutes / 60), rest = minutes % 60;
  return rest ? `约 ${hours} 小时 ${rest} 分钟` : `约 ${hours} 小时`;
}

/** 顶栏的进度：还剩几张、大概多久。没在转时返回 null。 */
export function progressText(counts: Counts, queue: Queue): string | null {
  const left = counts.queued + counts.running;
  if (!left) return null;
  const parallel = Math.max(1, queue.parallel || 1);
  return `还剩 ${left} 张 · ${durationText(Math.ceil(left / parallel) * (queue.seconds || 45))}`;
}

export const DEFAULT_POST: PostSettings = { mode: 'compose', colors: 'examples', texture: 0, restore: true };

/** 工程的成品处理设置；旧接口没有这一项时用默认的。 */
export function postOf(settings: Settings): PostSettings {
  return { ...DEFAULT_POST, ...settings.post };
}

/** 顶栏：改了成品处理设置或样例以后，还有几张没按新的重新处理。 */
export function refiningText(counts: Counts): string | null {
  return counts.refining ? `按新设置处理中 · 还剩 ${counts.refining} 张` : null;
}

/** 这张候选里模型画的原图（没有再处理）；和成品是同一张时不算。 */
export function rawOf(candidate: Candidate | null): string | null {
  const raw = candidate?.request.raw;
  return raw && raw !== candidate?.file ? raw : null;
}

export function metricsText(candidate: Candidate): string {
  const metrics = candidate.metrics;
  if (!metrics) return '';
  const parts = [];
  if (metrics.line_shift !== null) parts.push(`偏移 ${metrics.line_shift.toFixed(1)} px`);
  parts.push(`重合 ${metrics.iou.toFixed(2)}`);
  if (metrics.line_width !== null) parts.push(`线宽 ${metrics.line_width.toFixed(1)} px`);
  return parts.join(' · ');
}

export interface ExportEntry { target: Target; name: string; file: string; kind: ChoiceKind | 'original' }

/** 导出清单：有结果的用结果；没结果的按需要放原图，否则列进 missing。 */
export function exportPlan(targets: Target[], includeOriginals: boolean) {
  const entries: ExportEntry[] = [], missing: Target[] = [];
  const counts: Record<ExportEntry['kind'], number> = { manual: 0, picked: 0, auto: 0, none: 0, original: 0 };
  for (const target of targets) {
    const choice = choiceOf(target);
    if (choice.file) entries.push({ target, name: target.name, file: choice.file, kind: choice.kind });
    else if (includeOriginals) entries.push({ target, name: target.name, file: target.file, kind: 'original' });
    else missing.push(target);
    if (choice.file) counts[choice.kind] += 1;
    else if (includeOriginals) counts.original += 1;
  }
  return { entries, missing, counts };
}

const KIND_TEXT: Record<ExportEntry['kind'] | 'missing', string> = { manual: '手修版', picked: '人工选的', auto: '自动挑的', none: '没有结果', original: '原图（没有结果）', missing: '没有结果，未导出' };

function cell(value: string | number | null | undefined): string {
  const text = value === null || value === undefined ? '' : String(value);
  return /[",\n\r]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

/** report.csv：每张用了哪个结果、各项指标和问题。带 BOM，Excel 直接打开不乱码。 */
export function reportCsv(targets: Target[], groups: Group[], includeOriginals: boolean): string {
  const groupName = new Map(groups.map(group => [group.id, group.name]));
  const header = ['文件', '用的是', '候选编号', '参考组', '重合度', '轮廓偏移(px)', '旧线保留', '切口新线', '画到外面(px²)', '线色', '线宽(px)', '按原图补的线', '问题'];
  const rows = targets.map(target => {
    const choice = choiceOf(target), metrics = choice.candidate?.metrics;
    const kind = choice.file ? choice.kind : includeOriginals ? 'original' : 'missing';
    return [
      target.name, KIND_TEXT[kind], choice.candidate?.candidate_id ?? '', groupName.get(target.group_id ?? '') ?? '',
      metrics?.iou ?? '', metrics?.line_shift ?? '', metrics?.kept ?? '', metrics?.cut_ink ?? '', metrics?.extra_area ?? '',
      metrics?.ink ?? '', metrics?.line_width ?? '', choice.candidate?.request.post_info?.restored ?? '',
      (choice.candidate?.flags ?? []).map(flag => flag.text).join('；'),
    ];
  });
  return '﻿' + [header, ...rows].map(row => row.map(cell).join(',')).join('\r\n') + '\r\n';
}

/** 拖进来的文件：有相对路径（选文件夹、拖文件夹）就用它，否则用文件名。 */
export function relativePath(file: File & { webkitRelativePath?: string }, folder = ''): string {
  const own = file.webkitRelativePath || file.name;
  return folder ? `${folder}/${own}` : own;
}

/** 上传分批：每批不超过 count 个、不超过 bytes 字节（ZIP 单独一批）。 */
export function batches<T extends { size: number; name: string }>(files: T[], count = 20, bytes = 40 * 1024 * 1024): T[][] {
  const result: T[][] = [];
  let current: T[] = [], size = 0;
  for (const file of files) {
    const zip = file.name.toLowerCase().endsWith('.zip');
    if (current.length && (zip || current.length >= count || size + file.size > bytes)) { result.push(current); current = []; size = 0; }
    current.push(file);
    size += file.size;
    if (zip) { result.push(current); current = []; size = 0; }
  }
  if (current.length) result.push(current);
  return result;
}
