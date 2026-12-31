import type { StateCreator } from 'zustand';
import type { AppState } from '../../stores/appStore';
import type { ApiChatMessage } from '../../types/models';
import type { LastTaskInfo } from '../../types/api';
import { apiService } from '../../api/services';
import { isLoggedIn } from '../../utils/helpers';
import { buildMediaSeeds } from '../../utils/generationSeed';

export interface ActiveSessionTask {
  sessionId: string;
  messageId: string;
  taskId: string | null;
  progress: string;
  revision: number;
  partialMedia: Record<number, { image: string; seed: number | null }>;
}

const UNBOUND_SESSION_KEY = '__unbound__';

function sessionKey(sessionId: string | null | undefined): string {
  return sessionId || UNBOUND_SESSION_KEY;
}

export function projectSessionGeneration(
  activeTasksBySession: Record<string, ActiveSessionTask>,
  currentSessionId: string | null,
) {
  const active = activeTasksBySession[sessionKey(currentSessionId)];
  return {
    isGenerating: Boolean(active),
    currentGeneratingMessageId: active?.messageId ?? null,
    currentGenerationTaskId: active?.taskId ?? null,
    generationProgress: active?.progress ?? '',
  };
}

export interface GenerationSlice {
  activeTasksBySession: Record<string, ActiveSessionTask>;
  generationProgress: string;
  setGenerationProgress: (progress: string, sessionId?: string | null, taskId?: string | null) => void;
  isGenerating: boolean;
  currentGeneratingMessageId: string | null;
  currentGenerationTaskId: string | null;
  generationRevision: number;
  startGeneration: (messageId: string, taskId: string | null, sessionId?: string | null, progress?: string) => void;
  finishGeneration: (sessionId?: string | null, taskId?: string | null) => void;
  clearAllGenerations: () => void;
  syncActiveTasks: (tasks: LastTaskInfo[]) => void;
  syncCurrentSessionGeneration: (sessionId: string | null) => void;
  recordSessionMedia: (sessionId: string, messageId: string, image: string, index: number, seed: number | null) => void;
  retainGenerationImages: (messageId: string) => void;
  refreshGenerationRound: (sessionId: string, messageId: string) => Promise<string[]>;
  stopGeneration: (sessionId?: string | null) => Promise<void>;
}

