/** 换贴图：把传进来的图对齐到部件的位置，上传后写进工程。 */
import { live2dApi } from './api';
import { setPartTexture } from './edits';
import { currentDocument, useStudio } from './store';
import { canvasOf, cropPage, loadBitmap, pageOf, planPlacement, pngOf } from './textures';
import type { Part } from './types';

type Rect = Part['rect'];

export const openProject = (): string => {
  const project = useStudio.getState().project;
  if (!project) throw new Error('没有打开工程');
  return project.project_id;
};
export const MOVED = '已经换到别的工程，这次的改动没有写进去';

/** 上传一张画好的贴图，返回写进部件的字段。 */
export async function uploadPart(projectId: string, part: Part, canvas: HTMLCanvasElement, rect: Rect): Promise<{ id: string; texture: string; rect: Rect }> {
  const { texture } = await live2dApi.uploadTexture(projectId, part.id, await pngOf(canvas));
  return { id: part.id, texture, rect };
}

export async function replaceTexture(part: Part, file: Blob): Promise<void> {
  const character = currentDocument()?.character;
  if (!character) return;
  const projectId = openProject(), url = URL.createObjectURL(file);
  try {
    const image = await loadBitmap(url).catch(() => { throw new Error('这不是能打开的图片'); }), size = { width: image.naturalWidth, height: image.naturalHeight }, page = pageOf(character), plan = planPlacement(size, part, page);
    if (!plan) throw new Error(`尺寸对不上：部件是 ${part.rect[2]}×${part.rect[3]}${page ? `，原图是 ${page.width}×${page.height}` : ''}，这张是 ${size.width}×${size.height}`);
    let placed: { canvas: HTMLCanvasElement; rect: Rect };
    if (plan.kind === 'page') {
      const [canvas, context] = canvasOf(page!.width, page!.height);
      context.drawImage(image, 0, 0, page!.width, page!.height);
      placed = cropPage(canvas, context);
    } else {
      const [canvas, context] = canvasOf(part.rect[2], part.rect[3]);
      context.drawImage(image, 0, 0, part.rect[2], part.rect[3]);
      placed = { canvas, rect: part.rect };
    }
    const result = await uploadPart(projectId, part, placed.canvas, placed.rect);
    if (!useStudio.getState().editIn(projectId, `换${part.label}的贴图`, document => setPartTexture(document, part.id, result.texture, result.rect))) throw new Error(MOVED);
  } finally {
    URL.revokeObjectURL(url);
  }
}
