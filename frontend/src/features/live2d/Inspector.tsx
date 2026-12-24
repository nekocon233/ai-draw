import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { ColumnWidthOutlined, RightOutlined } from '@ant-design/icons';
import Tooltip from './StudioTooltip';
import { clock } from './clock';
import { channelValues, clampTo, decimalsOf, fieldKey, fixed, panelModels, stepOf, widerThan, type FieldModel } from './document';
import ExpressionBar from './ExpressionBar';
import KeysTab from './KeysTab';
import PartTab from './PartTab';
import RangeDialog from './RangeDialog';
import { UndoIcon } from './icons';
import { addKeys } from './actions';
import { loadOriginal, useDocument, useStudio } from './store';
import type { Character, Part } from './types';

/** 数值在滑块上的位置，0～1。 */
const ratio = (field: FieldModel, value: number) => ((clampTo(value, field) - field.min) / (field.max - field.min)).toFixed(4);

/** 工程最初版本里每个滑块的范围，也就是制作时验收过的。取不到时为空，不标黄。 */
function useVerifiedRanges(): Record<string, [number, number]> {
  const projectId = useStudio(state => state.project?.project_id);
  const [ranges, setRanges] = useState<{ id?: string; ranges: Record<string, [number, number]> }>({ ranges: {} });
  useEffect(() => {
    if (!projectId) return;
    let alive = true;
    loadOriginal().then(original => {
      const found: Record<string, [number, number]> = {};
      for (const [channel, control] of Object.entries(original.character.controls)) control.fields.forEach((field, index) => { found[fieldKey(channel, index)] = [field.min, field.max]; });
      if (alive) setRanges({ id: projectId, ranges: found });
    }).catch(() => undefined);
    return () => { alive = false; };
  }, [projectId]);
  return ranges.id === projectId ? ranges.ranges : {};
}

/** 一行滑块。播放时数值每帧都变，所以直接改输入框，不走 React 重渲染。 */
function ParamRow({ field, character, verified, onRange }: { field: FieldModel; character: Character; verified?: [number, number]; onRange: (field: FieldModel) => void }) {
  const slider = useRef<HTMLInputElement>(null), box = useRef<HTMLInputElement>(null), id = useId();
  const active = useStudio(state => state.field?.[0] === field.channel && state.field[1] === field.index);
  const held = useStudio(state => field.channel in state.overrides);
  const setField = useStudio(state => state.setField), setOverride = useStudio(state => state.setOverride), clearOverrides = useStudio(state => state.clearOverrides);
  const digits = decimalsOf(field), step = stepOf(field);

  useEffect(() => clock.subscribe(({ values }) => {
    const value = values[field.channel]?.[field.index] ?? 0, text = fixed(value, digits);
    if (slider.current && slider.current !== document.activeElement) slider.current.value = String(value);
    slider.current?.style.setProperty('--l2d-at', ratio(field, value));
    if (box.current && box.current !== document.activeElement && box.current.value !== text) box.current.value = text;
  }), [field, digits]);

  const put = (value: number) => {
    if (!Number.isFinite(value)) return;
    const values = channelValues(character, clock.get().values, field.channel);
    values[field.index] = clampTo(value, field);
    setField([field.channel, field.index]);
    setOverride(field.channel, values);
  };
  const origin = field.default ?? 0, unit = field.unit && field.unit !== '比例' ? ` ${field.unit}` : '';
  const range = `${field.min}～${field.max}${unit}`, wide = widerThan(field, verified);
  const beyond = wide ? `，超出了制作时验过的 ${verified![0]}～${verified![1]}${unit}` : '';
  return (
    <div className={`l2d-param ${active ? 'is-active' : ''} ${held ? 'is-held' : ''}`}>
      <div className="l2d-param-head">
        <Tooltip title={`${field.title}：${range}${beyond}${held ? '，还没写进动作，双击恢复' : ''}`} mouseEnterDelay={.6}>
          <label htmlFor={id} onClick={() => setField([field.channel, field.index])} onDoubleClick={() => clearOverrides(field.channel)}>{field.title}</label>
        </Tooltip>
        <Tooltip title={wide ? `范围 ${range}${beyond}` : `调整范围（${range}）`} mouseEnterDelay={.4}>
          <button type="button" className={`l2d-param-range ${wide ? 'is-wide' : ''}`} aria-label={`调整“${field.title}”的范围`} onClick={() => onRange(field)}><ColumnWidthOutlined aria-hidden="true" /></button>
        </Tooltip>
      </div>
      <input
        ref={slider} id={id} type="range" className="l2d-range" min={field.min} max={field.max} step={step} defaultValue={origin}
        style={{ '--l2d-from': ratio(field, origin) } as React.CSSProperties}
        onFocus={() => setField([field.channel, field.index])} onChange={event => put(Number(event.target.value))}
      />
      <input
        ref={box} type="number" className="l2d-number" aria-label={`${field.title}数值`} min={field.min} max={field.max} step={step} defaultValue={fixed(origin, digits)}
        onFocus={event => { setField([field.channel, field.index]); event.target.select(); }}
        onChange={event => { if (event.target.value !== '') put(Number(event.target.value)); }}
        onBlur={event => { event.target.value = fixed(clock.get().values[field.channel]?.[field.index] ?? 0, digits); }}
        onKeyDown={event => { if (event.key === 'Enter') event.currentTarget.blur(); }}
      />
    </div>
  );
}

