import { useId, useRef, useState, type ReactNode } from 'react';
import { App, Switch } from 'antd';
import { DownloadOutlined, DownOutlined, EditOutlined, HighlightOutlined, LoadingOutlined, UploadOutlined, UpOutlined } from '@ant-design/icons';
import Tooltip from './StudioTooltip';
import { useJobs } from './create/jobStore';
import { working } from './create/plan';
import { findPart, fixed, groupOf } from './document';
import { adjustOf, clampChain, movePartLayer, pivotOf, renamePart, restorePart, sane, setPartAdjust, setPartAlpha, setPartFields, setPartsHidden, transformParts, updateChain } from './edits';
import { UndoIcon } from './icons';
import RedrawDialog from './RedrawDialog';
import { loadOriginal, useStudio } from './store';
import { replaceTexture } from './textureUpload';
import type { Chain, Part, StudioDocument } from './types';

interface NumberRowProps { label: string; value: number; min: number; max: number; step: number; digits: number; unit?: string; origin?: number; onChange: (value: number) => void }

/** 一行滑块加数字框。拖动时连续的改动合并成一步撤销。 */
function NumberRow({ label, value, min, max, step, digits, unit, origin = min, onChange }: NumberRowProps) {
  const id = useId(), [draft, setDraft] = useState<string | null>(null), place = (v: number) => (Math.min(max, Math.max(min, v)) - min) / (max - min);
  return (
    <div className="l2d-param">
      <label htmlFor={id} title={unit ? `单位：${unit}` : undefined}>{label}</label>
      <input id={id} type="range" className="l2d-range" min={min} max={max} step={step} value={value} style={{ '--l2d-from': place(origin), '--l2d-at': place(value) } as React.CSSProperties} onChange={event => onChange(Number(event.target.value))} />
      <input
        type="number" className="l2d-number" aria-label={`${label}数值`} step={step} value={draft ?? fixed(value, digits)} onFocus={event => event.target.select()}
        onChange={event => { setDraft(event.target.value); if (event.target.value !== '' && Number.isFinite(Number(event.target.value))) onChange(sane(Number(event.target.value))); }} onBlur={() => setDraft(null)}
        onKeyDown={event => { if (event.key === 'Enter') event.currentTarget.blur(); }}
      />
    </div>
  );
}

const Section = ({ title, extra, children }: { title: string; extra?: ReactNode; children: ReactNode }) => (
  <section className="l2d-section"><div className="l2d-section-head as-text"><span>{title}</span>{extra}</div>{children}</section>
);

const clean = (value: number) => Math.round(value * 1e3) / 1e3;
/** 一对数值按同一比例改，用其中较大的那个当滑块。 */
const rescale = ([x, y]: [number, number], value: number): [number, number] => {
  const top = Math.max(Math.abs(x), Math.abs(y)) || 1;
  return [clean(x / top * value), clean(y / top * value)];
};
const largest = (pair: [number, number]) => Math.max(Math.abs(pair[0]), Math.abs(pair[1]));

function SpringSection({ studio, part }: { studio: StudioDocument; part: Part }) {
  const edit = useStudio(state => state.edit), chain = part.spring ? studio.character.physics?.chains[part.spring] : undefined;
  if (!part.spring || !chain) return null;
  const shared = studio.character.parts.filter(item => item.spring === part.spring).length, id = part.spring;
  const change = (label: string, key: string, next: (chain: Chain) => Chain) => edit(`${part.label}的${label}`, document => updateChain(document, id, item => clampChain(next(item))), `spring:${id}:${key}`);
  return (
    <Section title="弹簧手感" extra={shared > 1 ? <small className="l2d-muted">和另外 {shared - 1} 件共用</small> : undefined}>
      <NumberRow label="快慢" value={chain.hz} min={.6} max={9} step={.05} digits={2} onChange={value => change('快慢', 'hz', item => ({ ...item, hz: Math.max(.2, value) }))} />
      <NumberRow label="回弹" value={clean(1.2 - chain.damping)} min={0} max={1.1} step={.01} digits={2} onChange={value => change('回弹', 'damping', item => ({ ...item, damping: clean(Math.max(.05, 1.2 - value)) }))} />
      <NumberRow label="惯性" value={largest(chain.inertia)} min={0} max={3} step={.01} digits={2} onChange={value => change('惯性', 'inertia', item => ({ ...item, inertia: rescale(item.inertia, value) }))} />
      <NumberRow label="受风" value={largest(chain.wind)} min={0} max={20} step={.1} digits={1} unit="像素" onChange={value => change('受风', 'wind', item => ({ ...item, wind: rescale(item.wind, value) }))} />
      <NumberRow label="最大幅度" value={largest(chain.limit)} min={1} max={120} step={1} digits={0} unit="像素" onChange={value => change('最大幅度', 'limit', item => ({ ...item, limit: rescale(item.limit, Math.max(1, value)) }))} />
    </Section>
  );
}

