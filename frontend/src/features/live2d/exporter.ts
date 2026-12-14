/** 在看不见的画布上逐帧画，分批传给后端合成。和编辑用的画布分开，导出时不影响界面。 */
import { live2dApi, type RenderResult } from './api';
import { frameTimes, outputSize, type RenderFormat, type SheetLayout } from './exportPlan';
import { MeshPlayer, type Player } from './engine';
import { canvasOf, pngOf } from './textures';
import type { Action, Character, Values } from './types';
import type { Box } from './view';

const BATCH = 10;
const MARGIN = 4;

export interface RenderJob {
  projectId: string;
  format: RenderFormat;
  fps: number;
  scale: number;
  box: Box;
  /** null 表示透明。 */
  background: string | null;
  sheet?: SheetLayout;
  signal: AbortSignal;
  onProgress: (done: number, total: number, phase: 'draw' | 'pack') => void;
}

export class Exporter {
  private player: Player;
  private canvas: HTMLCanvasElement;
  private character: Character;
  private action: Action;

  private constructor(player: Player, canvas: HTMLCanvasElement, character: Character, action: Action) {
    this.player = player;
    this.canvas = canvas;
    this.character = character;
    this.action = action;
  }

  static async open(character: Character, action: Action, baseUrl: string): Promise<Exporter> {
    const canvas = document.createElement('canvas');
    return new Exporter(await MeshPlayer.create(canvas, character, action, path => baseUrl + path, { autoplay: false, pixelRatio: 1 }), canvas, character, action);
  }

  dispose() { this.player.destroy(); }

  /** 整段动作里角色到过的范围，四周留一点边。先用四分之一大小快速画一遍。 */
  async bounds(signal: AbortSignal): Promise<Box> {
    const [left, top, width, height] = this.character.stage, ratio = .25, times = frameTimes(this.action, Math.min(24, this.action.fps));
    this.player.setPixelRatio(ratio);
    const [copy, context] = canvasOf(this.canvas.width, this.canvas.height), seen = new Uint8Array(copy.width * copy.height);
    for (const [index, time] of times.entries()) {
      signal.throwIfAborted();
      this.player.seek(time);
      context.clearRect(0, 0, copy.width, copy.height);
      context.drawImage(this.canvas, 0, 0);
      const { data } = context.getImageData(0, 0, copy.width, copy.height);
      for (let i = 0; i < seen.length; i++) if (data[i * 4 + 3] > 8) seen[i] = 1;
      if (index % 30 === 29) await new Promise(resolve => setTimeout(resolve)); // 让界面喘口气
    }
    let x0 = copy.width, y0 = copy.height, x1 = -1, y1 = -1;
    for (let y = 0; y < copy.height; y++) for (let x = 0; x < copy.width; x++) if (seen[y * copy.width + x]) { x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y); }
    if (x1 < 0) return [left, top, width, height];
    const a = Math.max(left, left + x0 / ratio - MARGIN), b = Math.max(top, top + y0 / ratio - MARGIN);
    return [a, b, Math.min(left + width, left + (x1 + 1) / ratio + MARGIN) - a, Math.min(top + height, top + (y1 + 1) / ratio + MARGIN) - b];
  }

  /** 画一刻，按范围裁好。 */
  private draw(time: number, overrides: Values | null, box: Box, size: { width: number; height: number }, background: string | null): HTMLCanvasElement {
    this.player.seek(time, overrides);
    const [left, top, width] = this.character.stage, k = this.canvas.width / width, [target, context] = canvasOf(size.width, size.height);
    if (background) { context.fillStyle = background; context.fillRect(0, 0, size.width, size.height); }
    context.drawImage(this.canvas, (box[0] - left) * k, (box[1] - top) * k, box[2] * k, box[3] * k, 0, 0, size.width, size.height);
    return target;
  }

  still(time: number, overrides: Values, box: Box, scale: number, background: string | null): Promise<Blob> {
    this.player.setPixelRatio(scale);
    return pngOf(this.draw(time, overrides, box, outputSize(box, scale), background));
  }

  async render({ projectId, format, fps, scale, box, background, sheet, signal, onProgress }: RenderJob): Promise<RenderResult> {
    const times = frameTimes(this.action, fps), size = outputSize(box, scale);
    this.player.setPixelRatio(scale);
    const { render_id: id } = await live2dApi.startRender(projectId, { format, frames: times.length, ...size, fps, background, rows: sheet?.rows ?? 1, action: this.action.label });
    try {
      for (let start = 0; start < times.length; start += BATCH) {
        signal.throwIfAborted();
        const blobs = await Promise.all(times.slice(start, start + BATCH).map(time => pngOf(this.draw(time, null, box, size, null))));
        await live2dApi.sendFrames(projectId, id, start, blobs, signal);
        onProgress(Math.min(times.length, start + BATCH), times.length, 'draw');
      }
      onProgress(times.length, times.length, 'pack');
      return await live2dApi.finishRender(projectId, id, signal);
    } catch (error) {
      void live2dApi.cancelRender(projectId, id).catch(() => undefined);
      throw error;
    }
  }
}
