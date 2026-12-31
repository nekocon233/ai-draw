import assert from 'node:assert/strict';
import test from 'node:test';
import { createGenerationEventHandler } from '../src/features/generation/events.ts';
import type { GenerationEventPort, GenerationState } from '../src/features/generation/events.ts';
import type { ActiveSessionTask } from '../src/features/generation/slice.ts';
import type { LastTaskInfo } from '../src/types/api.ts';

function multiSessionSetup(initialSession = 'session-a') {
  let currentSessionId: string | null = initialSession;
  let activeTasksBySession: Record<string, ActiveSessionTask> = {};
  let revision = 1;
  const notices: string[] = [];
  const visibleMedia: Array<{ messageId: string; image: string; index: number; seed: number | null }> = [];
  const refreshed: string[] = [];
  const titles: Record<string, string> = { 'session-a': '视频会话', 'session-b': '生图会话' };

  const getState = (): GenerationState => {
    const cur = currentSessionId ? activeTasksBySession[currentSessionId] : undefined;
    return {
      isGenerating: Boolean(cur),
      currentGeneratingMessageId: cur?.messageId ?? null,
      currentGenerationTaskId: cur?.taskId ?? null,
      generationRevision: revision,
      currentSessionId,
      activeTasksBySession,
    };
  };

  const port: GenerationEventPort = {
    getState,
    start: (messageId, taskId, sessionId, progress) => {
      const sid = sessionId ?? currentSessionId ?? '';
      revision += 1;
      activeTasksBySession = {
        ...activeTasksBySession,
        [sid]: {
          sessionId: sid,
          messageId,
          taskId,
          progress: progress ?? '正在生成...',
          revision,
          partialMedia: {},
        },
      };
    },
    finish: (sessionId, taskId) => {
      const sid = sessionId ?? currentSessionId ?? '';
      const existing = activeTasksBySession[sid];
      if (!existing) return;
      if (taskId && existing.taskId && existing.taskId !== taskId) return;
      const next = { ...activeTasksBySession };
      delete next[sid];
      activeTasksBySession = next;
      revision += 1;
    },
    progress: (text, sessionId, taskId) => {
      const sid = sessionId ?? currentSessionId ?? '';
      const existing = activeTasksBySession[sid];
      if (!existing || (taskId && existing.taskId && existing.taskId !== taskId)) return;
      activeTasksBySession = {
        ...activeTasksBySession,
        [sid]: { ...existing, progress: text },
      };
    },
    syncActiveTasks: (tasks: LastTaskInfo[]) => {
      revision += 1;
      const next: Record<string, ActiveSessionTask> = {};
      for (const item of tasks) {
        if (item.status !== 'running' || !item.message_id || !item.session_id) continue;
        next[item.session_id] = {
          sessionId: item.session_id,
          messageId: item.message_id,
          taskId: item.task_id ?? null,
          progress: item.progress || '正在生成...',
          revision,
          partialMedia: {},
        };
      }
      activeTasksBySession = next;
    },
    recordSessionMedia: (sessionId, messageId, image, index, seed) => {
      const existing = activeTasksBySession[sessionId];
      if (existing && existing.messageId === messageId) {
        activeTasksBySession = {
          ...activeTasksBySession,
          [sessionId]: {
            ...existing,
            partialMedia: { ...existing.partialMedia, [index]: { image, seed } },
          },
        };
      }
      if (currentSessionId === sessionId) {
        visibleMedia.push({ messageId, image, index, seed });
      }
    },
    getSessionTitle: sessionId => titles[sessionId] ?? null,
    retainImages: () => {},
    appendMedia: (messageId, image, index, seed) => {
      visibleMedia.push({ messageId, image, index, seed });
    },
    refreshRound: async (sessionId, messageId) => {
      refreshed.push(`${sessionId}:${messageId}`);
      return ['result.png'];
    },
    notify: (kind, text) => {
      notices.push(`${kind}:${text}`);
    },
  };

  return {
    port,
    notices,
    visibleMedia,
    refreshed,
    switchTo: (sid: string) => { currentSessionId = sid; },
    handler: createGenerationEventHandler(port),
  };
}

