import { useEffect, useMemo, useRef, useState } from 'react';
import { App, Button, Modal, Progress, Select, Spin } from 'antd';
import { AppstoreOutlined, DownloadOutlined, FileImageOutlined, GifOutlined, GlobalOutlined, PictureOutlined, SelectOutlined, VideoCameraOutlined } from '@ant-design/icons';
import Tooltip from './StudioTooltip';
import { live2dApi, type RenderResult } from './api';
import { clock } from './clock';
import { findAction } from './document';
import { saveBlob } from './download';
import { Exporter } from './exporter';
import { frameTimes, outputSize, overLimit, sheetLayout, type RenderFormat } from './exportPlan';
import { exportPsd } from './psd';
import { currentDocument, stage, useStudio } from './store';
import type { Box } from './view';

type Format = RenderFormat | 'png' | 'bundle' | 'psd';

const FORMATS: { id: Format; label: string; hint: string; icon: React.ReactNode }[] = [
  { id: 'mp4', label: '视频 MP4', hint: '最通用，哪里都能放', icon: <VideoCameraOutlined /> },
  { id: 'gif', label: '动图 GIF', hint: '透明，边缘较硬', icon: <GifOutlined /> },
  { id: 'apng', label: '动图 APNG', hint: '透明，边缘平滑，文件大', icon: <PictureOutlined /> },
  { id: 'sheet', label: '精灵图', hint: '给游戏引擎逐帧播放', icon: <AppstoreOutlined /> },
  { id: 'png', label: '图片 PNG', hint: '播放头这一刻', icon: <FileImageOutlined /> },
  { id: 'bundle', label: '网页包', hint: '解开就能播放，也能再导回来', icon: <GlobalOutlined /> },
  { id: 'psd', label: '分层 PSD', hint: '在 PS、CSP 里改贴图', icon: <SelectOutlined /> },
];
const RATES: Record<RenderFormat, { values: number[]; initial: number }> = {
  mp4: { values: [24, 30, 60], initial: 30 }, gif: { values: [10, 20, 25], initial: 20 }, apng: { values: [12, 15, 24, 30], initial: 24 }, sheet: { values: [8, 12, 15, 24], initial: 12 },
};
const SCALES = [.25, .5, .75, 1, 1.5, 2];
const START_SCALE: Record<Format, number> = { mp4: 1, gif: .5, apng: .5, sheet: .5, png: 2, bundle: 1, psd: 1 };
const COLORS = [{ value: '#ffffff', label: '白' }, { value: '#f1efe9', label: '米白' }, { value: '#10142a', label: '深蓝' }, { value: '#00ff00', label: '绿幕' }];

const isRender = (format: Format): format is RenderFormat => format in RATES;
const sizeText = (bytes: number) => bytes > 1e6 ? `${(bytes / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1e3))} KB`;
const aborted = (error: unknown) => error instanceof DOMException && error.name === 'AbortError' || (error as { code?: string })?.code === 'ERR_CANCELED';

interface Work { phase: string; percent: number }

