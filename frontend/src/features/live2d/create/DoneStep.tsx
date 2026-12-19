import { useState } from 'react';
import { Button, Image } from 'antd';
import { CheckCircleFilled, CloseCircleFilled, EyeFilled } from '@ant-design/icons';
import { useStudio } from '../store';
import { agyName, type Fact, type JobDetail } from './plan';
import ReviseDialog from './ReviseDialog';

const ICON: Record<Fact['level'], React.ReactNode> = { ok: <CheckCircleFilled aria-label="通过" />, look: <EyeFilled aria-label="看一下" />, bad: <CloseCircleFilled aria-label="不合格" /> };
const PICTURES: [string, string, string][] = [
  ['flaws', '还没改好的地方', '左边是成品，右边是原图同一处；姿势类的右边是前后八格'],
  ['compare', '和原图对比', '左边原图，中间是拼回去的样子，右边越亮差得越多'],
  ['spots', '自动查出来的位置', '上面是成品，下面是原图同一处'],
  ['lines', '描线', '红色是没有墨线的边。毛发叠在一起的地方红是正常的，衣服和道具不该有'],
  ['face', '脸部动作', '全程 24 格'],
  ['sheet', '全身动作', '全程 24 格'],
  ['turn', '极限姿势', '每个滑块推到两头，露出品红就是漏缝'],
];

/** 做好了：自动检查的结果，和去编辑的入口。 */
export default function DoneStep({ job }: { job: JobDetail }) {
  const report = job.report ?? {}, facts = report.facts ?? [], shots = report.images ?? {};
  const [revising, setRevising] = useState(false), revisable = job.kind === 'create' && job.options.agent !== 'agy' && Boolean(job.project_id);
  return (
    <div className="l2d-create-main">
      <div className="l2d-create-scroll">
        <div className="l2d-done">
          <div className="l2d-run-preview">{job.layers?.preview && <img src={job.base_url + job.layers.preview} alt="做好的角色" />}</div>
          <div>
            <h1>“{job.name}”做好了</h1>
            <p className="l2d-lead">{report.parts ?? 0} 个部件，{report.chains ?? 0} 条弹簧，{Math.round(report.seconds ?? 0)} 秒循环；用了 {report.minutes ?? 0} 分钟{report.stalled ? `（另外断线等了 ${report.stalled} 分钟）` : ''}{report.week ? `、每周额度的 ${report.week}%` : ''}{report.credits ? `、${Math.round(report.credits)} 点余额` : ''}{report.agent ? `，由 ${report.agent === 'agy' ? agyName(report.model) : `Astra ${report.effort ?? 'max'}`} 制作` : ''}。</p>
            {report.cut_short && <p className="l2d-alert">AI 没有做完就停了，这是它最近一次完整的版本：{report.cut_short}</p>}
            <ul className="l2d-facts">{facts.map(fact => <li key={fact.id} className={`is-${fact.level}`}>{ICON[fact.level]}<span>{fact.label}</span><strong>{fact.value}</strong>{fact.hint && <small>{fact.hint}</small>}</li>)}</ul>
          </div>
        </div>
        {report.flaws?.length ? <div className="l2d-notes"><strong>放大看，还有这些地方没改好</strong><ul>{report.flaws.map(text => <li key={text}>{text}</li>)}</ul></div> : null}
        <section className="l2d-plan-section"><header><h2>检查图</h2></header>
          <ul className="l2d-shots">{PICTURES.filter(([key]) => shots[key]).map(([key, title, hint]) => <li key={key}><Image src={job.base_url + shots[key]} alt={title} loading="lazy" preview={{ mask: '放大看' }} /><strong>{title}</strong><small>{hint}</small></li>)}</ul>
        </section>
        {report.summary && <details className="l2d-plan-section l2d-briefing"><summary>AI 的制作说明</summary><pre>{report.summary}</pre></details>}
      </div>
      <footer className="l2d-create-foot">
        <span>哪里不满意，可以在编辑器里改，也可以让做它的 AI 接着改</span>
        {revisable && <Button onClick={() => setRevising(true)}>让 AI 接着改</Button>}
        <Button type="primary" disabled={!job.project_id} onClick={() => useStudio.getState().openStudio(job.project_id)}>打开编辑</Button>
      </footer>
      {revising && <ReviseDialog jobId={job.job_id} onClose={() => setRevising(false)} />}
    </div>
  );
}
