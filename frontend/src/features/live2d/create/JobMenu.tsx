import { Dropdown } from 'antd';
import { EllipsisOutlined } from '@ant-design/icons';
import type { JobSummary } from './plan';
import { useRemoveJob } from './useRemoveJob';

/** 任务的“…”菜单，列表卡片和任务页共用。正在做的要先停下来，后端也不让删。 */
export default function JobMenu({ job, label, onRemoved }: { job: JobSummary; label: string; onRemoved?: () => void }) {
  const remove = useRemoveJob(), running = job.status === 'running';
  return (
    <Dropdown trigger={['click']} menu={{ items: [{ key: 'remove', label: running ? '正在做，停下来才能删' : '删除', danger: true, disabled: running }], onClick: () => remove(job, onRemoved) }}>
      <button type="button" className="l2d-icon-button" aria-label={label}><EllipsisOutlined /></button>
    </Dropdown>
  );
}
