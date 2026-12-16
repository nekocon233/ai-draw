import { useMemo, useState } from 'react';
import { Button, Checkbox, Modal, Progress } from 'antd';
import { saveBlob } from '../live2d/download';
import { textBytes, zipStore, type ZipEntry } from '../live2d/zip';
import { exportPlan, reportCsv } from './logic';
import { useStyle } from './store';

/** 在浏览器里打包：每张用手修版、人工选的或自动挑的，文件名和文件夹跟上传时一样。 */
export default function ExportDialog({ onClose }: { onClose: () => void }) {
  const project = useStyle(state => state.project)!;
  const [originals, setOriginals] = useState(false);
  const [report, setReport] = useState(true);
  const [progress, setProgress] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const plan = useMemo(() => exportPlan(project.targets, originals), [project.targets, originals]);

  const build = async () => {
    setError(null);
    setProgress(0);
    try {
      const entries: ZipEntry[] = [];
      for (const [index, entry] of plan.entries.entries()) {
        const response = await fetch(project.base_url + entry.file);
        if (!response.ok) throw new Error(`${entry.name} 下载失败（${response.status}）`);
        entries.push({ name: entry.name, data: new Uint8Array(await response.arrayBuffer()) });
        setProgress(Math.round((index + 1) / plan.entries.length * 100));
      }
      if (report) entries.push({ name: 'report.csv', data: textBytes(reportCsv(project.targets, project.groups, originals)) });
      saveBlob(new Blob([zipStore(entries)], { type: 'application/zip' }), `${project.name}-风格迁移.zip`);
      onClose();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '打包失败');
      setProgress(null);
    }
  };

  const { counts } = plan;
  return (
    <Modal open title="导出" onCancel={onClose} rootClassName="stx-dialog" width={480} maskClosable={progress === null}
      footer={[
        <Button key="cancel" onClick={onClose} disabled={progress !== null}>取消</Button>,
        <Button key="ok" type="primary" loading={progress !== null} disabled={!plan.entries.length} onClick={() => void build()}>导出 ZIP</Button>,
      ]}>
      <div className="stx-export">
        <p>每张导出和原来同名、同尺寸的 PNG，文件夹结构不变。用哪张：手修版 &gt; 人工选的 &gt; 自动挑的。</p>
        <ul className="stx-export-counts">
          <li><strong>{counts.manual}</strong>张手修版</li>
          <li><strong>{counts.picked}</strong>张人工选的</li>
          <li><strong>{counts.auto}</strong>张自动挑的</li>
          <li><strong>{plan.missing.length + counts.original}</strong>张还没有结果</li>
        </ul>
        <Checkbox checked={originals} onChange={event => setOriginals(event.target.checked)}>没有结果的放原图</Checkbox>
        <Checkbox checked={report} onChange={event => setReport(event.target.checked)}>附上 report.csv（每张用的哪张、各项指标和问题）</Checkbox>
        {plan.missing.length > 0 && !originals && <p className="stx-muted">没有结果的 {plan.missing.length} 张不会放进包里，report.csv 里会列出来。</p>}
        {progress !== null && <Progress percent={progress} size="small" strokeColor="var(--stx-accent)" />}
        {error && <p className="stx-warn" role="alert">{error}</p>}
      </div>
    </Modal>
  );
}
