import { useEffect, useState } from 'react';
import { App, Input, InputNumber, Modal, Segmented, Select, Spin } from 'antd';
import { PlusOutlined, SettingOutlined } from '@ant-design/icons';
import Tooltip from './StudioTooltip';
import { live2dApi } from './api';
import { useStudio } from './store';
import type { ProjectSummary, ViewName } from './types';

const labels = { front: '正面', side: '侧面' };
const options = (['front', 'side'] as const).map(value => ({ value, label: labels[value] }));

function ViewDialog({ project, close }: { project: ProjectSummary; close: () => void }) {
  const { message } = App.useApp();
  const views = project.views;
  const other = project.view === 'side' ? 'front' : 'side';
  const [choices, setChoices] = useState<ProjectSummary[] | null>(null);
  const [selection, select] = useState<string>();
  const [name, setName] = useState(views ? project.name : `${project.name.slice(0, 64)} · 多朝向`);
  const [initial, setInitial] = useState<ViewName>(views?.default_view ?? project.view);
  const [height, setHeight] = useState<number | null>(views?.height ?? null);
  const [busy, setBusy] = useState(false), [failure, setFailure] = useState('');
  const source = choices?.find(p => p.project_id === selection);
  useEffect(() => {
    if (views) return;
    let active = true;
    live2dApi.list().then(({ projects }) => {
      if (active) setChoices(projects.filter(p => !p.views && p.view === other && p.project_id !== project.project_id));
    }).catch(() => { if (active) setFailure('工程列表加载失败，请关闭后重试。'); });
    return () => { active = false; };
  }, [views, other, project.project_id]);

  const submit = async () => {
    const state = useStudio.getState();
    const settings = { default_view: initial, height };
    if (busy || state.project?.project_id !== project.project_id) return;
    setBusy(true);
    setFailure('');
    try {
      if (views) {
        state.setViewSettings(settings);
      }
      await state.save();
      const current = useStudio.getState();
      if (current.project?.project_id !== project.project_id) return;
      if (current.saveState !== 'saved') throw new Error('当前改动尚未保存，请先处理顶栏的保存提示。');
      if (views) {
        message.success('已更新两个朝向共用的游戏设置');
      } else if (source) {
        const data = await live2dApi.combine(project.project_id, {
          ...settings, name: name.trim(), revision: current.project.revision,
          other_id: source.project_id, other_revision: source.revision,
        });
        const now = useStudio.getState();
        if (now.project?.project_id === project.project_id && now.saveState === 'saved') now.adoptProject(data);
        message.success(`已另存为“${data.name}”，原工程保留`);
      }
      close();
    } catch (error) {
      setFailure(error instanceof Error ? error.message : '没有保存，请重试');
    } finally { setBusy(false); }
  };

  return (
    <Modal open centered width={500} title={views ? '朝向设置' : '组合正面和侧面'} onCancel={close}
      okText={views ? '保存' : '另存为新工程'} cancelText="取消" confirmLoading={busy} keyboard={!busy} closable={!busy} maskClosable={!busy}
      cancelButtonProps={{ disabled: busy }} okButtonProps={{ disabled: !views && (!source || !name.trim()) }} onOk={() => void submit()} className="l2d-dialog">
      {!views && <>
        <p className="l2d-muted">复制两个工程的当前版本。新工程里可以分别改骨架和动作，原工程保持不变。</p>
        <div className="l2d-view-pair">
          {options.map(item => {
            const part = item.value === project.view ? project : source;
            const image = part?.thumbnail || part?.source_image;
            return <div key={item.value}>
              {image ? <img src={image} alt={item.label} /> : <span>{part ? '暂无缩略图' : '请选择工程'}</span>}
              <strong>{item.label}</strong><small>{part?.name ?? '待选择'}</small>
            </div>;
          })}
        </div>
        {!choices ? !failure && <Spin size="small" /> : choices.length ? <>
          <label className="l2d-field-block"><span>选择{labels[other]}工程</span>
            <Select showSearch={{ optionFilterProp: 'label' }} aria-label="选择另一朝向" placeholder={`选择${labels[other]}工程`} value={selection} onChange={select}
              options={choices.map(item => ({ value: item.project_id, label: item.name }))} />
          </label>
          <label className="l2d-field-block"><span>新工程名</span><Input value={name} maxLength={72} onChange={event => setName(event.target.value)} /></label>
        </> : <p className="l2d-alert">还没有单独的{labels[other]}工程。{other === 'side' ? '从图片新建角色时勾选“横版游戏用的正侧面角色”。' : '请先制作或导入一个正面角色。'}</p>}
      </>}
      {(views || choices?.length) ? <>
        <div className="l2d-view-settings">
          <div className="l2d-field-block"><span>默认朝向</span><Segmented block aria-label="默认朝向" options={options} value={initial} onChange={setInitial} /></div>
          <label className="l2d-field-block"><span>游戏身高（像素）</span><InputNumber aria-label="游戏身高" min={1} max={4096} precision={0} value={height} onChange={setHeight} placeholder="自动" /></label>
        </div>
        <p className="l2d-muted">导出到 Phaser 时自动对齐鞋底。身高留空时按正面测量，两个朝向使用同一高度。</p>
      </> : null}
      {failure && <p role="alert" className="l2d-alert">{failure}</p>}
    </Modal>
  );
}

export default function ViewControls() {
  const project = useStudio(s => s.project);
  const { message } = App.useApp();
  const [open, setOpen] = useState(false), [switching, setSwitching] = useState(false);
  if (!project) return null;
  const change = async (view: ViewName) => {
    if (switching || project.view === view) return;
    setSwitching(true);
    try {
      if (!await useStudio.getState().switchView(view) && useStudio.getState().project?.project_id === project.project_id) {
        message.warning('当前朝向的改动尚未保存，请检查后再切换');
      }
    } catch { message.error('朝向加载失败，已保留当前画面'); }
    finally { setSwitching(false); }
  };
  return <>
    {project.views ? <div className="l2d-views">
      <Segmented size="small" value={project.view} options={options} disabled={switching} onChange={value => void change(value)} />
      <Tooltip title="朝向设置"><button type="button" className="l2d-icon-button" aria-label="朝向设置" onClick={() => setOpen(true)} disabled={switching}><SettingOutlined /></button></Tooltip>
    </div> : <Tooltip title="组合正面和侧面"><button type="button" className="l2d-add-view" aria-label="组合朝向" onClick={() => setOpen(true)}><PlusOutlined /><span>组合朝向</span></button></Tooltip>}
    {open && <ViewDialog key={project.project_id} project={project} close={() => setOpen(false)} />}
  </>;
}
