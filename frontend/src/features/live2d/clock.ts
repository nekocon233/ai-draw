/** 播放头。每帧都在变，所以不放进界面状态，需要的组件自己订阅并直接改 DOM。 */
import type { Values } from './types';

export interface Tick {
  time: number;
  /** 这一刻各通道的数值，已经包含临时顶替的。 */
  values: Values;
}

let current: Tick = { time: 0, values: {} };
const listeners = new Set<(tick: Tick) => void>();

export const clock = {
  get: () => current,
  set(tick: Tick) {
    current = tick;
    listeners.forEach(listener => listener(tick));
  },
  subscribe(listener: (tick: Tick) => void) {
    listeners.add(listener);
    listener(current);
    return () => { listeners.delete(listener); };
  },
};
