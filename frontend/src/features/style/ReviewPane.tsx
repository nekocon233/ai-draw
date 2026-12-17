import { useEffect, useRef, useState, type CSSProperties } from 'react';
import { App, Button, Dropdown, Segmented, Select, Spin, Tooltip } from 'antd';
import { CloseOutlined, DownloadOutlined, EllipsisOutlined, LeftOutlined, ReloadOutlined, RightOutlined, UploadOutlined } from '@ant-design/icons';
import { saveBlob } from '../live2d/download';
import { styleApi } from './api';
import { choiceOf, metricsText, rawOf, visibleTargets } from './logic';
import { useStyle, type Backdrop, type Compare, type Zoom } from './store';
import type { Candidate, Target } from './types';

const COMPARES: { value: Compare; label: string }[] = [
  { value: 'slider', label: '滑块' }, { value: 'side', label: '并排' }, { value: 'lines', label: '叠旧线' }, { value: 'result', label: '只看结果' },
  { value: 'raw', label: '模型原图' },
];
const BACKDROPS: { value: Backdrop; label: string }[] = [{ value: 'checker', label: '棋盘格' }, { value: 'white', label: '白' }, { value: 'dark', label: '黑' }];
const ZOOMS: { value: string; label: string }[] = [{ value: 'fit', label: '适应' }, { value: '1', label: '1×' }, { value: '2', label: '2×' }];

const busy = (candidate: Candidate) => candidate.status === 'queued' || candidate.status === 'running';
/** 正在打字或拖滑块时，按键留给输入框。单选框、复选框（对比方式、底色那几排）不算：点过它们以后快捷键照样能用。 */
const typing = (target: EventTarget | null) => target instanceof HTMLElement && (
  target.isContentEditable || /^(TEXTAREA|SELECT)$/.test(target.tagName)
  || (target instanceof HTMLInputElement && !['radio', 'checkbox', 'button'].includes(target.type)));
/** 焦点在弹窗或下拉菜单里时，方向键和数字键留给它们。 */
const inPopup = () => Boolean(document.activeElement?.closest('.ant-modal, .ant-dropdown, .ant-select-dropdown, .ant-popover'));

/** 按网格现在的顺序翻到上一张或下一张。 */
function step(direction: -1 | 1, from: string): boolean {
  const state = useStyle.getState();
  if (!state.project) return false;
  const list = visibleTargets(state.project.targets, state.filter, state.sort), at = list.findIndex(item => item.target_id === from);
  const next = list[at + direction];
  if (next) state.setCurrent(next.target_id);
  return Boolean(next);
}

function Picture({ src, target, zoom, className }: { src: string; target: Target; zoom: Zoom; className?: string }) {
  const style = zoom === 'fit' ? undefined : { width: target.width * zoom, maxWidth: 'none', maxHeight: 'none' };
  return <img src={src} alt="" className={className} style={style} draggable={false} />;
}

function CandidateCard({ candidate, index, base, chosen, viewing, onView }: {
  candidate: Candidate; index: number; base: string; chosen: 'picked' | 'auto' | null; viewing: boolean; onView: () => void;
}) {
  if (candidate.status === 'done') {
    return (
      <li>
        <button type="button" className={`stx-candidate${viewing ? ' is-viewing' : ''}${chosen ? ` is-${chosen}` : ''}`} onClick={onView} aria-pressed={viewing}
          aria-label={`第 ${index} 张候选${chosen === 'picked' ? '，已选' : chosen === 'auto' ? '，自动挑的' : ''}`}>
          <span className="stx-candidate-image stx-backdrop-checker"><img src={base + (candidate.thumbnail ?? candidate.file)} alt="" loading="lazy" /></span>
          <span className="stx-candidate-meta">
            <strong>{index}{chosen === 'picked' ? ' · 已选' : chosen === 'auto' ? ' · 自动挑的' : ''}</strong>
            {candidate.metrics?.ink && <i className="stx-swatch" style={{ background: candidate.metrics.ink }} title={`模型画的线色 ${candidate.metrics.ink}`} />}
          </span>
          <small>{metricsText(candidate)}</small>
          {candidate.flags.map(flag => <small key={flag.code} className={flag.code === 'large' ? 'stx-flag is-soft' : 'stx-flag'}>{flag.text}</small>)}
        </button>
      </li>
    );
  }
  return (
    <li>
      <div className={`stx-candidate is-${candidate.status}`}>
        <span className="stx-candidate-image">{busy(candidate) ? <Spin size="small" /> : '×'}</span>
        <strong>{candidate.status === 'running' ? '正在转' : candidate.status === 'queued' ? '排队中' : '失败'}</strong>
        {candidate.error && <small className={candidate.status === 'failed' ? 'stx-flag' : undefined}>{candidate.error}</small>}
      </div>
    </li>
  );
}

