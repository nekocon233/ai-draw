import { useState } from 'react';
import { App, Button, Checkbox, Dropdown, Input, InputNumber, Modal, Segmented, Spin, Tooltip } from 'antd';
import { ArrowUpOutlined, BulbOutlined, EllipsisOutlined, PlusOutlined } from '@ant-design/icons';
import { styleApi } from './api';
import { useStyle } from './store';
import type { Example, Group } from './types';

/** 吻合度低于这个，多半改了设计（加了东西、换了表情），后端默认不勾。和 server/style/imaging.py 一致。 */
const DESIGN_CHANGED = 0.88;
const MAX_PAIRS = 3;

const projectId = () => useStyle.getState().project!.project_id;
const adopt = useStyle.getState().adopt;

function FilePick({ label, file, onPick }: { label: string; file: File | null; onPick: (file: File | null) => void }) {
  const [preview, setPreview] = useState<string | null>(null);
  const pick = (next: File | null) => {
    if (preview) URL.revokeObjectURL(preview);
    setPreview(next ? URL.createObjectURL(next) : null);
    onPick(next);
  };
  return (
    <label className="stx-file-pick">
      <span className="stx-file-pick-image">{preview ? <img src={preview} alt="" /> : <PlusOutlined />}</span>
      <strong>{label}</strong>
      <small>{file ? file.name : 'PNG、JPG 或 WebP，透明底或白底'}</small>
      <input type="file" accept="image/png,image/jpeg,image/webp" onChange={event => { pick(event.target.files?.[0] ?? null); event.target.value = ''; }} />
    </label>
  );
}

/** 上传一对旧图和新图：新建一组，或者加进已有的一组。 */
function PairDialog({ group, onClose }: { group: Group | null; onClose: () => void }) {
  const [old, setOld] = useState<File | null>(null), [fresh, setFresh] = useState<File | null>(null);
  const [name, setName] = useState(''), [busy, setBusy] = useState(false);
  const submit = async () => {
    if (!old || !fresh) return;
    setBusy(true);
    try {
      adopt(group ? await styleApi.addExamples(projectId(), group.id, old, fresh) : await styleApi.addGroup(projectId(), old, fresh, name.trim()));
      onClose();
    } catch {
      setBusy(false);
    }
  };
  return (
    <Modal open title={group ? `给「${group.name}」加一对样例` : '新建参考组'} onCancel={onClose} onOk={() => void submit()} okText={busy ? '正在拆开、对齐' : '上传'}
      okButtonProps={{ disabled: !old || !fresh, loading: busy }} cancelText="取消" width={560} rootClassName="stx-dialog" maskClosable={!busy}>
      <p className="stx-muted">同一张画的两个版本：旧画风一张、新画风一张。图里有几个角色或物体时会自动拆开、一一对齐；改了设计（加了东西、换了表情）的那几对默认不用，可以在列表里改。</p>
      <div className="stx-pair-picks">
        <FilePick label="旧画风" file={old} onPick={setOld} />
        <span aria-hidden="true" className="stx-pair-arrow">→</span>
        <FilePick label="新画风" file={fresh} onPick={setFresh} />
      </div>
      {!group && <Input value={name} onChange={event => setName(event.target.value)} maxLength={40} placeholder="组名，比如「角色」「道具」（可以不填）" aria-label="参考组的名字" />}
    </Modal>
  );
}

type View = 'lines' | 'old' | 'new';

