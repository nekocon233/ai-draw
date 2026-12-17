import { useEffect, useState } from 'react';
import { App, Button, InputNumber, Popover, Segmented, Slider, Switch, Tooltip } from 'antd';
import { CloseOutlined, ExportOutlined, PauseCircleOutlined, PlayCircleOutlined, SettingOutlined, WarningOutlined } from '@ant-design/icons';
import { styleApi } from './api';
import ExportDialog from './ExportDialog';
import { StyleIcon } from './icons';
import { postOf, progressText, refiningText, scopeTargets } from './logic';
import ProjectPicker from './ProjectPicker';
import ReferencePanel from './ReferencePanel';
import ReviewPane from './ReviewPane';
import RunDialog from './RunDialog';
import { useStyle } from './store';
import TargetGrid from './TargetGrid';
import type { Palette, PostSettings } from './types';
import './style.css';

function ProjectName() {
  const project = useStyle(state => state.project)!;
  const [editing, setEditing] = useState(false), [draft, setDraft] = useState(project.name);
  const finish = async (keep: boolean) => {
    setEditing(false);
    const name = draft.trim();
    if (!keep || !name || name === project.name) { setDraft(project.name); return; }
    try { useStyle.getState().adopt(await styleApi.update(project.project_id, { name })); } catch { setDraft(project.name); }
  };
  if (!editing) return <button type="button" className="stx-name" onClick={() => { setDraft(project.name); setEditing(true); }} title="改名">{project.name}</button>;
  return (
    <input className="stx-name" aria-label="工程名" autoFocus maxLength={80} value={draft} onChange={event => setDraft(event.target.value)}
      onFocus={event => event.target.select()} onBlur={() => void finish(true)}
      onKeyDown={event => { event.stopPropagation(); if (event.key === 'Enter') void finish(true); if (event.key === 'Escape') void finish(false); }} />
  );
}

const COLOR_NOTES: Record<PostSettings['colors'], string> = {
  examples: '参考图里有的颜色照参考图的变化换，所有碎图一致，参考图里没变的也不变；参考图里没有的颜色（特效等）用模型画的。',
  model: '全用模型画的颜色（每种原色取这张里模型画的主色）。每张单独配色，同一种颜色在不同碎图之间会有差别。',
  original: '保持原图的颜色，只换线条。',
};

/** 每个参考组的样例里学到的换色：成品按这张表换，所以每张颜色一致。 */
function PaletteList() {
  const project = useStyle(state => state.project)!;
  const [palettes, setPalettes] = useState<Record<string, Palette>>({});
  // 样例换了（文件名带内容编码），重新取一次
  const signature = project.groups.map(group => `${group.id}=${group.examples.map(example => example.new).join('+')}`).join('|');
  useEffect(() => {
    let alive = true;
    for (const entry of signature ? signature.split('|') : []) {
      const id = entry.split('=')[0];
      styleApi.palette(project.project_id, id).then(palette => { if (alive) setPalettes(previous => ({ ...previous, [id]: palette })); }).catch(() => undefined);
    }
    return () => { alive = false; };
  }, [project.project_id, signature]);
  const shown = project.groups.filter(group => group.examples.length && palettes[group.id]);
  if (!shown.length) return null;
  return (
    <div className="stx-palettes">
      {shown.map(group => {
        const palette = palettes[group.id];
        return (
          <div key={group.id} className="stx-palette">
            <span>{project.groups.length > 1 ? `「${group.name}」学到的换色` : '参考图里学到的换色'}</span>
            {palette.changes.length || palette.ink ? (
              <ul>
                {palette.ink && <li title={`描线 ${palette.ink_old ?? ''} → ${palette.ink}`}><i className="stx-swatch" style={{ background: palette.ink_old ?? '#000' }} />→<i className="stx-swatch" style={{ background: palette.ink }} />描线</li>}
                {palette.changes.map(change => (
                  <li key={change.old} title={`${change.old} → ${change.new}`}><i className="stx-swatch" style={{ background: change.old }} />→<i className="stx-swatch" style={{ background: change.new }} /></li>
                ))}
              </ul>
            ) : <p className="stx-muted">参考图里没有明显的换色</p>}
          </div>
        );
      })}
    </div>
  );
}

