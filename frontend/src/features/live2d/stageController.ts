/** 中间画布：播放、缩放平移、点选和叠加层。React 只负责外面的按钮，这里直接操作画布。 */
import { clock } from './clock';
import { findAction, findHandle, findPart, groupOf } from './document';
import { moveChainPoint, transformParts } from './edits';
import { MeshPlayer, type Player } from './engine';
import { newGesture } from './history';
import { outlineOf, warpPoints, type Loop } from './outline';
import { dragValues, toRestDelta, type DragStart } from './rigDrag';
import { stage, useStudio } from './store';
import { advance, durationOf, frameAt, sampleFrame } from './timeline';
import type { Action, Character, Handle, Part, Point, StudioDocument, Values } from './types';
import { characterBox, fitBox, toScreen, toStage, zoomAt, type View } from './view';

export interface StageStatus {
  phase: 'loading' | 'ready' | 'failed';
  renderer: Player['renderer'] | null;
  message?: string;
}

const ACCENT = '#e8437f';
const GUIDE = '#2563eb';
const CHAIN = '#0f9678';
const MAX_PIXEL_RATIO = 2;
/** “骨骼”模式下抓取圆圈的半径，屏幕像素。 */
const BRUSH = 40;
/** 旋转手柄离外框多远。 */
const TURN_GAP = 24;

export class StageController {
  private host: HTMLElement;
  private overlay: HTMLCanvasElement;
  private canvas = document.createElement('canvas');
  private onStatus: (status: StageStatus) => void;
  private onZoom: (zoom: number) => void;
  private baseUrl: string;
  private player: Player | null = null;
  private character: Character;
  private action: Action;
  private view: View = { zoom: 1, x: 0, y: 0 };
  private fitted = true;
  private dirty = true;
  private disposed = false;
  private frame = 0;
  private before = 0;
  private hovered: string | null = null;
  private pointer: Point | null = null;
  private pointers = new Map<number, Point>();
  private gesture: { kind: 'pan' | 'pinch' | 'press' | 'rig' | 'move' | 'turn' | 'scale' | 'node'; x: number; y: number; view: View; span: number; moved: boolean } | null = null;
  /** 正在拖的把手：开始时的数值和抓住的点。 */
  private rig: { handle: Handle; start: Omit<DragStart, 'fields'> } | null = null;
  /** 正在移动、旋转或缩放的部件：开始时的整份数据和中心。 */
  private shape: { document: StudioDocument; ids: string[]; center: Point; screen: Point; values: Values } | null = null;
  private node: { chain: string; index: number } | null = null;
  /** 选中部件在屏幕上的外框，画手柄和判断点中了哪个手柄用。 */
  private box: [number, number, number, number] | null = null;
  private lastPick: { at: Point; ids: string[]; index: number } | null = null;
  private outlines = new Map<string, Loop[]>();
  /** 拼整块高亮用的草稿画布。 */
  private sketch = document.createElement('canvas');
  private cleanups: (() => void)[] = [];
  private ratioTimer = 0;
  private springTimer = 0;
  private gestureKey = '';

  constructor(host: HTMLElement, overlay: HTMLCanvasElement, options: { baseUrl: string; onStatus: (status: StageStatus) => void; onZoom: (zoom: number) => void }) {
    const document = useStudio.getState().history!.present;
    this.host = host;
    this.overlay = overlay;
    this.baseUrl = options.baseUrl;
    this.onStatus = options.onStatus;
    this.onZoom = options.onZoom;
    this.character = document.character;
    this.action = findAction(document.actions, document.active);
    this.canvas.className = 'l2d-canvas';
    this.canvas.setAttribute('aria-hidden', 'true');
    host.prepend(this.canvas);
    const observer = new ResizeObserver(() => { if (this.fitted) this.fit(); else this.layout(); });
    observer.observe(host);
    this.cleanups.push(() => observer.disconnect(), useStudio.subscribe((now, old) => this.follow(now, old)));
    this.listen('pointerdown', this.onPointerDown);
    this.listen('pointermove', this.onPointerMove);
    this.listen('pointerup', this.onPointerUp);
    this.listen('pointercancel', this.onPointerUp);
    this.listen('pointerleave', () => { this.pointer = null; this.hovered = null; this.dirty = true; });
    this.listen('wheel', this.onWheel, { passive: false });
    this.listen('contextmenu', event => event.preventDefault());
    this.fit();
    void this.start();
  }

