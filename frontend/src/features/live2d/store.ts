import { create } from 'zustand';
import { absorbAction } from './absorb';
import { live2dApi } from './api';
import { clock } from './clock';
import { useJobs, type Draft } from './create/jobStore';
import type { JobDetail } from './create/plan';
import { readStudioLink, studioLink } from './deepLink';
import { findAction } from './document';
import { record, redo, startHistory, undo, type History } from './history';
import type { Player } from './engine';
import type { StageController } from './stageController';
import type { Action, FieldRef, ProjectDetail, StudioDocument, Values, ViewName, ViewSettings } from './types';

export type Tool = 'select' | 'rig' | 'mesh' | 'hand';
export type Backdrop = 'plain' | 'grid' | 'dark';
export type SaveState = 'saved' | 'dirty' | 'saving' | 'failed' | 'conflict';
type ProjectInfo = Omit<ProjectDetail, 'document'>;

interface StudioState {
  open: boolean;
  /** creating：正在看从图片新建的任务，内容在 create/jobStore.ts。 */
  status: 'picking' | 'loading' | 'ready' | 'failed' | 'creating';
  error: string | null;
  project: ProjectInfo | null;
  history: History<StudioDocument> | null;
  saveState: SaveState;
  selected: string | null;
  field: FieldRef | null;
  tool: Tool;
  /** 临时顶替的通道数值，点“添加关键帧”才写进动作。 */
  overrides: Values;
  playing: boolean;
  speed: number;
  loop: boolean;
  guides: boolean;
  solo: boolean;
  backdrop: Backdrop;
  /** 在画布上移动、旋转、缩放时，同组的部件一起动。 */
  together: boolean;

  openStudio: (projectId?: string | null, view?: ViewName) => void;
  /** 离开当前工程：先保存；没存上就留在原处并返回 false，force 时丢掉改动照样离开。 */
  leave: (target: 'chat' | 'projects', force?: boolean) => Promise<boolean>;
  loadProject: (projectId: string, view?: ViewName) => Promise<void>;
  switchView: (view: ViewName) => Promise<boolean>;
  setViewSettings: (settings: ViewSettings) => void;
  /** 用一张图新建；没有保存的工程会先保存。 */
  createFrom: (draft: Draft) => Promise<void>;
  openJob: (job: JobDetail | string) => Promise<void>;
  showProjects: () => void;
  adoptProject: (detail: ProjectDetail) => void;
  edit: (label: string, change: (document: StudioDocument) => StudioDocument, mergeKey?: string) => void;
  /**
   * AI 做好的新动作已经并进服务器上的工程（base 是并进去之前那一版）。打开着的正是那一版时，把新东西并进正在改的这一份，
   * 接着用服务器的新版本号，没保存的改动照常存；中间别处还改过时只能提示冲突。返回是否收进来了。
   */
  absorbAction: (detail: ProjectDetail, base: number, actionId: string, label: string) => Promise<boolean>;
  /** 等过上传之后再改：这期间换了工程就不写，返回 false。 */
  editIn: (projectId: string, label: string, change: (document: StudioDocument) => StudioDocument) => boolean;
  undo: () => void;
  redo: () => void;
  rename: (name: string) => void;
  save: () => Promise<void>;
  select: (partId: string | null) => void;
  setField: (field: FieldRef | null) => void;
  setTool: (tool: Tool) => void;
  setOverride: (channel: string, values: number[]) => void;
  setOverrides: (values: Values) => void;
  clearOverrides: (channel?: string) => void;
  setPlaying: (playing: boolean) => void;
  setSpeed: (speed: number) => void;
  setLoop: (loop: boolean) => void;
  setActive: (actionId: string) => void;
  toggle: (key: 'guides' | 'solo' | 'together') => void;
  setBackdrop: (backdrop: Backdrop) => void;
}

/** 正在画这个工程的播放器和画布。不放进状态：它们自己会变，界面不需要跟着重渲染。 */
export const stage: { player: Player | null; controller: StageController | null } = { player: null, controller: null };

const AUTOSAVE_MS = 1200;
let timer: number | undefined;
let saving: Promise<void> | null = null;
let pendingName: string | null = null;
let pendingViews: ViewSettings | null = null;
let loadToken = 0;

const syncUrl = (id: string | null, open: boolean, view?: ViewName) => {
  window.history?.replaceState(window.history.state, '', studioLink(window.location.href, id, open, view));
};

const blank = {
  selected: null, field: null, overrides: {}, playing: false, solo: false, saveState: 'saved' as SaveState, error: null,
};

