import type { LastTaskInfo, WSMessage } from '../../types/api';
import { readMediaSeed } from '../../utils/generationSeed.ts';
import type { ActiveSessionTask } from './slice';

export interface GenerationState {
  isGenerating: boolean;
  currentGeneratingMessageId: string | null;
  currentGenerationTaskId: string | null;
  generationRevision: number;
  currentSessionId: string | null;
  activeTasksBySession?: Record<string, ActiveSessionTask>;
}

export interface GenerationEventPort {
  progress?(text: string, sessionId?: string | null, taskId?: string | null): void;
  getState(): GenerationState;
  start(messageId: string, taskId: string | null, sessionId?: string | null, progress?: string): void;
  finish(sessionId?: string | null, taskId?: string | null): void;
  syncActiveTasks?(tasks: LastTaskInfo[]): void;
  recordSessionMedia?(sessionId: string, messageId: string, image: string, index: number, seed: number | null): void;
  getSessionTitle?(sessionId: string): string | null;
  retainImages(messageId: string): void;
  appendMedia(messageId: string, image: string, index: number, seed: number | null): void;
  refreshRound(sessionId: string, messageId: string): Promise<string[]>;
  notify(kind: 'info' | 'success' | 'warning' | 'error', text: string): void;
  /** Bring a round started elsewhere (an agent or another tab) into the visible session before following it. */
  adoptRound?(sessionId: string, messageId: string): Promise<void>;
  /** Reload the visible session after a task this tab was not following has ended. */
  syncSession?(sessionId: string): Promise<void>;
}

const TERMINAL_FIELDS = new Set(['error', 'generation_cancelled']);

export function matchesGeneration(message: WSMessage, state: GenerationState): boolean {
  if (!state.currentGeneratingMessageId) return false;
  if (message.message_id && message.message_id !== state.currentGeneratingMessageId) return false;
  if (message.task_id) return message.task_id === state.currentGenerationTaskId;
  if (state.currentGenerationTaskId) return false;
  return message.message_id === state.currentGeneratingMessageId;
}

function findMatchedSessionTask(message: WSMessage, state: GenerationState): ActiveSessionTask | null {
  const map = state.activeTasksBySession;
  if (!map) return null;
  const candidates = message.session_id && map[message.session_id]
    ? [map[message.session_id]]
    : Object.values(map);
  for (const item of candidates) {
    if (message.message_id && message.message_id !== item.messageId) continue;
    if (message.task_id) {
      if (item.taskId === message.task_id) return item;
      continue;
    }
    if (item.taskId) continue;
    if (message.message_id === item.messageId) return item;
  }
  return null;
}

function completionText(images: string[], recovered = false, sessionPrefix = ''): string {
  const isVideo = images.some(url => /\.(mp4|webm)$/i.test(url) || url.includes('/video/'));
  return `${sessionPrefix}生成${recovered ? '已完成（连接恢复）' : '完成！'}，共 ${images.length} 个${isVideo ? '视频' : '图片'}`;
}

