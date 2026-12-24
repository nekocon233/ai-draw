import { useState } from 'react';
import { Input, Modal } from 'antd';
import { CloseOutlined, PlusOutlined } from '@ant-design/icons';
import Tooltip from './StudioTooltip';
import { freeExpressionId, removeExpression, saveExpression } from './edits';
import { useStudio } from './store';
import type { Character, Values } from './types';

const ID = /^[A-Za-z][A-Za-z0-9_]{0,39}$/;

/** 存表情：名字给人看，编号给游戏用（setExpression("编号")）。同编号会覆盖。 */
function SaveDialog({ character, values, onClose }: { character: Character; values: Values; onClose: () => void }) {
  const [label, setLabel] = useState(''), [id, setId] = useState(() => freeExpressionId(character));
  const taken = character.expressions?.[id];
  const problem = !label.trim() ? '请填名字' : !ID.test(id) ? '编号用字母开头，只能有字母、数字和下划线' : null;
  const save = () => {
    if (problem) return;
    useStudio.getState().edit(`存表情：${label.trim()}`, document => saveExpression(document, id, label, values));
    onClose();
  };
  return (
    <Modal open centered width={420} title="存成表情" onCancel={onClose} okText={taken ? '覆盖' : '保存'} cancelText="取消" onOk={save} okButtonProps={{ disabled: Boolean(problem) }} className="l2d-dialog">
      <p className="l2d-muted">存的是现在调过的 {Object.keys(values).length} 个滑块：{Object.keys(values).map(channel => character.controls[channel]?.label ?? channel).join('、')}。游戏里套上这个表情时，只盖过这几个通道，其余照动作播。</p>
      <label className="l2d-create-field"><span>名字</span><Input autoFocus value={label} maxLength={30} placeholder="例如：微笑" onChange={event => setLabel(event.target.value)} onPressEnter={save} aria-label="表情名字" /></label>
      <label className="l2d-create-field"><span>编号（游戏里用）</span><Input value={id} maxLength={40} onChange={event => setId(event.target.value.trim())} onPressEnter={save} aria-label="表情编号" /></label>
      {problem ? <p className="l2d-alert" role="alert">{problem}</p> : taken && <p className="l2d-alert">已经有一个编号是 {id} 的表情（{taken.label}），保存会覆盖它。</p>}
    </Modal>
  );
}

/** 参数面板顶上的表情：点一个先套上看看（和拖滑块一样是临时的），把调过的滑块存成表情，或删掉。 */
export default function ExpressionBar({ character }: { character: Character }) {
  const overrides = useStudio(state => state.overrides), [saving, setSaving] = useState(false);
  const presets = Object.entries(character.expressions ?? {}), held = Object.keys(overrides).length;
  const apply = (values: Values) => {
    const { clearOverrides, setOverride } = useStudio.getState();
    clearOverrides();
    for (const [channel, value] of Object.entries(values)) if (character.controls[channel]) setOverride(channel, value);
  };
  return (
    <div className="l2d-expressions" aria-label="表情">
      <span className="l2d-expressions-title">表情</span>
      {presets.map(([id, preset]) => (
        <span key={id} className="l2d-chip">
          <Tooltip title={`${preset.label}（${id}）：点一下套上看看`} mouseEnterDelay={.4}>
            <button type="button" onClick={() => apply(preset.values)}>{preset.label}</button>
          </Tooltip>
          <button type="button" className="l2d-chip-remove" aria-label={`删除表情“${preset.label}”`} onClick={() => useStudio.getState().edit(`删除表情：${preset.label}`, document => removeExpression(document, id))}><CloseOutlined aria-hidden="true" /></button>
        </span>
      ))}
      <Tooltip title={held ? '把调过的滑块存成一个表情，游戏里用 setExpression 套上' : '先拖几个滑块摆出表情，再存'} mouseEnterDelay={.3}>
        <button type="button" className="l2d-link" disabled={!held} onClick={() => setSaving(true)}><PlusOutlined aria-hidden="true" /> 存成表情</button>
      </Tooltip>
      {saving && <SaveDialog character={character} values={overrides} onClose={() => setSaving(false)} />}
    </div>
  );
}
