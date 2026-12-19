/**
 * ai-draw Live2D Studio 角色的 Phaser 4 运行时。
 *
 * 由 `aidraw live2d export` 和播放引擎（engine.js）一起拷进游戏的 src/vendor/live2d/。不要在游戏里改它：
 * 重新导出会覆盖。要改就改 ai-draw 仓库的 tools/live2d_runtime/live2d.ts，再导出一次。
 *
 *   import "./vendor/live2d/live2d";                                   // 注册加载类型和 this.add.live2d
 *   this.load.live2d("heroine", "assets/live2d/heroine/heroine.json");  // 或者 asset pack 里写 { "type": "live2d", ... }
 *   const heroine = this.add.live2d(640, 700, "heroine");               // 默认播放工程当前的动作
 *   heroine.play("attack", { then: "idle" }).on("event", (name: string) => …);
 *   heroine.setExpression("smile").talk(true).lookAt(pointer.x, pointer.y);
 *
 * 每个朝向各用一块画布和 WebGL2 上下文，每帧只更新当前朝向。同屏一两个角色在桌面浏览器上没问题；
 * 浏览器对 WebGL 上下文的数量有上限（一般 16 个），角色多了要换做法。
 */
import Phaser from "phaser";
import "./engine.js";
import type { MeshPlayerApi, Player } from "./engine.js";
import type { Action, Character, Point, Values } from "./types";

export const LIVE2D_FORMAT = "ai-draw-live2d";
export const LIVE2D_RUNTIME_VERSION = 3;

const MeshPlayer = (globalThis as unknown as { MeshPlayer: MeshPlayerApi }).MeshPlayer;

/** 表情预设：一组滑块的数值，套上时盖过动作里这几个通道。 */
export interface ExpressionPreset {
	label?: string;
	values: Values;
}

export interface Live2DAction extends Action {
	/** 动作事件：[帧号, 名字]，播到那一帧时角色发出 "event"。 */
	events?: [number, string][];
}

export type Live2DViewName = "front" | "side";

export interface Live2DView {
	/** 从原画像素换算到游戏坐标的倍率。两个朝向按静止时的可见身高对齐。 */
	viewScale?: number;
	standingHeight?: number;
	character: Character & { expressions?: Record<string, ExpressionPreset> };
	actions: Record<string, Live2DAction>;
	/** 不指定动作时播的那一个 */
	default: string;
	anchor?: Point;
}

/** 默认朝向在顶层，单朝向文件没有 alternate。两个朝向的贴图都在这张图集里。 */
export interface Live2DData extends Live2DView {
	format: typeof LIVE2D_FORMAT;
	version: number;
	name: string;
	alternate?: Live2DView;
	/** 图集里每张部件贴图的位置 [x, y, 宽, 高]，图集是同名的 .png */
	atlas: { frames: Record<string, [number, number, number, number]> };
	source?: { project?: string; revision?: number; revisions?: Record<Live2DViewName, number>; exported_at?: string };
}

export interface Live2DFileConfig {
	key: string;
	/** <key>.json 的地址；图集和缩略图默认在同一目录、同名的 .png 和 .thumb.png */
	url?: string;
	atlasURL?: string;
	/** false 表示不加载缩略图（只有工作室的项目面板用它） */
	thumbnailURL?: string | false;
}

export interface Live2DOptions {
	/** 起始朝向。未指定时按动作选择，两个朝向都有的动作使用工程默认朝向。 */
	view?: Live2DViewName;
	/** 开始播哪个动作，默认是该朝向的待机 */
	action?: string;
	expression?: string;
	flipX?: boolean;
	/** 画布分辨率倍数，默认 1（和原图一样大） */
	resolution?: number;
	/** 自动眨眼：动作里没有眨眼、或者表情盖住了眼睛时才会眨。默认开 */
	autoBlink?: boolean;
	/** 锚点，默认用导出时算好的原图底边中点，侧面角色优先对齐鞋底 */
	origin?: [number, number];
}

