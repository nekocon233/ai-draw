/** 画布的缩放和平移。x、y 是舞台左上角在视口里的位置，zoom 是一个角色像素占多少屏幕像素。 */
import type { Character, Point } from './types';

export interface View {
  zoom: number;
  x: number;
  y: number;
}

export type Box = [number, number, number, number];
export const MIN_ZOOM = .1;
export const MAX_ZOOM = 8;

const limit = (zoom: number) => Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, zoom));

/** 以视口里的一点为中心缩放，那一点下面的画面不动。 */
export function zoomAt(view: View, zoom: number, cx: number, cy: number): View {
  const next = limit(zoom), k = next / view.zoom;
  return { zoom: next, x: cx - (cx - view.x) * k, y: cy - (cy - view.y) * k };
}

export function fitBox(stage: Box, box: Box, width: number, height: number, padding = 28): View {
  const zoom = limit(Math.min((width - padding * 2) / box[2], (height - padding * 2) / box[3]));
  return {
    zoom,
    x: width / 2 - (box[0] + box[2] / 2 - stage[0]) * zoom,
    y: height / 2 - (box[1] + box[3] / 2 - stage[1]) * zoom,
  };
}

export const toStage = (view: View, stage: Box, x: number, y: number): Point => [(x - view.x) / view.zoom + stage[0], (y - view.y) / view.zoom + stage[1]];
export const toScreen = (view: View, stage: Box, x: number, y: number): Point => [(x - stage[0]) * view.zoom + view.x, (y - stage[1]) * view.zoom + view.y];

/** 角色占的范围：所有部件外框的并集。 */
export function characterBox(character: Character): Box {
  const x0 = Math.min(...character.parts.map(part => part.rect[0])), y0 = Math.min(...character.parts.map(part => part.rect[1]));
  const x1 = Math.max(...character.parts.map(part => part.rect[0] + part.rect[2])), y1 = Math.max(...character.parts.map(part => part.rect[1] + part.rect[3]));
  return [x0, y0, x1 - x0, y1 - y0];
}
