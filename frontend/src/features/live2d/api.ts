import client from '../../api/client';
import type { ProjectDetail, ProjectSummary, StudioDocument, ViewName, ViewSettings } from './types';

export interface RenderResult {
  url: string;
  format: string;
  frames: number;
  fps: number;
  width: number;
  height: number;
  bytes: number;
  columns?: number;
  rows?: number;
  sheet_width?: number;
  sheet_height?: number;
}

const multipart = { headers: { 'Content-Type': 'multipart/form-data' } };
const project = (id: string) => `/live2d/projects/${encodeURIComponent(id)}`;

function form(file: Blob, name: string, fields: Record<string, string> = {}): FormData {
  const data = new FormData();
  data.append('file', file, name);
  Object.entries(fields).forEach(([key, value]) => data.append(key, value));
  return data;
}

export const live2dApi = {
  list: (): Promise<{ projects: ProjectSummary[] }> => client.get('/live2d/projects'),
  get: (id: string, view?: ViewName): Promise<ProjectDetail> => client.get(project(id), { params: { view } }),
  original: (id: string): Promise<{ document: StudioDocument }> => client.get(`${project(id)}/original`),
  importBundle: (file: File): Promise<ProjectDetail> => client.post('/live2d/projects/import', form(file, file.name), multipart),
  save: (id: string, body: { revision: number; name?: string; document?: StudioDocument; view_settings?: ViewSettings }): Promise<ProjectSummary> => client.put(project(id), body),
  combine: (id: string, body: ViewSettings & { name: string; revision: number; other_id: string; other_revision: number }): Promise<ProjectDetail> =>
    client.post(`${project(id)}/combine`, body),
  duplicate: (id: string): Promise<ProjectSummary> => client.post(`${project(id)}/duplicate`),
  remove: (id: string): Promise<{ success: boolean }> => client.delete(project(id)),
  uploadTexture: (id: string, part: string, image: Blob): Promise<{ texture: string; width: number; height: number }> =>
    client.post(`${project(id)}/textures`, form(image, `${part}.png`, { part }), multipart),
  uploadThumbnail: (id: string, image: Blob): Promise<{ thumbnail: string }> => client.post(`${project(id)}/thumbnail`, form(image, 'thumbnail.png'), multipart),

  startRender: (id: string, body: { format: string; frames: number; width: number; height: number; fps: number; background: string | null; rows: number; action: string }): Promise<{ render_id: string }> =>
    client.post(`${project(id)}/renders`, body),
  sendFrames: (id: string, render: string, start: number, frames: Blob[], signal: AbortSignal): Promise<{ received: number }> => {
    const data = new FormData();
    data.append('start', String(start));
    frames.forEach((frame, index) => data.append('files', frame, `${start + index}.png`));
    return client.post(`${project(id)}/renders/${render}/frames`, data, { ...multipart, signal });
  },
  finishRender: (id: string, render: string, signal: AbortSignal): Promise<RenderResult> => client.post(`${project(id)}/renders/${render}/finish`, undefined, { signal, timeout: 1_200_000 }),
  cancelRender: (id: string, render: string): Promise<unknown> => client.delete(`${project(id)}/renders/${render}`),
  /** 放进新建时用的那一轮聊天。 */
  attach: (id: string, url: string): Promise<{ session_id: string; message_id: string }> => client.post(`${project(id)}/attach`, { url }),
};