function Settings() {
  const project = useStyle(state => state.project)!;
  const { count, scale } = project.settings;
  const post = postOf(project.settings), composed = post.mode === 'compose';
  const [texture, setTexture] = useState<number | null>(null);  // 拖动中的值，松手才保存
  const save = async (settings: { count?: number; scale?: number | null; post?: Partial<PostSettings> }) => {
    try { useStyle.getState().adopt(await styleApi.update(project.project_id, { settings })); } catch { /* 提示已由接口层弹出 */ }
  };
  const content = (
    <div className="stx-settings">
      <div className="stx-settings-field"><span>每张出几张候选</span>
        <Segmented size="small" aria-label="每张出几张候选" value={count} onChange={value => void save({ count: Number(value) })} options={[1, 2, 3, 4].map(value => ({ value, label: String(value) }))} />
      </div>
      <div className="stx-settings-field"><span>倍数</span>
        <span className="stx-settings-row">
          <Switch size="small" aria-label="按旧线宽自动定倍数" checked={scale === null} onChange={auto => void save({ scale: auto ? null : project.groups[0]?.scale ?? 1.25 })} />
          <span>{scale === null ? '自动（按旧线宽）' : '手动'}</span>
          {scale !== null && <InputNumber size="small" aria-label="倍数" min={0.25} max={4} step={0.05} value={scale} onChange={value => value && void save({ scale: value })} />}
        </span>
      </div>
      <p className="stx-muted">碎图和样例放大到这个倍数再交给模型，基线测试用的是 1.25×。只影响之后转的。</p>
      <hr className="stx-settings-rule" />
      <div className="stx-settings-field"><span>成品</span>
        <Segmented size="small" block aria-label="成品" value={post.mode} onChange={value => void save({ post: { mode: value as PostSettings['mode'] } })}
          options={[{ value: 'compose', label: '只换线条（推荐）' }, { value: 'raw', label: '用模型的图' }]} />
      </div>
      <p className="stx-muted">{composed
        ? '线用模型画的新描线并清理干净，轮廓和透明边按原图：没有毛边。颜色按下面选的来，整块平涂。'
        : '直接用模型画的图，只套原图的透明边：会有模型加的纹理和毛边，颜色每张略有不同。'}</p>
      <div className="stx-settings-field"><span>颜色</span>
        <Segmented size="small" block aria-label="颜色" disabled={!composed} value={post.colors} onChange={value => void save({ post: { colors: value as PostSettings['colors'] } })}
          options={[{ value: 'examples', label: '按参考图' }, { value: 'model', label: '模型画的' }, { value: 'original', label: '保持原图' }]} />
      </div>
      {composed && <p className="stx-muted">{COLOR_NOTES[post.colors]}</p>}
      <div className="stx-settings-field"><span>填色纹理</span>
        <Slider aria-label="填色纹理" disabled={!composed} min={0} max={1} step={0.1} value={texture ?? post.texture} marks={{ 0: '平涂', 1: '模型画的' }}
          tooltip={{ formatter: value => (value ? `${Math.round(value * 100)}%` : '平涂') }}
          onChange={setTexture} onChangeComplete={value => { setTexture(null); if (value !== post.texture) void save({ post: { texture: value } }); }} />
      </div>
      <div className="stx-settings-field"><span>漏掉的线</span>
        <span className="stx-settings-row">
          <Switch size="small" aria-label="模型漏掉的线按原图补上" disabled={!composed} checked={post.restore} onChange={restore => void save({ post: { restore } })} />
          <span>按原图补上</span>
        </span>
      </div>
      {composed && post.colors === 'examples' && <PaletteList />}
      <p className="stx-muted">改了成品设置，已经转好的会按新设置重新处理，不再调用 GPT。</p>
    </div>
  );
  return (
    // bottom 放不下时 antd 会左右平移（bottomRight 只会翻转，手机上左边出屏）
    <Popover trigger="click" placement="bottom" content={content} title="设置">
      <button type="button" className="stx-bar-button" aria-label="设置"><SettingOutlined aria-hidden="true" /><span className="stx-bar-label">设置</span></button>
    </Popover>
  );
}