  private listen<K extends keyof HTMLElementEventMap>(type: K, handler: (event: HTMLElementEventMap[K]) => void, options?: AddEventListenerOptions) {
    this.overlay.addEventListener(type, handler, options);
    this.cleanups.push(() => this.overlay.removeEventListener(type, handler, options));
  }

  private async start() {
    this.onStatus({ phase: 'loading', renderer: null });
    try {
      const player = await MeshPlayer.create(this.canvas, this.character, this.action, path => this.baseUrl + path, { autoplay: false, pixelRatio: 1 });
      if (this.disposed || useStudio.getState().project?.base_url !== this.baseUrl) { player.destroy(); return; }
      this.player = player;
      stage.player = player;
      this.catchUp();
      this.sharpen();
      this.onStatus({ phase: 'ready', renderer: player.renderer });
      this.before = performance.now();
      this.frame = requestAnimationFrame(this.tick);
    } catch (error) {
      if (!this.disposed) this.onStatus({ phase: 'failed', renderer: null, message: error instanceof Error ? error.message : '画布打不开' });
    }
  }

  dispose() {
    this.disposed = true;
    cancelAnimationFrame(this.frame);
    window.clearTimeout(this.ratioTimer);
    window.clearTimeout(this.springTimer);
    this.cleanups.forEach(clean => clean());
    if (stage.player === this.player) stage.player = null;
    this.player?.destroy();
    this.canvas.remove();
  }

  // ---------------------------------------------------------------- 数据变化
  /** 载入贴图要一会儿，这期间可能已经改过东西，画布准备好后先追上。 */
  private catchUp() {
    const state = useStudio.getState(), latest = state.history?.present;
    if (!latest || !this.player) return;
    const action = findAction(latest.actions, latest.active);
    if (action !== this.action) { this.action = action; this.player.setAction(action, { springs: false }); }
    if (latest.character !== this.character || state.solo) this.showCharacter(latest.character, state.solo ? state.selected : null);
    this.settleSprings();
  }

  private showCharacter(character: Character, only: string | null) {
    this.character = character;
    void this.player?.setCharacter(this.presented(character, only), { springs: false }).then(() => this.settleSprings(), () => undefined);
  }

  private follow(now: ReturnType<typeof useStudio.getState>, old: ReturnType<typeof useStudio.getState>) {
    // Zustand 先通知，React 随后才卸载旧画布。旧播放器不能用自己的目录加载另一面的贴图。
    if (now.project?.base_url !== this.baseUrl) return;
    this.dirty = true;
    if (now.playing !== old.playing) this.sharpen();
    // 不循环播放时停在末尾，再按播放要从头来
    if (now.playing && !old.playing && clock.get().time >= durationOf(this.action) - 1e-3) clock.set({ ...clock.get(), time: 0 });
    if (now.tool !== old.tool) { this.hovered = null; this.overlay.title = ''; }
    const next = now.history?.present, last = old.history?.present;
    if (!next || !this.player) return;
    const action = findAction(next.actions, next.active);
    if (action !== this.action) {
      this.action = action;
      this.player.setAction(action, { springs: false });
    }
    if (next.character !== last?.character || now.solo !== old.solo || (now.solo && now.selected !== old.selected)) {
      this.showCharacter(next.character, now.solo ? now.selected : null);
    }
    this.settleSprings();
  }

  /** 改着的时候先沿用旧的弹簧结果，停手一会儿再重算。 */
  private settleSprings() {
    if (!this.player?.stale) return;
    window.clearTimeout(this.springTimer);
    this.springTimer = window.setTimeout(() => {
      if (this.disposed || !this.player?.stale) return;
      if (this.gesture) { this.settleSprings(); return; }
      this.player.refresh();
      this.dirty = true;
    }, 160);
  }

  /** “只看选中”时把其余部件调淡，选中的那件照常显示。 */
  private presented(character: Character, only: string | null): Character {
    const part = only && character.parts.find(item => item.id === only);
    if (!part) return character;
    const keep = new Set([part.id, part.mask, part.eye && part.role === 'upper' ? part.id : undefined]);
    return { ...character, parts: character.parts.map(item => keep.has(item.id) ? item : { ...item, alpha: (item.alpha ?? 1) * .1 }) };
  }

