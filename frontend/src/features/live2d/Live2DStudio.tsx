import { lazy, Suspense, useCallback, useEffect, useState } from 'react';
import { App, ConfigProvider } from 'antd';
import { CheckCircleOutlined, CloseOutlined, ExclamationCircleOutlined, ExportOutlined, FolderOpenOutlined, SyncOutlined } from '@ant-design/icons';
import Tooltip from './StudioTooltip';
import { addKeys, deleteKey } from './actions';
import { live2dApi } from './api';
import { clock } from './clock';
import { RedoIcon, StudioIcon, UndoIcon } from './icons';
import Inspector from './Inspector';
import PartsPanel from './PartsPanel';
import ProjectMenu from './ProjectMenu';
import ProjectPicker from './ProjectPicker';
import ViewControls from './ViewControls';
import { useJobs } from './create/jobStore';
import { jobsApi } from './create/jobsApi';
import type { StageController } from './stageController';
import StageView from './StageView';
import { currentAction, currentDocument, stage, useStudio, type SaveState } from './store';
import TimelineBar from './TimelineBar';
import { durationOf, frameAt, isRows } from './timeline';
import type { Part } from './types';
import './Live2DStudio.css';

const PartPainter = lazy(() => import('./PartPainter'));
const ExportDialog = lazy(() => import('./ExportDialog'));
const CreateWizard = lazy(() => import('./create/CreateWizard'));
const ActionJobDialog = lazy(() => import('./create/ActionJobDialog'));

const THEME = {
  token: { colorPrimary: '#d6336c', colorPrimaryHover: '#e8437f', colorPrimaryActive: '#b82a5b', colorTextLightSolid: '#ffffff', borderRadius: 8 },
  components: {
    Switch: { colorPrimary: '#d6336c', colorPrimaryHover: '#e8437f' },
    Checkbox: { colorPrimary: '#d6336c', colorPrimaryHover: '#e8437f', colorWhite: '#ffffff' },
    Segmented: { itemSelectedBg: '#d6336c', itemSelectedColor: '#ffffff' },
  },
};

const SAVE_LABEL: Record<SaveState, string> = { saved: '已保存', dirty: '有改动', saving: '正在保存', failed: '没有保存，点这里重试', conflict: '别处改过，点这里载入最新' };

function SaveBadge() {
  const { modal } = App.useApp();
  const state = useStudio(current => current.saveState), project = useStudio(current => current.project);
  const { save, loadProject } = useStudio.getState();
  const label = SAVE_LABEL[state], icon = state === 'saving' ? <SyncOutlined spin /> : state === 'failed' || state === 'conflict' ? <ExclamationCircleOutlined /> : <CheckCircleOutlined />;
  if (state !== 'failed' && state !== 'conflict') return <span className={`l2d-save is-${state}`} role="status">{icon} {label}</span>;
  const act = () => {
    if (state === 'failed') { useStudio.setState({ saveState: 'dirty' }); void save(); return; }
    modal.confirm({
      title: '载入最新版本？', content: '这个工程在别的窗口改过。载入后，这里还没保存的改动会丢掉。', okText: '载入最新', cancelText: '先不',
      onOk: () => { if (project) void loadProject(project.project_id); },
    });
  };
  return <button type="button" className={`l2d-save is-${state}`} onClick={act}>{icon} {label}</button>;
}

function ProjectName() {
  const name = useStudio(state => state.project?.name ?? ''), rename = useStudio(state => state.rename);
  const [draft, setDraft] = useState<string | null>(null);
  if (draft === null) return <Tooltip title="点一下改名"><button type="button" className="l2d-name" onClick={() => setDraft(name)}>{name}</button></Tooltip>;
  const finish = (keep: boolean) => { if (keep) rename(draft); setDraft(null); };
  return (
    <input
      className="l2d-name" aria-label="工程名" autoFocus maxLength={80} value={draft} onChange={event => setDraft(event.target.value)} onFocus={event => event.target.select()} onBlur={() => finish(true)}
      onKeyDown={event => { event.stopPropagation(); if (event.key === 'Enter') finish(true); if (event.key === 'Escape') finish(false); }}
    />
  );
}

