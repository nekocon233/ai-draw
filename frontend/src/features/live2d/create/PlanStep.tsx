import { useState, type ReactNode } from 'react';
import { Button, Checkbox, Input, InputNumber, Segmented, Select, Switch } from 'antd';
import { DeleteOutlined, PlusOutlined, RightOutlined } from '@ant-design/icons';
import { useJobs } from './jobStore';
import { addExtra, addImage, ENGINE_LABEL, engineOf, estimateSplit, minutesText, MODES, patchExtra, patchImage, planProblem, withSplit, type ExtraKey, type JobDetail, type Mode, type Plan, type PlanExtra, type PlanImage } from './plan';

const edit = (change: (plan: Plan) => Plan) => useJobs.getState().editPlan(change);
const Field = ({ label, children }: { label: string; children: ReactNode }) => <label className="l2d-create-field"><span>{label}</span>{children}</label>;

/** 一行一张图，点开再改细节。 */
function Row({ open, onToggle, use, onUse, title, text, tag, children }: { open: boolean; onToggle: () => void; use: boolean; onUse: (use: boolean) => void; title: string; text: string; tag?: ReactNode; children: ReactNode }) {
  return (
    <li className={`l2d-plan-row${use ? '' : ' is-off'}${open ? ' is-open' : ''}`}>
      <div className="l2d-plan-head">
        <Checkbox checked={use} onChange={event => onUse(event.target.checked)} aria-label={`要画${title}`} />
        <button type="button" aria-expanded={open} onClick={onToggle}><strong>{title || '没有名字'}</strong><span>{text || '还没写要画什么'}</span></button>
        {tag}
        <button type="button" className="l2d-icon-button" aria-label={`${open ? '收起' : '展开'}${title}`} onClick={onToggle}><RightOutlined className={`l2d-chevron${open ? ' is-open' : ''}`} /></button>
      </div>
      {open && <div className="l2d-plan-body">{children}</div>}
    </li>
  );
}

function ImageRow({ image, mode, open, onToggle }: { image: PlanImage; mode: Mode; open: boolean; onToggle: () => void }) {
  const set = (change: Partial<PlanImage>) => edit(plan => patchImage(plan, image.id, change));
  return (
    <Row
      open={open} onToggle={onToggle} use={image.use} onUse={use => set({ use })} title={image.title} text={image.draw}
      tag={mode === 'mixed' && image.seethrough.length > 0
        ? <Select size="small" variant="filled" className="l2d-engine" aria-label={`${image.title}用什么拆`} value={image.engine} onChange={engine => set({ engine })} options={(['seethrough', 'nanobanana'] as const).map(value => ({ value, label: ENGINE_LABEL[value] }))} />
        : <small className="l2d-tag">{ENGINE_LABEL[engineOf(image, mode)]}</small>}
    >
      <Field label="名字"><Input value={image.title} maxLength={30} onChange={event => set({ title: event.target.value })} /></Field>
      <Field label="画什么"><Input.TextArea value={image.draw} maxLength={400} autoSize={{ minRows: 2, maxRows: 8 }} onChange={event => set({ draw: event.target.value })} /></Field>
      <Field label="不画什么"><Input.TextArea value={image.skip} maxLength={400} autoSize={{ minRows: 1, maxRows: 6 }} onChange={event => set({ skip: event.target.value })} /></Field>
      <div className="l2d-plan-line">
        <Field label="分成"><Select value={image.split} onChange={split => edit(plan => ({ ...plan, images: plan.images.map(item => item.id === image.id ? withSplit(item, split) : item) }))} options={[{ value: 'none', label: '一层' }, { value: 'pair', label: '左右两层' }, { value: 'face', label: '脸底，眼睛留白' }]} /></Field>
        {image.split === 'pair' && image.labels.map((label, index) => <Field key={index} label={index ? '画面右边的' : '画面左边的'}><Input value={label} maxLength={30} onChange={event => set({ labels: image.labels.map((old, at) => at === index ? event.target.value : old) })} /></Field>)}
        <Field label="前后次序，大的在前"><InputNumber value={image.z} min={-99} max={99} step={.5} onChange={value => { if (value !== null) set({ z: value }); }} /></Field>
        <label className="l2d-switch-field"><Switch size="small" checked={image.hair} onChange={hair => set({ hair })} /><span>毛发，发束之间的空隙也抠掉</span></label>
      </div>
      <Button size="small" type="text" danger icon={<DeleteOutlined />} onClick={() => edit(plan => ({ ...plan, images: plan.images.filter(item => item.id !== image.id) }))}>删掉这一张</Button>
    </Row>
  );
}