  // ---------------------------------------------------------------- 每一帧
  private tick = (now: number) => {
    if (this.disposed) return;
    const state = useStudio.getState(), delta = Math.min(.1, (now - this.before) / 1000) * state.speed;
    if (state.project?.base_url !== this.baseUrl) return;
    this.before = now;
    let { time } = clock.get();
    if (state.playing) {
      const step = advance(time, delta, durationOf(this.action), state.loop);
      time = step.time;
      if (step.ended) state.setPlaying(false);
    }
    if (state.playing || this.dirty || time !== this.painted) this.paint(time, state.overrides);
    this.frame = requestAnimationFrame(this.tick);
  };
  private painted = -1;

  private paint(time: number, overrides: Values) {
    if (!this.player) return;
    this.dirty = false;
    this.painted = time;
    // 网格模式回到原图姿势，画面坐标就是部件坐标，折线可以直接拖
    const rest = useStudio.getState().tool === 'mesh';
    if (rest) this.player.pose({});
    else this.player.seek(time, overrides);
    // 网格模式只有画面回到原图，滑块还是播放头这一刻的数值，这样加关键帧不会写进一堆零
    clock.set({ time, values: { ...MeshPlayer.evaluate(this.action, sampleFrame(this.action, frameAt(this.action, time))), ...overrides } });
    this.drawOverlay();
  }

  /** 时间轴拖动播放头时调用。 */
  seek(time: number) {
    clock.set({ ...clock.get(), time });
    this.dirty = true;
  }

  // ---------------------------------------------------------------- 缩放和平移
  private size(): Point { return [this.host.clientWidth, this.host.clientHeight]; }

  fit() {
    const [width, height] = this.size();
    if (!width || !height) return;
    this.fitted = true;
    this.setView(fitBox(this.character.stage, characterBox(this.character), width, height), true);
  }

  actualSize() {
    const [width, height] = this.size();
    this.setView(zoomAt(this.view, 1, width / 2, height / 2));
  }

  zoomBy(factor: number) {
    const [width, height] = this.size();
    this.setView(zoomAt(this.view, this.view.zoom * factor, width / 2, height / 2));
  }

  private setView(view: View, fitted = false) {
    this.view = view;
    this.fitted = fitted;
    this.layout();
    this.onZoom(view.zoom);
    window.clearTimeout(this.ratioTimer);
    this.ratioTimer = window.setTimeout(() => this.sharpen(), 120);
  }

  private layout() {
    const [, , width, height] = this.character.stage, { zoom, x, y } = this.view, [w, h] = this.size(), dpr = window.devicePixelRatio || 1;
    Object.assign(this.canvas.style, { width: `${width * zoom}px`, height: `${height * zoom}px`, transform: `translate(${x}px, ${y}px)` });
    if (this.overlay.width !== Math.round(w * dpr) || this.overlay.height !== Math.round(h * dpr)) {
      this.overlay.width = Math.round(w * dpr);
      this.overlay.height = Math.round(h * dpr);
    }
    this.dirty = true;
  }

  /** 画布像素跟着缩放走，放大看描线也是清楚的。软件绘制较慢，播放时用半尺寸。 */
  private sharpen() {
    if (!this.player) return;
    const wanted = this.view.zoom * (window.devicePixelRatio || 1);
    const software = this.player.renderer === 'software', most = software ? (useStudio.getState().playing ? .5 : 1) : MAX_PIXEL_RATIO;
    this.player.setPixelRatio(Math.min(most, Math.max(.25, wanted)));
    this.dirty = true;
  }

  // ---------------------------------------------------------------- 指针
  private local(event: MouseEvent): Point {
    const rect = this.overlay.getBoundingClientRect();
    return [event.clientX - rect.left, event.clientY - rect.top];
  }

  private onWheel = (event: WheelEvent) => {
    event.preventDefault();
    const [x, y] = this.local(event), unit = event.deltaMode === 1 ? 16 : 1;
    this.setView(zoomAt(this.view, this.view.zoom * Math.exp(-event.deltaY * unit * (event.ctrlKey ? .01 : .0016)), x, y));
  };