export const createGenerationSlice: StateCreator<AppState, [], [], GenerationSlice> = (set, get) => ({
  activeTasksBySession: {},
  generationProgress: '',
  isGenerating: false,
  currentGeneratingMessageId: null,
  currentGenerationTaskId: null,
  generationRevision: 0,

  setGenerationProgress: (generationProgress, sessionId, taskId) => set(state => {
    const key = sessionKey(sessionId !== undefined ? sessionId : state.currentSessionId);
    const existing = state.activeTasksBySession[key];
    if (!existing) {
      if (sessionId === undefined || sessionId === state.currentSessionId) {
        return { generationProgress };
      }
      return state;
    }
    if (taskId && existing.taskId && existing.taskId !== taskId) return state;
    const nextMap = {
      ...state.activeTasksBySession,
      [key]: { ...existing, progress: generationProgress },
    };
    return {
      activeTasksBySession: nextMap,
      ...projectSessionGeneration(nextMap, state.currentSessionId),
    };
  }),

  startGeneration: (messageId, taskId, sessionId, progress) => set(state => {
    const resolvedSessionId = sessionId !== undefined ? sessionId : state.currentSessionId;
    const key = sessionKey(resolvedSessionId);
    const existing = state.activeTasksBySession[key];
    const nextRevision = state.generationRevision + 1;
    const keepPartial = existing && existing.messageId === messageId && (!taskId || !existing.taskId || existing.taskId === taskId);
    const nextTask: ActiveSessionTask = {
      sessionId: resolvedSessionId ?? '',
      messageId,
      taskId,
      progress: progress ?? (keepPartial ? existing.progress : '正在提交生成任务…'),
      revision: nextRevision,
      partialMedia: keepPartial ? existing.partialMedia : {},
    };
    const nextMap = { ...state.activeTasksBySession, [key]: nextTask };
    return {
      activeTasksBySession: nextMap,
      generationRevision: nextRevision,
      ...projectSessionGeneration(nextMap, state.currentSessionId),
    };
  }),

  finishGeneration: (sessionId, taskId) => set(state => {
    const resolvedSessionId = sessionId !== undefined ? sessionId : state.currentSessionId;
    const key = sessionKey(resolvedSessionId);
    const existing = state.activeTasksBySession[key];
    if (!existing) {
      if (resolvedSessionId === state.currentSessionId
        && (state.isGenerating || state.currentGeneratingMessageId || state.currentGenerationTaskId)) {
        return {
          generationProgress: '',
          isGenerating: false,
          currentGeneratingMessageId: null,
          currentGenerationTaskId: null,
          generationRevision: state.generationRevision + 1,
        };
      }
      return state;
    }
    if (taskId && existing.taskId && existing.taskId !== taskId) return state;
    const nextMap = { ...state.activeTasksBySession };
    delete nextMap[key];
    return {
      activeTasksBySession: nextMap,
      generationRevision: state.generationRevision + 1,
      ...projectSessionGeneration(nextMap, state.currentSessionId),
    };
  }),

  clearAllGenerations: () => set(state => ({
    activeTasksBySession: {},
    generationProgress: '',
    isGenerating: false,
    currentGeneratingMessageId: null,
    currentGenerationTaskId: null,
    generationRevision: state.generationRevision + 1,
  })),

  syncActiveTasks: tasks => set(state => {
    const nextRevision = state.generationRevision + 1;
    const nextMap: Record<string, ActiveSessionTask> = {};
    for (const item of tasks) {
      if (item.status !== 'running' || !item.message_id) continue;
      const key = sessionKey(item.session_id);
      const existing = state.activeTasksBySession[key];
      const keepPartial = existing && existing.messageId === item.message_id && existing.taskId === (item.task_id ?? null);
      nextMap[key] = {
        sessionId: item.session_id ?? '',
        messageId: item.message_id,
        taskId: item.task_id ?? null,
        progress: item.progress || (keepPartial ? existing.progress : '正在生成...'),
        revision: nextRevision,
        partialMedia: keepPartial ? existing.partialMedia : {},
      };
    }
    return {
      activeTasksBySession: nextMap,
      generationRevision: nextRevision,
      ...projectSessionGeneration(nextMap, state.currentSessionId),
    };
  }),

  syncCurrentSessionGeneration: sessionId => set(state => ({
    ...projectSessionGeneration(state.activeTasksBySession, sessionId),
  })),

  recordSessionMedia: (sessionId, messageId, image, index, seed) => {
    const key = sessionKey(sessionId);
    set(state => {
      const existing = state.activeTasksBySession[key];
      if (!existing || existing.messageId !== messageId) return state;
      return {
        activeTasksBySession: {
          ...state.activeTasksBySession,
          [key]: {
            ...existing,
            partialMedia: { ...existing.partialMedia, [index]: { image, seed } },
          },
        },
      };
    });
    if (get().currentSessionId === sessionId) {
      get().appendChatMedia(messageId, image, index, seed);
    }
  },

  retainGenerationImages: messageId => {
    const message = get().chatHistory.find(item => item.id === messageId);
    const images = (message?.images ?? []).filter((image): image is string => typeof image === 'string');
    get().updateChatImages(messageId, images, false);
  },

  refreshGenerationRound: async (sessionId, messageId) => {
    const activeBefore = get().activeTasksBySession[sessionKey(sessionId)];
    const expectedTaskId = activeBefore?.taskId ?? null;
    try {
      const response = await apiService.getMessageRound(sessionId, messageId);
      if (get().currentSessionId !== sessionId) return [];
      const activeNow = get().activeTasksBySession[sessionKey(sessionId)];
      if (activeNow && activeNow.taskId !== expectedTaskId) return [];
      const round = (response.messages as ApiChatMessage[]).map(item => ({
        ...item, session_id: sessionId, content: item.content || '', images: item.images || [],
        mediaSeeds: buildMediaSeeds(item.images, item.seeds),
      }));
      const byId = new Map(round.map(item => [item.id, item]));
      set(state => ({ chatHistory: state.chatHistory.map(item => byId.get(item.id) ?? item) }));
      return (byId.get(messageId)?.images ?? []).filter((image): image is string => typeof image === 'string');
    } catch (error) {
      console.error('刷新任务轮次失败:', error);
      return [];
    }
  },

  stopGeneration: async sessionId => {
    const before = get();
    const targetSessionId = sessionId !== undefined ? sessionId : before.currentSessionId;
    const key = sessionKey(targetSessionId);
    const active = before.activeTasksBySession[key];
    const taskId = active?.taskId ?? before.currentGenerationTaskId;
    const messageId = active?.messageId ?? before.currentGeneratingMessageId;
    const beforeRevision = active?.revision ?? before.generationRevision;
    const taskMessage = before.chatHistory.find(item => item.id === messageId);

    await apiService.stopGeneration(taskId ?? undefined);
    const current = get();
    const latestActive = current.activeTasksBySession[key];
    if (latestActive && ((latestActive.taskId && latestActive.taskId !== taskId) || latestActive.revision > beforeRevision + 1)) {
      return;
    }
    if (messageId && current.currentSessionId === targetSessionId) {
      current.retainGenerationImages(messageId);
    }
    current.finishGeneration(targetSessionId, taskId);
    if (current.currentSessionId === targetSessionId) {
      set({ loading: false });
    }
    if (isLoggedIn() && messageId && targetSessionId && targetSessionId === get().currentSessionId
      && (!taskMessage || taskMessage.session_id === targetSessionId)) {
      await get().refreshGenerationRound(targetSessionId, messageId);
    }
  },
});