export interface PlayOptions {
	/** 从上一个动作过渡过来的秒数，默认 0.2 */
	fade?: number;
	/** 已经在播这个动作时也从头播 */
	restart?: boolean;
	/** 不循环的动作播完以后接着播哪个 */
	then?: string;
}

const ATLAS = "__live2d_atlas";
const THUMB = "__live2d_thumb";
export const live2dAtlasKey = (key: string) => key + ATLAS;
export const live2dThumbKey = (key: string) => key + THUMB;

/** 已加载的角色数据；不是 Live2D 角色就返回 null。工作室也用这个格式标记认角色。 */
export function live2dData(scene: Phaser.Scene, key: string): Live2DData | null {
	const data = scene.cache.json.get(key) as Live2DData | undefined;
	return data && data.format === LIVE2D_FORMAT ? data : null;
}

// ---------------------------------------------------------------- 加载

function loadLive2D(this: Phaser.Loader.LoaderPlugin, key: string | Live2DFileConfig, url?: string) {
	const config: Live2DFileConfig = typeof key === "string" ? { key, url } : key;
	const json = config.url ?? `${config.key}.json`;
	const stem = json.replace(/\.json$/i, "");
	this.json(config.key, json);
	this.image(live2dAtlasKey(config.key), config.atlasURL ?? `${stem}.png`);
	if (config.thumbnailURL !== false) {
		this.image(live2dThumbKey(config.key), config.thumbnailURL ?? `${stem}.thumb.png`);
	}
	return this;
}

Phaser.Loader.FileTypesManager.register("live2d", loadLive2D);
// 已经建好的加载器（这个文件比游戏晚加载时）也能用
(Phaser.Loader.LoaderPlugin.prototype as unknown as { live2d: typeof loadLive2D }).live2d = loadLive2D;

/** 图集切成每个部件一张画布，同一个角色所有实例共用。 */
const slices = new WeakMap<object, Map<string, Record<string, HTMLCanvasElement>>>();

function partSources(scene: Phaser.Scene, key: string, data: Live2DData): Record<string, HTMLCanvasElement> {
	const textures = scene.sys.textures;
	let byKey = slices.get(textures);
	if (!byKey) {
		byKey = new Map();
		slices.set(textures, byKey);
	}
	const known = byKey.get(key);
	if (known) {
		return known;
	}
	if (!textures.exists(live2dAtlasKey(key))) {
		throw new Error(`Live2D 角色“${key}”的图集没有加载`);
	}
	const image = textures.get(live2dAtlasKey(key)).getSourceImage() as CanvasImageSource;
	const found: Record<string, HTMLCanvasElement> = {};
	for (const [path, [x, y, w, h]] of Object.entries(data.atlas.frames)) {
		const canvas = document.createElement("canvas");
		canvas.width = w;
		canvas.height = h;
		canvas.getContext("2d")!.drawImage(image, x, y, w, h, 0, 0, w, h);
		found[path] = canvas;
	}
	byKey.set(key, found);
	return found;
}

// ---------------------------------------------------------------- 小工具

const lerp = (a: number, b: number, t: number) => a + (b - a) * t;
const clamp = (value: number, low: number, high: number) => Math.min(high, Math.max(low, value));
const smooth = (t: number) => t * t * (3 - 2 * t);
const mix = (a: number[], b: number[], t: number) => Array.from({ length: Math.max(a.length, b.length) }, (_, i) => lerp(a[i] ?? 0, b[i] ?? 0, t));

/** 和引擎一致：不循环的动作停在最后一刻，循环的绕回开头。 */
function frameOf(clip: Action, seconds: number) {
	return clip.loop === false
		? Math.min(clip.frames * (1 - 1e-9), Math.max(0, seconds * clip.fps))
		: ((seconds * clip.fps % clip.frames) + clip.frames) % clip.frames;
}

const BLINK_SECONDS = 0.16;
const SYLLABLE_SECONDS = [0.1, 0.17];
let serial = 0;

// ---------------------------------------------------------------- 角色