function ExtraRow({ kind, extra, open, onToggle }: { kind: ExtraKey; extra: PlanExtra; open: boolean; onToggle: () => void }) {
  const set = (change: Partial<PlanExtra>) => edit(plan => patchExtra(plan, kind, extra.id, change));
  return (
    <Row open={open} onToggle={onToggle} use={extra.use} onUse={use => set({ use })} title={extra.title} text={extra.ask}>
      <Field label="名字"><Input value={extra.title} maxLength={30} onChange={event => set({ title: event.target.value })} /></Field>
      <Field label="在原图上改什么"><Input.TextArea value={extra.ask} maxLength={500} autoSize={{ minRows: 2, maxRows: 8 }} placeholder="只改一处，再写清楚哪些必须不变" onChange={event => set({ ask: event.target.value })} /></Field>
      <Button size="small" type="text" danger icon={<DeleteOutlined />} onClick={() => edit(plan => ({ ...plan, [kind]: plan[kind].filter(item => item.id !== extra.id) }))}>删掉这一张</Button>
    </Row>
  );
}

function Story({ plan }: { plan: Plan }) {
  const set = (index: number, change: { time?: string; text?: string }) => edit(current => ({ ...current, story: current.story.map((beat, at) => at === index ? { ...beat, ...change } : beat) }));
  return (
    <ol className="l2d-story">
      {plan.story.map((beat, index) => (
        <li key={index}>
          <Input variant="filled" aria-label={`第 ${index + 1} 拍的时间`} value={beat.time} maxLength={24} onChange={event => set(index, { time: event.target.value })} />
          <Input.TextArea variant="filled" aria-label={`第 ${index + 1} 拍的动作`} value={beat.text} maxLength={400} autoSize={{ minRows: 1, maxRows: 6 }} onChange={event => set(index, { text: event.target.value })} />
          <button type="button" className="l2d-icon-button" aria-label={`删掉第 ${index + 1} 拍`} onClick={() => edit(current => ({ ...current, story: current.story.filter((_, at) => at !== index) }))}><DeleteOutlined /></button>
        </li>
      ))}
    </ol>
  );
}

const lines = (text: string) => text.split('\n').map(line => line.trim()).filter(Boolean);

/** 给 AI 看的说明，平时不用动。多行文字先留在本地，离开输入框再写回清单。 */
function Briefing({ label, value, onChange }: { label: string; value: string[]; onChange: (value: string[]) => void }) {
  const [draft, setDraft] = useState<string | null>(null);
  return <Field label={label}><Input.TextArea value={draft ?? value.join('\n')} autoSize={{ minRows: 3, maxRows: 16 }} onChange={event => setDraft(event.target.value)} onBlur={() => { if (draft !== null) onChange(lines(draft)); setDraft(null); }} /></Field>;
}

function Replan({ job }: { job: JobDetail }) {
  const [busy, setBusy] = useState(false), wish = job.options.wish ?? '', setWish = (value: string) => useJobs.getState().editOptions({ wish: value });
  const run = async () => {
    setBusy(true);
    await useJobs.getState().replan();
    setBusy(false);
  };
  return (
    <div className="l2d-replan">
      <Input.TextArea value={wish} maxLength={600} autoSize={{ minRows: 1, maxRows: 5 }} placeholder="想换一段动作？写在这里，再重新列清单" aria-label="对动作的要求" onChange={event => setWish(event.target.value)} />
      <Button loading={busy} onClick={() => void run()}>重新列清单</Button>
    </div>
  );
}