/** 看一对样例对得准不准，需要时手动微调。 */
function ExampleDialog({ group, example, onClose }: { group: Group; example: Example; onClose: () => void }) {
  const { modal } = App.useApp();
  const base = useStyle(state => state.project?.base_url ?? '');
  const [view, setView] = useState<View>('lines');
  const [align, setAlign] = useState({ s: example.align.s, dx: example.align.dx, dy: example.align.dy });
  const [busy, setBusy] = useState(false);
  const changed = align.s !== example.align.s || align.dx !== example.align.dx || align.dy !== example.align.dy;
  const apply = async () => {
    setBusy(true);
    try { adopt(await styleApi.updateGroup(projectId(), group.id, { align: { [example.id]: align } })); } catch { /* 提示已由接口层弹出 */ }
    setBusy(false);
  };
  const remove = () => modal.confirm({
    title: '删除这对样例？', okText: '删除', cancelText: '取消', okButtonProps: { danger: true },
    onOk: async () => { adopt(await styleApi.removeExample(projectId(), group.id, example.id)); onClose(); },
  });
  const [width, height] = example.size;
  return (
    <Modal open title="样例" onCancel={onClose} footer={null} width={Math.min(960, Math.max(520, width + 64))} rootClassName="stx-dialog">
      <div className="stx-example-head">
        <Segmented value={view} onChange={value => setView(value as View)} options={[{ value: 'lines', label: '新图叠旧线' }, { value: 'old', label: '旧图' }, { value: 'new', label: '新图' }]} />
        <span className={example.align.iou < DESIGN_CHANGED ? 'stx-badge is-warn' : 'stx-badge'}>吻合度 {example.align.iou.toFixed(2)}</span>
        <span className="stx-muted">{width}×{height} · 旧线宽 {example.line_width ? `${example.line_width.toFixed(1)} px` : '量不出'}</span>
      </div>
      <div className="stx-example-view stx-backdrop-checker">
        <img src={base + (view === 'old' ? example.old : example.new)} alt="" />
        {view === 'lines' && <img src={base + example.lines} alt="" className="stx-lines" />}
      </div>
      {example.source === 'upload' && (
        <div className="stx-align">
          <span>对齐</span>
          <label>缩放<InputNumber size="small" value={align.s} step={0.002} min={0.2} max={5} onChange={value => setAlign({ ...align, s: value ?? align.s })} /></label>
          <label>左右<InputNumber size="small" value={align.dx} step={1} onChange={value => setAlign({ ...align, dx: value ?? align.dx })} /></label>
          <label>上下<InputNumber size="small" value={align.dy} step={1} onChange={value => setAlign({ ...align, dy: value ?? align.dy })} /></label>
          <Button size="small" type="primary" disabled={!changed} loading={busy} onClick={() => void apply()}>应用</Button>
          <span className="stx-muted">青色是旧图的线；新图的线压在青线上就对齐了。</span>
        </div>
      )}
      <div className="stx-dialog-foot"><Button danger onClick={remove}>删除这对样例</Button><Button onClick={onClose}>关闭</Button></div>
    </Modal>
  );
}

function Notes({ group }: { group: Group }) {
  const [text, setText] = useState(group.notes);
  const [describing, setDescribing] = useState(false);
  const save = async () => {
    if (text.trim() === group.notes) return;
    try { adopt(await styleApi.updateGroup(projectId(), group.id, { notes: text })); } catch { setText(group.notes); }
  };
  const describe = async () => {
    setDescribing(true);
    try {
      const detail = await styleApi.describe(projectId(), group.id);
      adopt(detail);
      setText(detail.groups.find(item => item.id === group.id)?.notes ?? text);
    } catch { /* 提示已由接口层弹出 */ }
    setDescribing(false);
  };
  return (
    <div className="stx-notes">
      <Input.TextArea value={text} onChange={event => setText(event.target.value)} onBlur={() => void save()} maxLength={300} autoSize={{ minRows: 2, maxRows: 6 }}
        placeholder="画风怎么变（可以不写）：比如「黑色描线换成深酒红色、边缘毛糙的蜡笔线，色块加细颗粒」" aria-label={`${group.name}的画风说明`} />
      <Tooltip title="让看图模型比较这组的第一对样例，写出画风的变化">
        <Button size="small" icon={<BulbOutlined />} loading={describing} disabled={!group.examples.length} onClick={() => void describe()}>看图写说明</Button>
      </Tooltip>
    </div>
  );
}

