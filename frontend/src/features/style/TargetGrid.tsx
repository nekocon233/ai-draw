import { memo, useCallback, useMemo, useRef, useState, type DragEvent } from 'react';
import { App, Button, Checkbox, Empty, Progress, Segmented, Select, Tooltip } from 'antd';
import { DeleteOutlined, FolderOpenOutlined, PictureOutlined, PlayCircleOutlined, WarningFilled } from '@ant-design/icons';
import { styleApi } from './api';
import { FILTERS, STATE_TEXT, batches, matches, previewOf, problemsOf, stateOf, visibleTargets, type SortMode } from './logic';
import { useStyle } from './store';
import type { Target } from './types';

interface Entry { file: File; path: string }
interface FsEntry {
  isFile: boolean;
  isDirectory: boolean;
  name: string;
  file?: (ok: (file: File) => void, fail: (error: unknown) => void) => void;
  createReader?: () => { readEntries: (ok: (entries: FsEntry[]) => void, fail: (error: unknown) => void) => void };
}

const wanted = (name: string) => /\.(png|zip)$/i.test(name);

async function walk(entry: FsEntry, prefix: string, out: Entry[]): Promise<void> {
  if (entry.isFile && entry.file) {
    const file = await new Promise<File>((ok, fail) => entry.file!(ok, fail));
    out.push({ file, path: prefix + file.name });
  } else if (entry.isDirectory && entry.createReader) {
    const reader = entry.createReader();
    for (;;) {
      const children = await new Promise<FsEntry[]>((ok, fail) => reader.readEntries(ok, fail));
      if (!children.length) break;
      for (const child of children) await walk(child, `${prefix}${entry.name}/`, out);
    }
  }
}

/** 拖进来的东西：文件夹要一层层读，取的入口必须在 drop 事件里同步拿到。 */
function droppedRoots(data: DataTransfer): FsEntry[] {
  return [...data.items].map(item => (item.webkitGetAsEntry?.() as FsEntry | null) ?? null).filter((entry): entry is FsEntry => entry !== null);
}

const Tile = memo(function Tile({ target, base, selected, current, groupName, onOpen, onToggle }: {
  target: Target; base: string; selected: boolean; current: boolean; groupName: string | null;
  onOpen: (target: Target) => void; onToggle: (target: Target, range: boolean) => void;
}) {
  const state = stateOf(target), problems = problemsOf(target), image = previewOf(target);
  const fileName = target.name.split('/').pop();
  return (
    <li className={`stx-tile is-${state}${selected ? ' is-selected' : ''}${current ? ' is-current' : ''}`}>
      <button type="button" className="stx-tile-main" onClick={event => (event.metaKey || event.ctrlKey || event.shiftKey ? onToggle(target, event.shiftKey) : onOpen(target))}
        aria-label={`${target.name}，${STATE_TEXT[state]}`} aria-current={current || undefined}>
        <span className="stx-tile-image stx-backdrop-checker">{image ? <img src={base + image} alt="" loading="lazy" /> : null}</span>
        <span className="stx-tile-name" title={target.name}>{fileName}</span>
      </button>
      <Checkbox className="stx-tile-check" checked={selected} onChange={() => onToggle(target, false)} aria-label={`选中 ${target.name}`} />
      <span className={`stx-state is-${state}`}>
        {problems.length > 0 && <WarningFilled aria-hidden="true" />}{STATE_TEXT[state]}
      </span>
      {problems.length > 0 && <Tooltip title={problems.map(flag => flag.text).join('；')}><span className="stx-tile-flags">{problems.map(flag => flag.text).join('；')}</span></Tooltip>}
      {groupName && <span className="stx-tile-group">{groupName}</span>}
    </li>
  );
});

