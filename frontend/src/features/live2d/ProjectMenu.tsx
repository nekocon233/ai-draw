import { useRef, useState } from 'react';
import { App, Dropdown } from 'antd';
import { LoadingOutlined, MoreOutlined } from '@ant-design/icons';
import { useJobs } from './create/jobStore';
import ReviseDialog from './create/ReviseDialog';
import { setPartTexture } from './edits';
import { readPsdChanges } from './psd';
import { currentDocument, loadOriginal, useStudio } from './store';
import { MOVED, uploadPart } from './textureUpload';

const reason = (error: unknown, fallback: string) => error instanceof Error ? error.message : fallback;

/** 顶栏的“更多”：把改过的分层 PSD 传回来、让做它的 AI 接着改，和恢复到最初版本。 */
export default function ProjectMenu() {
  const { message, modal } = App.useApp();
  const [busy, setBusy] = useState<string | null>(null), input = useRef<HTMLInputElement>(null), madeBy = useJobs(state => state.madeBy);
  const [revising, setRevising] = useState<string | null>(null);

  const uploadPsd = async (file: File | undefined) => {
    const { project, editIn } = useStudio.getState(), document = currentDocument();
    if (!file || !project || !document) return;
    setBusy('正在读 PSD');
    try {
      const report = await readPsdChanges(file, document.character, project.base_url), uploaded: Awaited<ReturnType<typeof uploadPart>>[] = [];
      for (const [index, { part, canvas, rect }] of report.changed.entries()) {
        setBusy(`正在上传 ${index + 1} / ${report.changed.length}`);
        uploaded.push(await uploadPart(project.project_id, part, canvas, rect));
      }
      if (uploaded.length && !editIn(project.project_id, `从 PSD 换了 ${uploaded.length} 件`, current => uploaded.reduce((next, item) => setPartTexture(next, item.id, item.texture, item.rect), current))) throw new Error(MOVED);
      const notes = [
        report.empty.length ? `这些图层是空的，保留了原来的贴图：${report.empty.join('、')}` : '',
        report.unknown.length ? `这些图层认不出是哪个部件，没有导入：${report.unknown.slice(0, 12).join('、')}。图层名末尾要保留 [编号]` : '',
      ].filter(Boolean);
      const title = uploaded.length ? `换了 ${uploaded.length} 件：${report.changed.map(item => item.part.label).slice(0, 12).join('、')}` : '没有发现改动过的图层';
      if (notes.length) modal.info({ title, content: <ul className="l2d-problems">{notes.map(note => <li key={note}>{note}</li>)}</ul>, okText: '知道了' });
      else if (uploaded.length) message.success(title); else message.info(title);
    } catch (error) { message.error(reason(error, 'PSD 没有导入')); } finally { setBusy(null); }
  };
  const restore = () => modal.confirm({
    title: '恢复到最初版本？', content: '部件、弹簧和动作都会回到导入时的样子。可以用撤销退回来。', okText: '恢复', cancelText: '取消',
    onOk: async () => {
      const id = useStudio.getState().project?.project_id;
      try { const original = await loadOriginal(); if (id) useStudio.getState().editIn(id, '恢复到最初版本', () => original); }
      catch { message.error('没有取到最初版本，请再试一次'); }
    },
  });

  return (
    <>
      <Dropdown
        trigger={['click']} placement="bottomRight" disabled={busy !== null}
        menu={{
          items: [
            { key: 'psd-in', label: '导入改过的 PSD' },
            ...(madeBy ? [{ key: 'job', label: '制作过程和检查结果' }, { key: 'revise', label: '让 AI 接着改…' }] : []),
            { type: 'divider' }, { key: 'restore', label: '恢复到最初版本' },
          ],
          onClick: ({ key }) => {
            if (key === 'psd-in') input.current?.click();
            else if (key === 'job') void useStudio.getState().openJob(madeBy!);
            else if (key === 'revise') setRevising(madeBy);
            else restore();
          },
        }}
      >
        <button type="button" className="l2d-bar-button" aria-label="更多操作">{busy ? <><LoadingOutlined /> {busy}</> : <MoreOutlined />}</button>
      </Dropdown>
      <input ref={input} type="file" accept=".psd,image/vnd.adobe.photoshop" hidden onChange={event => { void uploadPsd(event.target.files?.[0]); event.target.value = ''; }} />
      {revising && <ReviseDialog jobId={revising} onClose={() => setRevising(null)} />}
    </>
  );
}
