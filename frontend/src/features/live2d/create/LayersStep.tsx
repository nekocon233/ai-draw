import { useRef, useState } from 'react';
import { App, Button, Dropdown, Image, Input, Modal } from 'antd';
import { ExclamationCircleFilled, MoreOutlined, PictureOutlined } from '@ant-design/icons';
import BuildDialog from './BuildDialog';
import { useJobs } from './jobStore';
import { jobsApi } from './jobsApi';
import Picture, { PictureViewer } from './Picture';
import { ENGINE_LABEL, estimateSplit, EXTRA_LABEL, minutesText, patchImage, scoreText, unsettled, type Engine, type Extra, type JobDetail, type Layer, type Layers } from './plan';

interface Again { id: string; title: string; engines: Engine[]; engine: Engine; why?: string }

/** 重画一张：说清楚哪里不对，也可以换一种画法。 */
function AgainDialog({ job, again, onClose }: { job: JobDetail; again: Again; onClose: () => void }) {
  const [note, setNote] = useState(''), [engine, setEngine] = useState(again.engine), [busy, setBusy] = useState(false);
  const run = async () => {
    setBusy(true);
    const plan = job.plan && job.plan.images.some(item => item.id === again.id) ? patchImage(job.plan, again.id, { engine, use: true }) : job.plan ?? undefined;
    const ok = await useJobs.getState().start({ stage: 'split', only: [again.id], notes: note.trim() ? { [again.id]: note.trim() } : {}, plan });
    setBusy(false);
    if (ok) onClose();
  };
  return (
    <Modal open centered width={460} title={`重画“${again.title}”`} onCancel={onClose} okText="开始重画" cancelText="取消" confirmLoading={busy} onOk={() => void run()} className="l2d-dialog">
      {again.why && <p className="l2d-muted">检查结果：{again.why}</p>}
      {again.engines.length > 1 && (
        <div className="l2d-choices" role="radiogroup" aria-label="画法">
          {again.engines.map(item => <button key={item} type="button" role="radio" aria-checked={engine === item} onClick={() => setEngine(item)}><strong>{ENGINE_LABEL[item]}</strong><small>{item === 'nanobanana' ? '约 2 分钟，可以写要求' : '约 2.5 分钟，换一个随机种子再拆'}</small></button>)}
        </div>
      )}
      {engine === 'nanobanana' && <label className="l2d-create-field"><span>哪里不对（可以不填）</span><Input.TextArea value={note} maxLength={300} autoSize={{ minRows: 2, maxRows: 6 }} placeholder="例如：袖口画窄了；不要把腰带一起画进来" onChange={event => setNote(event.target.value)} /></label>}
    </Modal>
  );
}

function Card({ title, file, base, check, tag, layer, onAgain, onUpload }: { title: string; file: string | null; base: string; check: { ok: boolean; why?: string }; tag: string; layer?: Layer; onAgain: () => void; onUpload?: () => void }) {
  const note = layer?.note;
  return (
    <li className={`l2d-layer${check.ok ? '' : ' is-bad'}`}>
      <div className="l2d-layer-image">{file ? <Picture src={base + file} alt={title} box={layer?.box} size={layer?.size} /> : <PictureOutlined aria-hidden="true" />}</div>
      <div className="l2d-layer-text"><strong title={title}>{title}</strong><small>{tag}</small></div>
      {!check.ok && <p><ExclamationCircleFilled aria-hidden="true" /> {check.why || '没过检查'}</p>}
      {check.ok && note && <p className="is-note">{note}</p>}
      <Dropdown trigger={['click']} menu={{
        items: [{ key: 'again', label: file ? '重画' : '再画一次' }, ...(onUpload ? [{ key: 'upload', label: '换成自己画的' }] : []), ...(file ? [{ key: 'save', label: <a href={base + file} download={`${title}.png`}>下载</a> }] : [])],
        onClick: ({ key }) => { if (key === 'again') onAgain(); else if (key === 'upload') onUpload?.(); },
      }}>
        <button type="button" className="l2d-icon-button" aria-label={`${title}的操作`}><MoreOutlined /></button>
      </Dropdown>
    </li>
  );
}

