import { useState } from 'react';
import { Button, Input, Modal } from 'antd';
import { changeKeys } from './actions';
import { addEvent, removeEvent, updateEvent } from './timeline';

/** 常用的事件名：游戏里按名字处理，命中、脚步、音效、震屏。 */
const PRESETS = [['hit', '命中'], ['step', '脚步'], ['sound', '音效'], ['shake', '震屏']] as const;

/** 加一个动作事件，或改名、删除已有的。index 为空时是在 frame 处新加。 */
export default function EventDialog({ frame, fps, index, name, onClose }: { frame: number; fps: number; index?: number; name?: string; onClose: () => void }) {
  const [text, setText] = useState(name ?? 'hit');
  const clean = text.trim().slice(0, 40);
  const save = () => {
    if (!clean) return;
    if (index === undefined) changeKeys(`加事件“${clean}”`, action => addEvent(action, frame, clean));
    else if (clean !== name) changeKeys(`事件改名“${clean}”`, action => updateEvent(action, index, { name: clean }));
    onClose();
  };
  const remove = () => {
    if (index !== undefined) changeKeys(`删除事件“${name}”`, action => removeEvent(action, index));
    onClose();
  };
  return (
    <Modal
      open centered width={400} title={index === undefined ? `在 ${(frame / fps).toFixed(2)} 秒加事件` : `事件：${name}`} onCancel={onClose} onOk={save} okText="保存" cancelText="取消"
      okButtonProps={{ disabled: !clean }} className="l2d-dialog"
      footer={(_, { OkBtn, CancelBtn }) => <>{index !== undefined && <Button danger className="l2d-dialog-left" onClick={remove}>删除这个事件</Button>}<CancelBtn /><OkBtn /></>}
    >
      <p className="l2d-muted">游戏播到这一帧时发出 event，名字就是这里写的，例如攻击的命中帧写 hit，在那一刻扣血、出特效。</p>
      <Input autoFocus value={text} maxLength={40} onChange={event => setText(event.target.value)} onPressEnter={save} aria-label="事件名" />
      <div className="l2d-event-presets">
        {PRESETS.map(([value, label]) => <Button key={value} size="small" type={clean === value ? 'primary' : 'default'} onClick={() => setText(value)}>{value}（{label}）</Button>)}
      </div>
    </Modal>
  );
}
