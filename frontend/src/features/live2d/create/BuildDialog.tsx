import { useState } from 'react';
import { InputNumber, Modal, Segmented } from 'antd';
import { useJobs } from './jobStore';
import { EFFORTS, quotaText, type Effort, type JobDetail } from './plan';

const CREDITS_KEY = 'live2d-credits', DEFAULT_CREDITS = 500;
const remembered = (): number => {
  const value = Number(localStorage.getItem(CREDITS_KEY) ?? DEFAULT_CREDITS);
  return Number.isFinite(value) ? Math.min(3000, Math.max(0, Math.round(value))) : DEFAULT_CREDITS;
};

/** 开始制作前确认：谁来做、做多细、额度用完怎么办。 */
export default function BuildDialog({ job, bad, onClose }: { job: JobDetail; bad: number; onClose: () => void }) {
  const abilities = useJobs(state => state.worker?.abilities), quota = abilities?.quota;
  const [agent, setAgent] = useState<'astra' | 'agy'>(abilities?.astra === false ? 'agy' : 'astra'), [effort, setEffort] = useState<Effort>('max'), [spend, setSpend] = useState(() => remembered() > 0), [credits, setCredits] = useState(() => remembered() || DEFAULT_CREDITS), [busy, setBusy] = useState(false);
  const run = async () => {
    const limit = agent === 'astra' && spend ? credits : 0;
    if (agent === 'astra') localStorage.setItem(CREDITS_KEY, String(limit));
    setBusy(true);
    const ok = await useJobs.getState().start({ stage: 'build', options: { ...job.options, agent, effort, credits: limit } });
    setBusy(false);
    if (ok) onClose();
  };
  return (
    <Modal open centered width={520} title={`开始制作“${job.name}”`} onCancel={onClose} okText="开始制作" cancelText="再看看" confirmLoading={busy} onOk={() => void run()} okButtonProps={{ disabled: agent === 'astra' ? abilities?.astra === false : !abilities?.agy }} className="l2d-dialog">
      {bad > 0 && <p className="l2d-alert">还有 {bad} 张没过检查。可以直接做，AI 会尽量用原图补；重画过的效果更好。</p>}
      <div className="l2d-choices" role="radiogroup" aria-label="由谁制作">
        <button type="button" role="radio" aria-checked={agent === 'astra'} onClick={() => setAgent('astra')}><strong>Astra（推荐）</strong><small>剪件和动作都验证过</small></button>
        <button type="button" role="radio" aria-checked={agent === 'agy'} disabled={!abilities?.agy} onClick={() => setAgent('agy')}><strong>agy（实验）</strong><small>不花 Codex 额度，约 45 分钟；动起来线条比 Astra 碎</small></button>
      </div>
      {agent === 'astra' && (
        <fieldset className="l2d-credit">
          <legend>思考强度</legend>
          <Segmented block options={EFFORTS.map(item => item.id)} value={effort} onChange={setEffort} aria-label="思考强度" />
          <small>{EFFORTS.find(item => item.id === effort)!.hint}</small>
        </fieldset>
      )}
      {agent === 'astra' && (
        <fieldset className="l2d-credit">
          <legend>额度用完以后</legend>
          <label><input type="radio" name="spend" checked={spend} onChange={() => setSpend(true)} /><span>用余额接着做，最多花</span><InputNumber size="small" min={50} max={3000} step={50} value={credits} disabled={!spend} aria-label="余额上限" onChange={value => { if (value) setCredits(value); }} /><span>点</span></label>
          <label><input type="radio" name="spend" checked={!spend} onChange={() => setSpend(false)} /><span>等额度恢复了再接着做，不花余额</span></label>
          <small>{quotaText(quota)}</small>
        </fieldset>
      )}
      <p className="l2d-muted">可以关掉页面，做好了会提醒你。中途停下不会丢掉图层。</p>
    </Modal>
  );
}
