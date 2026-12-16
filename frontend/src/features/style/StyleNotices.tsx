import { useEffect } from 'react';
import { App, Button } from 'antd';
import { useStyle } from './store';

/** 一批转完时提醒，不管现在在聊天还是在看别的工程。 */
export default function StyleNotices() {
  const { notification } = App.useApp(), notices = useStyle(state => state.notices);
  useEffect(() => {
    for (const { key, projectId, name, done, failed } of notices) {
      const id = `style-${key}`, go = () => { notification.destroy(id); useStyle.getState().openStudio(projectId); };
      notification[failed ? 'warning' : 'success']({
        key: id, title: `风格迁移「${name}」转完了`, description: `${done} 张有结果${failed ? `，${failed} 次失败` : ''}，去挑一挑吧。`,
        duration: 12, actions: <Button size="small" onClick={go}>打开</Button>,
      });
      useStyle.getState().dismiss(key);
    }
  }, [notices, notification]);
  return null;
}