export default function ExportDialog({ onClose }: { onClose: () => void }) {
  const { message } = App.useApp();
  const project = useStudio(state => state.project)!, held = useStudio(state => Object.keys(state.overrides).length > 0);
  // 打开窗口那一刻的数据，导出途中继续编辑也不受影响
  const [studio] = useState(() => currentDocument()!), [actionId, setActionId] = useState(studio.active);
  const action = findAction(studio.actions, actionId);
  const [format, setFormat] = useState<Format>('mp4'), [rates, setRates] = useState<Partial<Record<RenderFormat, number>>>({}), [scales, setScales] = useState<Partial<Record<Format, number>>>({});
  const [background, setBackground] = useState('#ffffff'), [clear, setClear] = useState(true), [tight, setTight] = useState(true);
  const [boxes, setBoxes] = useState<Record<string, Box>>({}), [work, setWork] = useState<Work | null>(null), [result, setResult] = useState<RenderResult | null>(null), [attached, setAttached] = useState(false), [failure, setFailure] = useState<string | null>(null);
  const job = useRef<AbortController | null>(null);

  // 量一遍整段动作里角色到过的范围，裁切和尺寸提示都要用
  useEffect(() => {
    if (boxes[actionId]) return;
    const abort = new AbortController();
    void (async () => {
      const exporter = await Exporter.open(studio.character, action, project.base_url);
      try { const box = await exporter.bounds(abort.signal); if (!abort.signal.aborted) setBoxes(current => ({ ...current, [actionId]: box })); }
      finally { exporter.dispose(); }
    })().catch(error => { if (!aborted(error)) setFailure('画布打不开，没有量出尺寸'); });
    return () => abort.abort();
  }, [action, actionId, boxes, project.base_url, studio.character]);
  useEffect(() => () => job.current?.abort(), []);

  const box = tight ? boxes[actionId] : studio.character.stage as Box, scale = scales[format] ?? START_SCALE[format], fps = isRender(format) ? rates[format] ?? RATES[format].initial : 0;
  const count = isRender(format) ? frameTimes(action, fps).length : 1, size = box ? outputSize(box, scale) : null;
  const sheet = useMemo(() => format === 'sheet' && size ? sheetLayout(count, size.width, size.height) : undefined, [count, format, size?.width, size?.height]); // eslint-disable-line react-hooks/exhaustive-deps
  const color = format === 'mp4' || !clear ? background : null, problem = isRender(format) && size ? overLimit(format, count, size, sheet) : null;
  const choose = (next: Format) => { setFormat(next); setResult(null); setAttached(false); setFailure(null); };

  const run = async () => {
    const abort = new AbortController(), live = currentDocument() ?? studio;
    job.current = abort;
    setResult(null); setAttached(false); setFailure(null);
    const step = (phase: string, percent = 0) => setWork({ phase, percent });
    try {
      if (format === 'bundle') {
        step('正在打包', 40);
        const { buildBundle } = await import('./bundle');
        const input = { name: project.name, document: live, baseUrl: project.base_url, sourceUrl: project.source_image };
        const other = project.views && await live2dApi.get(project.views[project.view === 'front' ? 'side' : 'front']);
        const pair = other && project.views ? {
          current: project.view, settings: project.views,
          other: { name: project.name, document: other.document, baseUrl: other.base_url, sourceUrl: other.source_image },
        } : undefined;
        saveBlob(await buildBundle(input, pair), `${project.name}.zip`);
        message.success('网页包已导出');
      } else if (format === 'psd') {
        step('正在生成 PSD', 40);
        const visible = stage.controller?.visibleAtRest();
        if (!visible) throw new Error('画布还没准备好');
        saveBlob(await exportPsd({ character: live.character, baseUrl: project.base_url, sourceUrl: project.source_image, visible }), `${project.name}.psd`);
        message.success('PSD 已导出。改完从右上角“⋮”里传回来，只会替换动过的图层');
      } else {
        step('正在准备画布');
        // PNG 存的是画布上这一刻，用正在编辑的动作，不管别的格式里选了哪个
        const exporter = await Exporter.open(studio.character, format === 'png' ? findAction(studio.actions, studio.active) : action, project.base_url);
        try {
          if (format === 'png') {
            const { time } = clock.get(), { overrides } = useStudio.getState();
            saveBlob(await exporter.still(time, overrides, studio.character.stage as Box, scale, color), `${project.name}_${time.toFixed(2)}s.png`);
            message.success('图片已导出');
          } else {
            setResult(await exporter.render({
              projectId: project.project_id, format, fps, scale, box: box!, background: color, sheet, signal: abort.signal,
              onProgress: (done, total, phase) => step(phase === 'pack' ? '正在合成' : `正在画 ${done} / ${total} 帧`, phase === 'pack' ? 94 : done / total * 92),
            }));
          }
        } finally { exporter.dispose(); }
      }
    } catch (error) {
      if (!aborted(error)) setFailure((error instanceof Error ? error.message : '导出失败').split('\n')[0]);
    } finally { job.current = null; setWork(null); }
  };
  const attach = async () => {
    if (!result) return;
    try { await live2dApi.attach(project.project_id, result.url); setAttached(true); } catch { /* 请求层已经提示过原因 */ }
  };

  return (
    <Modal open centered width={760} title="导出" onCancel={() => { job.current?.abort(); onClose(); }} maskClosable={!work} footer={null} className="l2d-export-modal">
      <div className="l2d-export">
        <ul className="l2d-formats" role="radiogroup" aria-label="格式">
          {FORMATS.map(item => (
            <li key={item.id}>
              <button type="button" role="radio" aria-checked={format === item.id} disabled={Boolean(work)} onClick={() => choose(item.id)}>{item.icon}<span><strong>{item.label}</strong><small>{item.hint}</small></span></button>
            </li>
          ))}
        </ul>
        <div className="l2d-export-body">
          {isRender(format) && studio.actions.length > 1 && <label className="l2d-field"><span>动作</span><Select value={actionId} disabled={Boolean(work)} onChange={setActionId} options={studio.actions.map(item => ({ value: item.id, label: item.label }))} /></label>}
          {isRender(format) && <label className="l2d-field"><span>帧率</span><Select value={fps} disabled={Boolean(work)} onChange={value => setRates({ ...rates, [format]: value })} options={RATES[format].values.map(value => ({ value, label: `每秒 ${value} 帧` }))} /></label>}
          {(isRender(format) || format === 'png') && (
            <>
              <label className="l2d-field"><span>大小</span><Select value={scale} disabled={Boolean(work)} onChange={value => setScales({ ...scales, [format]: value })} options={SCALES.map(value => ({ value, label: `原图的 ${value * 100}%` }))} /></label>
              {format !== 'png' && <label className="l2d-field"><span>画面</span><Select value={tight} disabled={Boolean(work)} onChange={setTight} options={[{ value: true, label: '贴着角色裁切' }, { value: false, label: '保留整个画布' }]} /></label>}
              <div className="l2d-field"><span>背景</span><div className="l2d-colors">
                {format !== 'mp4' && <button type="button" className="is-clear" aria-label="透明" aria-pressed={clear} disabled={Boolean(work)} onClick={() => setClear(true)} />}
                {COLORS.map(item => (
                  <Tooltip key={item.value} title={item.label}>
                    <button type="button" aria-label={item.label} aria-pressed={color === item.value} disabled={Boolean(work)} style={{ background: item.value }} onClick={() => { setBackground(item.value); setClear(false); }} />
                  </Tooltip>
                ))}
                <input type="color" aria-label="自选颜色" value={background} disabled={Boolean(work)} onChange={event => { setBackground(event.target.value); setClear(false); }} />
              </div></div>
            </>
          )}
          <p className="l2d-export-note">
            {isRender(format) && !size && !failure && <><Spin size="small" /> 正在量尺寸</>}
            {isRender(format) && size && `${size.width}×${size.height}，${count} 帧，${(action.frames / action.fps).toFixed(1)} 秒${sheet ? `；整张 ${sheet.width}×${sheet.height}，${sheet.columns} 列 ${sheet.rows} 行${sheet.blanks ? `，空 ${sheet.blanks} 格` : ''}` : ''}`}
            {sheet && Math.max(sheet.width, sheet.height) > 4096 && <em>单边超过 4096，部分手机显示不了</em>}
            {scale > 1 && (isRender(format) || format === 'png') && <em>原图只有 {studio.character.source?.width ?? 768}×{studio.character.source?.height ?? 1024}，放大后线条会变软</em>}
            {format === 'png' && `播放头停在 ${clock.get().time.toFixed(2)} 秒${held ? '，包含还没写进动作的参数' : ''}`}
            {isRender(format) && held && <em>临时调的参数还没写进动作，不会出现在导出里</em>}
            {project.views && (format === 'bundle' ? '包含正面和侧面，可切换预览。' : `仅导出当前${project.view === 'front' ? '正面' : '侧面'}。 `)}
            {format === 'bundle' && 'ZIP 里有能直接打开的网页、Phaser 示例、播放引擎、全部动作和贴图。以后可以在工程列表里导回来。'}
            {format === 'psd' && `${studio.character.parts.length} 个部件各一层，按前后次序排好。改的时候保留图层名末尾的 [编号] 和画布大小。`}
          </p>
          {problem && <p className="l2d-alert" role="alert">{problem}</p>}
          {failure && <p className="l2d-alert" role="alert">{failure}</p>}
          {work ? (
            <div className="l2d-export-run"><Progress percent={Math.round(work.percent)} showInfo={false} strokeColor="var(--l2d-accent)" /><span role="status">{work.phase}</span><Button onClick={() => job.current?.abort()} disabled={!isRender(format)}>取消</Button></div>
          ) : result ? (
            <div className="l2d-export-done">
              <div className="l2d-export-view" style={color ? { background: color } : undefined}>{result.format === 'mp4' ? <video src={result.url} autoPlay loop muted playsInline controls /> : <img src={result.url} alt="导出结果" />}</div>
              <p className="l2d-muted">{result.sheet_width ? `${result.sheet_width}×${result.sheet_height}` : `${result.width}×${result.height}`}，{result.frames} 帧，{sizeText(result.bytes)}</p>
              <div className="l2d-export-actions">
                <Button type="primary" icon={<DownloadOutlined />} href={result.url} download={decodeURIComponent(result.url.split('/').pop()!).replace(/_[0-9a-f]{32}(?=\.)/, '')}>下载</Button>
                {project.origin && <Button disabled={attached} onClick={() => void attach()}>{attached ? '已放进聊天' : '放进来源那一轮聊天'}</Button>}
                <Button type="text" onClick={() => setResult(null)}>重新导出</Button>
              </div>
            </div>
          ) : <Button type="primary" size="large" block disabled={Boolean(problem) || (isRender(format) && !size)} onClick={() => void run()}>导出{FORMATS.find(item => item.id === format)!.label}</Button>}
        </div>
      </div>
    </Modal>
  );
}
