import { useState } from 'react';
import { Dropdown } from 'antd';
import { EllipsisOutlined, RobotOutlined } from '@ant-design/icons';
import ActionDialog from './ActionDialog';
import NewActionDialog from './create/NewActionDialog';
import { useJobs } from './create/jobStore';
import { actionStatusText } from './create/plan';
import { duplicateAction, removeAction } from './edits';
import { useStudio } from './store';
import type { Action } from './types';

/** 动作的新建、设置、复制和删除；能用自动制作时，还能让 AI 做新动作、看给这个工程做过的。 */
export default function ActionMenu({ action, count }: { action: Action; count: number }) {
  const edit = useStudio(state => state.edit), projectId = useStudio(state => state.project?.project_id);
  const enabled = useJobs(state => state.enabled), jobs = useJobs(state => state.actions);
  const [dialog, setDialog] = useState<'new' | 'settings' | 'ai' | null>(null);
  const recent = jobs.slice(0, 6);
  return (
    <>
      <Dropdown trigger={['click']} placement="topRight" menu={{
        items: [
          { key: 'new', label: '新建空动作…' },
          ...(enabled ? [{ key: 'ai', label: '让 AI 做新动作…', icon: <RobotOutlined /> }] : []),
          { key: 'settings', label: '动作设置…' },
          { key: 'copy', label: '复制这个动作' },
          { type: 'divider' as const },
          { key: 'remove', label: '删除', danger: true, disabled: count < 2 },
          ...(recent.length ? [{ type: 'group' as const, key: 'jobs', label: 'AI 做的动作', children: recent.map(job => ({ key: `job:${job.job_id}`, label: <span className="l2d-ai-job"><strong>{job.name}</strong><small>{actionStatusText(job)}</small></span> })) }] : []),
        ],
        onClick: ({ key }) => {
          if (key.startsWith('job:')) useJobs.getState().viewAction(key.slice(4));
          else if (key === 'new' || key === 'settings' || key === 'ai') setDialog(key);
          else if (key === 'copy') edit(`复制动作“${action.label}”`, document => duplicateAction(document, action.id));
          else edit(`删除动作“${action.label}”`, document => removeAction(document, action.id));
        },
      }}>
        <button type="button" className="l2d-icon-button" aria-label="动作的更多操作"><EllipsisOutlined /></button>
      </Dropdown>
      {(dialog === 'new' || dialog === 'settings') && <ActionDialog action={dialog === 'settings' ? action : null} onClose={() => setDialog(null)} />}
      {dialog === 'ai' && projectId && <NewActionDialog projectId={projectId} onClose={() => setDialog(null)} />}
    </>
  );
}
