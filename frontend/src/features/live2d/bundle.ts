/** 工程包：解开就能播放的网页，也是工程备份，能再导回来。 */
import engineSource from './engine/engine.js?raw';
import { textBytes, zipStore, type ZipEntry } from './zip';
import type { StudioDocument } from './types';

const bytesOf = async (url: string) => {
  const response = await fetch(url);
  if (!response.ok) throw new Error('有贴图没有读到，请检查网络后重试');
  return new Uint8Array(await response.arrayBuffer());
};

const base64 = (data: Uint8Array) => {
  let text = '';
  for (let i = 0; i < data.length; i += 0x8000) text += String.fromCharCode(...data.subarray(i, i + 0x8000));
  return btoa(text);
};

const escape = (text: string) => text.replace(/[&<>"]/g, mark => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[mark]!);

const page = (name: string, width: number, height: number) => `<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${escape(name)}</title>
<style>
  html, body { height: 100%; margin: 0; }
  body { display: grid; place-items: center; overflow: hidden; background: #f7f7fb; }
  canvas { width: min(100vw, ${(width / height * 100).toFixed(3)}vh); height: auto; display: block; }
</style>
<canvas id="stage"></canvas>
<script src="engine.js"></script>
<script src="data.js"></script>
<script>
  const { character, actions, active, textures } = window.LIVE2D;
  MeshPlayer.create(document.getElementById('stage'), character, actions[active], textures).then(player => {
    window.player = player; // 在控制台里试：player.pose({ faceX: [12] }, { springs: true })
  });
</script>
</html>
`;

const phaser = (name: string) => `<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${escape(name)} · Phaser 示例</title>
<style>html, body { height: 100%; margin: 0; background: #1c1c20; }</style>
<script src="https://cdn.jsdelivr.net/npm/phaser@4.2.1/dist/phaser.min.js"></script>
<script src="engine.js"></script>
<script src="data.js"></script>
<script>
  /** 把角色放进 Phaser：引擎画在一张离屏画布上，每帧刷新成贴图。用法和普通图片一样，可以移动、缩放、翻转、排层级。 */
  async function addLive2D(scene, x, y, data, { action = data.active, pixelRatio = 1 } = {}) {
    const canvas = document.createElement('canvas'), key = 'live2d-' + Phaser.Math.RND.uuid();
    const player = await MeshPlayer.create(canvas, data.character, data.actions[action], data.textures, { autoplay: false, pixelRatio });
    const texture = scene.textures.addImage(key, canvas), hero = scene.add.image(x, y, key);
    hero.setScale(1 / pixelRatio);
    let overrides = null;
    hero.play = name => player.setAction(data.actions[name]);
    hero.hold = values => { overrides = values; }; // 例如 hero.hold({ gaze: [6, 0] })，传 null 恢复
    const draw = time => { player.seek(time / 1000, overrides); texture.source[0].update(); };
    draw(0);
    scene.events.on('update', draw);
    hero.once('destroy', () => { scene.events.off('update', draw); player.destroy(); scene.textures.remove(key); });
    return hero;
  }

  new Phaser.Game({
    type: Phaser.AUTO, backgroundColor: '#2b2d3a', scale: { mode: Phaser.Scale.RESIZE },
    scene: {
      async create() {
        const hero = await addLive2D(this, this.scale.width / 2, this.scale.height / 2, window.LIVE2D);
        const fit = () => hero.setPosition(this.scale.width / 2, this.scale.height / 2).setScale(Math.min(this.scale.width / hero.width, this.scale.height / hero.height));
        fit();
        this.scale.on('resize', fit);
      },
    },
  });
</script>
</html>
`;

const readme = (name: string, actions: string[]) => `${name}

index.html    双击就能播放，不用联网
phaser.html   Phaser 4 示例，要联网加载 Phaser
engine.js     播放引擎，不依赖任何库
data.js       上面两个网页用的数据，内容和下面几项相同

character.json、project.json、actions/、textures/、source.png
              原始数据。在 ai-draw 的 Live2D Studio 里“导入工程包”可以接着改

动作：${actions.join('、')}

自己接到网页里：
  const { character, actions, active, textures } = window.LIVE2D;
  const player = await MeshPlayer.create(canvas, character, actions[active], textures);
  player.seek(1.5);                      停在 1.5 秒
  player.pose({ faceX: [12] });          摆姿势
  player.setAction(actions.idle);        换动作
没有 WebGL2 的浏览器会自动改用软件绘制。
`;

export async function buildBundle({ name, document, baseUrl, sourceUrl }: { name: string; document: StudioDocument; baseUrl: string; sourceUrl: string | null }): Promise<Blob> {
  const { character, actions, active } = document, paths = new Map<string, string>(), entries: ZipEntry[] = [], inline: Record<string, string> = {};
  // 存储时的贴图名带内容编码，导出时换成部件编号，好认
  for (const part of character.parts) if (!paths.has(part.texture)) paths.set(part.texture, `textures/${part.id}.png`);
  await Promise.all([...paths].map(async ([from, to]) => {
    const data = await bytesOf(baseUrl + from);
    entries.push({ name: to, data });
    inline[to] = `data:image/png;base64,${base64(data)}`;
  }));
  const clean = { ...character, name, parts: character.parts.map(part => ({ ...part, texture: paths.get(part.texture)! })) };
  const clips = Object.fromEntries(actions.map(({ id, ...action }) => [id, action])), [, , width, height] = character.stage;
  if (sourceUrl) entries.push({ name: 'source.png', data: await bytesOf(sourceUrl) });
  entries.sort((a, b) => a.name < b.name ? -1 : 1);
  const texts: [string, string][] = [
    ['说明.txt', readme(name, actions.map(action => action.label))], ['index.html', page(name, width, height)], ['phaser.html', phaser(name)], ['engine.js', engineSource],
    ['data.js', `window.LIVE2D = ${JSON.stringify({ character: clean, actions: clips, active, textures: inline })};\n`],
    ['character.json', JSON.stringify(clean)], ['project.json', JSON.stringify({ active, actions: actions.map(action => action.id) })], ...Object.entries(clips).map(([id, action]): [string, string] => [`actions/${id}.json`, JSON.stringify(action)]),
  ];
  return new Blob([zipStore([...texts.map(([file, text]) => ({ name: file, data: textBytes(text) })), ...entries])], { type: 'application/zip' });
}