export default function TargetGrid() {
  const { modal, message } = App.useApp();
  const project = useStyle(state => state.project)!;
  const filter = useStyle(state => state.filter), sort = useStyle(state => state.sort);
  const selected = useStyle(state => state.selected), current = useStyle(state => state.current), upload = useStyle(state => state.upload);
  const { setFilter, setSort, setSelected, setDialog, adopt, setUpload } = useStyle.getState();
  const [dragging, setDragging] = useState(false);
  const files = useRef<HTMLInputElement>(null), folder = useRef<HTMLInputElement>(null), anchor = useRef<string | null>(null);

  const shown = useMemo(() => visibleTargets(project.targets, filter, sort), [project.targets, filter, sort]);
  const tallies = useMemo(() => Object.fromEntries(FILTERS.map(item => [item.key, project.targets.filter(target => matches(target, item.key)).length])), [project.targets]);
  const groupNames = useMemo(() => new Map(project.groups.map(group => [group.id, group.name])), [project.groups]);
  const chosen = useMemo(() => new Set(selected), [selected]);
  const showGroups = project.groups.length > 1;

  const send = async (entries: Entry[], ignored = 0) => {
    const usable = entries.filter(entry => wanted(entry.path));
    ignored += entries.length - usable.length;
    if (!usable.length) {
      message.warning('只收 PNG 和装着 PNG 的 ZIP');
      return;
    }
    const skipped: { name: string; reason: string }[] = [];
    let done = 0, added = 0;
    setUpload({ done, total: usable.length });
    try {
      for (const batch of batches(usable.map(entry => ({ ...entry, name: entry.path, size: entry.file.size })))) {
        const result = await styleApi.addTargets(project.project_id, batch.map(entry => entry.file), batch.map(entry => entry.path));
        adopt(result);
        skipped.push(...result.skipped);
        added += result.added.length;
        done += batch.length;
        setUpload({ done, total: usable.length });
      }
    } catch {
      skipped.push({ name: `还有 ${usable.length - done} 个文件`, reason: '上传中断，没有传上去' });
    } finally {
      setUpload(null);
    }
    if (added) message.success(`传上来 ${added} 张`);
    if (skipped.length || ignored) {
      modal.warning({
        title: `有 ${skipped.length + ignored} 个文件没有加进来`,
        content: (
          <ul className="stx-problems">
            {ignored > 0 && <li>{ignored} 个不是 PNG 或 ZIP，跳过了</li>}
            {skipped.slice(0, 30).map(item => <li key={item.name}><strong>{item.name}</strong>：{item.reason}</li>)}
            {skipped.length > 30 && <li>还有 {skipped.length - 30} 个……</li>}
          </ul>
        ),
      });
    }
  };

  const onDrop = async (event: DragEvent) => {
    event.preventDefault();
    setDragging(false);
    const roots = droppedRoots(event.dataTransfer), loose = [...event.dataTransfer.files];
    const entries: Entry[] = [];
    if (roots.length) for (const root of roots) await walk(root, '', entries);
    else loose.forEach(file => entries.push({ file, path: file.name }));
    await send(entries);
  };
  const fromInput = (list: FileList | null) => {
    const entries = [...(list ?? [])].map(file => ({ file, path: (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name }));
    if (entries.length) void send(entries);
  };

  // 两个回调都从 store 现取状态，引用不变，格子推送更新时只重绘变了的那几张
  const open = useCallback((target: Target) => { anchor.current = target.target_id; useStyle.getState().setCurrent(target.target_id); }, []);
  const toggle = useCallback((target: Target, range: boolean) => {
    const state = useStyle.getState();
    if (range && anchor.current && state.project) {
      const ids = visibleTargets(state.project.targets, state.filter, state.sort).map(item => item.target_id);
      const from = ids.indexOf(anchor.current), to = ids.indexOf(target.target_id);
      if (from >= 0 && to >= 0) {
        state.setSelected([...new Set([...state.selected, ...ids.slice(Math.min(from, to), Math.max(from, to) + 1)])]);
        return;
      }
    }
    anchor.current = target.target_id;
    state.toggleSelected(target.target_id);
  }, []);
  const allShown = shown.length > 0 && shown.every(target => chosen.has(target.target_id));
  const assign = async (groupId: string) => {
    try { adopt(await styleApi.updateTargets(project.project_id, { target_ids: selected, group_id: groupId })); message.success('换好了'); } catch { /* 提示已由接口层弹出 */ }
  };
  const remove = () => modal.confirm({
    title: `删除选中的 ${selected.length} 张？`, content: '原图和转好的结果一起删除，不能恢复。正在转的那几张做完后结果也会丢掉。',
    okText: '删除', cancelText: '取消', okButtonProps: { danger: true },
    onOk: async () => { adopt(await styleApi.removeTargets(project.project_id, selected)); setSelected([]); },
  });

  return (
    <section className={`stx-panel stx-targets${dragging ? ' is-dragging' : ''}`} aria-label="要转的图"
      onDragOver={event => { if (event.dataTransfer.types.includes('Files')) { event.preventDefault(); setDragging(true); } }}
      onDragLeave={event => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false); }}
      onDrop={event => void onDrop(event)}>
      <header className="stx-targets-bar">
        <Button icon={<PictureOutlined />} onClick={() => files.current?.click()} disabled={Boolean(upload)}>添加图片</Button>
        <Button icon={<FolderOpenOutlined />} onClick={() => folder.current?.click()} disabled={Boolean(upload)}>添加文件夹</Button>
        <input ref={files} type="file" multiple accept=".png,.zip,image/png,application/zip" hidden onChange={event => { fromInput(event.target.files); event.target.value = ''; }} />
        <input ref={folder} type="file" multiple hidden {...{ webkitdirectory: '', directory: '' }} onChange={event => { fromInput(event.target.files); event.target.value = ''; }} />
        <span className="stx-spacer" />
        <Select size="small" value={sort} onChange={(value: SortMode) => setSort(value)} aria-label="排序" popupMatchSelectWidth={false}
          options={[{ value: 'problems', label: '有问题的在前' }, { value: 'order', label: '上传顺序' }]} />
      </header>
      <div className="stx-filters">
        <Segmented size="small" value={filter} onChange={value => setFilter(value as typeof filter)}
          options={FILTERS.map(item => ({ value: item.key, label: <span>{item.label}<small className="stx-filter-count">{tallies[item.key]}</small></span> }))} />
        {shown.length > 0 && <Checkbox checked={allShown} indeterminate={!allShown && shown.some(target => chosen.has(target.target_id))}
          onChange={() => setSelected(allShown ? selected.filter(id => !shown.some(target => target.target_id === id)) : [...new Set([...selected, ...shown.map(target => target.target_id)])])}>全选</Checkbox>}
      </div>
      {selected.length > 0 && (
        <div className="stx-bulk" role="toolbar" aria-label="对选中的图">
          <strong>已选 {selected.length} 张</strong>
          {project.groups.length > 0 && <Select size="small" placeholder="换参考组" value={null} onChange={(value: string) => void assign(value)} style={{ minWidth: 120 }}
            options={project.groups.map(group => ({ value: group.id, label: group.name }))} aria-label="换参考组" />}
          <Button size="small" type="primary" icon={<PlayCircleOutlined />} onClick={() => setDialog({ kind: 'run', scope: 'selected' })}>转换选中的</Button>
          <Button size="small" danger icon={<DeleteOutlined />} onClick={remove}>删除</Button>
          <button type="button" className="stx-link" onClick={() => setSelected([])}>取消选择</button>
        </div>
      )}
      {upload && <div className="stx-upload" role="status"><span>正在上传 {upload.done}/{upload.total}</span><Progress percent={Math.round(upload.done / upload.total * 100)} size="small" showInfo={false} strokeColor="var(--stx-accent)" /></div>}
      <div className="stx-scroll">
        {project.targets.length === 0 ? (
          <div className="stx-drop-hint">
            <PictureOutlined aria-hidden="true" />
            <p><strong>把要换画风的 PNG 拖到这里</strong></p>
            <p className="stx-muted">也可以拖整个文件夹或 ZIP。导出时保留原来的文件名和文件夹，尺寸不变。</p>
          </div>
        ) : shown.length === 0 ? (
          <Empty description="这一类没有图" />
        ) : (
          <ul className="stx-grid">
            {shown.map(target => (
              <Tile key={target.target_id} target={target} base={project.base_url} selected={chosen.has(target.target_id)} current={current === target.target_id}
                groupName={showGroups ? groupNames.get(target.group_id ?? '') ?? '没有参考组' : null} onOpen={open} onToggle={toggle} />
            ))}
          </ul>
        )}
      </div>
      {dragging && <div className="stx-drop-mask" aria-hidden="true"><p>松开就上传</p></div>}
    </section>
  );
}
