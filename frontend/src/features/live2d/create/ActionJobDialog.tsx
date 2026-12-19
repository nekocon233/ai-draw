import { useEffect, useRef, useState } from 'react';
import { App, Button, Image, Input, InputNumber, Modal, Progress, Spin, Switch } from 'antd';
import { CheckCircleFilled, CloseCircleFilled, DeleteOutlined, EyeFilled, PlusOutlined } from '@ant-design/icons';
import { currentDocument, useStudio } from '../store';
import { useJobs } from './jobStore';
import { jobsApi } from './jobsApi';
import { actionProblem, actionRemaining, actionStatusText, minutesText, working, type ActionJob, type ActionPlan, type Fact, type JobSummary, type Plan, type PlanExtra } from './plan';
import './create.css';

const SAVE_MS = 800, EXTRA_MINUTES = 1.5;
const ICON: Record<Fact['level'], React.ReactNode> = { ok: <CheckCircleFilled aria-label="通过" />, look: <EyeFilled aria-label="看一下" />, bad: <CloseCircleFilled aria-label="不合格" /> };
const SHOTS: [string, string][] = [['flaws', '还没改好的地方'], ['sheet', '全身动作，全程 24 格'], ['face', '脸部动作'], ['spots', '自动查出来的位置'], ['turn', '新滑块推到两头']];