/**
 * 场景里的一个角色。是一张普通的 Phaser 图片：位置、缩放、旋转、翻转、深度、透明度、相机、容器都照常用。
 * 事件："ready"（画出第一帧）、"start"（开始播一个动作）、"loop"（循环动作播完一圈）、
 * "complete"（不循环的动作播完）、"event"（动作事件，参数是名字和动作）。
 */
export class Live2DCharacter extends Phaser.GameObjects.Image {

	readonly characterKey: string;
	private readonly drawings = new Map<Live2DViewName, Live2DData>();
	private readonly players = new Map<Live2DViewName, { player: Player; key: string }>();
	private drawing: Live2DData;
	private readonly originOverride?: Point;
	private lastSide: "left" | "right" | null = null;

	/** 目前这套骨架和动作。 */
	get live2d(): Live2DData { return this.drawing; }
	get view(): Live2DViewName { return this.drawing.character.facing ? "side" : "front"; }
	get views(): Live2DViewName[] { return [...this.drawings.keys()]; }
	/** 第一帧画好以后完成 */
	readonly ready: Promise<this>;
	player: Player | null = null;
	/** 正在播的动作编号 */
	action: string;
	/** 动作里的第几秒 */
	time = 0;
	timeScale = 1;
	paused = false;
	autoBlink: boolean;

	private readonly pixelRatio: number;
	private get resolution(): number { return this.pixelRatio * (this.drawing.viewScale ?? 1); }
	private destroyed = false;
	private ended = false;
	private firstTick = true;
	private next: string | null = null;
	private mood: { name: string | null; from: Values; to: Values; k: number; length: number } = { name: null, from: {}, to: {}, k: 1, length: 0 };
	private speech = { on: false, manual: null as number | null, value: 0, start: 0, length: 0.12, amplitude: 0, clock: 0 };
	private blink = { clock: 0, next: 1 + Math.random() * 3, start: -1 };
	private gaze = { target: null as Point | null, x: 0, y: 0 };

	constructor(scene: Phaser.Scene, x: number, y: number, key: string, options: Live2DOptions = {}) {
		super(scene, x, y, "__DEFAULT");
		const data = live2dData(scene, key);
		if (!data) {
			throw new Error(`Live2D 角色“${key}”还没有加载：先在 preload 里 this.load.live2d("${key}", …)，或在 asset pack 里登记`);
		}
		this.characterKey = key;
		this.drawings.set(data.character.facing ? "side" : "front", data);
		if (data.alternate) {
			const { alternate, ...main } = data;
			this.drawings.set(alternate.character.facing ? "side" : "front", { ...main, ...alternate, alternate: main });
		}
		const preferred = options.view && this.drawings.get(options.view);
		this.drawing = preferred || (options.action && this.forAction(options.action)) || data;
		this.action = options.action && Object.prototype.hasOwnProperty.call(this.drawing.actions, options.action) ? options.action : this.drawing.default;
		this.pixelRatio = options.resolution ?? 1;
		this.autoBlink = options.autoBlink ?? true;
		this.originOverride = options.origin;
		this.align();
		if (options.flipX) this.setFlipX(true);
		if (options.expression) this.setExpression(options.expression, 0);
		this.ready = this.boot().then(() => this);
	}

	private forAction(name: string) {
		return [...this.drawings.values()].find(data => Object.prototype.hasOwnProperty.call(data.actions, name));
	}

	private align() {
		const [x, y] = this.originOverride ?? this.live2d.anchor ?? [0.5, 1];
		this.setOrigin(x, y);
	}

	private async boot() {
		try {
			// 两面一次备好。之后转身只更换贴图和播放器，不重新解码或重算弹簧。
			const sources = partSources(this.scene, this.characterKey, this.live2d);
			for (const [view, data] of this.drawings) {
				const canvas = document.createElement("canvas");
				const player = await MeshPlayer.create(canvas, data.character, data.actions[data.default], sources, {
					pixelRatio: this.pixelRatio * (data.viewScale ?? 1), autoplay: false,
				});
				if (this.destroyed) {
					player.destroy();
					return;
				}
				const key = `${this.characterKey}__live2d_${++serial}`;
				this.players.set(view, { player, key });
				player.prepare(Object.values(data.actions));
				this.scene.sys.textures.addImage(key, canvas as unknown as HTMLImageElement);
			}
			this.bindDrawing();
		} catch (error) {
			this.releaseDrawings();
			throw error;
		}
		this.emit("ready", this);
	}

