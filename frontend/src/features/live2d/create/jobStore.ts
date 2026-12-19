/** 自动制作的任务：列表、正在看的那个、清单的改动，工程里的重画和加动作。进度由服务器推送，推送漏掉时靠重新取。 */
import { create } from 'zustand';
import { jobsApi, type StartRequest } from './jobsApi';
import { finished, working, type JobDetail, type JobSummary, type Options, type Plan, type WorkerState } from './plan';

/** 选好了图，还没开始。 */
export interface Draft { preview: string; file?: File; url?: string; messageId?: string }
export interface Notice { key: number; text: string; good: boolean; job: JobSummary }

interface JobState {
  /** 这个账号能不能用自动制作；不能时不显示相关按钮。 */
  enabled: boolean;
  worker: WorkerState | null;
  jobs: JobSummary[];
  draft: Draft | null;
  job: JobDetail | null;
  error: string | null;
  /** 所有工程里正在画的重画，按任务编号记，画完才好提醒。 */
  active: Record<string, JobSummary>;
  /** 当前工程里的重画，按部件记最近的一个。 */
  redraws: Record<string, JobSummary>;
  /** 做出当前工程的那个任务。 */
  madeBy: string | null;
  /** 给当前工程加动作的任务，最近的在前。 */
  actions: JobSummary[];
  actionsProject: string | null;
  /** 正在看的加动作任务（弹窗）。 */
  actionView: string | null;
  /** 刚做好、已经并进服务器上工程的新动作，等打开着的编辑器收进来。 */
  arrivals: JobSummary[];
  notices: Notice[];

  refresh: () => Promise<void>;
  open: (jobId: string) => Promise<void>;
  reload: () => Promise<void>;
  adopt: (job: JobDetail) => void;
  startDraft: (draft: Draft) => void;
  close: () => void;
  editPlan: (change: (plan: Plan) => Plan) => void;
  editOptions: (change: Partial<Options>) => void;
  rename: (name: string) => void;
  start: (request: StartRequest) => Promise<boolean>;
  /** 用现在的要求重新列一份清单。 */
  replan: () => Promise<void>;
  remove: (jobId: string) => Promise<void>;
  receive: (summary: JobSummary) => void;
  loadRedraws: (projectId: string) => Promise<void>;
  viewAction: (jobId: string | null) => void;
  takeArrival: (jobId: string) => void;
  dismiss: (key: number) => void;
  reset: () => void;
}

const SAVE_MS = 900, RELOAD_MS = 1200;
const blank = { enabled: false, worker: null, jobs: [], draft: null, job: null, error: null, active: {}, redraws: {}, madeBy: null, actions: [], actionsProject: null, actionView: null, arrivals: [], notices: [] };
let saveTimer: number | undefined, reloadTimer: number | undefined, opened = 0, noticeKey = 0;

const textOf = (error: unknown, fallback: string) => error instanceof Error && error.message ? error.message.split('\n')[0] : fallback;