/** 给做好的角色加动作的任务：看分镜、改分镜、画姿势图、看进度、看结果。 */
export default function ActionJobDialog({ jobId, onClose }: { jobId: string; onClose: () => void }) {
  const { modal } = App.useApp();
  const summary = useJobs(state => state.actions.find(item => item.job_id === jobId) ?? state.active[jobId] ?? null);
  const [job, setJob] = useState<ActionJob | null>(null), [plan, setPlan] = useState<ActionPlan | null>(null), [busy, setBusy] = useState(false);
  const [wish, setWish] = useState(''), [notes, setNotes] = useState<Record<string, string>>({});
  const timer = useRef<number | undefined>(undefined), dirty = useRef(false), latest = useRef<ActionPlan | null>(null);
  const stamp = `${summary?.status}:${summary?.stage}:${summary?.updated_at}`;
  latest.current = plan;

  useEffect(() => {
    let alive = true;
    jobsApi.get(jobId).then(detail => {
      if (!alive) return;
      const found = detail as unknown as ActionJob;
      setJob(found);
      if (!dirty.current) setPlan(found.plan);
      setWish(current => current || found.options.wish || '');
    }, () => undefined);
    return () => { alive = false; };
  }, [jobId, stamp]);

  const save = async (next: ActionPlan) => { dirty.current = false; await jobsApi.save(jobId, { plan: next as unknown as Plan }).catch(() => undefined); };
  // 关掉弹窗时把没存的分镜存好
  useEffect(() => () => { window.clearTimeout(timer.current); if (dirty.current && latest.current) void save(latest.current); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const edit = (change: (current: ActionPlan) => ActionPlan) => {
    if (!plan) return;
    const next = change(plan);
    setPlan(next);
    dirty.current = true;
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => void save(next), SAVE_MS);
  };
  const adopt = (detail: unknown) => { const found = detail as ActionJob; setJob(found); setPlan(found.plan); useJobs.getState().receive(found as unknown as JobSummary); };
  const start = async (stage: 'split' | 'build', only?: string[], extra?: Record<string, string>) => {
    if (!plan || !job) return;
    window.clearTimeout(timer.current);
    dirty.current = false;
    setBusy(true);
    try { adopt(await jobsApi.start(jobId, { stage, plan: plan as unknown as Plan, options: job.options, ...(only ? { only, notes: extra } : {}) })); } catch { /* 请求层提示过了 */ } finally { setBusy(false); }
  };
  const replan = async () => { setBusy(true); try { adopt(await jobsApi.replan(jobId, wish.trim())); } catch { /* 请求层提示过了 */ } finally { setBusy(false); } };
  const stop = () => modal.confirm({ title: '停下来？', content: '画好的姿势图都留着；正在排的动作作废，可以重新开始。', okText: '停下', cancelText: '继续做', onOk: async () => { await jobsApi.stop(jobId).then(adopt, () => undefined); } });
  const remove = () => modal.confirm({
    title: '删除这个任务？', content: job?.status === 'done' ? '已经加进工程的动作不受影响。' : '分镜和画好的姿势图都会删掉。', okText: '删除', okButtonProps: { danger: true }, cancelText: '取消',
    onOk: async () => { await useJobs.getState().remove(jobId).then(onClose, () => undefined); },
  });
  const look = () => {
    const name = job?.report?.action ?? summary?.action;
    if (name && currentDocument()?.actions.some(item => item.id === name)) useStudio.getState().setActive(name);
    onClose();
  };

  if (!job) return <Modal open centered width={760} title="新动作" footer={null} onCancel={onClose} className="l2d-dialog"><div className="l2d-center"><Spin /></div></Modal>;
  const running = working(job), extras = [...(plan?.poses ?? []), ...(plan?.expressions ?? [])], drawn = new Map((job.layers?.extras ?? []).filter(item => item.file).map(item => [item.id, item]));
  const waiting = plan ? actionRemaining(plan, job.layers) : [], problem = plan ? actionProblem(plan) : '还没有分镜';
  const setExtra = (item: PlanExtra, change: Partial<PlanExtra>) => edit(current => {
    const key = current.poses.some(pose => pose.id === item.id) ? 'poses' : 'expressions';
    return { ...current, [key]: current[key].map(entry => entry.id === item.id ? { ...entry, ...change } : entry) };
  });

  const footer = (
    <div className="l2d-action-foot">
      <Button danger type="text" icon={<DeleteOutlined />} onClick={remove} disabled={job.status === 'running'}>删除任务</Button>
      <span className="l2d-muted">{actionStatusText(job)}</span>
      {running ? <Button onClick={stop} loading={job.stopping} disabled={job.status === 'planning'}>停下</Button>
        : job.status === 'done' ? <><Button onClick={() => void start('build')} loading={busy}>再做一版</Button><Button type="primary" onClick={look}>去看看</Button></>
          : waiting.length ? <Button type="primary" loading={busy} disabled={Boolean(problem)} onClick={() => void start('split')}>画{waiting.length} 张图（约 {minutesText(waiting.length * EXTRA_MINUTES)}）</Button>
            : <Button type="primary" loading={busy} disabled={Boolean(problem) || !plan} onClick={() => void start('build')}>开始制作</Button>}
    </div>
  );

  return (
    <Modal open centered width={780} title={`新动作：${job.name}`} onCancel={onClose} footer={footer} className="l2d-dialog l2d-action-job">
      <div className="l2d-action-body">
        {job.status === 'planning' && <div className="l2d-run-wait" role="status"><Spin /> 正在看原图和现在的滑块写分镜，一般 1～3 分钟。可以关掉，写好了会提醒你。</div>}
        {running && job.status !== 'planning' && (
          <section className="l2d-action-run" role="status">
            <p>{job.progress.text}</p>
            {job.stage === 'build' ? <Progress percent={Math.round(job.progress.percent ?? 0)} strokeColor="var(--l2d-accent)" railColor="var(--l2d-track)" /> : <Spin />}
            <div className="l2d-run-build">
              <div className="l2d-run-preview">{job.layers?.preview ? <Image src={job.base_url + job.layers.preview} alt="目前的样子" preview={{ mask: '放大看' }} /> : <span>{job.stage === 'build' ? '第一版出来以后显示在这里' : '画好一张就显示一张'}</span>}</div>
              <div className="l2d-run-notes"><h2>AI 在做什么</h2>{job.progress.notes?.length ? <ol>{[...job.progress.notes].reverse().map((text, index) => { const [at, ...rest] = text.split('　'); return <li key={index}><small>{at}</small><span>{rest.join('　') || at}</span></li>; })}</ol> : <p className="l2d-muted">还没有开口。</p>}</div>
            </div>
          </section>
        )}
        {job.status === 'done' && (
          <section>
            <p className="l2d-lead">已经加进这个工程，编号 <code>{job.report?.action ?? job.action}</code>：用了 {job.report?.minutes ?? 0} 分钟{job.report?.week ? `、每周额度的 ${job.report.week}%` : ''}{job.report?.credits ? `、${Math.round(job.report.credits)} 点余额` : ''}。不满意的地方可以在编辑器里直接改关键帧。</p>
            <ul className="l2d-facts">{(job.report?.facts ?? []).map(fact => <li key={fact.id} className={`is-${fact.level}`}>{ICON[fact.level]}<span>{fact.label}</span><strong>{fact.value}</strong>{fact.hint && <small>{fact.hint}</small>}</li>)}</ul>
            {job.report?.flaws?.length ? <div className="l2d-notes"><strong>放大看，还有这些地方没改好</strong><ul>{job.report.flaws.map(text => <li key={text}>{text}</li>)}</ul></div> : null}
            <ul className="l2d-shots">{SHOTS.filter(([key]) => job.report?.images?.[key]).map(([key, title]) => <li key={key}><Image src={job.base_url + job.report!.images![key]} alt={title} loading="lazy" preview={{ mask: '放大看' }} /><strong>{title}</strong></li>)}</ul>
            {job.report?.summary && <details className="l2d-briefing"><summary>AI 的说明</summary><pre>{job.report.summary}</pre></details>}
          </section>
        )}
        {job.error && !running && <p className="l2d-alert" role="alert">{job.error}</p>}
        {plan && !running && job.status !== 'done' && (
          <section className="l2d-action-plan">
            {!plan.suitable && <p className="l2d-alert">写分镜的人觉得这个动作不太好做，可以改一下要求重新写。</p>}
            {plan.problems.length > 0 && <div className="l2d-notes"><ul>{plan.problems.map(text => <li key={text}>{text}</li>)}</ul></div>}
            <div className="l2d-action-form is-compact">
              <label><span>动作名</span><Input size="small" value={plan.name} maxLength={20} onChange={event => edit(current => ({ ...current, name: event.target.value }))} aria-label="动作名" /></label>
              <label><span>编号（游戏里 play 用）</span><Input size="small" value={plan.id} maxLength={40} onChange={event => edit(current => ({ ...current, id: event.target.value.trim().toLowerCase() }))} aria-label="动作编号" /></label>
              <label><span>时长（秒）</span><InputNumber size="small" value={plan.seconds} min={0.3} max={20} step={0.1} onChange={value => value && edit(current => ({ ...current, seconds: value }))} aria-label="时长（秒）" /></label>
              <label className="l2d-action-loop"><Switch size="small" checked={plan.loop} onChange={loop => edit(current => ({ ...current, loop }))} aria-label="循环" /><span>{plan.loop ? '循环播放' : '只播一遍'}</span></label>
            </div>
            <header className="l2d-action-head"><h3>分镜</h3><Button size="small" type="text" icon={<PlusOutlined />} onClick={() => edit(current => ({ ...current, story: [...current.story, { time: '', text: '' }] }))}>加一拍</Button></header>
            <ol className="l2d-story">
              {plan.story.map((beat, index) => (
                <li key={index}>
                  <Input variant="filled" aria-label={`第 ${index + 1} 拍的时间`} value={beat.time} maxLength={24} onChange={event => edit(current => ({ ...current, story: current.story.map((item, at) => at === index ? { ...item, time: event.target.value } : item) }))} />
                  <Input.TextArea variant="filled" aria-label={`第 ${index + 1} 拍的动作`} value={beat.text} maxLength={400} autoSize={{ minRows: 1, maxRows: 5 }} onChange={event => edit(current => ({ ...current, story: current.story.map((item, at) => at === index ? { ...item, text: event.target.value } : item) }))} />
                  <button type="button" className="l2d-icon-button" aria-label={`删掉第 ${index + 1} 拍`} onClick={() => edit(current => ({ ...current, story: current.story.filter((_, at) => at !== index) }))}><DeleteOutlined /></button>
                </li>
              ))}
            </ol>
            <header className="l2d-action-head"><h3>游戏里的事件</h3><Button size="small" type="text" icon={<PlusOutlined />} onClick={() => edit(current => ({ ...current, events: [...current.events, { time: 0, name: 'hit' }] }))}>加一个</Button></header>
            {plan.events.length ? (
              <ul className="l2d-action-events">
                {plan.events.map((event, index) => (
                  <li key={index}>
                    <InputNumber size="small" value={event.time} min={0} max={plan.seconds} step={0.05} addonAfter="秒" aria-label="事件的时间" onChange={value => value !== null && edit(current => ({ ...current, events: current.events.map((item, at) => at === index ? { ...item, time: value } : item) }))} />
                    <Input size="small" value={event.name} maxLength={40} aria-label="事件名" onChange={changed => edit(current => ({ ...current, events: current.events.map((item, at) => at === index ? { ...item, name: changed.target.value } : item) }))} />
                    <button type="button" className="l2d-icon-button" aria-label="删掉这个事件" onClick={() => edit(current => ({ ...current, events: current.events.filter((_, at) => at !== index) }))}><DeleteOutlined /></button>
                  </li>
                ))}
              </ul>
            ) : <p className="l2d-muted">没有事件。攻击一般在命中的那一刻加一个 hit，游戏里在那一刻扣血、出特效。</p>}
            <header className="l2d-action-head"><h3>姿势图和表情图</h3><small>和原图逐像素对齐、只改一处的图，AI 照着剪新的手或五官</small></header>
            {extras.length ? (
              <ul className="l2d-action-extras">
                {extras.map(item => {
                  const picture = drawn.get(item.id);
                  return (
                    <li key={item.id} className={item.use ? '' : 'is-off'}>
                      <div className="l2d-action-picture">{picture?.file ? <Image src={job.base_url + picture.file} alt={item.title} preview={{ mask: '放大看' }} /> : <span>{item.use ? '还没画' : '不用'}</span>}</div>
                      <div className="l2d-action-extra-text">
                        <div className="l2d-action-extra-title"><Input size="small" value={item.title} maxLength={30} aria-label="图的名字" onChange={event => setExtra(item, { title: event.target.value })} /><Switch size="small" checked={item.use} onChange={use => setExtra(item, { use })} aria-label="用这张" /></div>
                        <Input.TextArea variant="filled" value={item.ask} maxLength={500} autoSize={{ minRows: 2, maxRows: 6 }} aria-label="要画成什么样" onChange={event => setExtra(item, { ask: event.target.value })} />
                        {picture && !picture.check.ok && <p className="l2d-alert">{picture.check.why}</p>}
                        {picture?.file && item.use && (
                          <div className="l2d-action-redraw">
                            <Input size="small" placeholder="重画时补一句（可以不写）" value={notes[item.id] ?? ''} maxLength={300} onChange={event => setNotes(current => ({ ...current, [item.id]: event.target.value }))} aria-label="重画时补一句" />
                            <Button size="small" loading={busy} onClick={() => void start('split', [item.id], notes[item.id] ? { [item.id]: notes[item.id] } : undefined)}>重画</Button>
                          </div>
                        )}
                      </div>
                    </li>
                  );
                })}
              </ul>
            ) : <p className="l2d-muted">这个动作不用新画手或表情，用现有的部件和滑块演。</p>}
            <details className="l2d-action-replan">
              <summary>改要求，重新写分镜</summary>
              <Input.TextArea value={wish} maxLength={600} autoSize={{ minRows: 2, maxRows: 6 }} onChange={event => setWish(event.target.value)} aria-label="对动作的要求" />
              <Button size="small" loading={busy} disabled={!wish.trim()} onClick={() => void replan()}>重新写</Button>
            </details>
            {problem && <p className="l2d-muted">{problem}</p>}
          </section>
        )}
      </div>
    </Modal>
  );
}
