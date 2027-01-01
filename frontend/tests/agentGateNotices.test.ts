import assert from 'node:assert/strict';
import test from 'node:test';
import {
  GATE_NOTICES_DISMISSED_KEY,
  GATE_NOTICES_MUTED_KEY,
  dismissGateNotice,
  isGateNoticeMuted,
  isGateNoticeStorageKey,
  readDismissedGateNotices,
  setGateNoticeMuted,
  shouldAnnounceGateNotice,
  type NoticeStorage,
} from '../src/features/agent/gateNotices.ts';
import type { ReviewGate } from '../src/features/agent/types.ts';

function memoryStorage(initial: Record<string, string> = {}): NoticeStorage {
  const data = new Map(Object.entries(initial));
  return {
    getItem: key => data.get(key) ?? null,
    setItem: (key, value) => { data.set(key, value); },
    removeItem: key => { data.delete(key); },
  };
}

const makeGate = (overrides: Partial<ReviewGate> = {}): ReviewGate => ({
  gate_id: 'gate-1',
  session_id: 'session-b',
  job: 'heroine',
  step: 'review',
  question: '确认这一版吗？',
  min_picks: 0,
  max_picks: 0,
  rounds: [],
  status: 'open',
  decision: null,
  picks: [],
  note: '',
  cancel_reason: null,
  created_at: 1,
  updated_at: 1,
  submitted_at: null,
  ...overrides,
});

test('mute preference persists and removes key when re-enabled', () => {
  const storage = memoryStorage();
  assert.equal(isGateNoticeMuted(storage), false);
  setGateNoticeMuted(true, storage);
  assert.equal(storage.getItem(GATE_NOTICES_MUTED_KEY), '1');
  assert.equal(isGateNoticeMuted(storage), true);
  setGateNoticeMuted(false, storage);
  assert.equal(storage.getItem(GATE_NOTICES_MUTED_KEY), null);
  assert.equal(isGateNoticeMuted(storage), false);
  assert.equal(isGateNoticeStorageKey(GATE_NOTICES_MUTED_KEY), true);
  assert.equal(isGateNoticeStorageKey(GATE_NOTICES_DISMISSED_KEY), true);
  assert.equal(isGateNoticeStorageKey('other_key'), false);
});

test('dismissed notices persist across reloads, prune expired entries and cap count', () => {
  const storage = memoryStorage();
  const base = 1_800_000_000_000;
  const expired = base - 31 * 24 * 3600 * 1000;
  storage.setItem(GATE_NOTICES_DISMISSED_KEY, JSON.stringify({ old: expired, bad: 'nope' }));

  const after = dismissGateNotice('gate-1', storage, base);
  assert.deepEqual(after, { 'gate-1': base });
  assert.deepEqual(readDismissedGateNotices(storage, base + 1000), { 'gate-1': base });

  const many: Record<string, number> = {};
  for (let i = 0; i < 220; i += 1) many[`g-${i}`] = base + i;
  storage.setItem(GATE_NOTICES_DISMISSED_KEY, JSON.stringify(many));
  const capped = readDismissedGateNotices(storage, base + 500);
  assert.equal(Object.keys(capped).length, 200);
  assert.equal('g-219' in capped, true);
  assert.equal('g-0' in capped, false);
});

test('malformed or failing storage falls back safely', () => {
  const broken: NoticeStorage = {
    getItem: () => { throw new Error('blocked'); },
    setItem: () => { throw new Error('quota'); },
    removeItem: () => { throw new Error('blocked'); },
  };
  assert.equal(isGateNoticeMuted(broken), false);
  assert.deepEqual(readDismissedGateNotices(broken), {});
  assert.doesNotThrow(() => setGateNoticeMuted(true, broken));
  assert.deepEqual(dismissGateNotice('gate-x', broken, 1234), { 'gate-x': 1234 });

  const corrupt = memoryStorage({ [GATE_NOTICES_DISMISSED_KEY]: '{not-json' });
  assert.deepEqual(readDismissedGateNotices(corrupt), {});
});

test('shouldAnnounceGateNotice filters muted, dismissed, current, closed, unknown and already announced gates', () => {
  const gate = makeGate();
  const baseCheck = {
    currentSessionId: 'session-a',
    knownSessionIds: new Set(['session-a', 'session-b']),
    announcedIds: new Set<string>(),
    dismissedIds: {} as Record<string, number>,
    muted: false,
  };

  assert.equal(shouldAnnounceGateNotice(gate, baseCheck), true);
  assert.equal(shouldAnnounceGateNotice(gate, { ...baseCheck, muted: true }), false);
  assert.equal(shouldAnnounceGateNotice(gate, { ...baseCheck, currentSessionId: 'session-b' }), false);
  assert.equal(shouldAnnounceGateNotice(gate, { ...baseCheck, announcedIds: new Set(['gate-1']) }), false);
  assert.equal(shouldAnnounceGateNotice(gate, { ...baseCheck, dismissedIds: { 'gate-1': 100 } }), false);
  assert.equal(shouldAnnounceGateNotice(gate, { ...baseCheck, knownSessionIds: new Set(['session-a']) }), false);
  assert.equal(shouldAnnounceGateNotice(gate, { ...baseCheck, knownSessionIds: new Set() }), true);
  assert.equal(shouldAnnounceGateNotice(makeGate({ status: 'cancelled' }), baseCheck), false);
  assert.equal(shouldAnnounceGateNotice(makeGate({ status: 'submitted' }), baseCheck), false);
});
