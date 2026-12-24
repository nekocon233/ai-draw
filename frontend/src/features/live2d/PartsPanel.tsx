import { useEffect, useMemo, useRef, useState, type DragEvent } from 'react';
import { Input } from 'antd';
import { EyeInvisibleOutlined, EyeOutlined, FolderOutlined, RightOutlined, SearchOutlined } from '@ant-design/icons';
import Tooltip from './StudioTooltip';
import { matchesPart, partTree } from './document';
import { placePart, setPartsHidden } from './edits';
import { useDocument, useStudio } from './store';
import type { Part } from './types';

/** 正在拖的部件。拖放期间浏览器不让读 dataTransfer，所以另外记一份。 */
let dragged: Part | null = null;

function PartRow({ part, baseUrl, selected }: { part: Part; baseUrl: string; selected: boolean }) {
  const [drop, setDrop] = useState<'front' | 'back' | null>(null);
  const sideOf = (event: DragEvent<HTMLLIElement>) => { const rect = event.currentTarget.getBoundingClientRect(); return event.clientY < rect.top + rect.height / 2 ? 'front' : 'back'; };
  const select = useStudio(state => state.select), edit = useStudio(state => state.edit);
  return (
    <li
      className={`l2d-part ${selected ? 'is-selected' : ''} ${part.hidden ? 'is-hidden' : ''} ${drop ? `drop-${drop}` : ''}`} draggable
      onDragStart={event => { dragged = part; event.dataTransfer.effectAllowed = 'move'; event.dataTransfer.setData('text/plain', part.label); }}
      onDragEnd={() => { dragged = null; }}
      onDragOver={event => { if (!dragged || dragged.id === part.id) return; event.preventDefault(); setDrop(sideOf(event)); }}
      onDragLeave={() => setDrop(null)}
      onDrop={event => {
        event.preventDefault(); setDrop(null);
        const moving = dragged, side = sideOf(event);
        if (moving && moving.id !== part.id) edit(`${moving.label}放到${part.label}${side === 'front' ? '前面' : '后面'}`, document => placePart(document, moving.id, part.id, side));
      }}
    >
      <button type="button" className="l2d-part-main" aria-pressed={selected} onClick={() => select(selected ? null : part.id)}>
        <span className="l2d-part-thumb"><img src={baseUrl + part.texture} alt="" loading="lazy" draggable={false} /></span>
        <span className="l2d-part-name">{part.label}</span>
      </button>
      <button
        type="button"
        className="l2d-icon-button"
        aria-label={`${part.hidden ? '显示' : '隐藏'}${part.label}`}
        aria-pressed={!part.hidden}
        onClick={() => edit(part.hidden ? `显示${part.label}` : `隐藏${part.label}`, document => setPartsHidden(document, [part.id], !part.hidden))}
      >
        {part.hidden ? <EyeInvisibleOutlined /> : <EyeOutlined />}
      </button>
    </li>
  );
}

export default function PartsPanel({ baseUrl }: { baseUrl: string }) {
  const studio = useDocument();
  const selected = useStudio(state => state.selected), edit = useStudio(state => state.edit);
  const [query, setQuery] = useState('');
  const [opened, setOpened] = useState<ReadonlySet<string>>(() => new Set()), [seen, setSeen] = useState<string | null>(null);
  const list = useRef<HTMLDivElement>(null), searching = Boolean(query.trim());
  const character = studio?.character;
  const tree = useMemo(() => character ? partTree(character) : [], [character]);
  // 换了选中的部件：展开它所在的组，在画布上点选时才找得到。只展开，从不替用户收起
  if (selected !== seen) {
    setSeen(selected);
    const home = tree.find(group => group.parts.some(part => part.id === selected));
    if (home && !opened.has(home.id)) setOpened(new Set(opened).add(home.id));
  }
  // 再滚到那一行。清掉搜索后列表变长，也要再找一次；手动展开、收起时不滚
  useEffect(() => { list.current?.querySelector('.l2d-part.is-selected')?.scrollIntoView({ block: 'nearest' }); }, [selected, searching]);
  if (!character) return null;

  const groups = tree.map(group => ({ ...group, parts: group.parts.filter(part => matchesPart(part, query)) })).filter(group => group.parts.length > 0);
  const visible = character.parts.filter(part => !part.hidden).length, total = character.parts.length;
  const toggle = (id: string) => {
    if (searching) return; // 搜索时全部展开，不记这时的点击
    const next = new Set(opened);
    if (!next.delete(id)) next.add(id);
    setOpened(next);
  };

  return (
    <aside className="l2d-panel l2d-parts" aria-label="部件">
      <header className="l2d-panel-head"><h2>部件</h2><span className="l2d-count">{total}</span></header>
      <div className="l2d-search">
        <Input size="small" allowClear prefix={<SearchOutlined aria-hidden="true" />} placeholder="搜索部件" aria-label="搜索部件" value={query} onChange={event => setQuery(event.target.value)} />
      </div>
      <div ref={list} className="l2d-scroll">
        {groups.map(group => {
          const open = searching || opened.has(group.id), off = group.parts.every(part => part.hidden);
          return (
            <section key={group.id} className="l2d-group">
              <div className="l2d-group-head">
                <button type="button" aria-expanded={open} onClick={() => toggle(group.id)}>
                  <RightOutlined className={`l2d-chevron ${open ? 'is-open' : ''}`} aria-hidden="true" />
                  <FolderOutlined aria-hidden="true" />
                  <span>{group.label}</span>
                  <small>{group.parts.length}</small>
                </button>
                <button
                  type="button"
                  className="l2d-icon-button l2d-group-eye"
                  aria-label={`${off ? '显示' : '隐藏'}整组${group.label}`}
                  onClick={() => edit(`${off ? '显示' : '隐藏'}${group.label}`, document => setPartsHidden(document, group.parts.map(part => part.id), !off))}
                >
                  {off ? <EyeInvisibleOutlined /> : <EyeOutlined />}
                </button>
              </div>
              {open && <ul>{group.parts.map(part => <PartRow key={part.id} part={part} baseUrl={baseUrl} selected={part.id === selected} />)}</ul>}
            </section>
          );
        })}
        {groups.length === 0 && <p className="l2d-empty">没有叫“{query.trim()}”的部件</p>}
      </div>
      <footer className="l2d-panel-foot">
        <span>{visible} / {total} 显示</span>
        <Tooltip title={visible === total ? '没有隐藏的部件' : '显示所有隐藏的部件'}>
          <button type="button" className="l2d-link" disabled={visible === total} onClick={() => edit('全部显示', document => setPartsHidden(document, document.character.parts.map(part => part.id), false))}>全部显示</button>
        </Tooltip>
      </footer>
    </aside>
  );
}
