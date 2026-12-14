import { useEffect, useState } from 'react';
import { App, Button, Image, Progress, Spin } from 'antd';
import { useJobs } from './jobStore';
import { jobsApi } from './jobsApi';
import Picture, { PictureViewer } from './Picture';
import { BUILD_MINUTES, minutesText, type Extra, type JobDetail } from './plan';

const TITLES: Record<JobDetail['stage'], string> = { plan: '正在看图列清单', split: '正在拆层', build: '正在做成角色', redraw: '正在重画' };

function useElapsed(since: number | null): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => { const timer = window.setInterval(() => setNow(Date.now()), 15_000); return () => window.clearInterval(timer); }, []);
  return since ? Math.max(0, (now - since) / 60_000) : 0;
}

/** 正在进行：进度、AI 说的话、已经出来的东西。 */
export default function RunStep({ job }: { job: JobDetail }) {
  const { modal } = App.useApp(), [busy, setBusy] = useState(false), elapsed = useElapsed(job.started_at), { progress, layers } = job, notes = [...(progress.notes ?? [])].reverse();
  const fresh = job.stage === 'split' ? [...(layers?.layers ?? []), ...(layers?.extras ?? [])].filter(item => item.file) : [];
  const stop = () => modal.confirm({
    title: '停下来？', content: job.stage === 'build' ? '这次制作会作废，图层都留着，可以重新开始。' : '画好的都留着，可以接着画剩下的。', okText: '停下', cancelText: '继续做',
    onOk: async () => { setBusy(true); await jobsApi.stop(job.job_id).then(useJobs.getState().adopt, () => undefined); setBusy(false); },
  });
  return (
    <div className="l2d-create-main">
      <div className="l2d-create-scroll">
        <div className="l2d-run" role="status">
          <h1>{job.stopping ? '正在停下' : job.status === 'queued' ? '排队中' : TITLES[job.stage]}</h1>
          <p>{progress.text}</p>
          {job.stage === 'plan' ? <div className="l2d-run-wait"><Spin /> 一般 2 分钟左右</div> : <Progress percent={Math.round(progress.percent ?? 0)} strokeColor="var(--l2d-accent)" railColor="var(--l2d-track)" />}
          <div className="l2d-run-foot">
            <span>{job.started_at ? `已经 ${minutesText(elapsed)}` : ''}{job.stage === 'build' && job.started_at && (job.options.effort ?? 'max') === 'max' ? `，一般 ${BUILD_MINUTES} 分钟` : ''}{progress.usage?.credits ? `，花了 ${Math.round(progress.usage.credits)} 点余额` : ''}</span>
            {job.stage !== 'plan' && <Button loading={busy || job.stopping} onClick={stop}>停下</Button>}
          </div>
        </div>
        {job.stage === 'build' && (
          <div className="l2d-run-build">
            <div className="l2d-run-preview">{layers?.preview ? <Image src={job.base_url + layers.preview} alt="目前的样子" preview={{ mask: '放大看' }} /> : <span>第一版大约 20 分钟后出来，会显示在这里</span>}</div>
            <div className="l2d-run-notes"><h2>AI 在做什么</h2>{notes.length ? <ol>{notes.map((text, index) => { const [at, ...rest] = text.split('　'); return <li key={`${notes.length - index}`}><small>{at}</small><span>{rest.join('　') || at}</span></li>; })}</ol> : <p className="l2d-muted">还没有开口，先在看图。</p>}</div>
          </div>
        )}
        {fresh.length > 0 && (
          <PictureViewer><ul className="l2d-layers">{fresh.map(item => {
            const layer = 'label' in item ? item : null, name = layer ? layer.label : (item as Extra).title;
            return <li key={item.file} className="l2d-layer"><div className="l2d-layer-image"><Picture src={job.base_url + item.file} alt={name} box={layer?.box} size={layer?.size} /></div><div className="l2d-layer-text"><strong>{name}</strong></div></li>;
          })}</ul></PictureViewer>
        )}
        <p className="l2d-muted l2d-run-tip">可以关掉页面去做别的，{job.stage === 'plan' ? '列好了' : '做完了'}会提醒你。</p>
      </div>
    </div>
  );
}
