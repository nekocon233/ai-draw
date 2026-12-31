import { lazy, Suspense, useEffect, useState } from 'react';
import { Layout, ConfigProvider, theme, App as AntApp, message } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import ChatInput from './components/ChatInput';
import StatusBar from './components/StatusBar';
import ChatSessionSidebar from './components/ChatSessionSidebar';
import LoginModal from './components/LoginModal';
import { apiService } from './api/services';
import { wsManager } from './api/websocket';
import { useAppStore } from './stores/appStore';
import { isLoggedIn, watchAccessToken } from './utils/helpers';
import { useGenerationConnection } from './features/generation/useGenerationConnection';
import ReviewGateBar from './features/agent/ReviewGateBar';
import JobNotices from './features/live2d/create/JobNotices';
import { useJobs } from './features/live2d/create/jobStore';
import { openLinkedStudio, useStudio } from './features/live2d/store';
import StyleNotices from './features/style/StyleNotices';
import { openLinkedStyle, useStyle } from './features/style/store';
import { useNodeStore } from './features/nodes/nodeStore';
import './App.css';

const ResultGrid = lazy(() => import('./components/ResultGrid'));
const Live2DStudio = lazy(() => import('./features/live2d/Live2DStudio'));
const StyleStudio = lazy(() => import('./features/style/StyleStudio'));

function AppContent() {
  const chatHistory = useAppStore(state => state.chatHistory);
  const [isDark, setIsDark] = useState(() => window.matchMedia('(prefers-color-scheme: dark)').matches);
  const [messageApi, contextHolder] = message.useMessage();
  const [forceLoginOpen, setForceLoginOpen] = useState(!isLoggedIn());
  const studioOpen = useStudio(state => state.open);
  const styleOpen = useStyle(state => state.open);
  const overlayOpen = studioOpen || styleOpen;

  useGenerationConnection(messageApi);

  // 主题检测
  useEffect(() => {
    const mediaQuery = window.matchMedia('(prefers-color-scheme: dark)');
    const applyTheme = (dark: boolean) => {
      setIsDark(dark);
      document.documentElement.dataset.theme = dark ? 'dark' : 'light';
    };

    applyTheme(mediaQuery.matches);

    const handleThemeChange = (e: MediaQueryListEvent) => {
      applyTheme(e.matches);
    };

    mediaQuery.addEventListener('change', handleThemeChange);
    return () => {
      mediaQuery.removeEventListener('change', handleThemeChange);
    };
  }, []);

  useEffect(() => watchAccessToken(() => {
    setForceLoginOpen(true);
    wsManager.disconnect();
    useAppStore.getState().reset();
    useJobs.getState().reset();
    useStyle.getState().reset();
    useNodeStore.getState().reset();
  }, apiService.refreshLogin), []);

  // 链接里带 ?live2d= 时直接打开 Studio，带 ?style= 时打开风格迁移（两个同时只开一个）
  useEffect(() => {
    if (!isLoggedIn()) return;
    openLinkedStudio();
    if (!useStudio.getState().open) openLinkedStyle();
  }, []);

  const controlSelectedColor = isDark ? '#6ea8fe' : '#2563eb';
  const controlSelectedHoverColor = isDark ? '#8bb9ff' : '#1d4ed8';
  const controlSelectedTextColor = isDark ? '#0d0d0d' : '#ffffff';

  return (
    <ConfigProvider
      locale={zhCN}
      theme={{
        algorithm: isDark ? theme.darkAlgorithm : theme.defaultAlgorithm,
        token: {
          colorPrimary: isDark ? '#f4f4f4' : '#0d0d0d',
          colorPrimaryHover: isDark ? '#d9d9d9' : '#2f2f2f',
          colorPrimaryActive: isDark ? '#c7c7c7' : '#000000',
          colorTextLightSolid: isDark ? '#0d0d0d' : '#ffffff',
          colorInfo: isDark ? '#6ea8fe' : '#2563eb',
          colorSuccess: isDark ? '#6fcf97' : '#248a5a',
          colorWarning: isDark ? '#f0b36b' : '#a85c24',
          colorError: isDark ? '#ff7185' : '#c23b4d',
          colorText: isDark ? '#f4f4f4' : '#0d0d0d',
          colorTextSecondary: isDark ? '#b4b4b4' : '#5d5d5d',
          colorBgBase: isDark ? '#000000' : '#ffffff',
          colorBgContainer: isDark ? '#212121' : '#f7f7f8',
          colorBgElevated: isDark ? '#212121' : '#ffffff',
          colorFillSecondary: isDark ? '#2f2f2f' : '#ececec',
          colorBorder: isDark ? '#303030' : '#e5e5e5',
          borderRadius: 12,
        },
        components: {
          // Image previews always use a dark overlay, regardless of the app theme.
          Image: {
            colorTextLightSolid: '#ffffff',
            previewOperationColor: 'rgba(255, 255, 255, 0.85)',
            previewOperationHoverColor: '#ffffff',
            previewOperationColorDisabled: 'rgba(255, 255, 255, 0.35)',
          },
          Switch: {
            colorPrimary: controlSelectedColor,
            colorPrimaryHover: controlSelectedHoverColor,
          },
          Checkbox: {
            colorPrimary: controlSelectedColor,
            colorPrimaryHover: controlSelectedHoverColor,
            colorWhite: controlSelectedTextColor,
          },
          Segmented: {
            itemSelectedBg: controlSelectedColor,
            itemSelectedColor: controlSelectedTextColor,
          },
        },
      }}
    >
      <AntApp>
        {contextHolder}
        <JobNotices />
        <StyleNotices />
        <LoginModal
          open={forceLoginOpen}
          onClose={() => {}}
          onSuccess={() => { window.location.reload(); }}
          closable={false}
        />
        <Layout
          className={`app-layout ${isDark ? 'dark-mode' : 'light-mode'} ${overlayOpen ? 'is-behind-studio' : ''}`}
          inert={forceLoginOpen || overlayOpen}
          aria-hidden={forceLoginOpen || overlayOpen}
        >
          <StatusBar />

          <div className="app-content">
            {/* 左侧会话栏 */}
            <ChatSessionSidebar />
            
            {/* 主内容区域 */}
            <div className={`chat-container ${chatHistory.length === 0 ? 'empty-state' : ''}`}>
              {/* 结果展示区域 */}
              <div className={`results-area ${chatHistory.length === 0 ? 'empty' : ''}`}>
                {chatHistory.length > 0 && (
                  <Suspense fallback={<div className="result-grid-loading" role="status">正在加载创作记录...</div>}>
                    <ResultGrid />
                  </Suspense>
                )}
              </div>
              
              {/* 聊天输入区域 */}
              <div className="chat-input-area">
                {chatHistory.length === 0 && (
                  <div className="chat-welcome">
                    <h1 className="welcome-title">今天想创作什么？</h1>
                    <p className="welcome-subtitle">描述画面、添加参考图，或选择视频工作流开始创作</p>
                  </div>
                )}
                <ReviewGateBar />
                <ChatInput />
              </div>
            </div>
          </div>
        </Layout>
        {studioOpen && !forceLoginOpen && (
          <Suspense fallback={<div className="lazy-component-loading" role="status">正在打开 Live2D Studio...</div>}>
            <Live2DStudio />
          </Suspense>
        )}
        {styleOpen && !studioOpen && !forceLoginOpen && (
          <Suspense fallback={<div className="lazy-component-loading" role="status">正在打开风格迁移...</div>}>
            <StyleStudio />
          </Suspense>
        )}
      </AntApp>
    </ConfigProvider>
  );
}

function App() {
  return <AppContent />;
}

export default App;
