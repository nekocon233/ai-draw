import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent } from 'react';
import { Select } from 'antd';
import { CaretRightFilled, FlagOutlined, PauseOutlined, RetweetOutlined, RobotOutlined, StepBackwardOutlined, StepForwardOutlined, TableOutlined } from '@ant-design/icons';
import Tooltip from './StudioTooltip';
import ActionMenu from './ActionMenu';
import { changeKeys, dragKey } from './actions';
import { clock } from './clock';
import { useJobs } from './create/jobStore';
import { actionOpen, actionStatusText } from './create/plan';
import { fieldModel, findAction, panelModels } from './document';
import DopeSheet from './DopeSheet';
import { MeshPlayer } from './engine';
import EventDialog from './EventDialog';
import { newGesture } from './history';
import { currentAction, useDocument, useStudio } from './store';
import { durationOf, easeOf, formatSeconds, frameAt, isRows, keyFrames, neighbourKey, rulerStep, updateEvent } from './timeline';
import type { FieldRef } from './types';

const SPEEDS = [.25, .5, 1, 1.5, 2].map(value => ({ value, label: `${value}×` }));
const PAD = 10;

/** 读一次当前主题的颜色，画布里不能直接用 CSS 变量。 */
const tone = (element: Element, name: string) => getComputedStyle(element).getPropertyValue(name).trim();

