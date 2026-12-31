import type { ChatSession, ChatSessionGroup } from '../types/models';

export const AGENT_SYSTEM_GROUP_KEY = 'agent';

export interface SessionSection {
  id: number | null;
  name: string;
  system_key?: string | null;
  is_pinned: boolean;
  is_collapsed: boolean;
  sessions: ChatSession[];
}

export function isSystemGroup(group: Pick<ChatSessionGroup, 'system_key'> | null | undefined): boolean {
  return Boolean(group?.system_key);
}

/** 仅在 Agent 系统分组内展示时省略重复的「Agent · 」前缀；保留数据库原标题。 */
export function displaySessionTitle(title: string, sectionSystemKey?: string | null): string {
  if (sectionSystemKey !== AGENT_SYSTEM_GROUP_KEY) return title;
  const stripped = title.replace(/^Agent\s*[·•:\-：]\s*/i, '').trim();
  return stripped || title;
}

/** 点击顶部「新对话」时继承普通项目分组，但绝不把用户手建对话混进系统分组（如 Agent）。 */
export function resolveNewSessionGroupId(
  currentSessionId: string | null,
  sessions: readonly Pick<ChatSession, 'id' | 'group_id'>[],
  groups: readonly Pick<ChatSessionGroup, 'id' | 'system_key'>[],
): number | null {
  if (!currentSessionId) return null;
  const currentGroupId = sessions.find(session => session.id === currentSessionId)?.group_id ?? null;
  if (currentGroupId === null) return null;
  const targetGroup = groups.find(group => group.id === currentGroupId);
  if (isSystemGroup(targetGroup)) return null;
  return currentGroupId;
}

export function summarizeSectionBadges(
  sessions: readonly Pick<ChatSession, 'id'>[],
  openGates: Readonly<Record<string, unknown>>,
  activeTasksBySession: Readonly<Record<string, unknown>>,
): { runningCount: number; openGateCount: number } {
  let runningCount = 0;
  let openGateCount = 0;
  for (const session of sessions) {
    if (activeTasksBySession[session.id]) runningCount += 1;
    if (openGates[session.id]) openGateCount += 1;
  }
  return { runningCount, openGateCount };
}

/**
 * 固定项目顺序，活动只影响组内排序；旧会话和已删除分组的会话落到未分组。
 * 内置系统分组（如 Agent）未置顶时沉底排在「未分组」之下；用户手动置顶后按置顶规则排前。
 */
export function buildSessionSections(
  sessions: ChatSession[], groups: ChatSessionGroup[], ungroupedCollapsed: boolean,
): SessionSection[] {
  const byOrder = (a: ChatSessionGroup, b: ChatSessionGroup) =>
    Number(b.is_pinned) - Number(a.is_pinned) || a.created_at - b.created_at || a.id - b.id;

  const topSections: SessionSection[] = groups
    .filter(group => !isSystemGroup(group) || group.is_pinned)
    .sort(byOrder)
    .map(group => ({ ...group, sessions: [] }));

  const bottomSections: SessionSection[] = groups
    .filter(group => isSystemGroup(group) && !group.is_pinned)
    .sort(byOrder)
    .map(group => ({ ...group, sessions: [] }));

  const ungrouped: SessionSection = {
    id: null, name: '未分组', system_key: null, is_pinned: false, is_collapsed: ungroupedCollapsed, sessions: [],
  };
  const sections: SessionSection[] = [...topSections, ungrouped, ...bottomSections];
  const byId = new Map<number | null, SessionSection>(sections.map(section => [section.id, section]));
  for (const session of sessions) {
    (byId.get(session.group_id ?? null) ?? ungrouped).sessions.push(session);
  }
  for (const section of sections) {
    section.sessions.sort((a, b) =>
      Number(b.is_pinned) - Number(a.is_pinned) || b.updated_at - a.updated_at || a.id.localeCompare(b.id));
  }
  return sections;
}
