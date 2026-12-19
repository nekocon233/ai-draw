import client from '../../../api/client';
import type { JobDetail, JobSummary, Options, Plan, WorkerState } from './plan';

const job = (id: string) => `/live2d/jobs/${encodeURIComponent(id)}`;
const multipart = { headers: { 'Content-Type': 'multipart/form-data' } };

export interface StartRequest { stage: 'split' | 'build'; name?: string; plan?: Plan; options?: Partial<Options>; only?: string[]; notes?: Record<string, string> }

export const jobsApi = {
  list: (projectId?: string): Promise<{ jobs: JobSummary[]; worker: WorkerState; enabled: boolean; made_by: string | null; redraws: JobSummary[]; actions?: JobSummary[] }> => client.get('/live2d/jobs', { params: projectId ? { project_id: projectId } : undefined }),
  get: (id: string): Promise<JobDetail> => client.get(job(id)),
  create: (source: { file?: File; url?: string; messageId?: string; wish: string; view?: 'front' | 'side' }): Promise<JobDetail> => {
    const data = new FormData();
    if (source.file) data.append('file', source.file, source.file.name);
    if (source.url) data.append('url', source.url);
    if (source.messageId) data.append('message_id', source.messageId);
    data.append('wish', source.wish);
    if (source.view) data.append('view', source.view);
    return client.post('/live2d/jobs', data, multipart);
  },
  save: (id: string, body: { name?: string; plan?: Plan; options?: Partial<Options> }): Promise<JobDetail> => client.put(job(id), body),
  replan: (id: string, wish: string): Promise<JobDetail> => client.post(`${job(id)}/plan`, { wish }),
  start: (id: string, body: StartRequest): Promise<JobDetail> => client.post(`${job(id)}/start`, body),
  stop: (id: string): Promise<JobDetail> => client.post(`${job(id)}/stop`),
  /** 让做过这个角色的对话接着改，交付时另存成新工程。credits 是这次最多再花多少余额。 */
  revise: (id: string, body: { prompt: string; name?: string; credits: number }): Promise<JobDetail> => client.post(`${job(id)}/revise`, body),
  remove: (id: string): Promise<unknown> => client.delete(job(id)),
  uploadLayer: (id: string, layer: string, file: File): Promise<JobDetail> => {
    const data = new FormData();
    data.append('file', file, file.name);
    return client.post(`${job(id)}/layers/${encodeURIComponent(layer)}`, data, multipart);
  },
  redraw: (projectId: string, body: { part: string; note: string; mode: 'hidden' | 'whole' }): Promise<JobDetail> => client.post(`/live2d/projects/${encodeURIComponent(projectId)}/redraw`, body),
  /** 给做好的角色加一个动作：先写分镜。 */
  createAction: (projectId: string, body: { wish: string; name?: string; options?: Partial<Options> }): Promise<JobDetail> => client.post(`/live2d/projects/${encodeURIComponent(projectId)}/actions`, body),
};