function Review({ target }: { target: Target }) {
  const { message, modal } = App.useApp();
  const project = useStyle(state => state.project)!;
  const compare = useStyle(state => state.compare), backdrop = useStyle(state => state.backdrop), zoom = useStyle(state => state.zoom);
  const { setCompare, setBackdrop, setZoom, setCurrent, adopt } = useStyle.getState();
  const [viewing, setViewing] = useState<string | null>(null);
  const [split, setSplit] = useState(50);
  const [working, setWorking] = useState<string | null>(null);
  const manualInput = useRef<HTMLInputElement>(null);
  const base = project.base_url, choice = choiceOf(target);
  const done = target.candidates.filter(item => item.status === 'done');
  const shownCandidate = viewing && viewing !== 'manual' ? done.find(item => item.candidate_id === viewing) ?? null : null;
  const result = viewing === 'manual' ? target.manual : shownCandidate ? shownCandidate.file : choice.file;
  // 模型画的原图（没有再处理），和成品对照着看
  const raw = viewing === 'manual' ? null : rawOf(shownCandidate ?? (choice.kind === 'manual' ? null : choice.candidate));
  const pending = target.candidates.filter(busy).length;
  const group = project.groups.find(item => item.id === target.group_id);

  const act = async (key: string, work: () => Promise<unknown>) => {
    setWorking(key);
    try { await work(); } catch { /* 提示已由接口层弹出 */ }
    setWorking(null);
  };
  const pick = (candidateId: string | null) => act('pick', async () => {
    adopt(await styleApi.updateTargets(project.project_id, { picks: { [target.target_id]: candidateId } }));
    setViewing(null);
  });
  const again = () => act('again', async () => {
    adopt(await styleApi.run(project.project_id, { target_ids: [target.target_id], count: project.settings.count }));
    message.success(`再出 ${project.settings.count} 张，已排进队列`);
  });
  const manual = (file: File | undefined) => file && act('manual', async () => { adopt(await styleApi.uploadManual(project.project_id, target.target_id, file)); setViewing(null); });
  const toExample = () => act('example', async () => {
    adopt(await styleApi.toExample(project.project_id, target.target_id));
    message.success(`加进了参考组「${group?.name ?? ''}」`);
  });
  const download = () => act('download', async () => {
    if (!result) return;
    const response = await fetch(base + result);
    saveBlob(await response.blob(), target.name.split('/').pop() ?? 'result.png');
  });
  const remove = () => modal.confirm({
    title: `删除「${target.name}」？`, content: '原图和转好的结果一起删除，不能恢复。', okText: '删除', cancelText: '取消', okButtonProps: { danger: true },
    onOk: async () => { adopt(await styleApi.removeTargets(project.project_id, [target.target_id])); setCurrent(null); },
  });

  // 键盘：左右翻页，数字键选第几张候选，R 再出几张，Esc 关掉
  const keys = useRef({ pick, again, done, target });
  useEffect(() => { keys.current = { pick, again, done, target }; });
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (typing(event.target) || event.metaKey || event.ctrlKey || event.altKey || inPopup()) return;
      const { pick: choose, again: more, done: ready, target: now } = keys.current;
      if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
        // 焦点在对比方式那几排上时，Segmented 自己也会用方向键换选项：在捕获阶段先拦下
        event.preventDefault();
        event.stopPropagation();
        step(event.key === 'ArrowLeft' ? -1 : 1, now.target_id);
      } else if (/^[1-9]$/.test(event.key) && ready[Number(event.key) - 1]) {
        void choose(ready[Number(event.key) - 1].candidate_id);
      } else if (event.key === 'r' || event.key === 'R') {
        void more();
      } else if (event.key === 'Escape') {
        useStyle.getState().setCurrent(null);
      }
    };
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, []);

  const original = <Picture src={base + target.file} target={target} zoom={zoom} />;
  const output = result ? <Picture src={base + result} target={target} zoom={zoom} /> : null;
  const scale = target.scale;
  return (
    <aside className="stx-panel stx-review" aria-label={`审核 ${target.name}`}>
      <header className="stx-review-head">
        <button type="button" className="stx-icon-button" aria-label="上一张" onClick={() => step(-1, target.target_id)}><LeftOutlined /></button>
        <div className="stx-review-title">
          <strong title={target.name}>{target.name}</strong>
          <small>{target.width}×{target.height}{scale ? ` · 按 ${scale.toFixed(2)}× 转` : ''}{target.has_alpha ? '' : ' · 不透明'}</small>
        </div>
        <button type="button" className="stx-icon-button" aria-label="下一张" onClick={() => step(1, target.target_id)}><RightOutlined /></button>
        <button type="button" className="stx-icon-button" aria-label="关闭审核" onClick={() => setCurrent(null)}><CloseOutlined /></button>
      </header>
      <div className="stx-view-bar">
        <Segmented size="small" value={compare} onChange={value => setCompare(value as Compare)} options={COMPARES} />
        <Segmented size="small" value={backdrop} onChange={value => setBackdrop(value as Backdrop)} options={BACKDROPS} />
        <Segmented size="small" value={String(zoom)} onChange={value => setZoom(value === 'fit' ? 'fit' : (Number(value) as Zoom))} options={ZOOMS} />
      </div>
      <div className={`stx-viewer stx-backdrop-${backdrop}${zoom === 'fit' ? ' is-fit' : ''}`}>
        {!output && <div className="stx-viewer-empty">{original}<p>{pending ? `正在转（${pending} 张）` : '还没有结果'}</p></div>}
        {output && compare === 'side' && <div className="stx-side"><figure>{original}<figcaption>原图</figcaption></figure><figure>{output}<figcaption>结果</figcaption></figure></div>}
        {output && compare === 'slider' && (
          <div className="stx-slider" style={{ '--split': `${split}%` } as CSSProperties}>
            {original}
            <Picture src={base + result} target={target} zoom={zoom} className="stx-over" />
            <input type="range" min={0} max={100} value={split} onChange={event => setSplit(Number(event.target.value))} aria-label="左边原图、右边结果的分界" />
          </div>
        )}
        {output && compare === 'lines' && <div className="stx-stack">{output}{target.lines && <Picture src={base + target.lines} target={target} zoom={zoom} className="stx-lines" />}</div>}
        {output && compare === 'result' && <div className="stx-stack">{output}</div>}
        {output && compare === 'raw' && (
          <div className="stx-side">
            <figure>{raw ? <Picture src={base + raw} target={target} zoom={zoom} /> : original}<figcaption>{raw ? '模型画的' : '原图（这张没有模型原图）'}</figcaption></figure>
            <figure>{output}<figcaption>成品</figcaption></figure>
          </div>
        )}
      </div>
      <div className="stx-review-body">
        <ul className="stx-candidates" aria-label="候选">
          {target.manual && (
            <li>
              <button type="button" className={`stx-candidate is-manual${viewing === 'manual' || (!viewing && choice.kind === 'manual') ? ' is-viewing' : ''}`} onClick={() => setViewing('manual')}>
                <span className="stx-candidate-image stx-backdrop-checker"><img src={base + target.manual} alt="" loading="lazy" /></span>
                <strong>手修版</strong><small>导出时优先用它</small>
              </button>
            </li>
          )}
          {target.candidates.filter(item => item.status !== 'cancelled').map(candidate => (
            <CandidateCard key={candidate.candidate_id} candidate={candidate} base={base}
              index={done.indexOf(candidate) + 1}
              chosen={target.picked_id === candidate.candidate_id ? 'picked' : !target.picked_id && target.auto_id === candidate.candidate_id ? 'auto' : null}
              viewing={viewing ? viewing === candidate.candidate_id : choice.candidate?.candidate_id === candidate.candidate_id && choice.kind !== 'manual'}
              onView={() => setViewing(candidate.candidate_id)} />
          ))}
        </ul>
        {!target.candidates.length && !target.manual && <p className="stx-muted">还没转过。点下面的「转这一张」，或者在顶栏一起转。</p>}
        <div className="stx-review-actions">
          {shownCandidate && target.picked_id !== shownCandidate.candidate_id && (
            <Button type="primary" loading={working === 'pick'} onClick={() => void pick(shownCandidate.candidate_id)}>选用这张</Button>
          )}
          {target.picked_id && <Button loading={working === 'pick'} onClick={() => void pick(null)}>改回自动挑</Button>}
          <Tooltip title={group?.usable ? `按设置出 ${project.settings.count} 张（R）` : '这一组还没有可用的样例'}>
            <Button icon={<ReloadOutlined />} loading={working === 'again'} disabled={!group?.usable} onClick={() => void again()}>
              {target.candidates.length ? `再出 ${project.settings.count} 张` : '转这一张'}
            </Button>
          </Tooltip>
          <Button icon={<UploadOutlined />} loading={working === 'manual'} onClick={() => manualInput.current?.click()}>{target.manual ? '换手修版' : '上传手修版'}</Button>
          <input ref={manualInput} type="file" accept="image/png" hidden onChange={event => { void manual(event.target.files?.[0]); event.target.value = ''; }} />
          <Dropdown trigger={['click']} menu={{
            items: [
              { key: 'example', label: '设为样例（原图和这张结果作为一对样例）', disabled: !result },
              { key: 'download', label: '下载这张结果', icon: <DownloadOutlined />, disabled: !result },
              ...(target.manual ? [{ key: 'unmanual', label: '删掉手修版' }] : []),
              { type: 'divider' as const },
              { key: 'remove', label: '删除这张图', danger: true },
            ],
            onClick: ({ key }) => {
              if (key === 'example') void toExample();
              else if (key === 'download') void download();
              else if (key === 'unmanual') void act('manual', async () => adopt(await styleApi.removeManual(project.project_id, target.target_id)));
              else remove();
            },
          }}>
            <Button icon={<EllipsisOutlined />} aria-label="更多操作" />
          </Dropdown>
        </div>
        {project.groups.length > 1 && (
          <label className="stx-review-group">参考组
            <Select size="small" value={target.group_id ?? undefined} placeholder="没有参考组" style={{ minWidth: 140 }}
              onChange={(value: string) => void act('group', async () => adopt(await styleApi.updateTargets(project.project_id, { target_ids: [target.target_id], group_id: value })))}
              options={project.groups.map(item => ({ value: item.id, label: item.name }))} />
          </label>
        )}
        <p className="stx-muted stx-keys">← → 翻页 · 数字键选第几张 · R 再出 · Esc 关掉</p>
      </div>
    </aside>
  );
}

export default function ReviewPane() {
  const target = useStyle(state => state.project?.targets.find(item => item.target_id === state.current) ?? null);
  if (!target) {
    return (
      <aside className="stx-panel stx-review is-empty" aria-label="审核">
        <p>点中间的一张图，在这里对比原图和结果、挑候选。</p>
        <p className="stx-muted">有问题的图会排在前面，并写明是哪里有问题。</p>
      </aside>
    );
  }
  return <Review key={target.target_id} target={target} />;
}