	private bindDrawing() {
		const slot = this.players.get(this.view);
		if (!slot) return;
		this.player = slot.player;
		this.player.setAction(this.live2d.actions[this.action]);
		this.setTexture(slot.key);
		this.align();
		this.render2d();
	}

	addedToScene() {
		this.addToUpdateList();
	}

	removedFromScene() {
		this.removeFromUpdateList();
	}

	/** 动作编号，按工程里的顺序。 */
	get actions(): string[] {
		return Object.keys(this.live2d.actions);
	}

	/** 表情预设的编号。 */
	get expressions(): string[] {
		return Object.keys(this.live2d.character.expressions ?? {});
	}

	get expression(): string | null {
		return this.mood.name;
	}

	/** 正在播的动作有多少秒。 */
	get duration(): number {
		const clip = this.live2d.actions[this.action];
		return clip.frames / clip.fps;
	}

	/** 侧面角色现在朝哪边（按画出来的朝向和 flipX 算）；正面角色是 null。 */
	get facing(): "left" | "right" | null {
		const drawn = this.live2d.character.facing;
		if (!drawn) {
			return null;
		}
		return this.flipX ? (drawn === "right" ? "left" : "right") : drawn;
	}

	/** 在同一个游戏对象上切换整套骨架。两面同名动作分别保留，切换时默认从待机开始。 */
	setView(view: Live2DViewName, action?: string): this {
		const next = this.drawings.get(view);
		if (!next || (action && !Object.prototype.hasOwnProperty.call(next.actions, action))) return this;
		if (next === this.drawing) return action ? this.play(action) : this;
		if (this.facing) this.lastSide = this.facing;
		this.drawing = next;
		this.action = action ?? next.default;
		this.time = 0;
		this.next = null;
		this.firstTick = true;
		this.ended = false;
		this.mood = { name: null, from: {}, to: {}, k: 1, length: 0 };
		this.gaze.x = this.gaze.y = 0;
		this.setFlipX(view === "side" && !!this.lastSide && this.lastSide !== next.character.facing);
		if (this.player) this.bindDrawing();
		else this.align();
		this.emit("viewchange", view);
		this.emit("start", this.action);
		return this;
	}

	/** 走动时按方向选侧面并翻转，交谈时用 front。没有对应朝向的老角色保持现状。 */
	face(direction: "left" | "right" | "front"): this {
		if (direction === "front") return this.setView("front");
		const side = this.drawings.get("side");
		if (side) {
			this.lastSide = direction;
			this.setView("side");
			this.setFlipX(side.character.facing !== direction);
		}
		return this;
	}

	/**
	 * 走、跑这类原地循环动作要用的移动速度（世界坐标，像素每秒，已经乘上缩放和 timeScale）。
	 * 动作没写 travel 时是 0。按这个速度移动角色，支撑脚才不会在地上打滑。
	 */
	speedOf(name: string = this.action): number {
		const data = Object.prototype.hasOwnProperty.call(this.drawing.actions, name) ? this.drawing : this.forAction(name);
		const clip = data?.actions[name];
		if (!data || !clip?.travel) {
			return 0;
		}
		return clip.travel / (clip.frames / clip.fps) * Math.abs(this.scaleX) * this.pixelRatio * (data.viewScale ?? 1) * this.timeScale;
	}

