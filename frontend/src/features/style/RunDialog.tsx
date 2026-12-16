import { useMemo, useState } from 'react';
import { App, Modal, Radio, Segmented } from 'antd';
import { styleApi } from './api';
import { durationText, estimateSeconds, scopeTargets } from './logic';
import { useStyle, type RunScope } from './store';

/** 开跑前确认：转哪些、每张出几张、要调用多少次、大概多久。 */
export default function RunDialog({ scope: initial, onClose }: { scope: RunScope; onClose: () => void }) {
  const { message } = App.useApp();
  const project = useStyle(state => state.project)!;
  const selected = useStyle(state => state.selected);
  const [scope, setScope] = useState<RunScope>(initial);
  const [count, setCount] = useState(project.settings.count);
  const [busy, setBusy] = useState(false);

  const options = useMemo(() => ([
    { scope: 'missing' as const, label: '还没转过的', targets: scopeTargets(project.targets, 'missing') },
    { scope: 'failed' as const, label: '只失败过、还没有结果的', targets: scopeTargets(project.targets, 'failed') },
    { scope: 'selected' as const, label: '选中的（每张再出几张）', targets: scopeTargets(project.targets, 'selected', selected) },
  ]), [project.targets, selected]);
  const chosen = options.find(item => item.scope === scope)!;
  const groups = new Map(project.groups.map(group => [group.id, group]));
  const unready = chosen.targets.filter(target => !groups.get(target.group_id ?? '')?.usable);
  const calls = chosen.targets.length * count;
  const ahead = project.queue.ahead ?? 0;

  const run = async () => {
    setBusy(true);
    try {
      const result = await styleApi.run(project.project_id, {
        target_ids: scope === 'missing' ? undefined : chosen.targets.map(target => target.target_id), count,
      });
      useStyle.getState().adopt(result);
      if (scope === 'selected') useStyle.getState().setSelected([]);
      message.success(`排进队列了：${result.queued} 张`);
      onClose();
    } catch {
      setBusy(false);
    }
  };

  return (
    <Modal open title="开始转换" onCancel={onClose} onOk={() => void run()} okText={`转 ${calls} 张`} cancelText="取消"
      okButtonProps={{ disabled: !calls || unready.length > 0, loading: busy }} rootClassName="stx-dialog" width={520}>
      <div className="stx-run">
        <Radio.Group value={scope} onChange={event => setScope(event.target.value)} className="stx-run-scope">
          {options.map(item => (
            <Radio key={item.scope} value={item.scope} disabled={!item.targets.length}>{item.label}<small>{item.targets.length} 张</small></Radio>
          ))}
        </Radio.Group>
        <div className="stx-run-count">
          <span>每张出</span>
          <Segmented value={count} onChange={value => setCount(Number(value))} options={[1, 2, 3, 4].map(value => ({ value, label: `${value} 张` }))} />
          <span className="stx-muted">多出几张好挑，但要多等、多用额度</span>
        </div>
        {unready.length > 0 && (
          <p className="stx-warn">{unready.slice(0, 3).map(target => target.name).join('、')}{unready.length > 3 ? ` 等 ${unready.length} 张` : ''}的参考组里还没有可用的样例，先在左边放样例或换组。</p>
        )}
        <dl className="stx-run-facts">
          <div><dt>调用 GPT Image</dt><dd>{calls} 次</dd></div>
          <div><dt>预计</dt><dd>{calls ? durationText(estimateSeconds(calls, project.queue, ahead)) : '—'}</dd></div>
          <div><dt>同时转</dt><dd>{project.queue.parallel} 张{ahead ? `，前面还排着别人的 ${ahead} 张` : ''}</dd></div>
        </dl>
        <p className="stx-muted">图片会发给 OpenAI 的 GPT Image 处理，用的是 ai-draw 的 Codex 订阅额度。关掉网页也会接着转，转完会提醒。</p>
      </div>
    </Modal>
  );
}