export const useJobs = create<JobState>((set, get) => {
  const save = async () => {
    window.clearTimeout(saveTimer);
    saveTimer = undefined;
    const job = get().job;
    if (!job?.plan || working(job)) return;
    await jobsApi.save(job.job_id, { name: job.name, plan: job.plan, options: job.options }).catch(() => undefined); // 请求层提示过了，开始时还会再传一次
  };
  const change = (patch: Partial<JobDetail>) => {
    const job = get().job;
    if (!job || working(job)) return;
    set({ job: { ...job, ...patch } });
    window.clearTimeout(saveTimer);
    saveTimer = window.setTimeout(() => void save(), SAVE_MS);
  };
  /** 换到别的任务之前，把还没传上去的清单改动存好。 */
  const flush = () => { if (saveTimer !== undefined) void save(); };
  const byId = (jobs: JobSummary[]) => Object.fromEntries(jobs.map(job => [job.job_id, job]));
  const upsert = (summary: JobSummary) => {
    if (summary.kind !== 'create') return;
    const others = get().jobs.filter(item => item.job_id !== summary.job_id);
    set({ jobs: summary.status === 'done' ? others : [summary, ...others] });
  };

  return {
    ...blank,

    refresh: async () => {
      const { jobs, worker, enabled, redraws } = await jobsApi.list();
      set({ jobs, worker, enabled, active: byId(redraws) });
    },
    open: async jobId => {
      const token = ++opened;
      flush();
      set({ job: get().job?.job_id === jobId ? get().job : null, draft: null, error: null });
      try {
        const job = await jobsApi.get(jobId);
        if (token === opened) set({ job, worker: job.worker ?? get().worker });
      } catch (error) {
        if (token === opened) set({ error: textOf(error, '任务打不开') });
      }
    },
    reload: async () => {
      const id = get().job?.job_id, token = opened;
      if (!id || saveTimer !== undefined) return; // 正在改清单时不覆盖
      const job = await jobsApi.get(id).catch(() => null);
      if (job && token === opened && get().job?.job_id === id && saveTimer === undefined) set({ job, worker: job.worker ?? get().worker });
    },
    adopt: job => { opened += 1; flush(); set({ job, draft: null, error: null }); upsert(job); },
    startDraft: draft => { opened += 1; flush(); set({ draft, job: null, error: null }); },
    close: () => { opened += 1; flush(); set({ draft: null, job: null, error: null }); },

    editPlan: edit => { const plan = get().job?.plan; if (plan) change({ plan: edit(plan) }); },
    editOptions: options => { const job = get().job; if (job) change({ options: { ...job.options, ...options } }); },
    rename: name => { const clean = name.trim().slice(0, 80); if (clean && clean !== get().job?.name) change({ name: clean }); },
    start: async request => {
      const job = get().job;
      if (!job) return false;
      window.clearTimeout(saveTimer);
      saveTimer = undefined;
      try {
        get().adopt(await jobsApi.start(job.job_id, { name: job.name, plan: job.plan ?? undefined, options: job.options, ...request }));
        return true;
      } catch { // 请求层提示过了。没开始成，刚才的改动还是要存
        if (get().job?.job_id === job.job_id) saveTimer = window.setTimeout(() => void save(), SAVE_MS);
        return false;
      }
    },

    replan: async () => {
      const job = get().job;
      if (!job) return;
      window.clearTimeout(saveTimer); // 旧清单马上就不要了，不用再存；晚到的保存还会被当成“任务正在进行”
      saveTimer = undefined;
      await jobsApi.replan(job.job_id, job.options.wish ?? '').then(get().adopt, () => undefined);
    },

    remove: async jobId => {
      try { await jobsApi.remove(jobId); } catch (error) {
        void get().refresh().catch(() => undefined); // 多半是刚开始做，或已经在别处删了，卡片要跟着变
        throw error;
      }
      if (get().job?.job_id === jobId) { // 没存上的改动不用再传了
        window.clearTimeout(saveTimer);
        saveTimer = undefined;
      }
      const active = { ...get().active };
      delete active[jobId];
      set({ jobs: get().jobs.filter(item => item.job_id !== jobId), actions: get().actions.filter(item => item.job_id !== jobId), active, notices: get().notices.filter(notice => notice.job.job_id !== jobId) });
    },

    receive: summary => {
      const { job, jobs, active, redraws, notices, actions, actionsProject, actionView } = get();
      const side = summary.kind === 'redraw' || summary.kind === 'action';
      const before = side ? active[summary.job_id] ?? actions.find(item => item.job_id === summary.job_id) : jobs.find(item => item.job_id === summary.job_id);
      const done = finished(before, summary);
      upsert(summary);
      if (side) set({ active: byId([...Object.values(active).filter(item => item.job_id !== summary.job_id), ...(working(summary) ? [summary] : [])]) });
      if (summary.kind === 'redraw' && summary.part && redraws[summary.part]?.job_id === summary.job_id) set({ redraws: { ...redraws, [summary.part]: summary } });
      let arrived = false;
      if (summary.kind === 'action' && summary.project_id === actionsProject) {
        set({ actions: [summary, ...actions.filter(item => item.job_id !== summary.job_id)] });
        // 做好的新动作已经并进服务器上的工程；打开着的编辑器要把它收进来，到时候另外提醒
        arrived = summary.status === 'done' && Boolean(summary.action) && Boolean(before) && working(before!);
        if (arrived) set({ arrivals: [...get().arrivals, summary] });
      }
      if ((summary.kind === 'action' && actionView === summary.job_id) || arrived) {
        // 正在看这个任务的弹窗，或者马上会收进打开着的工程，不用另外提醒
      } else if (job?.job_id === summary.job_id) {
        // 正在看的这个：状态马上更新，图层和清单要另外取
        set({ job: { ...job, ...summary } });
        window.clearTimeout(reloadTimer);
        reloadTimer = window.setTimeout(() => void get().reload(), working(summary) ? RELOAD_MS : 0);
      } else if (done) {
        noticeKey += 1;
        set({ notices: [...notices, { key: noticeKey, job: summary, ...done }] });
      }
    },
    loadRedraws: async projectId => {
      set({ redraws: {}, madeBy: null, actions: [], actionsProject: projectId, arrivals: [] });
      const found = await jobsApi.list(projectId).catch(() => null);
      if (found && get().actionsProject === projectId) set({ enabled: found.enabled, worker: found.worker, madeBy: found.made_by, active: byId(found.redraws), redraws: Object.fromEntries(found.jobs.slice().reverse().filter(job => job.part).map(job => [job.part!, job])), actions: found.actions ?? [] });
    },
    viewAction: jobId => set({ actionView: jobId }),
    takeArrival: jobId => set({ arrivals: get().arrivals.filter(item => item.job_id !== jobId) }),
    dismiss: key => set({ notices: get().notices.filter(notice => notice.key !== key) }),
    reset: () => { opened += 1; window.clearTimeout(saveTimer); window.clearTimeout(reloadTimer); saveTimer = undefined; set(blank); },
  };
});

const isJobSummary = (value: unknown): value is JobSummary => {
  const job = value as Partial<JobSummary> | null;
  return Boolean(job) && typeof job === 'object' && typeof job!.job_id === 'string' && typeof job!.status === 'string' && typeof job!.kind === 'string';
};

/** 跟着连接走：连上时取一次列表，之后听推送。 */
export function handleLive2dMessage(message: { type: string; field?: string; value?: unknown }): void {
  if (message.type === 'initial_state') {
    void useJobs.getState().refresh().catch(() => undefined);
    void useJobs.getState().reload();
  } else if (message.type === 'state_change' && message.field === 'live2d_job' && isJobSummary(message.value)) {
    useJobs.getState().receive({ ...message.value, progress: message.value.progress ?? {} });
  }
}
