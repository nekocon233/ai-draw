import { useEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from 'react';
import Tooltip from './StudioTooltip';
import { changeKeys, deleteKey, dragKey } from './actions';
import { clock } from './clock';
import { newGesture } from './history';
import { currentAction, useStudio } from './store';
import { durationOf, easeOf, isRows, keyedChannels, keyFrames, moveColumn, removeColumn } from './timeline';
import type { Action, Character } from './types';

const PAD = 10;  // 和时间轴一样，打开总表时时间轴左边让出同样宽的一列，两边逐帧对齐
type Picked = { channel: string | null; frame: number };

/**
 * 关键帧总表：每个有关键帧的通道一行，最上面一行是所有通道合在一起。
 * 点关键帧跳到那一帧并选中这个参数；拖动挪关键帧，拖最上面一行时同一帧的一起挪；选中后按 Delete 删掉。
 */
export default function DopeSheet({ action, character }: { action: Action; character: Character }) {
  const track = useRef<HTMLDivElement>(null), head = useRef<HTMLDivElement>(null), box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0), [picked, setPicked] = useState<Picked | null>(null);
  const field = useStudio(state => state.field), setField = useStudio(state => state.setField), setPlaying = useStudio(state => state.setPlaying);
  const names = keyedChannels(action), waves = Object.keys(action.channels).filter(name => !isRows(action.channels[name]));
  const inner = Math.max(1, width - PAD * 2), at = (frame: number) => PAD + frame / action.frames * inner, duration = durationOf(action);
  const label = (name: string) => character.controls[name]?.label ?? name;

  useEffect(() => {
    if (!track.current) return;
    const observer = new ResizeObserver(([entry]) => setWidth(Math.round(entry.contentRect.width)));
    observer.observe(track.current);
    return () => observer.disconnect();
  }, []);
  useEffect(() => clock.subscribe(({ time }) => {
    const left = track.current?.offsetLeft ?? 0;
    if (head.current) head.current.style.transform = `translateX(${left + PAD + Math.min(1, time / duration) * inner}px)`;
  }), [duration, inner]);

  const seek = (frame: number) => { setPlaying(false); clock.set({ ...clock.get(), time: Math.min(duration, Math.max(0, frame / action.fps)) }); };
  const choose = (choice: Picked) => {
    setPicked(choice);
    if (choice.channel) setField([choice.channel, field?.[0] === choice.channel ? field[1] : 0]);
    seek(choice.frame);
    box.current?.focus({ preventScroll: true });
  };
  /** 拖一个关键帧（channel 为空时是一整列）。挪动时不会越过前后的关键帧，所以按它在通道里的位置找回新的帧号。 */
  const drag = (event: PointerEvent<HTMLElement>, channel: string | null, frame: number) => {
    if (event.button !== 0) return;
    event.stopPropagation();
    const target = event.currentTarget, rect = track.current!.getBoundingClientRect(), from = event.clientX, gesture = newGesture();
    const reference = channel ?? names.find(name => (action.channels[name] as number[][]).some(row => row[0] === frame));
    const index = reference ? (action.channels[reference] as number[][]).findIndex(row => row[0] === frame) : -1;
    const now = () => { const rows = reference ? currentAction()?.channels[reference] : undefined; return isRows(rows) ? rows[index]?.[0] ?? frame : frame; };
    let moved = false;
    target.setPointerCapture(event.pointerId);
    target.onpointermove = move => {
      if (!moved && Math.abs(move.clientX - from) < 3) return;
      moved = true;
      const goal = (move.clientX - rect.left - PAD) / inner * action.frames, before = now();
      if (channel) dragKey(channel, before, goal, gesture);
      else changeKeys('移动一列关键帧', item => moveColumn(item, before, goal), gesture);
      seek(now());
    };
    target.onpointerup = target.onpointercancel = () => {
      target.onpointermove = target.onpointerup = target.onpointercancel = null;
      choose({ channel, frame: now() });
    };
  };
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (!picked || (event.key !== 'Delete' && event.key !== 'Backspace')) return;
    event.preventDefault();
    event.stopPropagation();
    if (picked.channel) deleteKey(picked.channel, picked.frame);
    else changeKeys('删除一列关键帧', item => removeColumn(item, picked.frame));
    setPicked(null);
  };
  const scrub = (event: PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    const rect = event.currentTarget.getBoundingClientRect();
    seek((event.clientX - rect.left - PAD) / inner * action.frames);
  };
  // 按序号作 key：拖动时帧号在变，换成新元素的话指针就跟丢了。关键帧不会越过前后的，序号不变
  const diamond = (channel: string | null, frame: number, index: number) => {
    const ease = channel ? easeOf(action, channel, frame) : null, fixed = frame === 0 || frame === action.frames;
    const chosen = picked?.channel === channel && picked?.frame === frame;
    return (
      <i
        key={index} className={`l2d-dope-key${ease ? ' is-eased' : ''}${chosen ? ' is-picked' : ''}${fixed ? ' is-fixed' : ''}`} style={{ left: at(frame) }}
        title={`${(frame / action.fps).toFixed(2)} 秒${ease ? `，${{ in: '缓入', out: '缓出', both: '两头都缓' }[ease]}` : ''}`}
        onPointerDown={event => drag(event, channel, frame)}
      />
    );
  };

  return (
    <div ref={box} className="l2d-dope" tabIndex={-1} onKeyDown={onKeyDown} aria-label="关键帧总表">
      <div className="l2d-dope-row is-all">
        <span className="l2d-dope-name">全部（{names.length} 个参数）</span>
        <div ref={track} className="l2d-dope-track" onPointerDown={scrub}>{keyFrames(action).map((frame, index) => diamond(null, frame, index))}</div>
      </div>
      <div className="l2d-dope-body">
        {names.map(name => (
          <div key={name} className={`l2d-dope-row${field?.[0] === name ? ' is-current' : ''}`}>
            <Tooltip title={label(name)}><button type="button" className="l2d-dope-name" onClick={() => setField([name, 0])}>{label(name)}</button></Tooltip>
            <div className="l2d-dope-track" onPointerDown={scrub}>{(action.channels[name] as number[][]).map((row, index) => diamond(name, row[0], index))}</div>
          </div>
        ))}
        {waves.map(name => (
          <div key={name} className="l2d-dope-row is-wave">
            <Tooltip title={label(name)}><button type="button" className="l2d-dope-name" onClick={() => setField([name, 0])}>{label(name)}</button></Tooltip>
            <div className="l2d-dope-track" onPointerDown={scrub}><span>循环的波形，加关键帧后转成关键帧</span></div>
          </div>
        ))}
        {!names.length && !waves.length && <p className="l2d-empty">这个动作还没有关键帧。拖滑块调姿势，按 K 或“添加关键帧”。</p>}
      </div>
      <div ref={head} className="l2d-dope-head" aria-hidden="true" />
    </div>
  );
}