	/** 播一个动作。默认用 0.2 秒从上一个过渡过来；正在播同一个动作时什么也不做（除非 restart）。 */
	play(name: string, options: PlayOptions = {}): this {
		const clip = Object.prototype.hasOwnProperty.call(this.drawing.actions, name) ? this.drawing.actions[name] : null;
		if (!clip) {
			const other = this.forAction(name);
			if (other) {
				this.setView(other.character.facing ? "side" : "front", name);
				this.next = options.then ?? null;
				return this;
			}
			console.warn(`Live2D 角色“${this.characterKey}”没有动作“${name}”，可以用的有：${this.actions.join("、")}`);
			return this;
		}
		this.next = options.then ?? null;
		if (name === this.action && !options.restart && !this.ended) {
			return this;
		}
		this.player?.setAction(clip, { fade: options.fade ?? 0.2 });
		this.action = name;
		this.time = 0;
		this.ended = false;
		this.firstTick = true;
		this.emit("start", name);
		return this;
	}

	/** 套上一个表情预设（null 是去掉），fade 秒内渐变。 */
	setExpression(name: string | null, fade = 0.25): this {
		const preset = name ? this.live2d.character.expressions?.[name] : undefined;
		if (name && !preset) {
			console.warn(`Live2D 角色“${this.characterKey}”没有表情“${name}”，可以用的有：${this.expressions.join("、") || "（没有）"}`);
			return this;
		}
		const base = this.base();
		this.mood = { name, from: this.faceValues(base), to: preset?.values ?? {}, k: fade > 0 ? 0 : 1, length: fade };
		return this;
	}

	/** 说话：嘴按音节一张一合。传 false 停下。 */
	talk(on = true): this {
		this.speech.on = on;
		return this;
	}

	/** 自己控制张嘴（0～1，比如按音量做口型），null 交回给 talk()。 */
	setMouth(value: number | null): this {
		this.speech.manual = value === null ? null : clamp(value, 0, 1);
		return this;
	}

	/** 看向世界坐标里的一点：转头加转眼珠。传 null 回到动作本来的朝向。 */
	lookAt(x: number | null, y?: number): this {
		this.gaze.target = x === null ? null : [x, y ?? this.y];
		return this;
	}

	/** 某个部件现在在世界坐标的哪里（有弹簧的取末梢），用来挂特效、道具、对话框。 */
	anchor(part: string): Phaser.Math.Vector2 | null {
		const at = this.player?.probe(this.time)[part];
		return at ? this.toWorld(at[0], at[1]) : null;
	}

	/** 世界坐标这一点上最上面的部件编号，没点中返回 null。比整张图的矩形准。 */
	partAt(worldX: number, worldY: number): string | null {
		if (!this.player) {
			return null;
		}
		const local = this.getWorldTransformMatrix().applyInverse(worldX, worldY);
		let lx = local.x + this.displayOriginX;
		const ly = local.y + this.displayOriginY;
		if (this.flipX) {
			lx = this.frame.realWidth - lx;
		}
		const [left, top] = this.live2d.character.stage;
		return this.player.pick(lx / this.resolution + left, ly / this.resolution + top)[0]?.id ?? null;
	}

	pause(): this {
		this.paused = true;
		return this;
	}

	resume(): this {
		this.paused = false;
		return this;
	}

	preUpdate(_time: number, delta: number) {
		if (!this.player) {
			return;
		}
		const dt = this.paused ? 0 : delta / 1000 * this.timeScale;
		this.advance(dt);
		this.mood.k = this.mood.length > 0 ? Math.min(1, this.mood.k + dt / this.mood.length) : 1;
		this.speech.clock += dt;
		this.blink.clock += dt;
		this.followGaze(dt);
		if (this.visible && this.alpha > 0) {
			this.render2d();
		}
	}

	preDestroy() {
		this.destroyed = true;
		this.releaseDrawings();
	}

	private releaseDrawings() {
		this.player = null;
		for (const { player, key } of this.players.values()) {
			player.destroy();
			if (this.scene?.sys.textures.exists(key)) this.scene.sys.textures.remove(key);
		}
		this.players.clear();
	}

	// ---------------------------------------------------------------- 内部

	private render2d() {
		this.player!.seek(this.time, this.overrides());
		this.texture.source[0].update();
	}