export default function TimelineBar() {
  const studio = useDocument();
  const picked = useStudio(state => state.field), playing = useStudio(state => state.playing), speed = useStudio(state => state.speed), loop = useStudio(state => state.loop);
  const { setPlaying, setSpeed, setLoop, setActive } = useStudio.getState();
  const track = useRef<HTMLDivElement>(null), curve = useRef<HTMLCanvasElement>(null), head = useRef<HTMLDivElement>(null), readout = useRef<HTMLSpanElement>(null);
  const [width, setWidth] = useState(0), [sheet, setSheet] = useState(false);
  // 给这个工程加动作、还没做完或等你看的 AI 任务，最近的一个
  const pending = useJobs(state => state.actions.find(actionOpen));
  const [eventDialog, setEventDialog] = useState<{ frame: number; index?: number; name?: string } | null>(null);
  const action = studio ? findAction(studio.actions, studio.active) : null, character = studio?.character;
  const duration = action ? durationOf(action) : 1;
  // 没点过滑块时，先显示姿势里第一个有动作的参数
  const field = useMemo<FieldRef | null>(() => {
    if (picked || !character || !action) return picked;
    const first = panelModels(character).flatMap(panel => panel.fields).find(item => item.channel in action.channels);
    return first ? [first.channel, first.index] : null;
  }, [picked, character, action]);
  const model = field && character ? fieldModel(character, field) : null;
  const channel = field && action ? action.channels[field[0]] : undefined;
  const marks = useMemo(() => isRows(channel) ? channel.map(row => row[0]) : [], [channel]);
  const inner = Math.max(1, width - PAD * 2), at = (frame: number) => PAD + frame / (action?.frames || 1) * inner;

  useEffect(() => {
    if (!track.current) return;
    const observer = new ResizeObserver(([entry]) => setWidth(Math.round(entry.contentRect.width)));
    observer.observe(track.current);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const canvas = curve.current, context = canvas?.getContext('2d');
    if (!canvas || !context || !action || !width) return;
    const draw = () => {
      const dpr = window.devicePixelRatio || 1, height = canvas.clientHeight;
      canvas.width = width * dpr; canvas.height = height * dpr;
      context.scale(dpr, dpr);
      if (!model || !field) return;
      const span = model.max - model.min || 1, y = (value: number) => height - 8 - (Math.min(model.max, Math.max(model.min, value)) - model.min) / span * (height - 16);
      const points = Array.from({ length: Math.ceil(inner / 2) + 1 }, (_, i) => {
        const x = Math.min(inner, i * 2), frame = x / inner * action.frames;
        const ease = action.ease?.[field[0]] ? { [field[0]]: action.ease[field[0]] } : undefined;
        const value = channel === undefined ? 0 : MeshPlayer.evaluate({ frames: action.frames, channels: { [field[0]]: channel }, ease }, Math.min(frame, action.frames - 1e-4))[field[0]][field[1]] ?? 0;
        return [PAD + x, y(value)];
      });
      const accent = tone(canvas, '--l2d-accent');
      context.beginPath();
      points.forEach(([x, top], index) => index ? context.lineTo(x, top) : context.moveTo(x, top));
      context.strokeStyle = accent; context.lineWidth = 1.5; context.lineJoin = 'round'; context.stroke();
      context.lineTo(PAD + inner, height); context.lineTo(PAD, height); context.closePath();
      context.globalAlpha = .1; context.fillStyle = accent; context.fill(); context.globalAlpha = 1;
    };
    draw();
    const theme = new MutationObserver(draw);
    theme.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    return () => theme.disconnect();
  }, [action, channel, field, inner, model, width]);

  useEffect(() => clock.subscribe(({ time }) => {
    if (head.current) head.current.style.transform = `translateX(${PAD + Math.min(1, time / duration) * inner}px)`;
    if (readout.current) readout.current.textContent = formatSeconds(time);
    track.current?.setAttribute('aria-valuenow', time.toFixed(2));
  }), [duration, inner]);

  if (!studio || !action) return null;
  const seek = (time: number) => { setPlaying(false); clock.set({ ...clock.get(), time: Math.min(duration, Math.max(0, time)) }); };
  const scrub = (event: PointerEvent<HTMLDivElement>) => {
    const rect = event.currentTarget.getBoundingClientRect();
    seek((event.clientX - rect.left - PAD) / inner * duration);
  };
  /** 拖动关键帧。挪动时它不会越过前后两个，所以一直是第 index 个。 */
  const dragMark = (event: PointerEvent<HTMLElement>, index: number) => {
    if (!field || event.button !== 0) return;
    event.stopPropagation();
    const target = event.currentTarget, rect = track.current!.getBoundingClientRect(), from = event.clientX;
    const rowsNow = () => { const rows = currentAction()?.channels[field[0]]; return isRows(rows) ? rows : []; };
    const gesture = newGesture();
    let moved = false;
    target.setPointerCapture(event.pointerId);
    target.onpointermove = move => {
      if (!moved && Math.abs(move.clientX - from) < 3) return;
      moved = true;
      const frame = rowsNow()[index]?.[0];
      if (frame === undefined) return;
      dragKey(field[0], frame, (move.clientX - rect.left - PAD) / inner * action.frames, gesture);
      seek((rowsNow()[index]?.[0] ?? frame) / action.fps);
    };
    target.onpointerup = target.onpointercancel = () => {
      target.onpointermove = target.onpointerup = target.onpointercancel = null;
      if (!moved) seek((rowsNow()[index]?.[0] ?? 0) / action.fps);
    };
  };
  /** 拖动事件旗子；只点一下就跳到那一帧，双击改名或删除。 */
  const dragEvent = (event: PointerEvent<HTMLElement>, index: number) => {
    if (event.button !== 0) return;
    event.stopPropagation();
    const target = event.currentTarget, rect = track.current!.getBoundingClientRect(), from = event.clientX, gesture = newGesture();
    let moved = false;
    target.setPointerCapture(event.pointerId);
    target.onpointermove = move => {
      if (!moved && Math.abs(move.clientX - from) < 3) return;
      moved = true;
      const frame = Math.round((move.clientX - rect.left - PAD) / inner * action.frames);
      changeKeys('移动事件', item => updateEvent(item, index, { frame }), gesture);
      seek(Math.min(action.frames, Math.max(0, frame)) / action.fps);
    };
    target.onpointerup = target.onpointercancel = () => {
      target.onpointermove = target.onpointerup = target.onpointercancel = null;
      if (!moved) seek((currentAction()?.events?.[index]?.[0] ?? 0) / action.fps);
    };
  };
  const jump = (direction: 1 | -1) => {
    const target = neighbourKey(marks.length ? marks : keyFrames(action), frameAt(action, clock.get().time), direction);
    if (target !== null) seek(target / action.fps);
  };
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const step = { ArrowLeft: -1, ArrowRight: 1, PageUp: -action.fps, PageDown: action.fps }[event.key];
    if (step !== undefined) { event.preventDefault(); event.stopPropagation(); seek((Math.round(frameAt(action, clock.get().time)) + step) / action.fps); }
    if (event.key === 'Home' || event.key === 'End') { event.preventDefault(); seek(event.key === 'Home' ? 0 : duration); }
  };
  const step = rulerStep(duration, inner), ticks = Array.from({ length: Math.floor(duration / step + 1e-6) + 1 }, (_, index) => index * step);

  return (
    <section className={`l2d-timeline${sheet ? ' has-sheet' : ''}`} aria-label="时间轴">
      <div className="l2d-transport">
        <div className="l2d-transport-group">
          <Tooltip title="上一个关键帧"><button type="button" className="l2d-icon-button" aria-label="上一个关键帧" onClick={() => jump(-1)}><StepBackwardOutlined /></button></Tooltip>
          <Tooltip title={playing ? '暂停（空格）' : '播放（空格）'}>
            <button type="button" className="l2d-play" aria-label={playing ? '暂停' : '播放'} onClick={() => setPlaying(!playing)}>{playing ? <PauseOutlined /> : <CaretRightFilled />}</button>
          </Tooltip>
          <Tooltip title="下一个关键帧"><button type="button" className="l2d-icon-button" aria-label="下一个关键帧" onClick={() => jump(1)}><StepForwardOutlined /></button></Tooltip>
          <span className="l2d-time"><span ref={readout}>00.00</span> / {formatSeconds(duration)}</span>
        </div>
        {pending
          ? <Tooltip title="打开这个 AI 任务">
              <button type="button" className={`l2d-ai-chip${pending.status === 'review' ? ' is-waiting' : ''}`} onClick={() => useJobs.getState().viewAction(pending.job_id)}><RobotOutlined aria-hidden="true" /><strong>{pending.name}</strong><span>{actionStatusText(pending)}</span></button>
            </Tooltip>
          : <span className="l2d-curve-name" title={model?.title}>{model?.title ?? '这个动作还没有关键帧'}</span>}
        <div className="l2d-transport-group">
          <Select size="small" className="l2d-action-select" aria-label="动作" value={action.id} popupMatchSelectWidth={false} onChange={setActive} options={studio.actions.map(item => ({ value: item.id, label: item.label }))} />
          <ActionMenu action={action} count={studio.actions.length} />
          <Tooltip title="在播放头处加事件（游戏里的命中、脚步声）"><button type="button" className="l2d-icon-button" aria-label="加事件" onClick={() => setEventDialog({ frame: Math.round(frameAt(action, clock.get().time)) })}><FlagOutlined /></button></Tooltip>
          <Tooltip title="关键帧总表"><button type="button" className="l2d-icon-button" aria-label="关键帧总表" aria-pressed={sheet} onClick={() => setSheet(!sheet)}><TableOutlined /></button></Tooltip>
          <Select size="small" className="l2d-speed-select" aria-label="播放速度" value={speed} onChange={setSpeed} options={SPEEDS} />
          <Tooltip title="循环播放"><button type="button" className="l2d-icon-button" aria-label="循环播放" aria-pressed={loop} onClick={() => setLoop(!loop)}><RetweetOutlined /></button></Tooltip>
        </div>
      </div>
      <div
        ref={track} className="l2d-track" role="slider" tabIndex={0} aria-label="播放位置" aria-valuemin={0} aria-valuemax={Number(duration.toFixed(2))}
        onPointerDown={event => { if (event.button !== 0) return; event.currentTarget.setPointerCapture(event.pointerId); scrub(event); }}
        onPointerMove={event => { if (event.currentTarget.hasPointerCapture(event.pointerId)) scrub(event); }}
        onKeyDown={onKeyDown}
      >
        {action.events?.length ? (
          <div className="l2d-events" aria-label="动作事件">
            {action.events.map(([frame, name], index) => (
              <button
                key={`${index}-${name}`} type="button" className="l2d-event" style={{ left: at(frame) }} title={`${name}：${(frame / action.fps).toFixed(2)} 秒。拖动挪位置，双击改名或删除`}
                onPointerDown={event => dragEvent(event, index)} onDoubleClick={() => setEventDialog({ frame, index, name })}
              ><FlagOutlined aria-hidden="true" /><span>{name}</span></button>
            ))}
          </div>
        ) : null}
        <div className="l2d-curve">
          <canvas ref={curve} aria-hidden="true" />
          {marks.map((frame, index) => <i key={index} className={`l2d-mark ${index === 0 || frame === action.frames ? 'is-fixed' : ''} ${field && easeOf(action, field[0], frame) ? 'is-eased' : ''}`} style={{ left: at(frame) }} onPointerDown={event => dragMark(event, index)} />)}
        </div>
        <div className="l2d-ruler" aria-hidden="true">
          {ticks.map(time => <span key={time} style={{ left: at(time * action.fps) }}>{Number(time.toFixed(2))}s</span>)}
        </div>
        <div ref={head} className="l2d-playhead" aria-hidden="true" />
      </div>
      {sheet && character && <DopeSheet action={action} character={character} />}
      {eventDialog && <EventDialog {...eventDialog} fps={action.fps} onClose={() => setEventDialog(null)} />}
    </section>
  );
}
