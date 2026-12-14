/** 贴图的尺寸判断、裁切和取色。上传在 textureUpload.ts。 */
import type { Character, Part } from './types';

type Rect = Part['rect'];
interface Size { width: number; height: number }
export type Placement = { kind: 'part' } | { kind: 'page'; scale: number } | { kind: 'scaled' };

/** 看尺寸判断这张图怎么对齐：和部件一样大、和原图（整张画布）一样大，或是它们的整体缩放。 */
export function planPlacement(size: Size, part: Part, page: Size | undefined): Placement | null {
  const [, , width, height] = part.rect, same = (a: number, b: number, tolerance: number) => Math.abs(a / b - 1) <= tolerance;
  if (size.width === width && size.height === height) return { kind: 'part' };
  if (page && size.width === page.width && size.height === page.height) return { kind: 'page', scale: 1 };
  if (page && page.width * page.height > width * height * 1.5 && same(size.width / size.height, page.width / page.height, .004)) return { kind: 'page', scale: page.width / size.width };
  if (same(size.width / size.height, width / height, .02) && size.width >= width / 2) return { kind: 'scaled' };
  return null;
}

/** 不透明像素的外框，四周留 margin 像素；全透明时返回 null。 */
export function opaqueBox(alpha: ArrayLike<number>, width: number, height: number, margin = 2): [number, number, number, number] | null {
  let x0 = width, y0 = height, x1 = -1, y1 = -1;
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) if (alpha[y * width + x] > 2) { x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y); }
  return x1 < 0 ? null : [x0 - margin, y0 - margin, x1 - x0 + 1 + margin * 2, y1 - y0 + 1 + margin * 2];
}

export const pageOf = (character: Character): Size | undefined => character.source;

export async function loadBitmap(url: string): Promise<HTMLImageElement> {
  const image = new Image();
  image.crossOrigin = 'anonymous';
  image.src = url;
  await image.decode();
  return image;
}

export function canvasOf(width: number, height: number): [HTMLCanvasElement, CanvasRenderingContext2D] {
  const canvas = document.createElement('canvas');
  canvas.width = width; canvas.height = height;
  const context = canvas.getContext('2d', { willReadFrequently: true });
  if (!context) throw new Error('浏览器不支持画布');
  context.imageSmoothingQuality = 'high';
  return [canvas, context];
}

/** 从一张和整页对齐的画布里裁出部件。 */
export function cropPage(page: HTMLCanvasElement, context: CanvasRenderingContext2D, left = 0, top = 0): { canvas: HTMLCanvasElement; rect: Rect } {
  const { data } = context.getImageData(0, 0, page.width, page.height), alpha = new Uint8Array(page.width * page.height);
  for (let i = 0; i < alpha.length; i++) alpha[i] = data[i * 4 + 3];
  const box = opaqueBox(alpha, page.width, page.height);
  if (!box) throw new Error('这张图是全透明的');
  const [canvas, target] = canvasOf(box[2], box[3]);
  target.drawImage(page, -box[0], -box[1]);
  return { canvas, rect: [box[0] + left, box[1] + top, box[2], box[3]] };
}

export const pngOf = (canvas: HTMLCanvasElement) => new Promise<Blob>((resolve, reject) => canvas.toBlob(blob => blob ? resolve(blob) : reject(new Error('图片导出失败')), 'image/png'));

/** 这件贴图里墨线的颜色：不透明的深色像素取中间值。没有深色就用近黑色。 */
export function inkColor(data: ArrayLike<number>): string {
  const dark: [number, number, number][] = [];
  for (let i = 0; i < data.length; i += 4) if (data[i + 3] > 250 && Math.max(data[i], data[i + 1], data[i + 2]) < 72) dark.push([data[i], data[i + 1], data[i + 2]]);
  if (dark.length < 12) return '#17151f';
  const middle = (channel: number) => dark.map(pixel => pixel[channel]).sort((a, b) => a - b)[dark.length >> 1];
  return `#${[0, 1, 2].map(channel => middle(channel).toString(16).padStart(2, '0')).join('')}`;
}