  private onPointerDown = (event: PointerEvent) => {
    const at = this.local(event), { tool } = useStudio.getState();
    this.overlay.setPointerCapture(event.pointerId);
    this.pointers.set(event.pointerId, at);
    if (this.pointers.size === 2) {
      const [a, b] = [...this.pointers.values()];
      this.gesture = { kind: 'pinch', x: (a[0] + b[0]) / 2, y: (a[1] + b[1]) / 2, view: this.view, span: Math.hypot(a[0] - b[0], a[1] - b[1]) || 1, moved: true };
      return;
    }
    const pan = tool === 'hand' || event.button === 1 || event.button === 2;
    const kind = pan ? 'pan' : tool === 'rig' ? this.grabRig(at) : tool === 'mesh' ? this.grabNode(at) : this.grabShape(at);
    this.gesture = { kind, x: at[0], y: at[1], view: this.view, span: 1, moved: false };
    this.gestureKey = newGesture();
    if (pan) this.overlay.classList.add('is-grabbing');
  };

  /** “骨骼”模式：圆圈里碰到的部件属于哪个把手，就拖哪几个滑块。 */
  private grabRig(at: Point): 'rig' | 'press' {
    const hit = this.reach(at), handle = hit && findHandle(this.character, hit.id);
    if (!hit || !handle) return 'press';
    const { values } = clock.get();
    this.rig = { handle, start: { character: this.character, part: hit.id, point: hit.at, values } };
    useStudio.getState().setPlaying(false);
    return 'rig';
  }

  /** 圆圈中心没碰到时，往外找最近的部件。 */
  private reach([x, y]: Point): { id: string; at: Point } | null {
    if (!this.player) return null;
    for (const radius of [0, BRUSH * .35, BRUSH * .7, BRUSH]) {
      for (let step = 0; step < (radius ? 12 : 1); step++) {
        const angle = step / 12 * Math.PI * 2, hit = this.player.pick(...toStage(this.view, this.character.stage, x + Math.cos(angle) * radius, y + Math.sin(angle) * radius))
          .find(item => findHandle(this.character, item.id));
        if (hit) return hit;
      }
    }
    return null;
  }

  /** “选择”模式：只有已经选中的部件能拖，点别的只是换选中，免得误移。 */
  private grabShape(at: Point): 'move' | 'turn' | 'scale' | 'press' {
    const { selected, together, history } = useStudio.getState(), part = findPart(this.character, selected), grip = this.gripAt(at);
    if (!part || !history || (!grip && !this.pickAt(at).includes(part.id))) return 'press';
    const ids = together ? groupOf(this.character, part.id) : [part.id], boxes = this.character.parts.filter(item => ids.includes(item.id)).map(item => item.rect);
    const x0 = Math.min(...boxes.map(r => r[0])), y0 = Math.min(...boxes.map(r => r[1])), x1 = Math.max(...boxes.map(r => r[0] + r[2])), y1 = Math.max(...boxes.map(r => r[1] + r[3]));
    const box = this.box ?? [at[0], at[1], at[0], at[1]];
    this.shape = { document: history.present, ids, center: [(x0 + x1) / 2, (y0 + y1) / 2], screen: [(box[0] + box[2]) / 2, (box[1] + box[3]) / 2], values: clock.get().values };
    useStudio.getState().setPlaying(false);
    return grip ?? 'move';
  }

  /** “网格”模式：拖弹簧折线上的点。第一个点是根，也可以挪。 */
  private grabNode([x, y]: Point): 'node' | 'press' {
    const part = findPart(this.character, useStudio.getState().selected), line = part?.spring && this.character.physics?.chains[part.spring]?.line;
    if (!part?.spring || !line) return 'press';
    const index = line.findIndex(point => { const [px, py] = toScreen(this.view, this.character.stage, ...point); return Math.hypot(px - x, py - y) < 11; });
    if (index < 0) return 'press';
    this.node = { chain: part.spring, index };
    return 'node';
  }

  private gripAt([x, y]: Point): 'turn' | 'scale' | null {
    if (!this.box || useStudio.getState().tool !== 'select') return null;
    const [x0, y0, x1, y1] = this.box, near = (px: number, py: number) => Math.hypot(px - x, py - y) < 10;
    if (near((x0 + x1) / 2, y0 - TURN_GAP)) return 'turn';
    return [[x0, y0], [x1, y0], [x0, y1], [x1, y1]].some(([px, py]) => near(px, py)) ? 'scale' : null;
  }

