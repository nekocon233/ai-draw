import { useEffect, useState } from 'react';
import { App, Button, Input, Modal, Progress } from 'antd';
import { useJobs } from './create/jobStore';
import { jobsApi } from './create/jobsApi';
import { working, type JobDetail } from './create/plan';
import { useStudio } from './store';
import { cropPage, canvasOf, loadBitmap } from './textures';
import { replaceTexture } from './textureUpload';
import type { Part } from './types';

type RedrawMode = 'hidden' | 'whole';
const MODES: { id: RedrawMode; label: string; hint: string }[] = [
  { id: 'hidden', label: '补全被挡住的地方', hint: '看得见的部分仍然用原来的像素' },
  { id: 'whole', label: '整件重新画', hint: '画坏了，或者想换个样子' },
];

/** 把和原图一样大的候选图裁到有内容的范围，方便和现在的并排看。 */
function useCropped(url: string | null): string | null {
  const [cropped, setCropped] = useState<{ of: string; url: string } | null>(null);
  useEffect(() => {
    if (!url) return;
    let alive = true;
    void loadBitmap(url).then(image => {
      const [canvas, context] = canvasOf(image.naturalWidth, image.naturalHeight);
      context.drawImage(image, 0, 0);
      if (alive) setCropped({ of: url, url: cropPage(canvas, context).canvas.toDataURL() });
    }, () => { if (alive) setCropped({ of: url, url }); });
    return () => { alive = false; };
  }, [url]);
  return cropped && cropped.of === url ? cropped.url : null;
}

/** 让 Nano Banana 重画一件：先说要求，画好后和现在的并排比较，点了才换上。 */
export default function RedrawDialog({ part, baseUrl, onClose }: { part: Part; baseUrl: string; onClose: () => void }) {
  const { message } = App.useApp();
  const summary = useJobs(state => state.redraws[part.id]), online = useJobs(state => state.worker?.online ?? false), projectId = useStudio(state => state.project?.project_id);
  const [detail, setDetail] = useState<JobDetail | null>(null), [mode, setMode] = useState<RedrawMode>('hidden'), [note, setNote] = useState(''), [busy, setBusy] = useState(false);
  const id = summary?.job_id, status = summary?.status;
  useEffect(() => {
    if (!id || status !== 'review') return;
    let alive = true;
    void jobsApi.get(id).then(job => { if (alive) setDetail(job); }, () => undefined);
    return () => { alive = false; };
  }, [id, status]);

  const current = detail?.job_id === id && status === 'review' ? detail : null, layer = current?.layers?.layers[0], url = current && layer?.file ? current.base_url + layer.file : null, preview = useCropped(url);
  const put = (job: JobDetail | null) => {
    const { [part.id]: old, ...others } = useJobs.getState().redraws;
    if (old && old.job_id !== job?.job_id) void jobsApi.remove(old.job_id).catch(() => undefined);
    useJobs.setState({ redraws: job ? { ...others, [part.id]: { ...job, part: part.id } } : others });
  };
  const begin = async () => {
    if (!projectId) return;
    setBusy(true);
    await useStudio.getState().save(); // 画的是服务器上的那一份
    await jobsApi.redraw(projectId, { part: part.id, note: note.trim(), mode }).then(put, () => undefined);
    setBusy(false);
  };
  const apply = async () => {
    if (!url) return;
    setBusy(true);
    try {
      await replaceTexture(part, await (await fetch(url)).blob());
      put(null);
      message.success(`已换上新的“${part.label}”，不满意可以撤销`);
      onClose();
    } catch (error) { message.error(error instanceof Error ? error.message : '没有换成'); } finally { setBusy(false); }
  };
  const stop = async () => { if (id) { setBusy(true); await jobsApi.stop(id).catch(() => undefined); setBusy(false); } };
  const running = Boolean(summary && working(summary));

  return (
    <Modal open centered width={running ? 420 : url ? 620 : 480} title={`用 Nano Banana 重画“${part.label}”`} onCancel={onClose} footer={null} className="l2d-dialog">
      {running ? (
        <div className="l2d-redraw-run" role="status">
          <Progress percent={Math.round(summary!.progress.percent ?? 5)} showInfo={false} strokeColor="var(--l2d-accent)" />
          <p>{summary!.stopping ? '正在停下' : summary!.progress.text || '排队中'}</p>
          <p className="l2d-muted">可以关掉这个窗口接着改别的，画好了会提醒你。</p>
          <Button loading={busy || summary!.stopping} onClick={() => void stop()}>停下</Button>
        </div>
      ) : status === 'review' ? (
        <>
          <div className="l2d-compare">
            <figure><div className="l2d-preview"><img src={baseUrl + part.texture} alt="现在的" /></div><figcaption>现在的</figcaption></figure>
            <figure><div className="l2d-preview">{preview && <img src={preview} alt="新画的" />}</div><figcaption>新画的</figcaption></figure>
          </div>
          {layer && !layer.check.ok && <p className="l2d-alert">检查发现：{layer.check.why}。换上之前多看一眼。</p>}
          <div className="l2d-dialog-foot"><Button type="text" onClick={() => { put(null); }}>不要，重新画</Button><Button type="primary" loading={busy} disabled={!url} onClick={() => void apply()}>换上这张</Button></div>
        </>
      ) : (
        <>
          {summary?.error && <p className="l2d-alert" role="alert">上一次没有画成：{summary.error}</p>}
          <div className="l2d-choices" role="radiogroup" aria-label="重画方式">
            {MODES.map(item => <button key={item.id} type="button" role="radio" aria-checked={mode === item.id} onClick={() => setMode(item.id)}><strong>{item.label}</strong><small>{item.hint}</small></button>)}
          </div>
          <label className="l2d-create-field"><span>{mode === 'whole' ? '想改成什么样' : '有什么要注意的（可以不填）'}</span><Input.TextArea value={note} maxLength={300} autoSize={{ minRows: 2, maxRows: 6 }} placeholder={mode === 'whole' ? '例如：袖口加一圈白边；改成长袖' : '例如：肩膀后面那一截是深蓝色'} onChange={event => setNote(event.target.value)} /></label>
          <div className="l2d-dialog-foot"><span className="l2d-muted">{online ? '约 1～4 分钟，会占用一次生成位' : '制作服务没有在线，暂时画不了'}</span><Button type="primary" loading={busy} disabled={!online || (mode === 'whole' && !note.trim())} onClick={() => void begin()}>开始画</Button></div>
        </>
      )}
    </Modal>
  );
}