export default function LayersStep({ job, layers }: { job: JobDetail; layers: Layers }) {
  const { message } = App.useApp();
  const [again, setAgain] = useState<Again | null>(null), [building, setBuilding] = useState(false), input = useRef<HTMLInputElement>(null), target = useRef<Layer | null>(null);
  const online = useJobs(state => state.worker?.online ?? false), plan = job.plan, base = job.base_url, score = scoreText(layers.score), bad = unsettled(layers), left = plan ? estimateSplit(plan, job.options.mode ?? 'mixed', layers) : null, missing = left ? left.local + left.remote : 0;
  const titleOf = (id: string) => plan?.images.find(item => item.id === id)?.title ?? id;
  const redraw = (layer: Layer) => {
    const item = plan?.images.find(image => image.id === layer.item), engines: Engine[] = item?.seethrough.length ? ['nanobanana', 'seethrough'] : ['nanobanana'];
    setAgain({ id: layer.item, title: titleOf(layer.item), engines, engine: 'nanobanana', why: layer.check.ok ? undefined : layer.check.why });
  };
  const upload = async (file: File | undefined) => {
    const layer = target.current;
    if (!file || !layer) return;
    await jobsApi.uploadLayer(job.job_id, layer.name, file).then(detail => { useJobs.getState().adopt(detail); message.success(`已换上你画的“${layer.label}”`); }, () => undefined);
  };
  const layerCard = (layer: Layer) => (
    <Card key={layer.name} title={layer.label} file={layer.file} base={base} check={layer.check} tag={ENGINE_LABEL[layer.engine]} layer={layer} onAgain={() => redraw(layer)} onUpload={layer.file ? () => { target.current = layer; input.current?.click(); } : undefined} />
  );
  const extraCard = (extra: Extra) => (
    <Card key={extra.id} title={extra.title} file={extra.file} base={base} check={extra.check} tag={EXTRA_LABEL[extra.kind]} onAgain={() => setAgain({ id: extra.id, title: extra.title, engines: ['nanobanana'], engine: 'nanobanana', why: extra.check.ok ? undefined : extra.check.why })} />
  );
  const front = [...layers.layers].sort((a, b) => b.z - a.z), good = front.filter(layer => layer.check.ok), goodExtras = layers.extras.filter(extra => extra.check.ok);
  return (
    <PictureViewer><div className="l2d-create-main">
      <div className="l2d-create-scroll">
        {job.error && <p className="l2d-alert" role="alert">{job.error}</p>}
        {score && (
          <div className={`l2d-score is-${score.level}`}>
            <div><strong>{bad.length ? `${bad.length} 张没过检查` : '都过了检查'}</strong><p>{score.text}。看得见的地方最后会用回原图，差一点不要紧；漏掉和画错的才需要重画。</p></div>
            {layers.missing && <Image src={base + layers.missing} alt="漏画示意图" preview={{ mask: '漏在哪里' }} />}
          </div>
        )}
        {bad.length > 0 && <section className="l2d-plan-section"><header><h2>要看一眼</h2><small>点右下角可以重画，或换成自己画的</small></header>
          <ul className="l2d-layers">{front.filter(layer => !layer.check.ok).map(layerCard)}{layers.extras.filter(extra => !extra.check.ok).map(extraCard)}</ul>
        </section>}
        {good.length > 0 && <section className="l2d-plan-section"><header><h2>图层</h2><small>从前往后排</small></header><ul className="l2d-layers">{good.map(layerCard)}</ul></section>}
        {goodExtras.length > 0 && <section className="l2d-plan-section"><header><h2>补画、表情和姿势</h2><small>给 AI 看清被挡住的地方，和动作里要用的表情、手势</small></header><ul className="l2d-layers is-wide">{goodExtras.map(extraCard)}</ul></section>}
        <input ref={input} type="file" accept="image/png" hidden onChange={event => { void upload(event.target.files?.[0]); event.target.value = ''; }} />
      </div>
      <footer className="l2d-create-foot">
        <span role={online ? undefined : 'alert'}>{!online ? '制作服务没有在线，暂时不能开始' : missing ? `清单里还有 ${missing} 张没画，约 ${minutesText(left!.minutes)}` : job.status === 'done' ? '重画过的图层可以拿去再做一版，原来的工程不动' : '看过没问题就可以开始制作'}</span>
        {missing > 0 && <Button disabled={!online} onClick={() => void useJobs.getState().start({ stage: 'split' })}>接着画</Button>}
        <Button type="primary" disabled={!online} onClick={() => setBuilding(true)}>{job.status === 'done' ? '再做一版' : '开始制作'}</Button>
      </footer>
      {again && <AgainDialog job={job} again={again} onClose={() => setAgain(null)} />}
      {building && <BuildDialog job={job} bad={bad.length} onClose={() => setBuilding(false)} />}
    </div></PictureViewer>
  );
}
