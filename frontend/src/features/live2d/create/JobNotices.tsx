import { useEffect } from 'react';
import { App, Button } from 'antd';
import { useStudio } from '../store';
import { useJobs } from './jobStore';

/** 一步做完时提醒，不管现在在聊天还是在改别的角色。 */
export default function JobNotices() {
  const { notification } = App.useApp(), notices = useJobs(state => state.notices);
  useEffect(() => {
    for (const { key, text, good, job } of notices) {
      const id = `live2d-${key}`, go = () => {
        notification.destroy(id);
        if (job.kind === 'redraw') useStudio.getState().openStudio(job.project_id === useStudio.getState().project?.project_id ? null : job.project_id);
        else if (job.kind === 'action') {
          useStudio.getState().openStudio(job.project_id === useStudio.getState().project?.project_id ? null : job.project_id);
          useJobs.getState().viewAction(job.job_id);
        }
        else if (job.status === 'done') useStudio.getState().openStudio(job.project_id);
        else void useStudio.getState().openJob(job.job_id);
      };
      notification[good ? 'success' : 'warning']({ key: id, title: 'Live2D Studio', description: text, duration: good ? 12 : false, actions: <Button size="small" onClick={go}>{job.status === 'done' ? '打开' : '去看看'}</Button> });
      useJobs.getState().dismiss(key);
    }
  }, [notices, notification]);
  return null;
}
