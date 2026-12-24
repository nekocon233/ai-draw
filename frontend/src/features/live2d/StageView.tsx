import { useEffect, useRef, useState } from 'react';
import { Dropdown, Spin } from 'antd';
import { AimOutlined, BgColorsOutlined, CompressOutlined, ExpandOutlined, MinusOutlined, PlusOutlined } from '@ant-design/icons';
import Tooltip from './StudioTooltip';
import { BoneIcon, CursorIcon, HandIcon, MeshIcon, SoloIcon } from './icons';
import { StageController, type StageStatus } from './stageController';
import { findPart } from './document';
import { useDocument, useStudio, type Backdrop, type Tool } from './store';

const TOOLS: { id: Tool; label: string; hint: string; key: string; icon: React.ReactNode }[] = [
  { id: 'select', label: '选择', hint: '点选部件，再拖动、旋转或缩放', key: 'V', icon: <CursorIcon /> },
  { id: 'rig', label: '骨骼', hint: '按住身体直接摆姿势', key: 'R', icon: <BoneIcon /> },
  { id: 'mesh', label: '网格', hint: '看网格，拖弹簧折线上的点', key: 'M', icon: <MeshIcon /> },
  { id: 'hand', label: '抓手', hint: '拖动画布', key: 'H', icon: <HandIcon /> },
];
const BACKDROPS: { key: Backdrop; label: string }[] = [{ key: 'plain', label: '浅色' }, { key: 'grid', label: '棋盘格' }, { key: 'dark', label: '深色' }];

/** controller 交给外层保存，键盘快捷键和缩略图要用。 */
export default function StageView({ baseUrl, onController }: { baseUrl: string; onController: (controller: StageController | null) => void }) {
  const host = useRef<HTMLDivElement>(null), overlay = useRef<HTMLCanvasElement>(null), controller = useRef<StageController | null>(null);
  const [status, setStatus] = useState<StageStatus>({ phase: 'loading', renderer: null });
  const [zoom, setZoom] = useState(1);
  const tool = useStudio(state => state.tool), guides = useStudio(state => state.guides), solo = useStudio(state => state.solo), backdrop = useStudio(state => state.backdrop), selected = useStudio(state => state.selected);
  const studio = useDocument(), part = studio ? findPart(studio.character, selected) : undefined;
  const { setTool, toggle, setBackdrop } = useStudio.getState();

  useEffect(() => {
    if (!host.current || !overlay.current) return;
    const created = new StageController(host.current, overlay.current, { baseUrl, onStatus: setStatus, onZoom: setZoom });
    controller.current = created;
    onController(created);
    return () => { controller.current = null; onController(null); created.dispose(); };
  }, [baseUrl, onController]);

  return (
    <div ref={host} className={`l2d-stage is-${backdrop} tool-${tool}`}>
      <canvas ref={overlay} className="l2d-overlay" aria-label="角色画布" />
      <div className="l2d-float l2d-tools" role="toolbar" aria-label="画布工具">
        {TOOLS.map(item => (
          <Tooltip key={item.id} title={`${item.hint}（${item.key}）`}>
            <button type="button" aria-pressed={tool === item.id} onClick={() => setTool(item.id)}>{item.icon}<span>{item.label}</span></button>
          </Tooltip>
        ))}
      </div>
      <div className="l2d-float l2d-view-options">
        <Dropdown trigger={['click']} placement="bottomRight" menu={{ selectable: true, selectedKeys: [backdrop], items: BACKDROPS, onClick: ({ key }) => setBackdrop(key as Backdrop) }}>
          <Tooltip title="背景"><button type="button" aria-label="背景"><BgColorsOutlined /></button></Tooltip>
        </Dropdown>
        <Tooltip title={selected ? '只看选中的部件' : '先选一个部件'}>
          <button type="button" aria-label="只看选中的部件" aria-pressed={solo} disabled={!selected && !solo} onClick={() => toggle('solo')}><SoloIcon /></button>
        </Tooltip>
      </div>
      {tool === 'mesh' && status.phase === 'ready' && (
        <div className="l2d-float l2d-mode-note" role="status">{!part ? '点一个部件，看它的网格' : part.spring ? '拖绿色折线上的点，改弯曲的位置；实心点是根部' : `“${part.label}”没有弹簧，只显示网格`}</div>
      )}
      <div className="l2d-corner">
        <button type="button" className="l2d-float l2d-chip" aria-pressed={guides} onClick={() => toggle('guides')}><kbd>G</kbd> {guides ? '隐藏骨架' : '显示骨架'}</button>
        {status.renderer === 'software' && (
          <Tooltip title="这个浏览器没有 WebGL2，改用软件绘制：播放时分辨率减半，暂停后恢复清晰。"><span className="l2d-float l2d-chip is-note">软件绘制</span></Tooltip>
        )}
      </div>
      <div className="l2d-float l2d-zoom" role="group" aria-label="缩放">
        <button type="button" aria-label="缩小" onClick={() => controller.current?.zoomBy(1 / 1.2)}><MinusOutlined /></button>
        <output aria-label="缩放比例">{Math.round(zoom * 100)}%</output>
        <button type="button" aria-label="放大" onClick={() => controller.current?.zoomBy(1.2)}><PlusOutlined /></button>
        <i aria-hidden="true" />
        <Tooltip title="适应窗口（0）"><button type="button" aria-label="适应窗口" onClick={() => controller.current?.fit()}><ExpandOutlined /></button></Tooltip>
        <Tooltip title="实际大小（1）"><button type="button" aria-label="实际大小" onClick={() => controller.current?.actualSize()}><CompressOutlined /></button></Tooltip>
      </div>
      {status.phase === 'loading' && <div className="l2d-stage-note" role="status"><Spin /> 正在载入部件</div>}
      {status.phase === 'failed' && <div className="l2d-stage-note is-error" role="alert"><AimOutlined aria-hidden="true" /> 画布打不开：{status.message}</div>}
    </div>
  );
}
