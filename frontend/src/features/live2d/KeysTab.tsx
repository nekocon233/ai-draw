import { useEffect, useRef, useState } from 'react';
import { Dropdown } from 'antd';
import { CopyOutlined, DeleteOutlined } from '@ant-design/icons';
import Tooltip from './StudioTooltip';
import { addKeys, changeKeys, deleteKey } from './actions';
import { clock } from './clock';
import { clampTo, decimalsOf, fieldModel, findAction, fixed, stepOf } from './document';
import { useStudio } from './store';
import { EaseIcon } from './icons';
import { copyKey, easeOf, frameAt, isRows, moveKey, setEase, setKeyValue } from './timeline';
import type { EaseMode, StudioDocument } from './types';

const EASES: [EaseMode | 'none', string, string][] = [
  ['none', '平滑', '照常平滑地经过'],
  ['in', '缓入', '到这一帧时慢下来'],
  ['out', '缓出', '从这一帧慢慢起步'],
  ['both', '两头都缓', '在这一帧停一下'],
];

/** 失去焦点或按回车才生效的数字框。 */
function CommitNumber({ value, label, digits, step, disabled, onCommit }: { value: number; label: string; digits: number; step: number; disabled?: boolean; onCommit: (value: number) => void }) {
  const [draft, setDraft] = useState<string | null>(null);
  const finish = () => {
    if (draft !== null && draft !== '' && Number.isFinite(Number(draft)) && Number(draft) !== Number(value.toFixed(digits))) onCommit(Number(draft));
    setDraft(null);
  };
  return (
    <input
      type="number" className="l2d-number" aria-label={label} step={step} disabled={disabled} value={draft ?? fixed(value, digits)} onFocus={event => event.target.select()}
      onChange={event => setDraft(event.target.value)} onBlur={finish}
      onKeyDown={event => { if (event.key === 'Enter') event.currentTarget.blur(); if (event.key === 'Escape') setDraft(null); }}
    />
  );
}

export default function KeysTab({ studio }: { studio: StudioDocument }) {
  const field = useStudio(state => state.field), setPlaying = useStudio(state => state.setPlaying), list = useRef<HTMLOListElement>(null);
  const action = findAction(studio.actions, studio.active), model = field && fieldModel(studio.character, field), channel = field ? action.channels[field[0]] : undefined;

  // 播放头走到哪个关键帧，那一行就亮起来
  useEffect(() => clock.subscribe(({ time }) => {
    const frame = frameAt(action, time);
    list.current?.querySelectorAll<HTMLElement>('li').forEach(row => row.classList.toggle('is-now', Math.abs(Number(row.dataset.frame) - frame) < .3));
  }), [action, channel]);

  if (!model || !field) return <p className="l2d-empty">先在“参数”里点一个滑块，这里会列出它的关键帧</p>;
  const rows = isRows(channel) ? channel : [], seek = (frame: number) => { setPlaying(false); clock.set({ ...clock.get(), time: frame / action.fps }); };
  return (
    <>
      <div className="l2d-tab-head"><h3>{model.title}</h3><span className="l2d-muted">{rows.length ? `${rows.length} 个` : channel ? '波形' : '没有动作'}</span></div>
      {rows.length === 0 && <p className="l2d-empty">{channel ? '这个参数用的是循环的波形。加一个关键帧后会转成关键帧，起伏不变。' : '这个参数在当前动作里不动。调一下滑块，再添加关键帧。'}</p>}
      <ol ref={list} className="l2d-scroll l2d-keys">
        {rows.map((row, index) => {
          const fixed = index === 0 || row[0] === action.frames, seconds = row[0] / action.fps;
          return (
            <li key={row[0]} data-frame={row[0]}>
              <button type="button" className="l2d-key-go" aria-label={`跳到 ${seconds.toFixed(2)} 秒`} onClick={() => seek(row[0])}><span className="l2d-diamond" aria-hidden="true" /></button>
              <CommitNumber value={seconds} label="时间（秒）" digits={2} step={.05} disabled={fixed} onCommit={value => changeKeys('移动关键帧', item => moveKey(item, field[0], row[0], value * item.fps))} />
              <CommitNumber value={row[model.index + 1] ?? 0} label={`${model.title}的数值`} digits={decimalsOf(model)} step={stepOf(model)} onCommit={value => changeKeys('改关键帧的数值', item => setKeyValue(item, field[0], row[0], model.index, clampTo(value, model)))} />
              <Dropdown trigger={['click']} placement="bottomRight" menu={{
                selectable: true, selectedKeys: [easeOf(action, field[0], row[0]) ?? 'none'],
                items: EASES.map(([key, label, hint]) => ({ key, label: <span className="l2d-ease-item"><EaseIcon mode={key} aria-hidden="true" /><span>{label}</span><small>{hint}</small></span> })),
                onClick: ({ key }) => changeKeys(`关键帧缓动：${EASES.find(item => item[0] === key)![1]}`, item => setEase(item, field[0], row[0], key === 'none' ? null : key as EaseMode)),
              }}>
                <Tooltip title={`缓动：${EASES.find(item => item[0] === (easeOf(action, field[0], row[0]) ?? 'none'))![1]}`}>
                  <button type="button" className={`l2d-icon-button${easeOf(action, field[0], row[0]) ? ' is-on' : ''}`} aria-label="缓动"><EaseIcon mode={easeOf(action, field[0], row[0]) ?? 'none'} /></button>
                </Tooltip>
              </Dropdown>
              <Tooltip title="复制到播放头"><button type="button" className="l2d-icon-button" aria-label="复制到播放头" onClick={() => changeKeys('复制关键帧', item => copyKey(item, field[0], row[0], frameAt(item, clock.get().time)))}><CopyOutlined /></button></Tooltip>
              <Tooltip title={fixed ? '首尾的关键帧不能删' : '删除'}><button type="button" className="l2d-icon-button" aria-label="删除关键帧" disabled={fixed} onClick={() => deleteKey(field[0], row[0])}><DeleteOutlined /></button></Tooltip>
            </li>
          );
        })}
      </ol>
      <footer className="l2d-key-foot"><button type="button" className="l2d-key-button" onClick={addKeys}><span className="l2d-diamond" aria-hidden="true" />在播放头处添加</button></footer>
    </>
  );
}