  private drag(kind: NonNullable<typeof this.gesture>['kind'], at: Point, from: Point, shift: boolean) {
    const { zoom } = this.view, delta: Point = [(at[0] - from[0]) / zoom, (at[1] - from[1]) / zoom], { edit, setOverrides, setField } = useStudio.getState();
    if (kind === 'rig' && this.rig) {
      const { handle, start } = this.rig, fields = shift && handle.shift?.length ? handle.shift : handle.drag;
      setOverrides(dragValues({ ...start, fields }, delta));
      if (fields[0]) setField(fields[0]);
    }
    if (kind === 'node' && this.node) {
      const { chain, index } = this.node, spot = toStage(this.view, this.character.stage, ...at);
      edit('调整弹簧折线', document => moveChainPoint(document, chain, index, spot), this.gestureKey);
    }
    if (!this.shape) return;
    const { document, ids, center, screen, values } = this.shape, name = ids.length > 1 ? '这一组' : findPart(this.character, ids[0])?.label ?? '部件', key = this.gestureKey;
    if (kind === 'move') {
      const [dx, dy] = toRestDelta(this.character, ids[0], values, delta);
      edit(`移动${name}`, () => transformParts(document, ids, { dx, dy }, center), key);
    }
    if (kind === 'turn') {
      const angle = (point: Point) => Math.atan2(point[1] - screen[1], point[0] - screen[0]) * 180 / Math.PI;
      const turn = ((angle(at) - angle(from) + 540) % 360) - 180;
      edit(`旋转${name}`, () => transformParts(document, ids, { turn: shift ? Math.round(turn / 15) * 15 : turn }, center), key);
    }
    if (kind === 'scale') {
      const reach = (point: Point) => Math.hypot(point[0] - screen[0], point[1] - screen[1]);
      edit(`缩放${name}`, () => transformParts(document, ids, { scale: Math.min(8, Math.max(.1, reach(at) / Math.max(1, reach(from)))) }, center), key);
    }
  }

  private onPointerMove = (event: PointerEvent) => {
    const at = this.local(event), gesture = this.gesture;
    this.pointer = event.pointerType === 'touch' ? null : at;
    if (this.pointers.has(event.pointerId)) this.pointers.set(event.pointerId, at);
    if (gesture?.kind === 'pinch' && this.pointers.size >= 2) {
      const [a, b] = [...this.pointers.values()], x = (a[0] + b[0]) / 2, y = (a[1] + b[1]) / 2;
      const zoomed = zoomAt(gesture.view, gesture.view.zoom * Math.hypot(a[0] - b[0], a[1] - b[1]) / gesture.span, gesture.x, gesture.y);
      this.setView({ ...zoomed, x: zoomed.x + x - gesture.x, y: zoomed.y + y - gesture.y });
      return;
    }
    if (gesture) {
      const dx = at[0] - gesture.x, dy = at[1] - gesture.y;
      if (!gesture.moved && Math.hypot(dx, dy) > 4) gesture.moved = true;
      // 用手指在“选择”模式下拖动时也平移画布
      if (!gesture.moved) return;
      if (gesture.kind === 'pan' || (gesture.kind === 'press' && event.pointerType === 'touch')) this.setView({ ...gesture.view, x: gesture.view.x + dx, y: gesture.view.y + dy });
      else if (gesture.kind !== 'press') this.drag(gesture.kind, at, [gesture.x, gesture.y], event.shiftKey);
      return;
    }
    if (useStudio.getState().tool !== 'hand') this.hover(at);
    this.dirty = true;
  };

  private onPointerUp = (event: PointerEvent) => {
    const gesture = this.gesture, at = this.local(event);
    this.pointers.delete(event.pointerId);
    this.overlay.classList.remove('is-grabbing');
    if (gesture?.kind === 'pinch') { if (this.pointers.size < 2) this.gesture = null; return; }
    this.gesture = null;
    this.rig = null; this.shape = null; this.node = null;
    this.settleSprings();
    if (gesture && gesture.kind !== 'pan' && !gesture.moved && event.type === 'pointerup') this.press(at);
    this.dirty = true;
  };