function TopBar() {
  const { modal } = App.useApp();
  const status = useStyle(state => state.status), project = useStyle(state => state.project);
  const ready = status === 'ready' && project;
  const { close, showProjects, setDialog, adopt } = useStyle.getState();
  const progress = ready ? progressText(project.counts, project.queue) : null;
  const refining = ready ? refiningText(project.counts) : null;
  const queued = project?.counts.queued ?? 0;
  const missing = ready ? scopeTargets(project.targets, 'missing').length : 0;
  const stop = () => modal.confirm({
    title: '停下排队中的？', content: `撤掉还在排队的 ${queued} 张；正在转的那几张做完，结果照样留着。`, okText: '停下', cancelText: '继续转',
    onOk: async () => { adopt(await styleApi.stop(project!.project_id)); },
  });
  const back = ready || status === 'loading' || status === 'failed' ? { go: showProjects, label: '回到全部工程' } : { go: close, label: '回到聊天' };
  return (
    <header className="stx-topbar">
      <Tooltip title={back.label}>
        <button type="button" className="stx-home" aria-label={`风格迁移，${back.label}`} onClick={back.go}><StyleIcon className="stx-logo" /><strong className="stx-brand">风格迁移</strong></button>
      </Tooltip>
      {ready && <><span className="stx-slash" aria-hidden="true">/</span><ProjectName /></>}
      <span className="stx-spacer" />
      {ready && project.queue.paused && (
        <Tooltip title={`${project.queue.resume_in} 秒后自动继续`}><span className="stx-paused" role="status"><WarningOutlined aria-hidden="true" /> {project.queue.reason}</span></Tooltip>
      )}
      {ready && progress && <span className="stx-progress" role="status">转换中 · {progress}</span>}
      {ready && refining && <span className="stx-progress" role="status">{refining}</span>}
      {ready && (
        <>
          <Settings />
          {queued > 0 && <button type="button" className="stx-bar-button" aria-label="停下" onClick={stop}><PauseCircleOutlined aria-hidden="true" /><span className="stx-bar-label">停下</span></button>}
          <Button type="primary" icon={<PlayCircleOutlined />} disabled={!project.targets.length} aria-label={missing ? `开始转换（${missing} 张）` : '开始转换'}
            onClick={() => setDialog({ kind: 'run', scope: missing ? 'missing' : 'failed' })}>
            <span className="stx-bar-label">{missing ? `开始转换（${missing} 张）` : '开始转换'}</span>
          </Button>
          <button type="button" className="stx-bar-button" aria-label="导出" disabled={!project.targets.length} onClick={() => setDialog({ kind: 'export' })}><ExportOutlined aria-hidden="true" /><span className="stx-bar-label">导出</span></button>
        </>
      )}
      <Tooltip title="回到聊天"><button type="button" className="stx-icon-button" aria-label="关闭风格迁移" onClick={close}><CloseOutlined /></button></Tooltip>
    </header>
  );
}

function Workspace() {
  const current = useStyle(state => state.current);
  return (
    <div className={`stx-workspace${current ? ' has-review' : ''}`}>
      <ReferencePanel />
      <TargetGrid />
      <ReviewPane />
    </div>
  );
}

export default function StyleStudio() {
  const status = useStyle(state => state.status), dialog = useStyle(state => state.dialog);
  const project = useStyle(state => state.project);
  const close = () => useStyle.getState().setDialog(null);
  // 打开时页面不滚动，关掉还原
  useEffect(() => {
    const previous = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => { document.body.style.overflow = previous; };
  }, []);
  return (
    <div className="stx" role="dialog" aria-modal="true" aria-label="风格迁移">
      <TopBar />
      {status === 'ready' && project ? <Workspace /> : <ProjectPicker />}
      {status === 'ready' && project && dialog?.kind === 'run' && <RunDialog scope={dialog.scope} onClose={close} />}
      {status === 'ready' && project && dialog?.kind === 'export' && <ExportDialog onClose={close} />}
    </div>
  );
}
