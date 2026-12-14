/** 分层 PSD：导出给 PS、CSP 改，改完传回来，只替换动过的层。ag-psd 用到时才加载。 */
import type { Layer } from 'ag-psd';
import { canvasOf, loadBitmap, opaqueBox } from './textures.ts';
import type { Character, Part } from './types';

const TAG = /\[([A-Za-z][A-Za-z0-9_]{0,39})\]\s*$/;
const GUIDE = '原图（只作参考，不会导入）';
const MAX_PIXELS = 64_000_000;

/** 图层名后面带编号，改完传回来靠它对上部件。 */
export const layerName = (part: Pick<Part, 'id' | 'label'>) => `${part.label} [${part.id}]`;
export const partIdOf = (name: string | undefined) => TAG.exec(name ?? '')?.[1] ?? null;

/** 从后到前排好，相邻又同组的放进一个文件夹：好找，叠起来的样子也不变。 */
export function layerRuns(character: Character): { label: string | null; parts: Part[] }[] {
  const groupOf = new Map((character.groups ?? []).flatMap(group => group.parts.map(id => [id, group.label] as const)));
  const runs: { label: string | null; parts: Part[] }[] = [];
  for (const part of [...character.parts].sort((a, b) => a.z - b.z)) {
    const label = groupOf.get(part.id) ?? null, last = runs.at(-1);
    if (last && label !== null && last.label === label) last.parts.push(part);
    else runs.push({ label, parts: [part] });
  }
  return runs.map(run => run.parts.length > 1 ? run : { ...run, label: null });
}

export interface Pixels {
  left: number;
  top: number;
  width: number;
  height: number;
  data: ArrayLike<number>;
}

/** 两层画的是不是同一样东西。按乘过透明度的颜色比，容许画布取整带来的几级误差。 */
export function sameLayer(a: Pixels, b: Pixels, tolerance = 4): boolean {
  const x0 = Math.min(a.left, b.left), y0 = Math.min(a.top, b.top), x1 = Math.max(a.left + a.width, b.left + b.width), y1 = Math.max(a.top + a.height, b.top + b.height);
  const read = (layer: Pixels, x: number, y: number) => {
    const px = x - layer.left, py = y - layer.top;
    return px < 0 || py < 0 || px >= layer.width || py >= layer.height ? -1 : (py * layer.width + px) * 4;
  };
  for (let y = y0; y < y1; y++) for (let x = x0; x < x1; x++) {
    const i = read(a, x, y), j = read(b, x, y), p = i < 0 ? 0 : a.data[i + 3], q = j < 0 ? 0 : b.data[j + 3];
    if (p <= tolerance && q <= tolerance) continue;
    if (Math.abs(p - q) > tolerance) return false;
    for (let c = 0; c < 3; c++) if (Math.abs(a.data[i + c] * p - b.data[j + c] * q) > tolerance * 255) return false;
  }
  return true;
}

interface PsdSource {
  character: Character;
  baseUrl: string;
  sourceUrl: string | null;
  /** 静止时看得见的部件；其余（别的口型、表情）在 PSD 里先藏起来。 */
  visible: ReadonlySet<string>;
}

export async function exportPsd({ character, baseUrl, sourceUrl, visible }: PsdSource): Promise<Blob> {
  const { writePsdUint8Array } = await import('ag-psd'), [left, top, width, height] = character.stage;
  const layer = async (part: Part): Promise<Layer> => {
    const [canvas, context] = canvasOf(part.rect[2], part.rect[3]);
    context.drawImage(await loadBitmap(baseUrl + part.texture), 0, 0, part.rect[2], part.rect[3]);
    return { name: layerName(part), left: part.rect[0] - left, top: part.rect[1] - top, canvas, hidden: !visible.has(part.id) || Boolean(part.hidden) };
  };
  const children: Layer[] = [], [composite, flat] = canvasOf(width, height);
  if (sourceUrl && character.source) {
    const [canvas, context] = canvasOf(character.source.width, character.source.height);
    context.drawImage(await loadBitmap(sourceUrl), 0, 0, canvas.width, canvas.height);
    children.push({ name: GUIDE, left: -left, top: -top, canvas, hidden: true });
  }
  for (const run of layerRuns(character)) {
    const layers = await Promise.all(run.parts.map(layer));
    if (run.label) children.push({ name: run.label, opened: false, children: layers });
    else children.push(...layers);
  }
  // 合成图给不认图层的看图软件用
  const paint = (layers: Layer[]) => layers.forEach(item => { if (item.children) paint(item.children); else if (!item.hidden && item.canvas) flat.drawImage(item.canvas, item.left ?? 0, item.top ?? 0); });
  paint(children);
  const bytes = writePsdUint8Array({ width, height, children, canvas: composite }, { noBackground: true, generateThumbnail: false });
  return new Blob([bytes as Uint8Array<ArrayBuffer>], { type: 'image/vnd.adobe.photoshop' });
}

