/** 选中部件的描边：先在贴图上描出轮廓，再让轮廓跟着变形后的网格走。 */

/** 首尾相接的一圈点 [x, y, x, y, …]。 */
export type Loop = Float32Array;

/** 把一段段线接成闭合的圈。每个端点正好属于两段线。 */
function joinLoops(segments: number[]): Loop[] {
  const key = (x: number, y: number) => `${Math.round(x * 1024)},${Math.round(y * 1024)}`, at = new Map<string, number[]>(), used = new Uint8Array(segments.length / 4);
  for (let i = 0; i < segments.length; i += 4) for (const end of [key(segments[i], segments[i + 1]), key(segments[i + 2], segments[i + 3])]) {
    const list = at.get(end);
    if (list) list.push(i / 4); else at.set(end, [i / 4]);
  }
  const loops: Loop[] = [];
  for (let first = 0; first < used.length; first++) {
    if (used[first]) continue;
    const points = [segments[first * 4], segments[first * 4 + 1]];
    let current = first, x = segments[first * 4 + 2], y = segments[first * 4 + 3];
    used[first] = 1;
    for (;;) {
      points.push(x, y);
      const here = key(x, y), next = at.get(here)?.find(index => !used[index]);
      if (next === undefined) break;
      used[next] = 1; current = next;
      const start = key(segments[current * 4], segments[current * 4 + 1]) === here ? 2 : 0;
      x = segments[current * 4 + start]; y = segments[current * 4 + start + 1];
    }
    if (points.length >= 6) loops.push(new Float32Array(points));
  }
  return loops;
}

/** 按透明度描出轮廓，单位是贴图像素。有洞的部件会有好几圈。 */
export function traceOutline(alpha: ArrayLike<number>, width: number, height: number, threshold = 96): Loop[] {
  const at = (x: number, y: number) => x < 0 || y < 0 || x >= width || y >= height ? 0 : alpha[y * width + x];
  const out: number[] = [];
  for (let y = -1; y < height; y++) {
    for (let x = -1; x < width; x++) {
      const a = at(x, y), b = at(x + 1, y), c = at(x + 1, y + 1), d = at(x, y + 1);
      const code = (a > threshold ? 1 : 0) | (b > threshold ? 2 : 0) | (c > threshold ? 4 : 0) | (d > threshold ? 8 : 0);
      if (code === 0 || code === 15) continue;
      const mix = (p: number, q: number) => (threshold - p) / (q - p);
      const top = () => out.push(x + .5 + mix(a, b), y + .5), right = () => out.push(x + 1.5, y + .5 + mix(b, c));
      const bottom = () => out.push(x + .5 + mix(d, c), y + 1.5), left = () => out.push(x + .5, y + .5 + mix(a, d));
      switch (code) {
        case 1: case 14: left(); top(); break;
        case 2: case 13: top(); right(); break;
        case 3: case 12: left(); right(); break;
        case 4: case 11: right(); bottom(); break;
        case 6: case 9: top(); bottom(); break;
        case 7: case 8: left(); bottom(); break;
        case 5: left(); top(); right(); bottom(); break;
        default: top(); right(); left(); bottom(); break;
      }
    }
  }
  return joinLoops(out);
}

export interface WarpGrid {
  xy: ArrayLike<number>;
  columns: number;
  rows: number;
  rect: readonly [number, number, number, number];
}

/** 把静止坐标里的点搬到变形后的位置。点按 (columns + 1) × (rows + 1) 的网格插值，和引擎切三角形的方向一致。 */
export function warpPoints(grid: WarpGrid, points: ArrayLike<number>, offsetX = 0, offsetY = 0): Float32Array {
  const { xy, columns, rows, rect: [x0, y0, w, h] } = grid, out = new Float32Array(points.length);
  for (let i = 0; i < points.length; i += 2) {
    const u = (points[i] + offsetX - x0) / w * columns, v = (points[i + 1] + offsetY - y0) / h * rows;
    const c = Math.min(columns - 1, Math.max(0, Math.floor(u))), r = Math.min(rows - 1, Math.max(0, Math.floor(v))), fu = u - c, fv = v - r;
    const p00 = (r * (columns + 1) + c) * 2, p10 = p00 + 2, p01 = p00 + (columns + 1) * 2, p11 = p01 + 2;
    for (let k = 0; k < 2; k++) {
      out[i + k] = fu + fv <= 1
        ? xy[p00 + k] + fu * (xy[p10 + k] - xy[p00 + k]) + fv * (xy[p01 + k] - xy[p00 + k])
        : xy[p11 + k] + (1 - fu) * (xy[p01 + k] - xy[p11 + k]) + (1 - fv) * (xy[p10 + k] - xy[p11 + k]);
    }
  }
  return out;
}

const cache = new Map<string, Promise<Loop[]>>();

/** 读一张贴图并描出轮廓，同一张只算一次。 */
export function outlineOf(url: string): Promise<Loop[]> {
  let outline = cache.get(url);
  if (!outline) {
    outline = new Promise((resolve, reject) => {
      const image = new Image();
      image.crossOrigin = 'anonymous';
      image.onload = () => {
        const canvas = document.createElement('canvas');
        canvas.width = image.naturalWidth; canvas.height = image.naturalHeight;
        const context = canvas.getContext('2d', { willReadFrequently: true });
        if (!context) { reject(new Error('读不到贴图')); return; }
        context.drawImage(image, 0, 0);
        const { data } = context.getImageData(0, 0, canvas.width, canvas.height), alpha = new Uint8Array(canvas.width * canvas.height);
        for (let i = 0; i < alpha.length; i++) alpha[i] = data[i * 4 + 3];
        resolve(traceOutline(alpha, canvas.width, canvas.height));
      };
      image.onerror = () => reject(new Error('读不到贴图'));
      image.src = url;
    });
    outline.catch(() => cache.delete(url));
    if (cache.size > 400) cache.clear();
    cache.set(url, outline);
  }
  return outline;
}