export default function PlanStep({ job, plan }: { job: JobDetail; plan: Plan }) {
  const [open, setOpen] = useState<string | null>(null), [busy, setBusy] = useState(false), online = useJobs(state => state.worker?.online ?? false);
  const mode = job.options.mode ?? 'mixed', estimate = estimateSplit(plan, mode, job.layers), count = estimate.local + estimate.remote, problem = planProblem(plan), started = Boolean(job.layers?.layers.length);
  const toggle = (id: string) => setOpen(open === id ? null : id);
  const add = (change: (plan: Plan) => { plan: Plan; id: string }) => { const next = change(plan); edit(() => next.plan); setOpen(next.id); };
  const start = async () => {
    setBusy(true);
    await useJobs.getState().start({ stage: 'split' });
    setBusy(false);
  };
  const extras = (key: ExtraKey, title: string, hint: string) => (
    <section className="l2d-plan-section">
      <header><h2>{title}</h2><small>{hint}</small><Button size="small" type="text" icon={<PlusOutlined />} onClick={() => add(current => addExtra(current, key))}>加一张</Button></header>
      <ul>{plan[key].map(extra => <ExtraRow key={extra.id} kind={key} extra={extra} open={open === extra.id} onToggle={() => toggle(extra.id)} />)}</ul>
    </section>
  );
  return (
    <div className="l2d-create-main">
      <div className="l2d-create-scroll">
        {job.error && <p className="l2d-alert" role="alert">{job.error}</p>}
        {!plan.suitable && <p className="l2d-alert" role="alert">AI 觉得这张图不适合做：{plan.problems.join('；') || '需要单个角色、全身入镜'}。可以换一张，也可以照样继续。</p>}
        {plan.suitable && plan.problems.length > 0 && <div className="l2d-notes"><strong>AI 提醒</strong><ul>{plan.problems.map(text => <li key={text}>{text}</li>)}</ul></div>}

        <section className="l2d-plan-section">
          <header><h2>拆层方式</h2></header>
          <Segmented block value={mode} onChange={value => useJobs.getState().editOptions({ mode: value })} options={MODES.map(item => ({ value: item.id, label: item.label }))} />
          <p className="l2d-muted l2d-mode-hint">{MODES.find(item => item.id === mode)!.hint}。{count ? `本地模型 ${estimate.local} 张，Nano Banana ${estimate.remote} 张，约 ${minutesText(estimate.minutes)}。` : ''}</p>
        </section>

        <section className="l2d-plan-section">
          <header><h2>图层</h2><small>每张单独画完整，被挡住的地方也补上</small><Button size="small" type="text" icon={<PlusOutlined />} onClick={() => add(addImage)}>加一张</Button></header>
          <ul>{plan.images.map(image => <ImageRow key={image.id} image={image} mode={mode} open={open === image.id} onToggle={() => toggle(image.id)} />)}</ul>
        </section>
        {extras('hints', '补画', '去掉一样东西，看清它后面')}
        {extras('expressions', '表情和道具', '动作里要用到的')}
        {extras('poses', '动作姿势', '手和手臂做动作时的样子，AI 照着剪')}

        <section className="l2d-plan-section">
          <header><h2>待机演什么</h2><small>做的时候还能改关键帧</small><Button size="small" type="text" icon={<PlusOutlined />} onClick={() => edit(current => ({ ...current, story: [...current.story, { time: '', text: '' }] }))}>加一拍</Button></header>
          <Story plan={plan} />
          <Replan job={job} />
        </section>

        <details className="l2d-plan-section l2d-briefing">
          <summary>给 AI 看的说明</summary>
          <Briefing label="角色长什么样，一行一处" value={plan.character} onChange={character => edit(current => ({ ...current, character }))} />
          <Briefing label="最后至少分开哪些部件，一行一处" value={plan.parts} onChange={parts => edit(current => ({ ...current, parts }))} />
        </details>
      </div>
      <footer className="l2d-create-foot">
        <span role={online ? undefined : 'alert'}>{!online ? '制作服务没有在线，暂时不能开始' : problem ?? (count ? `${started ? '还要画' : '要画'} ${count} 张，约 ${minutesText(estimate.minutes)}。画图会占用生成位，每画完一张会空出 20 秒让你插队` : '清单里的都画好了')}</span>
        <Button type="primary" loading={busy} disabled={!online || Boolean(problem) || !count} onClick={() => void start()}>{started ? '接着画' : '开始拆层'}</Button>
      </footer>
    </div>
  );
}
