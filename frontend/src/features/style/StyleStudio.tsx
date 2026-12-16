import { useEffect, useState } from 'react';
import { App, Button, InputNumber, Popover, Segmented, Switch, Tooltip } from 'antd';
import { CloseOutlined, ExportOutlined, PauseCircleOutlined, PlayCircleOutlined, SettingOutlined, WarningOutlined } from '@ant-design/icons';
import { styleApi } from './api';
import ExportDialog from './ExportDialog';
import { StyleIcon } from './icons';
import { progressText, scopeTargets } from './logic';
import ProjectPicker from './ProjectPicker';
import ReferencePanel from './ReferencePanel';
import ReviewPane from './ReviewPane';
import RunDialog from './RunDialog';
import { useStyle } from './store';
import TargetGrid from './TargetGrid';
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

function Settings() {
  const project = useStyle(state => state.project)!;
  const { count, scale } = project.settings;
  const save = async (settings: { count?: number; scale?: number | null }) => {
    try { useStyle.getState().adopt(await styleApi.update(project.project_id, { settings })); } catch { /* 提示已由接口层弹出 */ }
  };
  const content = (
    <div className="stx-settings">
      <label>每张出几张候选
        <Segmented size="small" value={count} onChange={value => void save({ count: Number(value) })} options={[1, 2, 3, 4].map(value => ({ value, label: String(value) }))} />
      </label>
      <label>倍数
        <span className="stx-settings-row">
          <Switch size="small" checked={scale === null} onChange={auto => void save({ scale: auto ? null : project.groups[0]?.scale ?? 1.25 })} />
          <span>{scale === null ? '自动（按旧线宽）' : '手动'}</span>
          {scale !== null && <InputNumber size="small" min={0.25} max={4} step={0.05} value={scale} onChange={value => value && void save({ scale: value })} />}
        </span>
      </label>
      <p className="stx-muted">碎图和样例放大到这个倍数再交给模型，基线测试用的是 1.25×。只影响之后转的。</p>
    </div>
  );
  return (
    <Popover trigger="click" placement="bottomRight" content={content} title="设置">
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