function ParamsTab({ character }: { character: Character }) {
  const panels = useMemo(() => panelModels(character), [character]);
  const held = useStudio(state => Object.keys(state.overrides).length);
  const setOverride = useStudio(state => state.setOverride), clearOverrides = useStudio(state => state.clearOverrides);
  const [closed, setClosed] = useState<ReadonlySet<string>>(() => new Set(['more']));
  const verified = useVerifiedRanges(), [ranging, setRanging] = useState<FieldModel | null>(null);
  const toRest = () => Object.entries(character.controls).forEach(([channel, control]) => {
    if (!control.dynamicOnly) setOverride(channel, control.fields.map(field => field.default ?? 0));
  });
  return (
    <>
      <div className="l2d-tab-head">
        <h3>参数</h3>
        {held > 0
          ? <button type="button" className="l2d-link" onClick={() => clearOverrides()}>跟随动作</button>
          : <button type="button" className="l2d-link" onClick={toRest}><UndoIcon aria-hidden="true" /> 原图姿势</button>}
      </div>
      <ExpressionBar character={character} />
      <div className="l2d-scroll">
        {panels.map(panel => {
          const open = !closed.has(panel.id);
          return (
            <section key={panel.id} className="l2d-section">
              <button type="button" className="l2d-section-head" aria-expanded={open} onClick={() => setClosed(current => {
                const next = new Set(current);
                if (!next.delete(panel.id)) next.add(panel.id);
                return next;
              })}>
                <span>{panel.label}</span><RightOutlined className={`l2d-chevron ${open ? 'is-open' : ''}`} aria-hidden="true" />
              </button>
              {open && panel.fields.map(field => {
                const key = fieldKey(field.channel, field.index);
                return <ParamRow key={key} field={field} character={character} verified={verified[key]} onRange={setRanging} />;
              })}
            </section>
          );
        })}
      </div>
      <KeyButton character={character} />
      {ranging && <RangeDialog field={ranging} verified={verified[fieldKey(ranging.channel, ranging.index)]} onClose={() => setRanging(null)} />}
    </>
  );
}

/** 把临时调的数值写进动作。没调过时，给当前参数在播放头处钉一个关键帧。 */
function KeyButton({ character }: { character: Character }) {
  const held = useStudio(state => Object.keys(state.overrides).length), field = useStudio(state => state.field);
  const name = field && character.controls[field[0]]?.label;
  return (
    <footer className="l2d-key-foot">
      <Tooltip title={held ? '把调过的参数写进动作，位置是播放头所在的时间' : name ? `在播放头处给“${name}”加一个关键帧，数值不变` : '先调一个参数'}>
        <button type="button" className="l2d-key-button" disabled={!held && !field} onClick={addKeys}><span className="l2d-diamond" aria-hidden="true" />添加关键帧{held > 1 ? `（${held} 项）` : ''}</button>
      </Tooltip>
    </footer>
  );
}

const TABS = [['params', '参数'], ['part', '部件'], ['keys', '关键帧']] as const;

export default function Inspector({ baseUrl, onPaint }: { baseUrl: string; onPaint: (part: Part) => void }) {
  const studio = useDocument();
  const [tab, setTab] = useState<(typeof TABS)[number][0]>('params');
  if (!studio) return null;
  return (
    <aside className="l2d-panel l2d-inspector" aria-label="属性">
      <div className="l2d-tabs" role="tablist" aria-label="属性">
        {TABS.map(([id, label]) => (
          <button key={id} type="button" role="tab" id={`l2d-tab-${id}`} aria-selected={tab === id} aria-controls={`l2d-tabpanel-${id}`} onClick={() => setTab(id)}>{label}</button>
        ))}
      </div>
      <div className="l2d-tabpanel" role="tabpanel" id={`l2d-tabpanel-${tab}`} aria-labelledby={`l2d-tab-${tab}`}>
        {tab === 'params' && <ParamsTab character={studio.character} />}
        {tab === 'part' && <PartTab studio={studio} baseUrl={baseUrl} onPaint={onPaint} />}
        {tab === 'keys' && <KeysTab studio={studio} />}
      </div>
    </aside>
  );
}
