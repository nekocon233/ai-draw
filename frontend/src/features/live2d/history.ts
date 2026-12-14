/** 撤销和重做。每一步存整份数据，没改的部分在新旧版本之间共用，所以不占多少内存。 */

export interface Step<T> {
  value: T;
  /** 做了什么，显示在撤销按钮的提示里。 */
  label: string;
}

export interface History<T> {
  past: Step<T>[];
  present: T;
  future: Step<T>[];
  /** 最近一步的合并标记：连续拖同一个滑块只算一步。 */
  merge: { key: string; at: number } | null;
}

export const HISTORY_LIMIT = 100;
export const MERGE_WINDOW_MS = 1200;
/** 合并标记以它开头，表示同一次拖动。 */
export const GESTURE = 'gesture:';
let gestures = 0;
/** 每次按下时取一个新的标记。 */
export const newGesture = () => `${GESTURE}${++gestures}`;

export const startHistory = <T>(present: T): History<T> => ({ past: [], present, future: [], merge: null });

export function record<T>(history: History<T>, next: T, label: string, key: string | null = null, now = Date.now()): History<T> {
  if (next === history.present) return history;
  // 一次拖动从按下到松开算一步，中途停多久都一样；滑块没有按下和松开，按间隔判断
  const merged = key !== null && history.merge?.key === key && history.past.length > 0 && (key.startsWith(GESTURE) || now - history.merge.at < MERGE_WINDOW_MS);
  return {
    past: merged ? history.past : [...history.past, { value: history.present, label }].slice(-HISTORY_LIMIT),
    present: next,
    future: [],
    merge: key === null ? null : { key, at: now },
  };
}

export function undo<T>(history: History<T>): History<T> {
  const step = history.past.at(-1);
  if (!step) return history;
  return { past: history.past.slice(0, -1), present: step.value, future: [{ value: history.present, label: step.label }, ...history.future], merge: null };
}

export function redo<T>(history: History<T>): History<T> {
  const step = history.future[0];
  if (!step) return history;
  return { past: [...history.past, { value: history.present, label: step.label }], present: step.value, future: history.future.slice(1), merge: null };
}
