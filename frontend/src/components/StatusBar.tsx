import { useState } from 'react';
import { App, Tag, Button, Dropdown } from 'antd';
import type { MenuProps } from 'antd';
import { LoadingOutlined, UserOutlined, LogoutOutlined, LoginOutlined, BellOutlined } from '@ant-design/icons';
import { useAppStore } from '../stores/appStore';
import { useShallow } from 'zustand/react/shallow';
import LoginModal from './LoginModal';
import { apiService } from '../api/services';
import { useGateStore } from '../features/agent/gateStore';
import { isLoggedIn as checkLoggedIn, getUsername, getAccessToken, clearAccessToken } from '../utils/helpers';
import { clearExpansionDrafts } from '../utils/promptExpansionDrafts';

export function AccountMenu({ collapsed = false }: { collapsed?: boolean }) {
  const [loginModalOpen, setLoginModalOpen] = useState(false);
  const [username, setUsername] = useState(getUsername() || '');
  const noticesMuted = useGateStore(state => state.noticesMuted);
  const setNoticesMuted = useGateStore(state => state.setNoticesMuted);
  const { message } = App.useApp();
  const isLoggedIn = checkLoggedIn();

  const handleLogout = async () => {
    const token = getAccessToken();
    clearAccessToken(token ?? undefined);
    clearExpansionDrafts(); // 扩写草稿含创作内容，退出登录时一并清除
    setUsername('');
    if (token) await apiService.logout(token).catch(() => undefined);
    window.location.reload(); // 刷新页面清空状态
  };

  const handleLoginSuccess = (newUsername: string) => {
    setUsername(newUsername);
    // 刷新页面以加载用户数据
    window.location.reload();
  };

  const toggleGateNotices = () => {
    const nextMuted = !noticesMuted;
    setNoticesMuted(nextMuted);
    void message.info(nextMuted ? '已关闭「Agent 等你审核」弹窗提醒' : '已开启「Agent 等你审核」弹窗提醒');
  };

  const userMenuItems: MenuProps['items'] = [
    {
      key: 'gate-notices',
      icon: <BellOutlined />,
      label: noticesMuted ? '开启审核弹窗提醒' : '关闭审核弹窗提醒',
      onClick: toggleGateNotices,
    },
    { type: 'divider' },
    {
      key: 'logout',
      icon: <LogoutOutlined />,
      label: '退出登录',
      onClick: handleLogout,
    },
  ];

  return (
    <>
      {isLoggedIn ? (
        <Dropdown menu={{ items: userMenuItems }} placement="topLeft" trigger={['click']}>
          <Button
            className="account-menu-button"
            type="text"
            icon={<UserOutlined />}
            aria-label={collapsed ? `账户：${username}` : undefined}
          >
            {!collapsed && <span>{username}</span>}
          </Button>
        </Dropdown>
      ) : (
        <Button
          className="account-menu-button"
          type="text"
          icon={<LoginOutlined />}
          onClick={() => setLoginModalOpen(true)}
          aria-label={collapsed ? '登录' : undefined}
        >
          {!collapsed && <span>登录</span>}
        </Button>
      )}

      <LoginModal
        open={loginModalOpen}
        onClose={() => setLoginModalOpen(false)}
        onSuccess={handleLoginSuccess}
      />
    </>
  );
}

export default function StatusBar() {
  const { isGenerating, activeTaskCount, isGeneratingPrompt, error, clearError, isServiceAvailable, serviceStatusChecked } = useAppStore(useShallow(state => ({
    isGenerating: state.isGenerating,
    activeTaskCount: Object.keys(state.activeTasksBySession).length,
    isGeneratingPrompt: state.isGeneratingPrompt,
    error: state.error,
    clearError: state.clearError,
    isServiceAvailable: state.isServiceAvailable,
    serviceStatusChecked: state.serviceStatusChecked,
  })));

  const serviceUnavailable = serviceStatusChecked && !isServiceAvailable;
  const anyGenerating = isGenerating || activeTaskCount > 0;
  if (!anyGenerating && !isGeneratingPrompt && !error && !serviceUnavailable) return null;

  return (
    <div className="app-status-bar" role="status" aria-live="polite">
      {anyGenerating && (
        <Tag icon={<LoadingOutlined />} color="processing">
          {activeTaskCount > 1 ? `正在生成 (${activeTaskCount})` : '正在生成'}
        </Tag>
      )}
      {isGeneratingPrompt && (
        <Tag icon={<LoadingOutlined />} color="processing">
          正在生成提示词
        </Tag>
      )}
      {error && (
        <Tag color="error" role="alert" closable onClose={clearError} aria-label={`${error}，关闭错误提示`}>
          {error}
        </Tag>
      )}
      {serviceUnavailable && !error && (
        <Tag color="error" role="alert">ComfyUI 服务暂不可用</Tag>
      )}
    </div>
  );
}
