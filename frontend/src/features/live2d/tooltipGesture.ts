const HOLD_MS = 500;
const MOVE_LIMIT = 10;

type Press = Pick<PointerEvent, 'pointerType' | 'pointerId' | 'isPrimary' | 'clientX' | 'clientY'>;

/** 轻点交给按钮原有的 click。只有长按或手势取消时才拦截后续的触屏点击。 */
export function createTooltipGesture(setOpen: (open: boolean) => void, host: EventTarget = window) {
  let timer: ReturnType<typeof setTimeout> | undefined;
  let tracking: AbortController | undefined;
  let suppressClick = false;

  function dispose() {
    clearTimeout(timer);
    tracking?.abort();
    tracking = undefined;
  }
  function close() {
    dispose();
    setOpen(false);
  }
  function cancel() {
    suppressClick = true;
    close();
  }
  function down({ pointerType, pointerId, isPrimary, clientX, clientY }: Press) {
    suppressClick = false;
    if (pointerType !== 'touch') return;
    close();
    if (!isPrimary) return cancel();

    // 手指可能已经滑出了按钮。只在按住期间监听窗口，第二指落在别处也要取消。
    tracking = new AbortController();
    const options = { capture: true, signal: tracking.signal };
    host.addEventListener('pointerdown', cancel, options);
    host.addEventListener('blur', cancel, { signal: tracking.signal });
    host.addEventListener('pointercancel', cancel, options);
    host.addEventListener('pointermove', event => {
      const move = event as PointerEvent;
      if (move.pointerId === pointerId && Math.hypot(move.clientX - clientX, move.clientY - clientY) > MOVE_LIMIT) cancel();
    }, options);
    host.addEventListener('pointerup', event => {
      if ((event as PointerEvent).pointerId === pointerId) close();
    }, options);
    timer = setTimeout(() => {
      suppressClick = true;
      setOpen(true);
    }, HOLD_MS);
  }

  return {
    down, dispose,
    enter(pointerType: string, delay: number) {
      if (pointerType === 'touch' || tracking) return;
      clearTimeout(timer);
      timer = setTimeout(() => setOpen(true), delay * 1000);
    },
    leave() { if (!tracking) close(); },
    blockContextMenu: () => Boolean(tracking) || suppressClick,
    // 键盘和辅助技术触发的 click 没有点击次数。新的指针按下会重新开始判断。
    blockClick: (detail: number) => suppressClick && detail > 0,
  };
}
