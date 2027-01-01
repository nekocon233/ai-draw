import type { ReviewGate } from './types.ts';

export const GATE_NOTICES_MUTED_KEY = 'agent_gate_notices_muted';
export const GATE_NOTICES_DISMISSED_KEY = 'agent_gate_notices_dismissed';

const DISMISSED_TTL_MS = 30 * 24 * 3600 * 1000;
const DISMISSED_MAX_ENTRIES = 200;

export interface NoticeStorage {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

function defaultStorage(): NoticeStorage | null {
  try {
    return typeof globalThis.localStorage !== 'undefined' ? globalThis.localStorage : null;
  } catch {
    return null;
  }
}

export function isGateNoticeStorageKey(key: string): boolean {
  return key === GATE_NOTICES_MUTED_KEY || key === GATE_NOTICES_DISMISSED_KEY;
}

export function isGateNoticeMuted(storage: NoticeStorage | null = defaultStorage()): boolean {
  if (!storage) return false;
  try {
    return storage.getItem(GATE_NOTICES_MUTED_KEY) === '1';
  } catch {
    return false;
  }
}

export function setGateNoticeMuted(muted: boolean, storage: NoticeStorage | null = defaultStorage()): void {
  if (!storage) return;
  try {
    if (muted) storage.setItem(GATE_NOTICES_MUTED_KEY, '1');
    else storage.removeItem(GATE_NOTICES_MUTED_KEY);
  } catch {
    // 浏览器禁用或存储满时静默降级为内存状态
  }
}

function pruneDismissed(raw: Record<string, unknown>, now: number): Record<string, number> {
  const cutoff = now - DISMISSED_TTL_MS;
  const entries = Object.entries(raw)
    .filter((entry): entry is [string, number] => typeof entry[1] === 'number' && Number.isFinite(entry[1]) && entry[1] >= cutoff)
    .sort((a, b) => b[1] - a[1])
    .slice(0, DISMISSED_MAX_ENTRIES);
  return Object.fromEntries(entries);
}

export function readDismissedGateNotices(
  storage: NoticeStorage | null = defaultStorage(),
  now: number = Date.now(),
): Record<string, number> {
  if (!storage) return {};
  try {
    const raw = storage.getItem(GATE_NOTICES_DISMISSED_KEY);
    if (!raw) return {};
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {};
    return pruneDismissed(parsed as Record<string, unknown>, now);
  } catch {
    return {};
  }
}

export function dismissGateNotice(
  gateId: string,
  storage: NoticeStorage | null = defaultStorage(),
  now: number = Date.now(),
): Record<string, number> {
  const next = pruneDismissed({ ...readDismissedGateNotices(storage, now), [gateId]: now }, now);
  if (storage) {
    try {
      storage.setItem(GATE_NOTICES_DISMISSED_KEY, JSON.stringify(next));
    } catch {
      // 存储不可用时至少更新当前会话内存
    }
  }
  return next;
}

export interface GateNoticeCheck {
  currentSessionId: string | null;
  knownSessionIds: ReadonlySet<string>;
  announcedIds: ReadonlySet<string>;
  dismissedIds: Readonly<Record<string, number>>;
  muted: boolean;
}

/** 只有打开中、未被全局静音、不在当前会话、且未曾提示/关闭过的跨会话关卡才弹通知。 */
export function shouldAnnounceGateNotice(gate: ReviewGate, check: GateNoticeCheck): boolean {
  if (gate.status !== 'open' || check.muted) return false;
  if (gate.session_id === check.currentSessionId) return false;
  if (check.knownSessionIds.size > 0 && !check.knownSessionIds.has(gate.session_id)) return false;
  if (check.announcedIds.has(gate.gate_id)) return false;
  if (Object.prototype.hasOwnProperty.call(check.dismissedIds, gate.gate_id)) return false;
  return true;
}