	private advance(dt: number) {
		if (dt <= 0) return;
		const clip = this.live2d.actions[this.action];
		const duration = clip.frames / clip.fps;
		const before = this.time;
		// 有些走跑动作在第 0 帧落脚。首播、重播都要触发；循环回零已由下方跨圈分支处理。
		const from = this.firstTick ? -1e-9 : before;
		this.firstTick = false;
		if (clip.loop === false) {
			if (this.ended) {
				return;
			}
			this.time = Math.min(duration, before + dt);
			this.fire(clip, from, this.time);
			if (this.time >= duration) {
				this.ended = true;
				this.emit("complete", this.action);
				if (this.next) {
					const next = this.next;
					this.next = null;
					this.play(next);
				}
			}
			return;
		}
		this.time = before + dt;
		if (this.time < duration) {
			this.fire(clip, from, this.time);
			return;
		}
		this.fire(clip, from, duration);
		this.time %= duration;
		this.emit("loop", this.action);
		this.fire(clip, -1e-9, this.time);
	}

	/** 播放头从 from 走到 to（秒）时经过的动作事件。 */
	private fire(clip: Live2DAction, from: number, to: number) {
		for (const [frame, name] of clip.events ?? []) {
			const at = frame / clip.fps;
			if (at > from && at <= to) {
				this.emit("event", name, this.action);
			}
		}
	}

	/** 动作在这一刻的通道数值。 */
	private base(): Values {
		const clip = this.live2d.actions[this.action];
		return MeshPlayer.evaluate(clip, frameOf(clip, this.time));
	}

	private zeros(channel: string): number[] {
		return (this.live2d.character.controls[channel]?.fields ?? [{}]).map(() => 0);
	}

	/** 表情这一刻盖在哪些通道上、是什么数值。 */
	private faceValues(base: Values): Values {
		const { from, to, k } = this.mood;
		const g = smooth(k), out: Values = {};
		for (const channel of new Set([...Object.keys(from), ...Object.keys(to)])) {
			const now = base[channel] ?? this.zeros(channel);
			out[channel] = mix(from[channel] ?? now, to[channel] ?? now, g);
		}
		if (k >= 1) {
			this.mood.from = {};
		}
		return out;
	}

	/** 表情、说话、眨眼、看向叠在动作上之后，要盖掉的通道。什么都没有时返回 null，引擎少算一遍。 */
	private overrides(): Values | null {
		const controls = this.live2d.character.controls;
		const base = this.base();
		const out = this.faceValues(base);
		const read = (channel: string) => out[channel] ?? base[channel] ?? this.zeros(channel);
		// 说话
		const mouth = this.mouthOpen();
		if (mouth !== null && controls.mouthOpen) {
			const value = read("mouthOpen").slice();
			value[0] = mouth;
			out.mouthOpen = value;
		}
		// 眨眼：动作自己会眨就不另外眨，除非表情盖住了眼睛
		const clip = this.live2d.actions[this.action];
		const eyes = ["eyeL", "eyeR"].filter(channel => controls[channel]);
		const ownBlink = eyes.some(channel => channel in clip.channels) && !eyes.some(channel => channel in this.mood.to);
		const closed = this.autoBlink && !ownBlink ? this.blinkValue() : 0;
		if (closed > 0) {
			for (const channel of eyes) {
				const value = read(channel).slice();
				value[0] = Math.max(value[0] ?? 0, closed);
				out[channel] = value;
			}
		}
		// 看向
		if (Math.abs(this.gaze.x) > 1e-3 || Math.abs(this.gaze.y) > 1e-3) {
			this.addGaze(out, read);
		}
		return Object.keys(out).length ? out : null;
	}

	private mouthOpen(): number | null {
		const s = this.speech;
		if (s.manual !== null) {
			return s.manual;
		}
		if (!s.on && s.value <= 1e-3) {
			return null;
		}
		const p = (s.clock - s.start) / s.length;
		if (p >= 1) {
			// 下一个音节：大小不一，偶尔停一下
			s.start = s.clock;
			s.length = lerp(SYLLABLE_SECONDS[0], SYLLABLE_SECONDS[1], Math.random());
			s.amplitude = s.on ? (Math.random() < 0.12 ? 0 : lerp(0.35, 1, Math.random())) : 0;
		}
		const q = clamp((s.clock - s.start) / s.length, 0, 1);
		s.value = s.amplitude * Math.sin(Math.PI * q);
		return s.value;
	}

