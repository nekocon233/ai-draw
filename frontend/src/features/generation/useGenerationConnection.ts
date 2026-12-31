import { useEffect } from 'react';
import type { MessageInstance } from 'antd/es/message/interface';
import { wsManager } from '../../api/websocket';
import { apiService } from '../../api/services';
import { useAppStore } from '../../stores/appStore';
import { isLoggedIn } from '../../utils/helpers';
import { createGenerationEventHandler } from './events';
import { adoptRound, handleAgentBridgeMessage, startAgentBridge, syncSessionTail } from '../agent/connection';
import { handleLive2dMessage } from '../live2d/create/jobStore';
import { handleStyleMessage } from '../style/store';
import { useNodeStore } from '../nodes/nodeStore';
import type { GpuNodeStatus } from '../../types/api';

export function useGenerationConnection(messageApi: MessageInstance) {
  useEffect(() => {
    let disposed = false;
    const handleMessage = createGenerationEventHandler({
      getState: useAppStore.getState,
      progress: (text, sessionId, taskId) => useAppStore.getState().setGenerationProgress(text, sessionId, taskId),
      start: (messageId, taskId, sessionId, progress) =>
        useAppStore.getState().startGeneration(messageId, taskId, sessionId, progress),
      finish: (sessionId, taskId) => useAppStore.getState().finishGeneration(sessionId, taskId),
      syncActiveTasks: tasks => useAppStore.getState().syncActiveTasks(tasks),
      recordSessionMedia: (sessionId, messageId, image, index, seed) =>
        useAppStore.getState().recordSessionMedia(sessionId, messageId, image, index, seed),
      getSessionTitle: sessionId =>
        useAppStore.getState().sessions.find(item => item.id === sessionId)?.title ?? null,
      retainImages: messageId => useAppStore.getState().retainGenerationImages(messageId),
      appendMedia: (messageId, image, index, seed) => useAppStore.getState().appendChatMedia(messageId, image, index, seed),
      refreshRound: async (sessionId, messageId) => {
        if (disposed) return [];
        const images = await useAppStore.getState().refreshGenerationRound(sessionId, messageId);
        return disposed ? [] : images;
      },
      notify: (kind, text) => { if (!disposed) void messageApi[kind](text); },
      adoptRound: async (sessionId, messageId) => { if (!disposed) await adoptRound(sessionId, messageId); },
      syncSession: async sessionId => { if (!disposed) await syncSessionTail(sessionId); },
    });
    const stopAgentBridge = startAgentBridge();

    const unsubscribe = wsManager.subscribe(message => {
      if (disposed) return;
      if (message.type === 'state_change') {
        if (message.field === 'is_service_available' && typeof message.value === 'boolean') {
          useAppStore.getState().setServiceStatus({ available: message.value });
        } else if (message.field === 'is_generating_prompt' && typeof message.value === 'boolean') {
          useAppStore.setState({ isGeneratingPrompt: message.value });
        } else if (message.field === 'service_nodes' && Array.isArray(message.value)) {
          useNodeStore.getState().setNodes(message.value as GpuNodeStatus[]);
        }
      } else if (message.type === 'initial_state' && message.data) {
        useAppStore.setState({ isGeneratingPrompt: message.data.is_generating_prompt === true });
        if (Array.isArray(message.data.service_nodes)) {
          useNodeStore.getState().setNodes(message.data.service_nodes);
        }
      }
      void handleMessage(message);
      // Shares this subscription: wsManager.disconnect() drops every handler at once.
      void handleAgentBridgeMessage(message);
      handleLive2dMessage(message);
      handleStyleMessage(message);
    });

    const loadData = async () => {
      const store = useAppStore.getState();
      if (isLoggedIn() && !store.currentSessionId) useAppStore.setState({ sessionConfigStatus: 'loading', sessionConfigError: null });
      await store.loadDefaultConfig();
      await store.loadAvailableWorkflows();
      if (isLoggedIn()) {
        await store.loadUserConfig();
        void useNodeStore.getState().loadNodes();
      }
      await store.loadSessions();
      if (!disposed && isLoggedIn()) {
        await store.loadPromptPresets().catch(error => console.error('加载默认提示词预设失败:', error));
      }
      if (!disposed && isLoggedIn()) wsManager.connect();
    };
    void loadData().catch(error => { if (!disposed) useAppStore.getState().setError(String(error)); });
    void apiService.getServiceStatus()
      .then(status => { if (!disposed) useAppStore.getState().setServiceStatus(status); })
      .catch(error => { if (!disposed) useAppStore.getState().setError(String(error)); });

    return () => {
      disposed = true;
      unsubscribe();
      stopAgentBridge();
      wsManager.disconnect();
    };
  }, [messageApi]);
}
