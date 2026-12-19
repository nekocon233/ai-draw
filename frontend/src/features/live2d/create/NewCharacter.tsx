import { useEffect, useState } from 'react';
import { Button, Checkbox, Input } from 'antd';
import { useStudio } from '../store';
import type { Draft } from './jobStore';
import { jobsApi } from './jobsApi';

const NEEDS = ['只有一个角色，从头到脚都在画面里', '正面或四分之三侧面，手脚没有完全叠在一起；横版游戏用的正侧面也可以', '背景干净；不是白底会自动抠掉'];
const IDEAS = ['听见动静，抬头看一眼', '打个哈欠，揉揉眼睛', '被风吹了一下，扶住帽子', '得意地笑一下'];

export default function NewCharacter({ draft }: { draft: Draft }) {
  const [wish, setWish] = useState(''), [side, setSide] = useState(false), [busy, setBusy] = useState(false), [failure, setFailure] = useState<string | null>(null);
  useEffect(() => () => { if (draft.file) URL.revokeObjectURL(draft.preview); }, [draft]);
  const begin = async () => {
    setBusy(true); setFailure(null);
    try {
      const job = await jobsApi.create({ file: draft.file, url: draft.url, messageId: draft.messageId, wish: wish.trim(), view: side ? 'side' : 'front' });
      useStudio.getState().openJob(job);
    } catch (error) {
      setFailure(error instanceof Error ? error.message.split('\n')[0] : '没有开始');
      setBusy(false);
    }
  };
  return (
    <div className="l2d-create is-new">
      <div className="l2d-new-picture"><img src={draft.preview} alt="角色原图" /></div>
      <div className="l2d-create-main">
        <div className="l2d-create-scroll">
          <h1>做成会动的角色</h1>
          <p className="l2d-lead">AI 先看图，列出要拆的部位和待机动作给你核对。确认之后才开始拆层和制作。</p>
          <ul className="l2d-needs">{NEEDS.map(text => <li key={text}>{text}</li>)}</ul>
          <label className="l2d-create-field">
            <span>想让它做什么动作（可以不填）</span>
            <Input.TextArea value={wish} maxLength={600} autoSize={{ minRows: 3, maxRows: 8 }} placeholder="不填就由 AI 按角色的性格安排一段 10 秒左右的待机" onChange={event => setWish(event.target.value)} />
          </label>
          <div className="l2d-ideas" aria-label="动作示例">{IDEAS.map(text => <button key={text} type="button" onClick={() => setWish(text)}>{text}</button>)}</div>
          <Checkbox className="l2d-side-choice" checked={side} onChange={event => setSide(event.target.checked)}>
            <strong>横版游戏用的正侧面角色（朝右）</strong>
            <small>四肢按近侧、远侧分开拆，腿做成能走能跑的骨架；做好以后在动作菜单里让 AI 加走、跑、跳</small>
          </Checkbox>
          {failure && <p className="l2d-alert" role="alert">{failure}</p>}
        </div>
        <footer className="l2d-create-foot">
          <span>列清单约 2 分钟</span>
          <Button onClick={() => useStudio.getState().showProjects()}>取消</Button>
          <Button type="primary" loading={busy} onClick={() => void begin()}>看图列清单</Button>
        </footer>
      </div>
    </div>
  );
}
