import { App } from 'antd';
import { useJobs } from './jobStore';
import type { JobSummary } from './plan';

/** 先问一句再删任务，删完做 after。 */
export function useRemoveJob(): (job: JobSummary, after?: () => void) => void {
  const { modal } = App.useApp();
  return (job, after) => void modal.confirm({
    title: `删除“${job.name}”？`, content: job.status === 'done' ? '只删制作过程和图层，做好的工程不受影响。' : '清单和画好的图层会一起删除，不能恢复。', okText: '删除', cancelText: '取消', okButtonProps: { danger: true },
    onOk: async () => { await useJobs.getState().remove(job.job_id); after?.(); },
  });
}
