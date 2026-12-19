import { useCallback, useEffect, useRef, useState } from 'react';
import { App, Button, Dropdown, Empty, Progress, Spin } from 'antd';
import { EllipsisOutlined, ImportOutlined, PictureOutlined } from '@ant-design/icons';
import { live2dApi } from './api';
import JobMenu from './create/JobMenu';
import { useJobs } from './create/jobStore';
import { statusText, working, type JobSummary } from './create/plan';
import { StudioIcon } from './icons';
import { useStudio } from './store';
import type { ProjectSummary } from './types';

const when = (time: number) => new Date(time).toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' });

/** 还没做完的角色，放在工程前面。 */
function JobCard({ job }: { job: JobSummary }) {
  const busy = working(job);
  return (
    <li>
      <button type="button" className="l2d-card is-job" onClick={() => void useStudio.getState().openJob(job.job_id)}>
        <span className="l2d-card-image"><img src={job.source_image} alt="" loading="lazy" /></span>
        <strong>{job.name}</strong>
        <small className={busy ? undefined : 'is-waiting'}>{statusText(job)}</small>
        {busy && <Progress percent={Math.round(job.progress.percent ?? 0)} showInfo={false} size="small" strokeColor="var(--l2d-accent)" railColor="var(--l2d-track)" />}
      </button>
      <JobMenu job={job} label={`${job.name}的更多操作`} />
    </li>
  );
}

export default function ProjectPicker() {
  const { message, modal } = App.useApp();
  const status = useStudio(state => state.status), error = useStudio(state => state.error);
  const enabled = useJobs(state => state.enabled), jobs = useJobs(state => state.jobs);
  const { loadProject, adoptProject, createFrom } = useStudio.getState();
  const [projects, setProjects] = useState<ProjectSummary[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [importing, setImporting] = useState(false);
  const input = useRef<HTMLInputElement>(null), picture = useRef<HTMLInputElement>(null);

  const refresh = useCallback(() => {
    void useJobs.getState().refresh().catch(() => undefined);
    return live2dApi.list().then(result => { setProjects(result.projects); setFailed(false); }, () => setFailed(true));
  }, []);
  useEffect(() => { void refresh(); }, [refresh]);

  const importFile = async (file: File | undefined) => {
    if (!file) return;
    setImporting(true);
    try {
      adoptProject(await live2dApi.importBundle(file));
    } catch (reason) {
      const [title, ...problems] = (reason instanceof Error ? reason.message : '导入失败').split('\n');
      if (problems.length) modal.error({ title, content: <ul className="l2d-problems">{problems.slice(0, 12).map(line => <li key={line}>{line}</li>)}</ul> });
    } finally {
      setImporting(false);
    }
  };
  const fromPicture = (file: File | undefined) => { if (file) void createFrom({ file, preview: URL.createObjectURL(file) }); };
  const duplicate = async (project: ProjectSummary) => { await live2dApi.duplicate(project.project_id).then(() => message.success('已复制'), () => undefined); await refresh(); };
  const remove = (project: ProjectSummary) => modal.confirm({
    title: `删除“${project.name}”？`, content: project.views ? '正面和侧面的部件、贴图和动作会一起删除，不能恢复。' : '部件贴图和动作会一起删除，不能恢复。', okText: '删除', cancelText: '取消', okButtonProps: { danger: true },
    onOk: async () => { await live2dApi.remove(project.project_id); await refresh(); },
  });

  if (status === 'loading') return <div className="l2d-center" role="status"><Spin /> 正在打开工程</div>;
  return (
    <main className="l2d-picker">
      <header>
        <div><h1>Live2D Studio</h1><p>{enabled ? '打开一个角色接着调，或者用一张图做新的。' : '打开一个角色，调部件、参数和动作。'}</p></div>
        <div className="l2d-picker-actions">
          <Button icon={<ImportOutlined />} loading={importing} onClick={() => input.current?.click()}>导入工程包</Button>
          {enabled && <Button type="primary" icon={<PictureOutlined />} onClick={() => picture.current?.click()}>从图片新建</Button>}
        </div>
        <input ref={input} type="file" accept=".zip,application/zip" hidden onChange={event => { void importFile(event.target.files?.[0]); event.target.value = ''; }} />
        <input ref={picture} type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={event => { fromPicture(event.target.files?.[0]); event.target.value = ''; }} />
      </header>
      {status === 'failed' && <p className="l2d-alert" role="alert">这个工程打不开：{error}</p>}
      {failed && <p className="l2d-alert" role="alert">工程列表没有载入。<button type="button" className="l2d-link" onClick={() => void refresh()}>重试</button></p>}
      {projects === null && !failed && <div className="l2d-center" role="status"><Spin /> 正在载入工程</div>}
      {projects?.length === 0 && jobs.length === 0 && <Empty image={<StudioIcon className="l2d-empty-icon" />} description={enabled ? '还没有工程。从一张图新建，或导入一个工程包' : '还没有工程，先导入一个工程包'} />}
      {(jobs.length > 0 || Boolean(projects?.length)) && (
        <ul className="l2d-cards">
          {jobs.map(job => <JobCard key={job.job_id} job={job} />)}
          {projects?.map(project => (
            <li key={project.project_id}>
              <button type="button" className="l2d-card" onClick={() => void loadProject(project.views?.[project.views.default_view] ?? project.project_id)}>
                <span className={`l2d-card-image${project.views ? ' has-views' : ''}`}>
                  {project.thumbnail || project.source_image ? <img src={project.thumbnail ?? project.source_image!} alt="" loading="lazy" /> : <StudioIcon />}
                  {project.views && (project.side_thumbnail ? <img src={project.side_thumbnail} alt="" loading="lazy" /> : <StudioIcon />)}
                </span>
                <strong>{project.name}</strong>
                <small>{project.views ? '正面 + 侧面 · ' : project.view === 'side' ? '侧面 · ' : ''}{project.part_count} 个部件 · {when(project.updated_at)}</small>
              </button>
              <Dropdown trigger={['click']} menu={{
                items: [{ key: 'copy', label: '复制一份' }, { key: 'remove', label: '删除', danger: true }],
                onClick: ({ key }) => { if (key === 'copy') void duplicate(project); else remove(project); },
              }}>
                <button type="button" className="l2d-icon-button" aria-label={`${project.name}的更多操作`}><EllipsisOutlined /></button>
              </Dropdown>
            </li>
          ))}
        </ul>
      )}
      {enabled && <p className="l2d-muted l2d-picker-tip">在聊天的结果图上点“Live2D”也可以新建，做完导出时能放回那一轮聊天。</p>}
    </main>
  );
}
