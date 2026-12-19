import { useEffect, useState } from 'react';
import { Button, Input, InputNumber, Modal, Spin } from 'antd';
import { useStudio } from '../store';
import { jobsApi } from './jobsApi';
import { CREDITS_KEY, DEFAULT_CREDITS, WIDER_RANGE_PROMPT, quotaText, rememberedCredits, type JobDetail } from './plan';

/** 让做过这个角色的对话接着改。改的是 AI 上次交的那一版，交付时另存成新工程，原来的工程不动。 */
export default function ReviseDialog({ jobId, onClose }: { jobId: string; onClose: () => void }) {
  const [job, setJob] = useState<JobDetail | null>(null), [failed, setFailed] = useState(false);
  const [prompt, setPrompt] = useState(''), [name, setName] = useState('');
  const [spend, setSpend] = useState(() => rememberedCredits() > 0), [credits, setCredits] = useState(() => rememberedCredits() || DEFAULT_CREDITS), [busy, setBusy] = useState(false);
  useEffect(() => {
    let alive = true;
    jobsApi.get(jobId).then(found => { if (alive) { setJob(found); setName(`${found.name}·改`.slice(0, 80)); } }, () => { if (alive) setFailed(true); });
    return () => { alive = false; };
  }, [jobId]);

  const online = job?.worker?.online !== false, agy = job?.options.agent === 'agy', ready = Boolean(job) && job!.status === 'done' && online && !agy;
  const send = async () => {
    if (!job || !ready || !prompt.trim()) return;
    const limit = spend ? credits : 0;
    localStorage.setItem(CREDITS_KEY, String(limit));
    setBusy(true);
    try {
      const started = await jobsApi.revise(job.job_id, { prompt: prompt.trim(), name: name.trim(), credits: limit });
      onClose();
      void useStudio.getState().openJob(started);
    } catch { // 请求层提示过了
      setBusy(false);
    }
  };
  return (
    <Modal
      open centered width={600} title={job ? `让 AI 接着改“${job.name}”` : '让 AI 接着改'} onCancel={onClose} okText="开始改" cancelText="取消"
      confirmLoading={busy} onOk={() => void send()} okButtonProps={{ disabled: !ready || !prompt.trim() }} className="l2d-dialog"
    >
      {!job ? (failed ? <p className="l2d-alert">没有取到制作记录，请稍后再试。</p> : <Spin />) : (
        <>
          <p className="l2d-muted">做这个角色的对话会接着改它上次交的那一版，改完另存成新工程，原来的工程不动。你在编辑器里做的改动不会带过去。改完照样会放大挑毛病，再交回去改。</p>
          {agy && <p className="l2d-alert">agy 做的角色暂时不能接着改。</p>}
          {!online && <p className="l2d-alert">制作服务没有在线，请稍后再试。</p>}
          {job.status !== 'done' && <p className="l2d-alert">这个任务现在不是“做好了”的状态，等它做完再改。</p>}
          <label className="l2d-create-field">
            <span>要改什么</span>
            <Input.TextArea value={prompt} maxLength={4000} showCount autoSize={{ minRows: 6, maxRows: 14 }} placeholder="写清楚哪里不满意、要改成什么样，最好带上第几秒和画面上的位置" onChange={event => setPrompt(event.target.value)} />
          </label>
          <div className="l2d-revise-presets"><span>常用：</span><Button size="small" onClick={() => setPrompt(WIDER_RANGE_PROMPT)}>放宽骨骼幅度</Button></div>
          <label className="l2d-create-field"><span>新工程的名字</span><Input value={name} maxLength={80} onChange={event => setName(event.target.value)} /></label>
          <fieldset className="l2d-credit">
            <legend>额度用完以后</legend>
            <label><input type="radio" name="revise-spend" checked={spend} onChange={() => setSpend(true)} /><span>用余额接着做，这次最多再花</span><InputNumber size="small" min={50} max={3000} step={50} value={credits} disabled={!spend} aria-label="余额上限" onChange={value => { if (value) setCredits(value); }} /><span>点</span></label>
            <label><input type="radio" name="revise-spend" checked={!spend} onChange={() => setSpend(false)} /><span>等额度恢复了再接着做，不花余额</span></label>
            <small>{quotaText(job.worker?.abilities.quota)}</small>
          </fieldset>
        </>
      )}
    </Modal>
  );
}
