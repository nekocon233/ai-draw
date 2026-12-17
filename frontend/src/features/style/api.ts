import client from '../../api/client';
import type { Palette, PostSettings, ProjectDetail, ProjectSummary, Queue, UploadResult } from './types';

const multipart = { headers: { 'Content-Type': 'multipart/form-data' }, timeout: 900_000 };
const project = (id: string) => `/style/projects/${encodeURIComponent(id)}`;

export interface GroupChange {
  name?: string;
  notes?: string;
  order?: string[];
  enabled?: Record<string, boolean>;
  align?: Record<string, { s: number; dx: number; dy: number }>;
}

function pair(old: File, fresh: File, name?: string): FormData {
  const data = new FormData();
  data.append('old', old, old.name);
  data.append('new', fresh, fresh.name);
  if (name) data.append('name', name);
  return data;
}

export const styleApi = {
  list: (): Promise<{ projects: ProjectSummary[]; queue: Queue }> => client.get('/style/projects'),
  create: (name: string): Promise<ProjectDetail> => client.post('/style/projects', { name }),
  get: (id: string): Promise<ProjectDetail> => client.get(project(id)),
  update: (id: string, body: { name?: string; settings?: { count?: number; scale?: number | null; post?: Partial<PostSettings> | null } }): Promise<ProjectDetail> =>
    client.patch(project(id), body),
  remove: (id: string): Promise<{ ok: boolean }> => client.delete(project(id)),

  addGroup: (id: string, old: File, fresh: File, name?: string): Promise<ProjectDetail> => client.post(`${project(id)}/groups`, pair(old, fresh, name), multipart),
  addExamples: (id: string, group: string, old: File, fresh: File): Promise<ProjectDetail> =>
    client.post(`${project(id)}/groups/${group}/examples`, pair(old, fresh), multipart),
  updateGroup: (id: string, group: string, body: GroupChange): Promise<ProjectDetail> => client.patch(`${project(id)}/groups/${group}`, body),
  removeGroup: (id: string, group: string): Promise<ProjectDetail> => client.delete(`${project(id)}/groups/${group}`),
  removeExample: (id: string, group: string, example: string): Promise<ProjectDetail> => client.delete(`${project(id)}/groups/${group}/examples/${example}`),
  describe: (id: string, group: string): Promise<ProjectDetail> => client.post(`${project(id)}/groups/${group}/describe`, undefined, { timeout: 180_000 }),
  palette: (id: string, group: string): Promise<Palette> => client.get(`${project(id)}/groups/${group}/palette`, { timeout: 120_000 }),

  /** files 和 paths 一一对应：paths 是上传时的相对路径，导出时原样使用。 */
  addTargets: (id: string, files: File[], paths: string[], group?: string | null): Promise<UploadResult> => {
    const data = new FormData();
    files.forEach((file, index) => { data.append('files', file, file.name); data.append('paths', paths[index]); });
    if (group) data.append('group_id', group);
    return client.post(`${project(id)}/targets`, data, multipart);
  },
  updateTargets: (id: string, body: { target_ids?: string[]; group_id?: string; picks?: Record<string, string | null> }): Promise<ProjectDetail> =>
    client.patch(`${project(id)}/targets`, body),
  removeTargets: (id: string, targetIds: string[]): Promise<ProjectDetail> => client.delete(`${project(id)}/targets`, { data: { target_ids: targetIds } }),
  uploadManual: (id: string, target: string, file: File): Promise<ProjectDetail> => {
    const data = new FormData();
    data.append('file', file, file.name);
    return client.post(`${project(id)}/targets/${target}/manual`, data, multipart);
  },
  removeManual: (id: string, target: string): Promise<ProjectDetail> => client.delete(`${project(id)}/targets/${target}/manual`),
  toExample: (id: string, target: string, group?: string): Promise<ProjectDetail> => client.post(`${project(id)}/targets/${target}/example`, { group_id: group ?? null }),

  run: (id: string, body: { target_ids?: string[]; count: number }): Promise<ProjectDetail & { queued: number }> => client.post(`${project(id)}/run`, body),
  stop: (id: string): Promise<ProjectDetail> => client.post(`${project(id)}/stop`),
  queue: (): Promise<Queue> => client.get('/style/queue'),
};
