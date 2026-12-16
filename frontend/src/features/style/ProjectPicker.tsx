import { useCallback, useEffect, useState } from 'react';
import { App, Button, Dropdown, Empty, Input, Progress, Spin } from 'antd';
import { EllipsisOutlined, PlusOutlined } from '@ant-design/icons';
import { styleApi } from './api';
import { StyleIcon } from './icons';
import { useStyle } from './store';
import type { ProjectSummary } from './types';

const when = (time: string | null) => (time ? new Date(time).toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '');

function Card({ project, onRemove }: { project: ProjectSummary; onRemove: (project: ProjectSummary) => void }) {
  const { counts } = project, working = counts.queued + counts.running;
  return (
    <li>
      <button type="button" className="stx-card" onClick={() => void useStyle.getState().load(project.project_id)}>
        <span className="stx-card-image">{project.thumbnail ? <img src={project.base_url + project.thumbnail} alt="" loading="lazy" /> : <StyleIcon />}</span>
        <strong>{project.name}</strong>
        <small>{counts.targets} 张 · 已转 {counts.converted} 张 · {when(project.updated_at)}</small>
        {working > 0 && <Progress percent={counts.targets ? Math.round(counts.converted / counts.targets * 100) : 0} showInfo={false} size="small" strokeColor="var(--stx-accent)" railColor="var(--stx-track)" />}
      </button>
      <Dropdown trigger={['click']} menu={{ items: [{ key: 'remove', label: '删除', danger: true }], onClick: () => onRemove(project) }}>
        <button type="button" className="stx-icon-button" aria-label={`${project.name}的更多操作`}><EllipsisOutlined /></button>
      </Dropdown>
    </li>
  );
}

export default function ProjectPicker() {
  const { modal } = App.useApp();
  const status = useStyle(state => state.status), error = useStyle(state => state.error);
  const [projects, setProjects] = useState<ProjectSummary[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState('');

  const refresh = useCallback(() => styleApi.list().then(result => { setProjects(result.projects); setFailed(false); }, () => setFailed(true)), []);
  useEffect(() => { void refresh(); }, [refresh]);

  const create = async () => {
    setCreating(true);
    try {
      useStyle.getState().adopt(await styleApi.create(name.trim()));
    } catch {
      setCreating(false);
    }
  };
  const remove = (project: ProjectSummary) => modal.confirm({
    title: `删除“${project.name}”？`, content: '参考组、上传的碎图和转好的结果会一起删除，不能恢复。正在排队的也会撤掉。',
    okText: '删除', cancelText: '取消', okButtonProps: { danger: true },
    onOk: async () => { await styleApi.remove(project.project_id); await refresh(); },
  });

  if (status === 'loading') return <div className="stx-center" role="status"><Spin /> 正在打开工程</div>;
  return (
    <main className="stx-picker">
      <header>
        <div>
          <h1>风格迁移</h1>
          <p>给一组「旧画风 → 新画风」的样例，把一批碎图换成新画风。形状和位置不变，只换线条、质感和配色。</p>
        </div>
        <form className="stx-picker-actions" onSubmit={event => { event.preventDefault(); void create(); }}>
          <Input value={name} onChange={event => setName(event.target.value)} maxLength={80} placeholder="新工程的名字（可以不填）" aria-label="新工程的名字" />
          <Button type="primary" htmlType="submit" icon={<PlusOutlined />} loading={creating}>新建工程</Button>
        </form>
      </header>
      {status === 'failed' && <p className="stx-alert" role="alert">这个工程打不开：{error}</p>}
      {failed && <p className="stx-alert" role="alert">工程列表没有载入。<button type="button" className="stx-link" onClick={() => void refresh()}>重试</button></p>}
      {projects === null && !failed && <div className="stx-center" role="status"><Spin /> 正在载入工程</div>}
      {projects?.length === 0 && <Empty image={<StyleIcon className="stx-empty-icon" />} description="还没有工程。新建一个，先放一组新旧画风的样例，再把要转的碎图拖进来" />}
      {Boolean(projects?.length) && <ul className="stx-cards">{projects!.map(project => <Card key={project.project_id} project={project} onRemove={remove} />)}</ul>}
      <ol className="stx-steps" aria-label="怎么用">
        <li><strong>放样例</strong>同一张画的旧画风和新画风各一张，合图会自动拆开、对齐。</li>
        <li><strong>传碎图</strong>拖进 PNG、整个文件夹或 ZIP，导出时保留原来的文件名和文件夹。</li>
        <li><strong>转换</strong>每张出几张候选，排队转。图片会发给 OpenAI 的 GPT Image 处理。</li>
        <li><strong>挑结果</strong>有问题的排在前面；可以选候选、再出几张，或者上传自己修好的。</li>
      </ol>
    </main>
  );
}