export function createGenerationEventHandler(port: GenerationEventPort) {
  const sessionLabel = (sessionId: string | null | undefined, currentSessionId: string | null): string => {
    if (!sessionId || sessionId === currentSessionId) return '';
    const title = port.getSessionTitle?.(sessionId);
    return title ? `「${title}」` : '后台会话';
  };

  const refresh = async (sessionId: string, messageId: string, recovered: boolean, task?: LastTaskInfo) => {
    const revision = port.getState().generationRevision;
    const images = await port.refreshRound(sessionId, messageId);
    if (port.getState().generationRevision !== revision) return;
    if (task?.phase === 'cancelled') {
      port.notify('info', '生成已停止，已完成的结果已保留');
    } else if (task?.status === 'error') {
      port.notify('error', '上次生成失败: ' + (task.error || '未知错误'));
    } else if (images.length > 0) {
      port.notify('success', completionText(images, recovered));
    }
  };

  // Multi-session concurrent handler (active when the store provides activeTasksBySession & syncActiveTasks).
  const handleMultiSession = async (message: WSMessage): Promise<void> => {
    if (message.type === 'initial_state' && message.data) {
      const state = port.getState();
      const activeTasks = Array.isArray(message.data.active_tasks)
        ? message.data.active_tasks.filter(item => item.status === 'running' && item.message_id)
        : (message.data.is_generating && message.data.last_task?.status === 'running' && message.data.last_task.message_id
          ? [message.data.last_task]
          : []);

      const hadActiveCount = Object.keys(state.activeTasksBySession ?? {}).length;
      if (activeTasks.length > 0) {
        const previousIds = new Set(Object.values(state.activeTasksBySession ?? {}).map(item => item.taskId));
        port.syncActiveTasks!(activeTasks);
        const restoredNew = activeTasks.some(item => !previousIds.has(item.task_id ?? null));
        if (restoredNew) {
          port.notify(
            'info',
            activeTasks.length > 1
              ? `检测到 ${activeTasks.length} 个正在进行的生成任务，已恢复显示`
              : '检测到正在进行的生成任务，已恢复显示',
          );
        }
        const currentMatch = activeTasks.find(item => item.session_id && item.session_id === state.currentSessionId);
        if (currentMatch?.session_id && currentMatch.message_id) {
          await port.refreshRound(currentMatch.session_id, currentMatch.message_id);
        }
        return;
      }

      const lastTask = message.data.last_task;
      if (lastTask?.message_id && lastTask.session_id
        && (lastTask.status === 'completed' || lastTask.status === 'error')) {
        const currentTracked = state.activeTasksBySession?.[lastTask.session_id];
        // A delayed reconnect snapshot must not clear a newer local submission in that session.
        if (currentTracked?.taskId && lastTask.task_id && currentTracked.taskId !== lastTask.task_id) return;
        port.syncActiveTasks!([]);
        if (lastTask.session_id === state.currentSessionId) {
          await refresh(lastTask.session_id, lastTask.message_id, true, lastTask);
        } else if (lastTask.status === 'error' && lastTask.phase !== 'cancelled') {
          port.notify('error', `${sessionLabel(lastTask.session_id, state.currentSessionId)}上次生成失败: ${lastTask.error || '未知错误'}`);
        }
        return;
      }

      if (hadActiveCount > 0) {
        if (state.currentGeneratingMessageId) port.retainImages(state.currentGeneratingMessageId);
        port.syncActiveTasks!([]);
        port.notify('warning', '连接已恢复，生成任务状态已重置');
      }
      return;
    }

    if (message.type !== 'state_change') return;
    const state = port.getState();
    const matched = findMatchedSessionTask(message, state);

    if (!matched) {
      const sessionId = message.session_id ?? null;
      if (message.field === 'is_generating' && message.value === true && message.message_id && message.task_id) {
        const existingInSession = sessionId ? state.activeTasksBySession?.[sessionId] : undefined;
        if (existingInSession) return;
        if (sessionId && sessionId === state.currentSessionId) {
          await port.adoptRound?.(sessionId, message.message_id);
        }
        const latest = port.getState();
        if (sessionId && latest.activeTasksBySession?.[sessionId]) return;
        port.start(message.message_id, message.task_id, sessionId, '正在生成...');
        return;
      }
      const ended = TERMINAL_FIELDS.has(message.field ?? '') || (message.field === 'is_generating' && message.value === false);
      if (ended && message.task_id && sessionId && sessionId === state.currentSessionId) {
        await port.syncSession?.(sessionId);
      }
      return;
    }

    const targetSessionId = matched.sessionId || message.session_id || null;
    const isVisible = Boolean(targetSessionId && targetSessionId === state.currentSessionId);
    const prefix = sessionLabel(targetSessionId, state.currentSessionId);

    if (message.field === 'generation_progress' && typeof message.value === 'string') {
      port.progress?.(message.value, targetSessionId, matched.taskId);
    } else if (message.field === 'generation_cancelled') {
      if (isVisible) port.retainImages(matched.messageId);
      port.finish(targetSessionId, matched.taskId);
      const revision = port.getState().generationRevision;
      if (isVisible && targetSessionId) await port.refreshRound(targetSessionId, matched.messageId);
      if (port.getState().generationRevision === revision) {
        const text = typeof message.value === 'string' ? message.value : '生成已停止，已完成的结果已保留';
        port.notify('info', prefix ? `${prefix}${text}` : text);
      }
    } else if (message.field === 'is_generating' && message.value === false) {
      port.finish(targetSessionId, matched.taskId);
      if (isVisible && targetSessionId) {
        await refresh(targetSessionId, matched.messageId, false);
      } else {
        const count = Object.keys(matched.partialMedia).length;
        port.notify('success', count > 0 ? `${prefix}生成完成，共 ${count} 个结果` : `${prefix}生成完成`);
      }
    } else if (message.field === 'error' && typeof message.value === 'string' && message.value) {
      port.finish(targetSessionId, matched.taskId);
      port.notify('error', `${prefix}生成失败: ${message.value}`);
      if (isVisible && targetSessionId) await port.refreshRound(targetSessionId, matched.messageId);
    } else if (message.field === 'media_generated' && typeof message.value === 'object' && message.value) {
      const value = message.value as Record<string, unknown>;
      if (typeof value.image === 'string' && value.image && typeof value.index === 'number'
        && Number.isInteger(value.index) && value.index >= 0) {
        const seed = readMediaSeed(value.seed);
        if (port.recordSessionMedia && targetSessionId) {
          port.recordSessionMedia(targetSessionId, matched.messageId, value.image, value.index, seed);
        } else if (isVisible) {
          port.appendMedia(matched.messageId, value.image, value.index, seed);
        }
      }
    }
  };

  // Single-task fallback (preserves full compatibility with legacy unit tests without activeTasksBySession).
  const followForeignTask = async (message: WSMessage, state: GenerationState): Promise<void> => {
    const sessionId = message.session_id ?? null;
    if (message.field === 'is_generating' && message.value === true && message.message_id && message.task_id) {
      if (state.isGenerating || state.currentGeneratingMessageId) return;
      if (sessionId && sessionId === state.currentSessionId) await port.adoptRound?.(sessionId, message.message_id);
      const latest = port.getState();
      if (latest.isGenerating || latest.currentGeneratingMessageId) return;
      port.start(message.message_id, message.task_id);
      return;
    }
    const ended = TERMINAL_FIELDS.has(message.field ?? '') || (message.field === 'is_generating' && message.value === false);
    if (ended && message.task_id && sessionId && sessionId === state.currentSessionId) {
      await port.syncSession?.(sessionId);
    }
  };

  return async (message: WSMessage): Promise<void> => {
    if (port.syncActiveTasks && port.getState().activeTasksBySession !== undefined) {
      await handleMultiSession(message);
      return;
    }

    if (message.type === 'initial_state' && message.data) {
      const state = port.getState();
      const lastTask = message.data.last_task;
      if (message.data.is_generating && lastTask?.status === 'running' && lastTask.message_id) {
        if (state.currentGeneratingMessageId !== lastTask.message_id
          || state.currentGenerationTaskId !== (lastTask.task_id ?? null)) {
          port.start(lastTask.message_id, lastTask.task_id ?? null);
          port.notify('info', '检测到正在进行的生成任务，已恢复显示');
        }
        if (lastTask.session_id && lastTask.session_id === state.currentSessionId) {
          await port.refreshRound(lastTask.session_id, lastTask.message_id);
        }
        return;
      }
      if (lastTask?.message_id && lastTask.session_id
        && (lastTask.status === 'completed' || lastTask.status === 'error')) {
        if (state.isGenerating && state.currentGenerationTaskId
          && lastTask.task_id !== state.currentGenerationTaskId) return;
        port.finish();
        if (lastTask.session_id === state.currentSessionId) {
          await refresh(lastTask.session_id, lastTask.message_id, true, lastTask);
        } else if (lastTask.status === 'error' && lastTask.phase !== 'cancelled') {
          port.notify('error', '上次生成失败: ' + (lastTask.error || '未知错误'));
        }
        return;
      }
      if (!message.data.is_generating && (state.isGenerating || state.currentGeneratingMessageId)) {
        if (state.currentGeneratingMessageId) port.retainImages(state.currentGeneratingMessageId);
        port.finish();
        port.notify('warning', '连接已恢复，生成任务状态已重置');
      }
      return;
    }

    const state = port.getState();
    if (message.type !== 'state_change') return;
    if (!matchesGeneration(message, state)) {
      await followForeignTask(message, state);
      return;
    }
    const messageId = state.currentGeneratingMessageId!;
    if (message.field === 'generation_progress' && typeof message.value === 'string') {
      port.progress?.(message.value);
    }
    if (message.field === 'generation_cancelled') {
      port.retainImages(messageId);
      port.finish();
      const revision = port.getState().generationRevision;
      if (message.session_id) await port.refreshRound(message.session_id, messageId);
      if (port.getState().generationRevision === revision) {
        port.notify('info', typeof message.value === 'string' ? message.value : '生成已停止，已完成的结果已保留');
      }
    } else if (message.field === 'is_generating' && message.value === false) {
      port.finish();
      if (message.session_id) await refresh(message.session_id, messageId, false);
    } else if (message.field === 'error' && typeof message.value === 'string' && message.value) {
      port.finish();
      port.notify('error', '生成失败: ' + message.value);
      if (message.session_id) await port.refreshRound(message.session_id, messageId);
    } else if (message.field === 'media_generated' && typeof message.value === 'object' && message.value) {
      const value = message.value as Record<string, unknown>;
      if (typeof value.image === 'string' && value.image && typeof value.index === 'number'
        && Number.isInteger(value.index) && value.index >= 0) {
        port.appendMedia(messageId, value.image, value.index, readMediaSeed(value.seed));
      }
    }
  };
}
