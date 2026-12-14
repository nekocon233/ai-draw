import { useEffect, useState, type ReactNode } from 'react';
import { Button, Spin } from 'antd';
import { CheckOutlined } from '@ant-design/icons';
import { useStudio } from '../store';
import DoneStep from './DoneStep';
import JobMenu from './JobMenu';
import { useJobs } from './jobStore';
import LayersStep from './LayersStep';
import NewCharacter from './NewCharacter';
import { pageOf, working, type JobDetail } from './plan';
import PlanStep from './PlanStep';
import RunStep from './RunStep';
import { useRemoveJob } from './useRemoveJob';
import './create.css';

type Page = 'plan' | 'layers' | 'build';
const PAGES: { id: Page; label: string; hint: string }[] = [
  { id: 'plan', label: '核对清单', hint: '拆哪些部位、演什么动作' },
  { id: 'layers', label: '看图层', hint: '没拆好的重画或换成自己画的' },
  { id: 'build', label: '做成角色', hint: 'AI 剪件、绑骨架、排动作' },
];

/** 现在做到第几步。 */
const reached = (job: JobDetail): number => {
  if (job.status === 'done' || (working(job) && job.stage === 'build')) return 2;
  return job.layers?.layers.length || (working(job) && job.stage === 'split') ? 1 : 0;
};

function Name({ job }: { job: JobDetail }) {
  const rename = useJobs(state => state.rename);
  return <input key={job.name} className="l2d-create-name" aria-label="角色名" defaultValue={job.name} maxLength={80} disabled={working(job)} onBlur={event => rename(event.target.value)} onKeyDown={event => { if (event.key === 'Enter') event.currentTarget.blur(); }} />;
}

function Aside({ job, page, onPage }: { job: JobDetail; page: Page; onPage: (page: Page) => void }) {
  const step = reached(job), busy = working(job);
  return (
    <aside className="l2d-create-side">
      <div className="l2d-create-picture"><img src={job.source_image} alt="角色原图" /></div>
      <div className="l2d-create-title">
        <Name job={job} />
        <JobMenu job={job} label="更多操作" onRemoved={useStudio.getState().showProjects} />
      </div>
      <ol className="l2d-steps">
        {PAGES.map((item, index) => {
          const past = index < step || job.status === 'done', active = item.id === page;
          return (
            <li key={item.id}>
              <button type="button" aria-current={active ? 'step' : undefined} disabled={busy || index > step || item.id === 'build' && job.status !== 'done'} onClick={() => onPage(item.id)}>
                <span className={`l2d-step-mark${past ? ' is-past' : ''}`}>{past ? <CheckOutlined /> : index + 1}</span>
                <span><strong>{item.label}</strong><small>{item.hint}</small></span>
              </button>
            </li>
          );
        })}
      </ol>
    </aside>
  );
}

function JobView({ job }: { job: JobDetail }) {
  const now = pageOf(job), [chosen, setChosen] = useState<{ at: string; page: Page } | null>(null), at = `${job.status}:${job.stage}`;
  const current: Page = now === 'run' ? (job.stage === 'build' ? 'build' : job.stage === 'split' ? 'layers' : 'plan') : now === 'done' ? 'build' : now;
  const page = chosen?.at === at ? chosen.page : current; // 一步做完就回到该看的那一页
  let content: ReactNode;
  if (now === 'run') content = <RunStep job={job} />;
  else if (page === 'plan' && job.plan) content = <PlanStep job={job} plan={job.plan} />;
  else if (page === 'layers' && job.layers) content = <LayersStep job={job} layers={job.layers} />;
  else if (job.status === 'done') content = <DoneStep job={job} />;
  else content = <NoPlan job={job} />;
  return <div className="l2d-create"><Aside job={job} page={page} onPage={next => setChosen({ at, page: next })} />{content}</div>;
}

/** 清单没有列出来。 */
function NoPlan({ job }: { job: JobDetail }) {
  const [busy, setBusy] = useState(false), remove = useRemoveJob();
  const again = async () => {
    setBusy(true);
    await useJobs.getState().replan();
    setBusy(false);
  };
  return <div className="l2d-create-main"><div className="l2d-create-scroll"><p className="l2d-alert" role="alert">{job.error || '清单没有列出来'}</p><div className="l2d-no-plan"><Button type="primary" loading={busy} onClick={() => void again()}>重新列清单</Button><Button danger disabled={busy} onClick={() => remove(job, useStudio.getState().showProjects)}>删除</Button></div></div></div>;
}

export default function CreateWizard() {
  const draft = useJobs(state => state.draft), job = useJobs(state => state.job), error = useJobs(state => state.error);
  const id = job?.job_id, busy = job ? working(job) : false;
  // 推送可能漏掉，进行中时隔一会儿自己取一次
  useEffect(() => {
    if (!id || !busy) return;
    const timer = window.setInterval(() => { if (!document.hidden) void useJobs.getState().reload(); }, 10_000);
    return () => window.clearInterval(timer);
  }, [id, busy]);
  if (draft) return <NewCharacter draft={draft} />;
  if (job) return <JobView key={job.job_id} job={job} />;
  if (error) return <main className="l2d-picker"><p className="l2d-alert" role="alert">这个任务打不开：{error}</p><Button onClick={() => useStudio.getState().showProjects()}>回到工程列表</Button></main>;
  return <div className="l2d-center" role="status"><Spin /> 正在打开任务</div>;
}