function TopBar() {
  const { modal } = App.useApp(), [exporting, setExporting] = useState(false);
  const status = useStudio(state => state.status), ready = status === 'ready', creating = status === 'creating', jobName = useJobs(state => state.job?.name);
  const undoLabel = useStudio(state => state.history?.past.at(-1)?.label), redoLabel = useStudio(state => state.history?.future[0]?.label);
  const { undo, redo, leave } = useStudio.getState();
  const go = async (target: 'chat' | 'projects') => {
    if (await leave(target)) return;
    modal.confirm({
      title: '还有改动没有保存', content: '现在离开，这些改动会丢掉。', okText: '不保存，离开', cancelText: '留下', okButtonProps: { danger: true },
      onOk: () => { void leave(target, true); },
    });
  };
  // 左上角往回退一级：工程和制作任务回到列表，列表回到聊天
  const back = ready || creating || status === 'loading' ? { target: 'projects', label: '回到全部工程' } as const : { target: 'chat', label: '回到聊天' } as const;
  return (
    <header className="l2d-topbar">
      <Tooltip title={back.label}>
        <button type="button" className="l2d-home" aria-label={`Live2D Studio，${back.label}`} onClick={() => void go(back.target)}><StudioIcon className="l2d-logo" /><strong className="l2d-brand">Live2D Studio</strong></button>
      </Tooltip>
      {ready && <><span className="l2d-slash" aria-hidden="true">/</span><ProjectName /><ViewControls /></>}
      {creating && <><span className="l2d-slash" aria-hidden="true">/</span><span className="l2d-crumb">{jobName ?? '从图片新建'}</span></>}
      <span className="l2d-spacer" />
      {creating && <button type="button" className="l2d-bar-button" onClick={() => void go('projects')}><FolderOpenOutlined aria-hidden="true" /> 全部工程</button>}
      {ready && (
        <>
          <Tooltip title={undoLabel ? `撤销：${undoLabel}` : '没有可以撤销的'}><button type="button" className="l2d-icon-button" aria-label="撤销" disabled={!undoLabel} onClick={undo}><UndoIcon /></button></Tooltip>
          <Tooltip title={redoLabel ? `重做：${redoLabel}` : '没有可以重做的'}><button type="button" className="l2d-icon-button" aria-label="重做" disabled={!redoLabel} onClick={redo}><RedoIcon /></button></Tooltip>
          <SaveBadge />
          <button type="button" className="l2d-bar-button" onClick={() => void go('projects')}><FolderOpenOutlined aria-hidden="true" /> 打开</button>
          <ProjectMenu />
          <button type="button" className="l2d-export-button" onClick={() => { useStudio.getState().setPlaying(false); setExporting(true); }}><ExportOutlined aria-hidden="true" /> 导出</button>
          {exporting && <Suspense fallback={null}><ExportDialog onClose={() => setExporting(false)} /></Suspense>}
        </>
      )}
      <Tooltip title="回到聊天"><button type="button" className="l2d-icon-button" aria-label="关闭 Live2D Studio" onClick={() => void go('chat')}><CloseOutlined /></button></Tooltip>
    </header>
  );
}

/** 删掉当前参数在播放头处的关键帧。 */
function removeKeyHere() {
  const field = useStudio.getState().field, action = currentAction(), channel = field && action?.channels[field[0]];
  if (!field || !action || !isRows(channel ?? undefined)) return;
  const frame = frameAt(action, clock.get().time), row = (channel as number[][]).find(item => Math.abs(item[0] - frame) < .3);
  if (row) deleteKey(field[0], row[0]);
}

const typing = (target: EventTarget | null) => target instanceof HTMLElement && (target.isContentEditable || (target.matches('input, textarea, select, [role="combobox"]') && !target.matches('input[type="range"]')));

/** AI 做好的新动作已经并进服务器上的工程：收进打开着的这一份，告诉用户。 */
function useArrivals(projectId: string) {
  const { notification } = App.useApp(), arrivals = useJobs(state => state.arrivals);
  useEffect(() => {
    for (const job of arrivals) {
      useJobs.getState().takeArrival(job.job_id);
      if (job.project_id !== projectId || !job.action) continue;
      const name = job.action;
      void Promise.all([live2dApi.get(projectId), jobsApi.get(job.job_id)]).then(async ([detail, full]) => {
        const base = full.report?.revision?.[0];
        const taken = base !== undefined && await useStudio.getState().absorbAction(detail, base, name, job.name);
        notification[taken ? 'success' : 'warning']({
          key: `live2d-action-${job.job_id}`, title: 'Live2D Studio', duration: taken ? 10 : 0,
          description: taken ? `AI 做的新动作“${job.name}”已经加进来，正在播放。不满意可以撤销，或者直接改关键帧。` : `新动作“${job.name}”已经存进工程，但这里打开的不是最新的一版。先保存好手上的改动，再从“打开”里重新载入这个工程。`,
        });
      }, () => undefined);
    }
  }, [arrivals, projectId, notification]);
}