test('tracks two concurrent sessions independently without blocking or cross-talk', async () => {
  const ctx = multiSessionSetup('session-a');
  ctx.port.start('msg-a-reply', 'task-a', 'session-a');
  assert.equal(ctx.port.getState().isGenerating, true);

  // Switching to session-b unlocks the composer immediately.
  ctx.switchTo('session-b');
  assert.equal(ctx.port.getState().isGenerating, false);
  ctx.port.start('msg-b-reply', 'task-b', 'session-b');
  assert.equal(ctx.port.getState().isGenerating, true);
  assert.equal(Object.keys(ctx.port.getState().activeTasksBySession!).length, 2);

  // Background session-a emits media & progress while user views session-b.
  await ctx.handler({
    type: 'state_change', field: 'generation_progress', value: '正在编码视频...',
    task_id: 'task-a', session_id: 'session-a', message_id: 'msg-a-reply',
  });
  await ctx.handler({
    type: 'state_change', field: 'media_generated',
    value: { image: '/uploads/video/1/v.mp4', index: 0, seed: 42 },
    task_id: 'task-a', session_id: 'session-a', message_id: 'msg-a-reply',
  });
  assert.equal(ctx.visibleMedia.length, 0, 'background media must not mutate visible session-b');
  assert.equal(ctx.port.getState().activeTasksBySession!['session-a'].progress, '正在编码视频...');
  assert.equal(ctx.port.getState().activeTasksBySession!['session-a'].partialMedia[0].image, '/uploads/video/1/v.mp4');

  // Session-a finishes in the background while session-b stays active.
  await ctx.handler({
    type: 'state_change', field: 'is_generating', value: false,
    task_id: 'task-a', session_id: 'session-a', message_id: 'msg-a-reply',
  });
  assert.equal(ctx.port.getState().activeTasksBySession!['session-a'], undefined);
  assert.equal(ctx.port.getState().isGenerating, true, 'session-b must remain generating');
  assert.match(ctx.notices[0], /^success:「视频会话」生成完成/);

  // Session-b emits image while visible and finishes.
  await ctx.handler({
    type: 'state_change', field: 'media_generated',
    value: { image: '/uploads/generated/1/img.png', index: 0, seed: 99 },
    task_id: 'task-b', session_id: 'session-b', message_id: 'msg-b-reply',
  });
  assert.equal(ctx.visibleMedia.length, 1);
  await ctx.handler({
    type: 'state_change', field: 'is_generating', value: false,
    task_id: 'task-b', session_id: 'session-b', message_id: 'msg-b-reply',
  });
  assert.equal(ctx.port.getState().isGenerating, false);
  assert.deepEqual(ctx.refreshed, ['session-b:msg-b-reply']);
});

test('reconnect restores multiple concurrent active_tasks at once', async () => {
  const ctx = multiSessionSetup('session-b');
  await ctx.handler({
    type: 'initial_state',
    data: {
      is_generating: true,
      active_tasks: [
        {
          task_id: 'task-a', session_id: 'session-a', message_id: 'msg-a-reply',
          status: 'running', phase: 'running', progress: '视频渲染中', images: [], error: null, finished_at: null,
        },
        {
          task_id: 'task-b', session_id: 'session-b', message_id: 'msg-b-reply',
          status: 'running', phase: 'running', progress: '出图中', images: [], error: null, finished_at: null,
        },
      ],
    },
  });
  const tasks = ctx.port.getState().activeTasksBySession!;
  assert.equal(Object.keys(tasks).length, 2);
  assert.equal(tasks['session-a'].taskId, 'task-a');
  assert.equal(tasks['session-b'].taskId, 'task-b');
  assert.equal(ctx.port.getState().currentGenerationTaskId, 'task-b');
  assert.match(ctx.notices[0], /2 个正在进行的生成任务/);
  assert.deepEqual(ctx.refreshed, ['session-b:msg-b-reply']);
});