  private pickAt([x, y]: Point): string[] {
    if (!this.player) return [];
    const [sx, sy] = toStage(this.view, this.character.stage, x, y);
    return this.player.pick(sx, sy).map(hit => hit.id);
  }

  private hover(at: Point) {
    const rig = useStudio.getState().tool === 'rig', id = rig ? this.reach(at)?.id ?? null : this.pickAt(at)[0] ?? null, grip = this.gripAt(at);
    this.overlay.style.cursor = grip === 'turn' ? 'grab' : grip === 'scale' ? 'nwse-resize' : '';
    if (id !== this.hovered) { this.hovered = id; this.overlay.title = id && !rig ? this.part(id)?.label ?? '' : ''; }
  }

  /** 点一下选最上面的部件，在原处再点依次选下面的。 */
  private press(at: Point) {
    const ids = this.pickAt(at), last = this.lastPick, { selected, select } = useStudio.getState();
    if (!ids.length) { this.lastPick = null; select(null); return; }
    const again = last && Math.hypot(at[0] - last.at[0], at[1] - last.at[1]) < 5 && last.ids.join() === ids.join() && selected === last.ids[last.index];
    const index = again ? (last.index + 1) % ids.length : 0;
    this.lastPick = { at, ids, index };
    select(ids[index]);
  }

  private part(id: string): Part | undefined { return this.character.parts.find(part => part.id === id); }

  // ---------------------------------------------------------------- 叠加层
  private drawOverlay() {
    const context = this.overlay.getContext('2d');
    if (!context || !this.player) return;
    const dpr = window.devicePixelRatio || 1, { selected, tool, guides, together } = useStudio.getState();
    context.setTransform(1, 0, 0, 1, 0, 0);
    context.clearRect(0, 0, this.overlay.width, this.overlay.height);
    context.setTransform(dpr, 0, 0, dpr, 0, 0);
    context.lineJoin = context.lineCap = 'round';
    this.box = null;
    if (guides) this.drawGuides(context);
    if (tool === 'rig') { this.drawRig(context); return; }
    if (tool !== 'hand' && this.hovered && this.hovered !== selected && !this.gesture?.moved) this.drawOutline(context, this.hovered, 1.25, `${ACCENT}99`);
    if (!selected) return;
    const mates = together && tool === 'select' ? groupOf(this.character, selected) : [selected];
    for (const id of mates) if (id !== selected) this.grow(this.drawOutline(context, id, 1.25, `${ACCENT}aa`));
    this.grow(this.drawOutline(context, selected, 2, ACCENT));
    if (tool === 'mesh') this.drawMesh(context, selected);
    if (tool === 'select' && this.box) this.drawGrips(context, this.box);
  }

  private grow(box: [number, number, number, number] | null) {
    if (box) this.box = this.box ? [Math.min(this.box[0], box[0]), Math.min(this.box[1], box[1]), Math.max(this.box[2], box[2]), Math.max(this.box[3], box[3])] : box;
  }

  /** 圆圈和它会拖动的部位。几件合成一整块，只留外轮廓。 */
  private drawRig(context: CanvasRenderingContext2D) {
    const handle = this.rig?.handle ?? (this.hovered ? findHandle(this.character, this.hovered) : undefined);
    if (handle) this.drawRegion(context, handle.parts);
    if (!this.pointer) return;
    const [x, y] = this.pointer;
    context.beginPath(); context.arc(x, y, BRUSH, 0, Math.PI * 2);
    context.fillStyle = `${GUIDE}${this.rig ? '22' : '38'}`; context.fill();
    context.strokeStyle = `${GUIDE}90`; context.lineWidth = 1; context.stroke();
    if (!handle) return;
    const hint = handle.shift?.length && JSON.stringify(handle.shift) !== JSON.stringify(handle.drag) ? `${handle.label}（按住 Shift 换一种动法）` : handle.label;
    context.font = '12px system-ui, sans-serif';
    const width = context.measureText(hint).width + 16, top = y + BRUSH + 8;
    context.beginPath(); context.roundRect(x - width / 2, top, width, 24, 7); context.fillStyle = 'rgba(20, 20, 28, .86)'; context.fill();
    context.fillStyle = '#fff'; context.textAlign = 'center'; context.textBaseline = 'middle'; context.fillText(hint, x, top + 12.5); context.textAlign = 'start';
  }