function Workspace() {
  const project = useStudio(state => state.project)!;
  const [painting, setPainting] = useState<Part | null>(null);
  const actionView = useJobs(state => state.actionView);
  const keep = useCallback((created: StageController | null) => { stage.controller = created; }, []);
  useArrivals(project.project_id);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const state = useStudio.getState(), command = event.ctrlKey || event.metaKey, key = event.key.toLowerCase();
      const dialog = [...document.querySelectorAll('.ant-modal-wrap:not([style*="display: none"])')].pop();
      if (typing(event.target)) return;
      if (dialog) {
        // 弹窗只认焦点在它里面时的 Esc。刚打开时，或点过的按钮换成进度条以后，焦点可能在外面
        if (key === 'escape' && !dialog.contains(event.target as Node)) dialog.querySelector<HTMLElement>('.ant-modal-close')?.click();
        return;
      }
      if (command && key === 'z') { event.preventDefault(); if (event.shiftKey) state.redo(); else state.undo(); return; }
      if (command && key === 'y') { event.preventDefault(); state.redo(); return; }
      if (command && key === 's') { event.preventDefault(); void state.save(); return; }
      if (command || event.altKey) return;
      const action = currentAction(), step = key === 'arrowleft' ? -1 : key === 'arrowright' ? 1 : 0;
      if (step && action && !(event.target instanceof HTMLInputElement)) {
        event.preventDefault();
        state.setPlaying(false);
        clock.set({ ...clock.get(), time: Math.min(durationOf(action), Math.max(0, (Math.round(frameAt(action, clock.get().time)) + step) / action.fps)) });
        return;
      }
      const shortcuts: Record<string, () => void> = {
        ' ': () => state.setPlaying(!state.playing), g: () => state.toggle('guides'), v: () => state.setTool('select'), r: () => state.setTool('rig'), m: () => state.setTool('mesh'), h: () => state.setTool('hand'),
        k: addKeys, delete: removeKeyHere, backspace: removeKeyHere,
        '0': () => stage.controller?.fit(), '1': () => stage.controller?.actualSize(), '+': () => stage.controller?.zoomBy(1.2), '=': () => stage.controller?.zoomBy(1.2), '-': () => stage.controller?.zoomBy(1 / 1.2),
        escape: () => state.select(null),
      };
      // 焦点在按钮上时，空格是按那个按钮
      if (key === ' ' && event.target instanceof HTMLButtonElement) return;
      if (shortcuts[key]) { event.preventDefault(); shortcuts[key](); }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  // 还没有缩略图的工程，打开几秒后补一张
  useEffect(() => {
    if (project.thumbnail) return;
    const timer = window.setTimeout(() => {
      stage.controller?.thumbnail()?.toBlob(blob => {
        if (blob) live2dApi.uploadThumbnail(project.project_id, blob).then(({ thumbnail }) => {
          const current = useStudio.getState().project;
          if (current?.project_id === project.project_id) useStudio.setState({ project: { ...current, thumbnail } });
        }, () => undefined);
      }, 'image/png');
    }, 4000);
    return () => window.clearTimeout(timer);
  }, [project.project_id, project.thumbnail]);

  return (
    <div className="l2d-workspace">
      <PartsPanel baseUrl={project.base_url} />
      <div className="l2d-middle"><StageView baseUrl={project.base_url} onController={keep} /><TimelineBar /></div>
      <Inspector baseUrl={project.base_url} onPaint={setPainting} />
      {actionView && <Suspense fallback={null}><ActionJobDialog key={actionView} jobId={actionView} onClose={() => useJobs.getState().viewAction(null)} /></Suspense>}
      {painting && (
        <Suspense fallback={<div className="lazy-component-loading" role="status">正在打开画板...</div>}>
          <PartPainter key={painting.id} part={painting} character={currentDocument()!.character} baseUrl={project.base_url} sourceUrl={project.source_image} onClose={() => setPainting(null)} />
        </Suspense>
      )}
    </div>
  );
}

export default function Live2DStudio() {
  const status = useStudio(state => state.status), projectId = useStudio(state => state.project?.project_id);
  const unsaved = useStudio(state => state.saveState !== 'saved');
  useEffect(() => {
    if (!unsaved) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [unsaved]);
  return (
    <ConfigProvider theme={THEME}>
      <App component={false}>
        <div className="l2d" role="region" aria-label="Live2D Studio">
          <TopBar />
          {status === 'ready' && projectId ? <Workspace key={projectId} />
            : status === 'creating' ? <Suspense fallback={<div className="l2d-center" role="status">正在打开</div>}><CreateWizard /></Suspense>
              : <ProjectPicker />}
        </div>
      </App>
    </ConfigProvider>
  );
}