export default function PartTab({ studio, baseUrl, onPaint }: { studio: StudioDocument; baseUrl: string; onPaint: (part: Part) => void }) {
  const { message } = App.useApp();
  const selected = useStudio(state => state.selected), edit = useStudio(state => state.edit), together = useStudio(state => state.together), toggle = useStudio(state => state.toggle);
  const [busy, setBusy] = useState(false), [redrawing, setRedrawing] = useState(false), input = useRef<HTMLInputElement>(null);
  const part = findPart(studio.character, selected);
  const enabled = useJobs(state => state.enabled), sourced = useStudio(state => Boolean(state.project?.source_image)), canRedraw = enabled && sourced, redraw = useJobs(state => part ? state.redraws[part.id] : undefined);
  if (!part) return <p className="l2d-empty">在左边或画布上点一个部件</p>;

  const mates = groupOf(studio.character, part.id), ids = together ? mates : [part.id], [x, y, turn, sx, sy] = adjustOf(part), scale = (sx + sy) / 2, name = together ? '这一组' : part.label;
  const boxes = studio.character.parts.filter(item => ids.includes(item.id)).map(item => item.rect);
  const center: [number, number] = together
    ? [(Math.min(...boxes.map(r => r[0])) + Math.max(...boxes.map(r => r[0] + r[2]))) / 2, (Math.min(...boxes.map(r => r[1])) + Math.max(...boxes.map(r => r[1] + r[3]))) / 2]
    : pivotOf(studio.character, part);
  const shape = (label: string, key: string, change: Parameters<typeof transformParts>[2]) => edit(`${label}${name}`, document => transformParts(document, ids, change, center), `tab:${key}:${ids.join()}`);
  const moved = studio.character.parts.some(item => ids.includes(item.id) && item.adjust), [near, bulge, ...rest] = part.depth ?? [0, 0];

  const upload = async (file: File | undefined) => {
    if (!file) return;
    setBusy(true);
    try { await replaceTexture(part, file); message.success(`已换上新的“${part.label}”`); }
    catch (error) { message.error(error instanceof Error ? error.message : '没有换成'); }
    finally { setBusy(false); }
  };
  const restore = async () => {
    const id = useStudio.getState().project?.project_id, original = await loadOriginal().catch(() => null);
    if (original && id) useStudio.getState().editIn(id, `${part.label}恢复原样`, document => restorePart(document, original, part.id));
  };
  return (
    <div className="l2d-scroll">
      <div className="l2d-part-top">
        <div className="l2d-preview"><img src={baseUrl + part.texture} alt={part.label} /></div>
        <input key={part.id + part.label} className="l2d-part-title" aria-label="部件名称" defaultValue={part.label} maxLength={60} onBlur={event => edit('改部件名称', document => renamePart(document, part.id, event.target.value))} onKeyDown={event => { if (event.key === 'Enter') event.currentTarget.blur(); }} />
        <div className="l2d-actions">
          <Tooltip title="传一张改好的 PNG：和部件一样大，或和原图一样大"><button type="button" className="l2d-button" disabled={busy} onClick={() => input.current?.click()}><UploadOutlined aria-hidden="true" /> {busy ? '正在换' : '换贴图'}</button></Tooltip>
          <button type="button" className="l2d-button" onClick={() => onPaint(part)}><EditOutlined aria-hidden="true" /> 画板</button>
          <a className="l2d-button" href={baseUrl + part.texture} download={`${part.label}.png`}><DownloadOutlined aria-hidden="true" /> 下载</a>
          <button type="button" className="l2d-button" onClick={() => void restore()}><UndoIcon aria-hidden="true" /> 恢复原样</button>
          {canRedraw && (
            <button type="button" className={`l2d-button is-wide${redraw?.status === 'review' ? ' is-ready' : ''}`} onClick={() => setRedrawing(true)}>
              {redraw && working(redraw) ? <><LoadingOutlined aria-hidden="true" /> Nano Banana 正在画</> : redraw?.status === 'review' ? <><HighlightOutlined aria-hidden="true" /> 画好了，看看新的</> : <><HighlightOutlined aria-hidden="true" /> 用 Nano Banana 重画</>}
            </button>
          )}
        </div>
        {redrawing && <RedrawDialog key={part.id} part={part} baseUrl={baseUrl} onClose={() => setRedrawing(false)} />}
        <input ref={input} type="file" accept="image/png" hidden onChange={event => { void upload(event.target.files?.[0]); event.target.value = ''; }} />
      </div>

      <Section title="显示" extra={<Switch size="small" checked={!part.hidden} aria-label="显示这个部件" onChange={checked => edit(`${checked ? '显示' : '隐藏'}${part.label}`, document => setPartsHidden(document, [part.id], !checked))} />}>
        <NumberRow label="不透明度" value={Math.round((part.alpha ?? 1) * 100)} min={0} max={100} step={1} digits={0} unit="%" onChange={value => edit(`${part.label}的不透明度`, document => setPartAlpha(document, part.id, Math.min(100, Math.max(0, value)) / 100), `alpha:${part.id}`)} />
        <div className="l2d-row"><span>前后次序</span><span className="l2d-row-buttons">
          <Tooltip title="往前一层"><button type="button" className="l2d-icon-button" aria-label="往前一层" onClick={() => edit(`${part.label}往前一层`, document => movePartLayer(document, part.id, 1))}><UpOutlined /></button></Tooltip>
          <Tooltip title="往后一层"><button type="button" className="l2d-icon-button" aria-label="往后一层" onClick={() => edit(`${part.label}往后一层`, document => movePartLayer(document, part.id, -1))}><DownOutlined /></button></Tooltip>
        </span></div>
      </Section>

      <Section title="位置和形状" extra={moved ? <button type="button" className="l2d-link" onClick={() => edit(`${name}归位`, document => setPartAdjust(document, ids, () => [0, 0, 0, 1, 1]))}>归位</button> : undefined}>
        {mates.length > 1 && <div className="l2d-row"><span>同组 {mates.length} 件一起动</span><Switch size="small" checked={together} aria-label="同组部件一起动" onChange={() => toggle('together')} /></div>}
        <NumberRow label="右移" value={x} min={-60} max={60} step={.5} digits={1} unit="像素" origin={0} onChange={value => shape('移动', 'x', { dx: value - x })} />
        <NumberRow label="下移" value={y} min={-60} max={60} step={.5} digits={1} unit="像素" origin={0} onChange={value => shape('移动', 'y', { dy: value - y })} />
        {!part.mask && <NumberRow label="旋转" value={turn} min={-45} max={45} step={.5} digits={1} unit="度，顺时针为正" origin={0} onChange={value => shape('旋转', 'turn', { turn: value - turn })} />}
        <NumberRow label="大小" value={Math.round(scale * 1000) / 10} min={50} max={200} step={1} digits={0} unit="%" origin={100} onChange={value => shape('缩放', 'scale', { scale: Math.max(5, value) / 100 / scale })} />
      </Section>

      {part.volume && (
        <Section title="转头转身时的深度">
          <NumberRow label="靠前" value={near} min={-80} max={120} step={1} digits={0} origin={0} onChange={value => edit(`${part.label}的深度`, document => setPartFields(document, part.id, { depth: [value, bulge, ...rest] }), `depth:${part.id}`)} />
          <NumberRow label="隆起" value={bulge} min={0} max={120} step={1} digits={0} onChange={value => edit(`${part.label}的隆起`, document => setPartFields(document, part.id, { depth: [near, value, ...rest] }), `bulge:${part.id}`)} />
        </Section>
      )}
      <SpringSection studio={studio} part={part} />
    </div>
  );
}
