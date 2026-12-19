import { useMemo, useState } from 'react';
import { Button, InputNumber, Modal } from 'antd';
import { decimalsOf, fixed, rangeProblem, stepOf, usedRange, type FieldModel } from './document';
import { setControlRange } from './edits';
import { MeshPlayer } from './engine';
import { currentDocument, useStudio } from './store';

/** 改一个滑块的范围。verified 是工程最初版本里的范围，也就是制作时验收过的；超出时提醒推到头可能露底。 */
export default function RangeDialog({ field, verified, onClose }: { field: FieldModel; verified?: [number, number]; onClose: () => void }) {
  const [min, setMin] = useState<number | null>(field.min), [max, setMax] = useState<number | null>(field.max);
  const used = useMemo(() => {
    const document = currentDocument();
    return document ? usedRange(document.actions, field.channel, field.index, (action, frame) => MeshPlayer.evaluate(action, frame)) : null;
  }, [field]);
  const digits = decimalsOf(field), unit = field.unit && field.unit !== '比例' ? ` ${field.unit}` : '', suffix = unit ? `（${unit.trim()}）` : '';
  const span = (low: number, high: number) => `${fixed(low, digits)}～${fixed(high, digits)}${unit}`;
  const problem = rangeProblem(min ?? NaN, max ?? NaN, field, used);
  const wide = !problem && verified !== undefined && (min! < verified[0] - 1e-9 || max! > verified[1] + 1e-9);
  const save = () => {
    if (problem) return;
    useStudio.getState().edit(`改滑块范围：${field.title}`, document => setControlRange(document, field.channel, field.index, min!, max!));
    onClose();
  };
  return (
    <Modal open centered width={420} title={`滑块范围：${field.title}`} onCancel={onClose} okText="保存" cancelText="取消" onOk={save} okButtonProps={{ disabled: Boolean(problem) }} className="l2d-dialog">
      <div className="l2d-range-edit">
        <label><span>最小{suffix}</span><InputNumber size="small" value={min} step={stepOf(field)} onChange={setMin} onPressEnter={save} aria-label="最小值" /></label>
        <label><span>最大{suffix}</span><InputNumber size="small" value={max} step={stepOf(field)} onChange={setMax} onPressEnter={save} aria-label="最大值" /></label>
      </div>
      {verified && (
        <p className="l2d-muted">
          制作时验过：{span(...verified)}
          {(min !== verified[0] || max !== verified[1]) && <Button type="link" size="small" className="l2d-range-restore" onClick={() => { setMin(verified[0]); setMax(verified[1]); }}>恢复成这个</Button>}
        </p>
      )}
      {used && <p className="l2d-muted">动作里用到：{span(...used)}</p>}
      {problem
        ? <p className="l2d-alert" role="alert">{problem}</p>
        : wide && <p className="l2d-alert">超出了制作时验过的范围，推到头可能露底、断线。拖到那里时先放大看看。</p>}
    </Modal>
  );
}