function GroupCard({ group, onAdd }: { group: Group; onAdd: (group: Group) => void }) {
  const { modal } = App.useApp();
  const base = useStyle(state => state.project?.base_url ?? '');
  const targets = useStyle(state => state.project?.targets.filter(target => target.group_id === group.id).length ?? 0);
  const [renaming, setRenaming] = useState(false), [name, setName] = useState(group.name);
  const [viewing, setViewing] = useState<Example | null>(null);
  const enabled = group.examples.filter(example => example.enabled).length;
  const patch = async (body: Parameters<typeof styleApi.updateGroup>[2]) => {
    try { adopt(await styleApi.updateGroup(projectId(), group.id, body)); } catch { /* 提示已由接口层弹出 */ }
  };
  const rename = () => {
    setRenaming(false);
    if (name.trim() && name.trim() !== group.name) void patch({ name: name.trim() });
    else setName(group.name);
  };
  const moveUp = (index: number) => {
    const order = group.examples.map(example => example.id);
    [order[index - 1], order[index]] = [order[index], order[index - 1]];
    void patch({ order });
  };
  const remove = () => modal.confirm({
    title: `删除参考组「${group.name}」？`, content: targets ? `用这一组的 ${targets} 张会改用剩下的第一组。` : undefined,
    okText: '删除', cancelText: '取消', okButtonProps: { danger: true },
    onOk: async () => { adopt(await styleApi.removeGroup(projectId(), group.id)); },
  });
  return (
    <section className="stx-group" aria-label={`参考组${group.name}`}>
      <header className="stx-group-head">
        {renaming
          ? <Input size="small" autoFocus value={name} maxLength={40} onChange={event => setName(event.target.value)} onBlur={rename} onPressEnter={rename} aria-label="参考组的名字" />
          : <button type="button" className="stx-group-name" onClick={() => { setName(group.name); setRenaming(true); }} title="改名">{group.name}</button>}
        <Tooltip title="这组的倍数：碎图和样例放大到这个倍数再交给模型，让旧线在画布上约 8.6 像素"><span className="stx-chip">{group.scale.toFixed(2)}×</span></Tooltip>
        <span className="stx-muted">{targets} 张</span>
        <Dropdown trigger={['click']} menu={{
          items: [{ key: 'add', label: '加一对样例' }, { key: 'remove', label: '删除这一组', danger: true }],
          onClick: ({ key }) => (key === 'add' ? onAdd(group) : remove()),
        }}>
          <button type="button" className="stx-icon-button" aria-label={`${group.name}的更多操作`}><EllipsisOutlined /></button>
        </Dropdown>
      </header>
      {group.examples.length === 0 && <p className="stx-muted">这一组还没有样例。</p>}
      <ul className="stx-examples">
        {group.examples.map((example, index) => (
          <li key={example.id} className={example.enabled ? undefined : 'is-off'}>
            <Checkbox checked={example.enabled} onChange={event => void patch({ enabled: { [example.id]: event.target.checked } })} aria-label="用这对样例" />
            <button type="button" className="stx-example" onClick={() => setViewing(example)} aria-label={`查看第 ${index + 1} 对样例`}>
              <span className="stx-example-thumb"><img src={base + example.old} alt="" loading="lazy" /></span>
              <span aria-hidden="true">→</span>
              <span className="stx-example-thumb"><img src={base + example.new} alt="" loading="lazy" /></span>
              <small className={example.align.iou < DESIGN_CHANGED ? 'is-warn' : undefined}>
                {example.source === 'target' ? '来自结果' : example.align.iou < DESIGN_CHANGED ? '可能改了设计' : `吻合 ${example.align.iou.toFixed(2)}`}
              </small>
            </button>
            {index > 0 && <Tooltip title="往前挪：每次只带前 3 个勾选的"><button type="button" className="stx-icon-button" aria-label="往前挪" onClick={() => moveUp(index)}><ArrowUpOutlined /></button></Tooltip>}
          </li>
        ))}
      </ul>
      {enabled > MAX_PAIRS && <p className="stx-muted">勾了 {enabled} 对，每次只带前 {MAX_PAIRS} 对。</p>}
      {group.examples.length > 0 && enabled === 0 && <p className="stx-warn">一对都没勾，这组的碎图转不了。</p>}
      <Notes key={`${group.id}:${group.notes}`} group={group} />
      {viewing && <ExampleDialog key={viewing.id} group={group} example={group.examples.find(item => item.id === viewing.id) ?? viewing} onClose={() => setViewing(null)} />}
    </section>
  );
}

export default function ReferencePanel() {
  const groups = useStyle(state => state.project?.groups ?? []);
  const [adding, setAdding] = useState<{ group: Group | null } | null>(null);
  const loading = useStyle(state => state.status !== 'ready');
  return (
    <aside className="stx-panel stx-refs" aria-label="参考组">
      <header className="stx-panel-head">
        <h2>参考组</h2>
        <span className="stx-count">{groups.length}</span>
        <span className="stx-spacer" />
        <Button size="small" icon={<PlusOutlined />} onClick={() => setAdding({ group: null })}>新建</Button>
      </header>
      <div className="stx-scroll">
        {loading && <Spin />}
        {!groups.length && (
          <div className="stx-empty">
            <p>先放一组样例：同一张画的旧画风和新画风各一张。</p>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setAdding({ group: null })}>新建参考组</Button>
          </div>
        )}
        {groups.map(group => <GroupCard key={group.id} group={group} onAdd={item => setAdding({ group: item })} />)}
        {groups.length > 0 && <p className="stx-muted stx-refs-tip">碎图默认用第一组。不同内容（角色、道具）可以分开建组，在中间多选后换组。</p>}
      </div>
      {adding && <PairDialog group={adding.group} onClose={() => setAdding(null)} />}
    </aside>
  );
}