	private blinkValue(): number {
		const b = this.blink;
		if (b.start < 0 && b.clock >= b.next) {
			b.start = b.clock;
		}
		if (b.start < 0) {
			return 0;
		}
		const p = (b.clock - b.start) / BLINK_SECONDS;
		if (p >= 1) {
			b.start = -1;
			b.clock = 0;
			b.next = 2 + Math.random() * 4;
			return 0;
		}
		return Math.sin(Math.PI * p);
	}

	/** 头的中心：转头用的那个体积的中心，没有就取原图上方四分之一处。 */
	private head(): Point {
		const volume = Object.values(this.live2d.character.volumes ?? {}).find(item => item.yaw === "faceX");
		if (volume) {
			return [volume.center[0], volume.center[1]];
		}
		const source = this.live2d.character.source ?? { width: this.live2d.character.stage[2], height: this.live2d.character.stage[3] };
		return [source.width / 2, source.height * 0.25];
	}

	private followGaze(dt: number) {
		const g = this.gaze;
		let tx = 0, ty = 0;
		if (g.target) {
			const head = this.toWorld(...this.head());
			tx = clamp((g.target[0] - head.x) / Math.max(1, this.displayWidth * 0.5), -1, 1);
			ty = clamp((g.target[1] - head.y) / Math.max(1, this.displayHeight * 0.5), -1, 1);
			if (this.flipX) {
				tx = -tx;
			}
		}
		const k = 1 - Math.exp(-dt / 0.12);
		g.x = lerp(g.x, tx, k);
		g.y = lerp(g.y, ty, k);
	}

	private addGaze(out: Values, read: (channel: string) => number[]) {
		const controls = this.live2d.character.controls;
		const shift = (channel: string, index: number, amount: number) => {
			const field = controls[channel]?.fields[index];
			if (!field) {
				return;
			}
			const value = read(channel).slice();
			const room = amount >= 0 ? field.max : -field.min;
			value[index] = clamp((value[index] ?? 0) + amount * Math.max(0, room), field.min, field.max);
			out[channel] = value;
		};
		const { x, y } = this.gaze;
		shift("faceX", 0, x * 0.6);
		shift("faceY", 0, -y * 0.45);
		shift("gaze", 0, x);
		shift("gaze", 1, y);
	}

	/** 角色坐标（原图像素）→ 世界坐标。 */
	private toWorld(px: number, py: number): Phaser.Math.Vector2 {
		const [left, top] = this.live2d.character.stage;
		let lx = (px - left) * this.resolution;
		const ly = (py - top) * this.resolution;
		if (this.flipX) {
			lx = this.frame.realWidth - lx;
		}
		const point = this.getWorldTransformMatrix().transformPoint(lx - this.displayOriginX, ly - this.displayOriginY);
		return new Phaser.Math.Vector2(point.x, point.y);
	}
}

Phaser.GameObjects.GameObjectFactory.register("live2d", function (this: Phaser.GameObjects.GameObjectFactory, x: number, y: number, key: string, options?: Live2DOptions) {
	return this.displayList.add(new Live2DCharacter(this.scene, x, y, key, options));
});

declare global {
	namespace Phaser.Loader {
		interface LoaderPlugin {
			/** 加载 ai-draw Live2D 角色：<key>.json 加同目录同名的图集 .png（和缩略图 .thumb.png）。 */
			live2d(key: string | Live2DFileConfig, url?: string): this;
		}
	}
	namespace Phaser.GameObjects {
		interface GameObjectFactory {
			/** 放一个 ai-draw Live2D 角色。 */
			live2d(x: number, y: number, key: string, options?: Live2DOptions): Live2DCharacter;
		}
	}
}
