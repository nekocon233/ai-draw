import { useState } from 'react';
import { Input, InputNumber, Modal, Segmented } from 'antd';
import { useJobs } from './jobStore';
import { jobsApi } from './jobsApi';
import { currentDocument } from '../store';
import { ACTION_PRESETS, CREDITS_KEY, DEFAULT_CREDITS, SIDE_ACTION_PRESETS, quotaText, rememberedCredits, type Effort } from './plan';

const EFFORT_HINTS: Record<Effort, string> = {
  max: '推荐。此前制作战斗动作每段约 30～35 分钟，实际用时取决于动作和修改次数。',
  xhigh: '比 max 少一些思考时间，用量取决于修改次数。',
  high: '思考时间较短，动作的细节可能少一些。',
};

/** 让 AI 给这个角色做一个新动作：选常用的或自己写，先写分镜给你看。 */
export default function NewActionDialog({ projectId, onClose }: { projectId: string; onClose: () => void }) {
  const worker = useJobs(state => state.worker), quota = worker?.abilities.quota;
  // 横版游戏的侧面角色（character.facing）换成走、跑、跳这一套
  const [presets] = useState(() => currentDocument()?.character.facing ? SIDE_ACTION_PRESETS : ACTION_PRESETS);
  const [preset, setPreset] = useState<string | null>(presets[0].label), [wish, setWish] = useState(presets[0].wish), [name, setName] = useState(presets[0].label);
  const [effort, setEffort] = useState<Effort>('max'), [spend, setSpend] = useState(() => rememberedCredits() > 0), [credits, setCredits] = useState(() => rememberedCredits() || DEFAULT_CREDITS);
  const [busy, setBusy] = useState(false);
  const pick = (label: string) => {
    const found = presets.find(item => item.label === label)!;
    setPreset(label);
    setWish(found.wish);
    setName(label);
  };
  const start = async () => {
    if (!wish.trim()) return;
    const limit = spend ? credits : 0;
    localStorage.setItem(CREDITS_KEY, String(limit));
    setBusy(true);
    try {
      const job = await jobsApi.createAction(projectId, { wish: wish.trim(), name: name.trim(), options: { agent: 'astra', effort, credits: limit } });
      useJobs.getState().receive(job);
      useJobs.getState().viewAction(job.job_id);
      onClose();
    } catch { /* 请求层提示过了 */ } finally {
      setBusy(false);
    }
  };
  return (
    <Modal open centered width={560} title="让 AI 做新动作" onCancel={onClose} okText="先写分镜" cancelText="取消" confirmLoading={busy} onOk={() => void start()} okButtonProps={{ disabled: !wish.trim() }} className="l2d-dialog">
      <p className="l2d-muted">AI 先看原图写分镜（1～3 分钟），你看过、改过以后，需要的话先画姿势图，再用现有的部件和骨架排出这个动作，做好后加进这个工程。已有的部件和动作不会被改。</p>
      <div className="l2d-action-presets" role="radiogroup" aria-label="常用的动作">
        {presets.map(item => <button key={item.label} type="button" role="radio" aria-checked={preset === item.label} onClick={() => pick(item.label)}>{item.label}</button>)}
      </div>
      <label className="l2d-field-block"><span>想要什么样的动作</span>
        <Input.TextArea value={wish} maxLength={600} autoSize={{ minRows: 3, maxRows: 8 }} onChange={event => { setWish(event.target.value); setPreset(null); }} aria-label="想要什么样的动作" />
      </label>
      <label className="l2d-field-block"><span>动作名（不写就由分镜定）</span><Input value={name} maxLength={40} onChange={event => setName(event.target.value)} aria-label="动作名" /></label>
      <fieldset className="l2d-credit">
        <legend>思考强度</legend>
        <Segmented block options={(['max', 'xhigh', 'high'] as Effort[])} value={effort} onChange={setEffort} aria-label="思考强度" />
        <small>{EFFORT_HINTS[effort]}</small>
      </fieldset>
      <fieldset className="l2d-credit">
        <legend>额度用完以后</legend>
        <label><input type="radio" name="action-spend" checked={spend} onChange={() => setSpend(true)} /><span>用余额接着做，最多花</span><InputNumber size="small" min={50} max={3000} step={50} value={credits} disabled={!spend} aria-label="余额上限" onChange={value => { if (value) setCredits(value); }} /><span>点</span></label>
        <label><input type="radio" name="action-spend" checked={!spend} onChange={() => setSpend(false)} /><span>等额度恢复了再接着做，不花余额</span></label>
        <small>{quotaText(quota)}{worker?.online ? '' : '。制作服务现在不在线，分镜照样能写，开始制作要等它上线'}</small>
      </fieldset>
    </Modal>
  );
}
