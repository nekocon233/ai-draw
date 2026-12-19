import { useMemo, useState } from 'react';
import { Checkbox, Input, InputNumber, Modal, Select, Switch } from 'antd';
import { ACTION_ID, addAction, freeActionId, setActionId, setTravel, updateAction } from './edits';
import { MeshPlayer } from './engine';
import { currentDocument, useStudio } from './store';
import { durationOf, retime } from './timeline';
import type { Action } from './types';

const RATES = [12, 24, 30, 60].map(value => ({ value, label: `${value} 帧/秒` }));
const MAX_SECONDS = 150;

/** 新建空动作，或改当前动作的名称、编号、时长、帧率和循环。action 为空时是新建。 */
export default function ActionDialog({ action, onClose }: { action: Action | null; onClose: () => void }) {
  const document = currentDocument();
  const start = useMemo(() => action
    ? { label: action.label, id: action.id, seconds: Number(durationOf(action).toFixed(2)), fps: action.fps, loop: action.loop !== false }
    : { label: '新动作', id: document ? freeActionId(document, 'action') : 'action', seconds: 1.5, fps: 24, loop: false }, [action, document]);
  const [label, setLabel] = useState(start.label), [id, setId] = useState(start.id);
  const [seconds, setSeconds] = useState<number | null>(start.seconds), [fps, setFps] = useState(start.fps), [loop, setLoop] = useState(start.loop);
  const [stretch, setStretch] = useState(true);
  const [travel, setDistance] = useState<number | null>(action?.travel ?? null);
  if (!document) return null;
  const side = Boolean(document.character.facing);
  const taken = document.actions.some(item => item.id === id && item.id !== action?.id);
  const problem = !label.trim() ? '写一个名称'
    : !ACTION_ID.test(id) ? '编号只能用英文字母、数字、下划线和短横线，最长 60 个'
      : taken ? '这个编号已经有动作在用了'
        : !seconds || seconds <= 0 || seconds * fps > 3600 || seconds > MAX_SECONDS ? `时长要在 0～${MAX_SECONDS} 秒之间，总帧数不超过 3600` : null;
  const resized = action !== null && seconds !== null && Math.abs(seconds - durationOf(action)) > 1e-6;

  const save = () => {
    if (problem || seconds === null) return;
    const { edit } = useStudio.getState();
    if (!action) {
      edit(`新建动作“${label.trim()}”`, current => addAction(current, { id, label, fps, frames: seconds * fps, loop, travel: travel ?? undefined }));
    } else {
      edit(`动作设置：${label.trim()}`, current => {
        const timed = updateAction(current, action.id, item => {
          const named = item.label === label.trim() ? item : { ...item, label: label.trim().slice(0, 40) };
          const next = retime(named, { seconds, fps, loop, stretch }, frame => MeshPlayer.evaluate(item, frame));
          return side ? setTravel(next, travel) : next;
        });
        return setActionId(timed, action.id, id);
      });
    }
    onClose();
  };

  return (
    <Modal open centered width={440} title={action ? '动作设置' : '新建空动作'} onCancel={onClose} okText={action ? '保存' : '新建'} cancelText="取消" onOk={save} okButtonProps={{ disabled: Boolean(problem) }} className="l2d-dialog">
      <div className="l2d-action-form">
        <label><span>名称</span><Input size="small" autoFocus value={label} maxLength={40} onChange={event => setLabel(event.target.value)} onPressEnter={save} aria-label="动作名称" /></label>
        <label><span>编号（游戏里 play 用）</span><Input size="small" value={id} maxLength={60} onChange={event => setId(event.target.value.trim())} onPressEnter={save} aria-label="动作编号" /></label>
        <label><span>时长（秒）</span><InputNumber size="small" value={seconds} min={0.05} max={MAX_SECONDS} step={0.1} onChange={setSeconds} onPressEnter={save} aria-label="时长（秒）" /></label>
        <label><span>帧率</span><Select size="small" value={fps} onChange={setFps} options={RATES} aria-label="帧率" /></label>
        <label className="l2d-action-loop"><Switch size="small" checked={loop} onChange={setLoop} aria-label="循环" /><span>{loop ? '循环播放（待机、走路）' : '只播一遍，停在最后（攻击、受击）'}</span></label>
        {side && loop && <label><span>每圈前进（原图像素）</span><InputNumber size="small" value={travel} placeholder="原地" min={0} max={20000} step={1} onChange={setDistance} onPressEnter={save} aria-label="每圈前进（原图像素）" /></label>}
      </div>
      {side && loop && <p className="l2d-muted">{travel && seconds && seconds > 0
        ? `游戏中原尺寸速度约为 ${Math.round(travel * fps / Math.max(1, Math.round(seconds * fps)))} 像素/秒。预览时角色留在原地。`
        : '走、跑填写完整两步的前进距离。待机留空。'}</p>}
      {side && !loop && !!action?.travel && <p className="l2d-alert">关闭循环会清除每圈的前进距离。</p>}
      {resized && <Checkbox checked={stretch} onChange={event => setStretch(event.target.checked)}>关键帧跟着拉伸（整段变快或变慢）</Checkbox>}
      {resized && !stretch && <p className="l2d-muted">关键帧留在原来的时刻：加长时末尾多出一段，剪短时剪掉后面。</p>}
      {action && id !== action.id && !problem && <p className="l2d-alert">游戏里用 play("{action.id}") 的地方要跟着改成 "{id}"。</p>}
      {!action && <p className="l2d-muted">新动作从原图的样子开始：拖滑块调姿势，在想要的时刻加关键帧。</p>}
      {problem && <p className="l2d-alert" role="alert">{problem}</p>}
    </Modal>
  );
}