export const useStudio = create<StudioState>((set, get) => {
  const schedule = () => {
    window.clearTimeout(timer);
    timer = window.setTimeout(() => void get().save(), AUTOSAVE_MS);
  };
  const changed = (history: History<StudioDocument>) => {
    if (history === get().history) return;
    set({ history, saveState: get().saveState === 'conflict' ? 'conflict' : 'dirty' });
    if (get().saveState !== 'conflict') schedule();
  };
  // 仅保留同一工程另一个朝向的撤销记录。切回时先取服务器的版本，不能覆盖别处或 AI 的修改。
  let parked: { id: string; revision: number; history: History<StudioDocument> } | null = null;
  const show = (detail: ProjectDetail, switching = false) => {
    const { document, ...project } = detail;
    const cached = switching && parked?.id === project.project_id && parked.revision === project.revision ? parked.history : null;
    const current = get();
    parked = switching && current.project && current.history
      ? { id: current.project.project_id, revision: current.project.revision, history: current.history } : null;
    pendingName = null;
    pendingViews = null;
    window.clearTimeout(timer);
    clock.set({ time: 0, values: {} });
    set({ ...blank, status: 'ready', project, history: cached ?? startHistory(document), playing: switching ? current.playing : true });
    syncUrl(project.views?.front ?? project.project_id, true, project.views ? project.view : undefined);
    void useJobs.getState().loadRedraws(project.project_id);
  };
  /** 换工程、去看任务之前，把正在改的工程存好放下。没存上就留在原处，顶栏会显示怎么回事。 */
  const putDown = async (): Promise<boolean> => !get().project || get().leave('projects');

  return {
    open: false, status: 'picking', project: null, history: null, tool: 'select', speed: 1, loop: true, guides: false, backdrop: 'plain', together: false, ...blank,

    openStudio: (projectId, view) => {
      set({ open: true });
      const current = get().project?.project_id;
      if (projectId && projectId !== current) void putDown().then(ok => { if (ok) void get().loadProject(projectId, view); });
      else if (current) {
        const project = get().project!;
        syncUrl(project.views?.front ?? current, true, project.views ? project.view : undefined);
      }
      else if (get().status === 'creating') syncUrl(useJobs.getState().job?.job_id ?? null, true);
      else { set({ status: 'picking' }); syncUrl(null, true); }
    },
    leave: async (target, force = false) => {
      if (!force) {
        await get().save();
        if (get().saveState !== 'saved') return false;
      }
      window.clearTimeout(timer);
      loadToken += 1;
      parked = null;
      if (get().status === 'creating') useJobs.getState().close();
      set({ ...blank, open: target === 'projects', project: null, history: null, status: 'picking' });
      syncUrl(null, target === 'projects');
      return true;
    },
    createFrom: async draft => {
      if (!await putDown()) { set({ open: true }); return; }
      useJobs.getState().startDraft(draft);
      set({ open: true, status: 'creating' });
      syncUrl(null, true);
    },
    openJob: async job => {
      if (!await putDown()) { set({ open: true }); return; }
      const id = typeof job === 'string' ? job : job.job_id;
      if (typeof job === 'string') void useJobs.getState().open(job);
      else useJobs.getState().adopt(job);
      set({ open: true, status: 'creating' });
      syncUrl(id, true);
    },
    showProjects: () => { void get().leave('projects'); },
    loadProject: async (projectId, view) => {
      const token = ++loadToken;
      if (get().status === 'creating') useJobs.getState().close();
      set({ ...blank, status: 'loading', project: null, history: null });
      try {
        const detail = await live2dApi.get(projectId, view);
        if (token === loadToken) show(detail);
      } catch (error) {
        if (token === loadToken) set({ status: 'failed', error: error instanceof Error ? error.message : '工程打不开' });
      }
    },
    switchView: async view => {
      const from = get().project;
      if (!from?.views || from.view === view) return false;
      const token = ++loadToken;
      await get().save();
      if (token !== loadToken || get().saveState !== 'saved') return false;
      const detail = await live2dApi.get(from.views[view]);
      // 等请求时仍可编辑、离开、切到别的工程。发生改动时保留原画布，让用户重试。
      if (token !== loadToken || get().project?.project_id !== from.project_id || get().saveState !== 'saved'
        || detail.views?.front !== from.views.front || detail.view !== view) return false;
      show(detail, true);
      return true;
    },
    setViewSettings: settings => {
      const { project, saveState } = get();
      if (!project?.views || saveState === 'conflict') return;
      pendingViews = settings;
      set({ project: { ...project, views: { ...project.views, ...settings } }, saveState: 'dirty' });
      schedule();
    },
    adoptProject: detail => { loadToken += 1; show(detail); },

    edit: (label, change, mergeKey) => {
      const history = get().history;
      if (history) changed(record(history, change(history.present), label, mergeKey ?? null));
    },
    absorbAction: async (detail, base, actionId, label) => {
      while (saving) await saving; // 正在存的那一次先有结果：它可能就是并进去之前的那一版
      const { project, history, saveState } = get();
      if (!project || !history || project.project_id !== detail.project_id) return false;
      if (project.revision !== base) {
        set({ saveState: 'conflict' });
        return false;
      }
      window.clearTimeout(timer);
      const clean = saveState === 'saved', next = record(history, absorbAction(history.present, detail.document, actionId), `AI 做的新动作“${label}”`, null);
      clock.set({ time: 0, values: {} });
      set({ history: next, overrides: {}, project: { ...project, revision: detail.revision, part_count: detail.part_count, updated_at: detail.updated_at }, saveState: clean ? 'saved' : 'dirty' });
      if (!clean) schedule();
      return true;
    },
    editIn: (projectId, label, change) => {
      if (get().project?.project_id !== projectId) return false;
      get().edit(label, change);
      return true;
    },
    undo: () => { const history = get().history; if (history) changed(undo(history)); },
    redo: () => { const history = get().history; if (history) changed(redo(history)); },
    rename: name => {
      const project = get().project;
      const clean = name.trim().slice(0, 80);
      if (!project || !clean || clean === project.name) return;
      pendingName = clean;
      set({ project: { ...project, name: clean }, saveState: get().saveState === 'conflict' ? 'conflict' : 'dirty' });
      schedule();
    },

    save: async () => {
      window.clearTimeout(timer);
      while (saving) await saving; // 几处同时来存时排队，后面的会看到已经存好
      const { project, history, saveState } = get();
      if (!project || !history || saveState === 'saved' || saveState === 'conflict') return;
      const document = history.present, name = pendingName, settings = pendingViews, id = project.project_id;
      set({ saveState: 'saving' });
      saving = live2dApi.save(id, { revision: project.revision, document, ...(name ? { name } : {}), ...(settings ? { view_settings: settings } : {}) }).then(summary => {
        const now = get();
        if (now.project?.project_id !== id) return;
        if (pendingName === name) pendingName = null;
        if (pendingViews === settings) pendingViews = null;
        const clean = now.history?.present === document && pendingName === null && pendingViews === null;
        set({ project: { ...now.project, revision: summary.revision, part_count: summary.part_count, updated_at: summary.updated_at }, saveState: clean ? 'saved' : 'dirty' });
        if (!clean) schedule();
      }, (error: { status?: number }) => {
        if (get().project?.project_id === id) set({ saveState: error?.status === 409 ? 'conflict' : 'failed' });
      }).finally(() => { saving = null; });
      await saving;
    },

    select: selected => set({ selected }),
    setField: field => set({ field }),
    setTool: tool => set(tool === 'mesh' ? { tool, playing: false } : { tool }),
    setOverride: (channel, values) => set({ overrides: { ...get().overrides, [channel]: values }, playing: false }),
    setOverrides: values => set({ overrides: { ...get().overrides, ...values }, playing: false }),
    clearOverrides: channel => {
      if (channel === undefined) { set({ overrides: {} }); return; }
      const overrides = { ...get().overrides };
      delete overrides[channel];
      set({ overrides });
    },
    // 网格模式停在原图姿势，一播放就回到选择
    setPlaying: playing => set(playing && get().tool === 'mesh' ? { playing, tool: 'select' } : { playing }),
    setSpeed: speed => set({ speed }),
    setLoop: loop => set({ loop }),
    setActive: actionId => {
      const history = get().history;
      if (!history || history.present.active === actionId || !history.present.actions.some(action => action.id === actionId)) return;
      clock.set({ time: 0, values: {} });
      set({ overrides: {} });
      changed({ ...history, present: { ...history.present, active: actionId } });
    },
    toggle: key => set({ [key]: !get()[key] }),
    setBackdrop: backdrop => set({ backdrop }),
  };
});

export const currentDocument = () => useStudio.getState().history?.present ?? null;
export const useDocument = () => useStudio(state => state.history?.present ?? null);
export function currentAction(): Action | null {
  const document = currentDocument();
  return document ? findAction(document.actions, document.active) : null;
}

/** 页面打开时看一次链接。 */
export function openLinkedStudio(): void {
  const link = readStudioLink(window.location.href);
  if (link.jobId) void useStudio.getState().openJob(link.jobId);
  else if (link.open) useStudio.getState().openStudio(link.projectId, link.view);
}

let originals: { id: string; document: Promise<StudioDocument> } | null = null;

/** 导入时的样子，“恢复原样”用。同一个工程只取一次。 */
export function loadOriginal(): Promise<StudioDocument> {
  const id = useStudio.getState().project?.project_id;
  if (!id) return Promise.reject(new Error('没有打开工程'));
  if (originals?.id !== id) {
    const document = live2dApi.original(id).then(result => result.document);
    originals = { id, document };
    document.catch(() => { if (originals?.id === id) originals = null; });
  }
  return originals!.document;
}
