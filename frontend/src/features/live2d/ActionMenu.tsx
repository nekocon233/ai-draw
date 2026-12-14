import { useRef } from 'react';
import { App, Dropdown, Input } from 'antd';
import { EllipsisOutlined } from '@ant-design/icons';
import { duplicateAction, removeAction, updateAction } from './edits';
import { useStudio } from './store';
import type { Action } from './types';

/** 当前动作的复制、改名和删除。 */
export default function ActionMenu({ action, count }: { action: Action; count: number }) {
  const { modal } = App.useApp(), name = useRef(''), edit = useStudio(state => state.edit);
  const rename = () => {
    name.current = action.label;
    modal.confirm({
      title: '动作名称', icon: null, okText: '保存', cancelText: '取消',
      content: <Input autoFocus defaultValue={action.label} maxLength={40} aria-label="动作名称" onChange={event => { name.current = event.target.value; }} />,
      onOk: () => { const label = name.current.trim(); if (label) edit('改动作名称', document => updateAction(document, action.id, item => ({ ...item, label }))); },
    });
  };
  return (
    <Dropdown trigger={['click']} placement="topRight" menu={{
      items: [{ key: 'copy', label: '复制这个动作' }, { key: 'rename', label: '改名' }, { key: 'remove', label: '删除', danger: true, disabled: count < 2 }],
      onClick: ({ key }) => {
        if (key === 'copy') edit(`复制动作“${action.label}”`, document => duplicateAction(document, action.id));
        else if (key === 'rename') rename();
        else edit(`删除动作“${action.label}”`, document => removeAction(document, action.id));
      },
    }}>
      <button type="button" className="l2d-icon-button" aria-label="动作的更多操作"><EllipsisOutlined /></button>
    </Dropdown>
  );
}