  private drawGrips(context: CanvasRenderingContext2D, [x0, y0, x1, y1]: [number, number, number, number]) {
    const middle = (x0 + x1) / 2;
    context.setLineDash([4, 4]); context.strokeStyle = `${ACCENT}99`; context.lineWidth = 1; context.strokeRect(x0, y0, x1 - x0, y1 - y0); context.setLineDash([]);
    context.beginPath(); context.moveTo(middle, y0); context.lineTo(middle, y0 - TURN_GAP); context.stroke();
    const grip = (x: number, y: number, round: boolean) => {
      context.beginPath();
      if (round) context.arc(x, y, 5.5, 0, Math.PI * 2); else context.roundRect(x - 4.5, y - 4.5, 9, 9, 2);
      context.fillStyle = '#fff'; context.fill(); context.strokeStyle = ACCENT; context.lineWidth = 1.5; context.stroke();
    };
    [[x0, y0], [x1, y0], [x0, y1], [x1, y1]].forEach(([x, y]) => grip(x, y, false));
    grip(middle, y0 - TURN_GAP, true);
  }

  private drawMesh(context: CanvasRenderingContext2D, id: string) {
    const grid = this.player?.geometry(id), part = this.part(id), at = (x: number, y: number) => toScreen(this.view, this.character.stage, x, y);
    if (grid) {
      context.beginPath();
      for (let i = 0; i < grid.indices.length; i += 3) {
        const points = [0, 1, 2].map(k => at(grid.xy[grid.indices[i + k] * 2], grid.xy[grid.indices[i + k] * 2 + 1]));
        context.moveTo(...points[0]); context.lineTo(...points[1]); context.lineTo(...points[2]); context.closePath();
      }
      context.strokeStyle = `${GUIDE}66`; context.lineWidth = .75; context.stroke();
    }
    const line = part?.spring && this.character.physics?.chains[part.spring]?.line;
    if (!line) return;
    context.beginPath(); line.forEach((point, index) => index ? context.lineTo(...at(...point)) : context.moveTo(...at(...point)));
    context.strokeStyle = '#fff'; context.lineWidth = 5; context.stroke(); context.strokeStyle = CHAIN; context.lineWidth = 2.5; context.stroke();
    line.forEach((point, index) => {
      context.beginPath(); context.arc(...at(...point), index ? 5.5 : 7, 0, Math.PI * 2);
      context.fillStyle = index ? '#fff' : CHAIN; context.fill(); context.strokeStyle = index ? CHAIN : '#fff'; context.lineWidth = 2; context.stroke();
    });
  }

  /** 部件轮廓在屏幕上的路径；贴图还没读完时返回 null。 */
  private shapeOf(id: string): { path: Path2D; box: [number, number, number, number] } | null {
    const part = this.part(id), shape = part?.mask ? this.part(part.mask) : part, grid = shape && this.player?.geometry(shape.id);
    if (!shape || !grid) return null;
    const url = this.baseUrl + shape.texture, loops = this.outlines.get(url);
    if (!loops) {
      void outlineOf(url).then(result => { this.outlines.set(url, result); this.dirty = true; }, () => undefined);
      return null;
    }
    const { zoom, x, y } = this.view, [left, top] = this.character.stage, path = new Path2D(), box: [number, number, number, number] = [Infinity, Infinity, -Infinity, -Infinity];
    for (const loop of loops) {
      const moved = warpPoints(grid, loop, shape.rect[0], shape.rect[1]);
      for (let i = 0; i < moved.length; i += 2) {
        const px = (moved[i] - left) * zoom + x, py = (moved[i + 1] - top) * zoom + y;
        if (i) path.lineTo(px, py); else path.moveTo(px, py);
        box[0] = Math.min(box[0], px); box[1] = Math.min(box[1], py); box[2] = Math.max(box[2], px); box[3] = Math.max(box[3], py);
      }
      path.closePath();
    }
    return loops.length ? { path, box } : null;
  }

