import './engine.js';
import type { MeshPlayerApi } from './engine.js';

/** 引擎是一份不带模块语法的脚本，导出的网页也直接用它，所以从全局取。 */
export const MeshPlayer = (globalThis as unknown as { MeshPlayer: MeshPlayerApi }).MeshPlayer;
export type { MeshPlayerApi, Player, TextureSource } from './engine.js';