export interface PsdChange {
  part: Part;
  canvas: HTMLCanvasElement;
  rect: Part['rect'];
}

export interface PsdReport {
  changed: PsdChange[];
  /** 认不出是哪个部件的图层名。 */
  unknown: string[];
  /** 被清空的图层，保留原来的贴图。 */
  empty: string[];
  kept: number;
}

export async function readPsdChanges(file: Blob, character: Character, baseUrl: string): Promise<PsdReport> {
  const { readPsd } = await import('ag-psd'), buffer = await file.arrayBuffer(), [left, top, width, height] = character.stage;
  // 先只看结构，尺寸不对或大得离谱就不解码
  let outline;
  try { outline = readPsd(buffer, { skipLayerImageData: true, skipCompositeImageData: true, skipThumbnail: true }); }
  catch { throw new Error('这个文件不是能读的 PSD'); }
  if (outline.width !== width || outline.height !== height) throw new Error(`画布大小变了：导出时是 ${width}×${height}，这个是 ${outline.width}×${outline.height}。请保持原来的画布大小和分辨率`);
  const leaves = (layers: Layer[] | undefined): Layer[] => (layers ?? []).flatMap(item => item.children ? leaves(item.children) : [item]);
  const area = leaves(outline.children).reduce((sum, item) => sum + Math.max(0, (item.right ?? 0) - (item.left ?? 0)) * Math.max(0, (item.bottom ?? 0) - (item.top ?? 0)), 0);
  if (area > MAX_PIXELS) throw new Error('这个 PSD 的图层太大');

  const psd = readPsd(buffer, { skipCompositeImageData: true, skipThumbnail: true, useImageData: true }), parts = new Map(character.parts.map(part => [part.id, part]));
  const report: PsdReport = { changed: [], unknown: [], empty: [], kept: 0 }, done = new Set<string>();
  for (const item of leaves(psd.children)) {
    if (item.name === GUIDE) continue;
    const part = parts.get(partIdOf(item.name) ?? '');
    if (!part || done.has(part.id)) { report.unknown.push(item.name ?? '没有名字的图层'); continue; }
    done.add(part.id);
    const image = item.imageData, alpha = image ? Uint8Array.from({ length: image.width * image.height }, (_, i) => Number(image.data[i * 4 + 3])) : null;
    const box = image && alpha ? opaqueBox(alpha, image.width, image.height) : null;
    if (!image || !box) { report.empty.push(part.label); continue; }
    const now: Pixels = { left: (item.left ?? 0) + left, top: (item.top ?? 0) + top, width: image.width, height: image.height, data: image.data as ArrayLike<number> };
    const [old, context] = canvasOf(part.rect[2], part.rect[3]);
    context.drawImage(await loadBitmap(baseUrl + part.texture), 0, 0, old.width, old.height);
    if (sameLayer({ left: part.rect[0], top: part.rect[1], width: old.width, height: old.height, data: context.getImageData(0, 0, old.width, old.height).data }, now)) { report.kept += 1; continue; }
    const [whole, page] = canvasOf(image.width, image.height), [canvas, target] = canvasOf(box[2], box[3]);
    page.putImageData(new ImageData(Uint8ClampedArray.from(image.data as ArrayLike<number>), image.width, image.height), 0, 0);
    target.drawImage(whole, -box[0], -box[1]);
    report.changed.push({ part, canvas, rect: [now.left + box[0], now.top + box[1], box[2], box[3]] });
  }
  return report;
}