  /** 描出部件轮廓，返回它在屏幕上的外框。 */
  private drawOutline(context: CanvasRenderingContext2D, id: string, width: number, color: string): [number, number, number, number] | null {
    const shape = this.shapeOf(id);
    if (!shape) return null;
    context.strokeStyle = 'rgba(255, 255, 255, .85)'; context.lineWidth = width + 2; context.stroke(shape.path);
    context.strokeStyle = color; context.lineWidth = width; context.stroke(shape.path);
    return shape.box;
  }

  /** 几件合成一整块：先画粗线，再把里面挖空，剩下的就是外轮廓。 */
  private drawRegion(context: CanvasRenderingContext2D, ids: string[]) {
    const shapes = ids.flatMap(id => this.shapeOf(id) ?? []), { width, height } = this.overlay, dpr = window.devicePixelRatio || 1;
    if (!shapes.length) return;
    if (this.sketch.width !== width || this.sketch.height !== height) { this.sketch.width = width; this.sketch.height = height; }
    const layer = this.sketch.getContext('2d');
    if (!layer) return;
    const stamp = (alpha: number, paint: () => void) => {
      layer.setTransform(1, 0, 0, 1, 0, 0); layer.globalCompositeOperation = 'source-over'; layer.clearRect(0, 0, width, height); layer.setTransform(dpr, 0, 0, dpr, 0, 0);
      paint();
      context.save(); context.setTransform(1, 0, 0, 1, 0, 0); context.globalAlpha = alpha; context.drawImage(this.sketch, 0, 0); context.restore();
    };
    layer.lineJoin = 'round';
    stamp(.2, () => { layer.fillStyle = GUIDE; shapes.forEach(shape => layer.fill(shape.path)); });
    stamp(.95, () => {
      layer.strokeStyle = GUIDE; layer.lineWidth = 4; shapes.forEach(shape => layer.stroke(shape.path));
      layer.globalCompositeOperation = 'destination-out'; shapes.forEach(shape => layer.fill(shape.path));
    });
  }

  private drawGuides(context: CanvasRenderingContext2D) {
    const player = this.player!, at = (point: Point) => toScreen(this.view, this.character.stage, ...point);
    const bones = player.skeleton(), byId = new Map(bones.map(bone => [bone.id, bone]));
    const line = (from: Point, to: Point) => { const a = at(from), b = at(to); context.moveTo(a[0], a[1]); context.lineTo(b[0], b[1]); };
    context.beginPath();
    for (const id of Object.keys(this.character.physics?.chains ?? {})) {
      const points = player.chain(id);
      points?.slice(1).forEach((point, index) => line(points[index], point));
    }
    context.strokeStyle = `${CHAIN}c0`; context.lineWidth = 1.5; context.stroke();
    context.beginPath();
    for (const bone of bones) {
      const parent = bone.parent ? byId.get(bone.parent) : undefined;
      if (bone.to) line(bone.at, bone.to);
      else if (parent) line(parent.at, bone.at);
    }
    context.strokeStyle = `${GUIDE}b0`; context.lineWidth = 1.5; context.stroke();
    for (const bone of bones) {
      const [x, y] = at(bone.at);
      context.beginPath(); context.arc(x, y, 3.5, 0, Math.PI * 2);
      context.fillStyle = '#fff'; context.fill();
      context.strokeStyle = GUIDE; context.lineWidth = 1.5; context.stroke();
    }
  }

  /** 静止姿势下看得见的部件，导出 PSD 时用。 */
  visibleAtRest(): Set<string> {
    const player = this.player;
    if (!player) return new Set();
    player.pose({});
    const visible = new Set(this.character.parts.filter(part => part.hidden || player.geometry(part.id)).map(part => part.id));
    this.dirty = true;
    return visible;
  }

  /** 给工程列表用的小图：整个角色，透明底。 */
  thumbnail(edge = 320): HTMLCanvasElement | null {
    if (!this.player) return null;
    const box = characterBox(this.character), [left, top, width] = this.character.stage, scale = this.canvas.width / width, k = edge / Math.max(box[2], box[3]);
    const image = document.createElement('canvas');
    image.width = Math.round(box[2] * k); image.height = Math.round(box[3] * k);
    const context = image.getContext('2d');
    if (!context) return null;
    context.imageSmoothingQuality = 'high';
    context.drawImage(this.canvas, (box[0] - left) * scale, (box[1] - top) * scale, box[2] * scale, box[3] * scale, 0, 0, image.width, image.height);
    return image;
  }
}
