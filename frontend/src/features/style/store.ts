import { create } from 'zustand';
import { styleApi } from './api';
import { readStyleLink, styleLink } from './deepLink';
import type { Filter, SortMode } from './logic';
import type { ProjectDetail, StyleEvent, Target } from './types';

export type Backdrop = 'checker' | 'white' | 'dark';
export type Compare = 'side' | 'slider' | 'lines' | 'result' | 'raw';
export type Zoom = 'fit' | 1 | 2;

export interface Notice { key: string; projectId: string; name: string; done: number; failed: number }
export type RunScope = 'missing' | 'failed' | 'selected';
export type Dialog = { kind: 'run'; scope: RunScope } | { kind: 'export' } | null;

interface StyleState {
  open: boolean;
  /** picking：工程列表；loading / failed：正在打开、打不开某个工程；ready：工程已打开。 */
  status: 'picking' | 'loading' | 'ready' | 'failed';
  error: string | null;
  project: ProjectDetail | null;
  /** 网格里多选的目标（批量换组、转换、删除）。 */
  selected: string[];
  /** 右边正在看的那一张。 */
  current: string | null;
  filter: Filter;
  sort: SortMode;
  compare: Compare;
  backdrop: Backdrop;
  zoom: Zoom;
  upload: { done: number; total: number } | null;
  notices: Notice[];
  /** 开跑确认、导出：顶栏和网格都能打开。 */
  dialog: Dialog;

  openStudio: (projectId?: string | null) => void;
  close: () => void;
  showProjects: () => void;
  load: (projectId: string, quiet?: boolean) => Promise<void>;
  adopt: (detail: ProjectDetail) => void;
  receive: (event: StyleEvent) => void;
  setCurrent: (targetId: string | null) => void;
  setSelected: (ids: string[]) => void;
  toggleSelected: (id: string) => void;
  setFilter: (filter: Filter) => void;
  setSort: (sort: SortMode) => void;
  setCompare: (compare: Compare) => void;
  setBackdrop: (backdrop: Backdrop) => void;
  setZoom: (zoom: Zoom) => void;
  setUpload: (upload: { done: number; total: number } | null) => void;
  setDialog: (dialog: Dialog) => void;
  dismiss: (key: string) => void;
  reset: () => void;
}

const syncUrl = (id: string | null, open: boolean) => {
  window.history?.replaceState(window.history.state, '', styleLink(window.location.href, id, open));
};

let loadToken = 0;
let reloadTimer: number | undefined;
/** 各工程上次推送时还在不在转，转完时（且没开着这个工程）提示一下。 */
const busy: Record<string, boolean> = {};

const merge = (targets: Target[], changed: Target[]) => {
  if (!changed.length) return targets;
  const byId = new Map(changed.map(target => [target.target_id, target]));
  return targets.map(target => byId.get(target.target_id) ?? target);
};

const blank = {
  open: false, status: 'picking' as const, error: null, project: null, selected: [], current: null,
  filter: 'all' as Filter, sort: 'problems' as SortMode, compare: 'slider' as Compare, backdrop: 'checker' as Backdrop, zoom: 'fit' as Zoom,
  upload: null, notices: [], dialog: null as Dialog,
};

export const useStyle = create<StyleState>()((set, get) => ({
  ...blank,

  openStudio: projectId => {
    set({ open: true });
    if (projectId) void get().load(projectId);
    else get().showProjects();
  },
  close: () => {
    loadToken += 1;
    set({ open: false, status: 'picking', project: null, error: null, selected: [], current: null, dialog: null });
    syncUrl(null, false);
  },
  showProjects: () => {
    loadToken += 1;
    set({ status: 'picking', project: null, error: null, selected: [], current: null, dialog: null });
    syncUrl(null, true);
  },
  load: async (projectId, quiet = false) => {
    const token = ++loadToken;
    if (!quiet) set({ status: 'loading', error: null });
    try {
      const detail = await styleApi.get(projectId);
      if (token === loadToken) get().adopt(detail);
    } catch (reason) {
      if (token !== loadToken || quiet) return;
      set({ status: 'failed', error: reason instanceof Error ? reason.message : '打不开这个工程', project: null });
      syncUrl(null, true);
    }
  },
  adopt: detail => {
    const known = new Set(detail.targets.map(target => target.target_id));
    const { current, selected, project } = get();
    if (project && project.project_id !== detail.project_id) loadToken += 1;
    busy[detail.project_id] = detail.counts.queued + detail.counts.running > 0;
    set({
      project: detail, status: 'ready', error: null,
      current: current && known.has(current) ? current : null,
      selected: project?.project_id === detail.project_id ? selected.filter(id => known.has(id)) : [],
    });
    syncUrl(detail.project_id, true);
  },
  receive: event => {
    const working = event.counts.queued + event.counts.running > 0;
    const { project, open } = get();
    const watching = open && project?.project_id === event.project_id;
    if (busy[event.project_id] && !working && !watching) {
      const notice = { key: `${event.project_id}-${Date.now()}`, projectId: event.project_id, name: event.name, done: event.counts.converted, failed: event.counts.failed };
      set({ notices: [...get().notices, notice] });
    }
    busy[event.project_id] = working;
    if (!project || project.project_id !== event.project_id) return;
    const targets = merge(project.targets, event.targets);
    set({ project: { ...project, name: event.name, counts: event.counts, queue: { ...project.queue, ...event.queue }, targets } });
    // 别的标签页改了参考组或传了新图：悄悄重新载入一次
    if (event.revision !== project.revision || event.counts.targets !== targets.length) {
      window.clearTimeout(reloadTimer);
      reloadTimer = window.setTimeout(() => { if (get().project?.project_id === event.project_id) void get().load(event.project_id, true); }, 400);
    }
  },
  setCurrent: targetId => set({ current: targetId }),
  setSelected: ids => set({ selected: ids }),
  toggleSelected: id => set({ selected: get().selected.includes(id) ? get().selected.filter(item => item !== id) : [...get().selected, id] }),
  setFilter: filter => set({ filter }),
  setSort: sort => set({ sort }),
  setCompare: compare => set({ compare }),
  setBackdrop: backdrop => set({ backdrop }),
  setZoom: zoom => set({ zoom }),
  setUpload: upload => set({ upload }),
  setDialog: dialog => set({ dialog }),
  dismiss: key => set({ notices: get().notices.filter(notice => notice.key !== key) }),
  reset: () => {
    loadToken += 1;
    window.clearTimeout(reloadTimer);
    Object.keys(busy).forEach(key => delete busy[key]);
    set(blank);
  },
}));

/** 链接里带 ?style= 时直接打开。 */
export function openLinkedStyle(): void {
  const link = readStyleLink(window.location.href);
  if (link.open) useStyle.getState().openStudio(link.projectId);
}

const isEvent = (value: unknown): value is StyleEvent => {
  const event = value as Partial<StyleEvent> | null;
  return Boolean(event) && typeof event === 'object' && typeof event!.project_id === 'string' && Array.isArray(event!.targets) && typeof event!.counts === 'object';
};

/** 跟着 WebSocket 走：收到进度就更新；重新连上时把开着的工程刷新一次。 */
export function handleStyleMessage(message: { type: string; field?: string; value?: unknown }): void {
  if (message.type === 'state_change' && message.field === 'style_job' && isEvent(message.value)) {
    useStyle.getState().receive(message.value);
  } else if (message.type === 'initial_state') {
    const { open, project } = useStyle.getState();
    if (open && project) void useStyle.getState().load(project.project_id, true);
  }
}
