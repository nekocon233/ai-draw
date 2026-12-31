import { useState } from 'react';
import { App, Button, Popover, Switch, Tooltip } from 'antd';
import { ClearOutlined, ReloadOutlined, ThunderboltOutlined } from '@ant-design/icons';
import { useNodeStore } from '../features/nodes/nodeStore';
import type { GpuNodeStatus } from '../types/api';
import './GpuNodesControl.css';

const getErrorMessage = (error: unknown) => (error instanceof Error ? error.message : String(error));

function formatGb(mb: number): string {
  return `${(mb / 1024).toFixed(1)} GB`;
}

function summarizeNodes(nodes: GpuNodeStatus[]): { label: string; tone: 'ready' | 'busy' | 'degraded' | 'offline' } {
  const schedulable = nodes.filter(node => node.schedulable);
  const remote = nodes.find(node => !node.is_local);
  const anyBusy = nodes.some(node => node.busy);
  if (schedulable.length >= 2) {
    return {
      label: anyBusy ? `双卡协同中` : `双卡就绪`,
      tone: anyBusy ? 'busy' : 'ready',
    };
  }
  if (schedulable.length === 1) {
    if (remote && !remote.enabled) return { label: `${remote.label} 已暂停`, tone: 'degraded' };
    if (remote && !remote.online) return { label: `仅本机 · ${remote.label} 离线`, tone: 'degraded' };
    if (remote && (remote.game_detected || (remote.leases && remote.leases.length > 0))) {
      return { label: `仅本机 · ${remote.label} 避让中`, tone: 'degraded' };
    }
    return { label: `仅本机可用`, tone: 'degraded' };
  }
  return { label: 'GPU 节点不可用', tone: 'offline' };
}

export default function GpuNodesControl({ collapsed = false }: { collapsed?: boolean }) {
  const nodes = useNodeStore(state => state.nodes);
  const togglingId = useNodeStore(state => state.togglingId);
  const freeingId = useNodeStore(state => state.freeingId);
  const loadNodes = useNodeStore(state => state.loadNodes);
  const toggleNode = useNodeStore(state => state.toggleNode);
  const freeNodeVram = useNodeStore(state => state.freeNodeVram);
  const [open, setOpen] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const { message } = App.useApp();

  // 单节点模式不显示任何额外 UI
  if (nodes.length <= 1) return null;

  const summary = summarizeNodes(nodes);

  const handleOpenChange = (nextOpen: boolean) => {
    setOpen(nextOpen);
    if (nextOpen) {
      void loadNodes(true);
    }
  };

  const handleRefresh = async () => {
    setRefreshing(true);
    try {
      await loadNodes(true);
    } finally {
      setRefreshing(false);
    }
  };

  const handleToggle = async (node: GpuNodeStatus, checked: boolean) => {
    try {
      await toggleNode(node.id, checked, !checked && !node.busy);
      void message.success(checked ? `已启用 ${node.label} 参与调度` : `已暂停向 ${node.label} 派发任务`);
    } catch (err: unknown) {
      void message.error(getErrorMessage(err));
    }
  };

  const handleFreeVram = async (node: GpuNodeStatus) => {
    try {
      const freed = await freeNodeVram(node.id);
      void message.info(freed ? `已释放 ${node.label} 显存缓存` : `${node.label} 当前无需释放显存`);
    } catch (err: unknown) {
      void message.error(getErrorMessage(err));
    }
  };

  const content = (
    <div className="gpu-nodes-popover">
      <div className="gpu-nodes-header">
        <span className="gpu-nodes-title">GPU 算力节点</span>
        <Tooltip title="刷新状态">
          <Button
            type="text"
            size="small"
            icon={<ReloadOutlined spin={refreshing} />}
            onClick={() => void handleRefresh()}
            aria-label="刷新 GPU 节点状态"
          />
        </Tooltip>
      </div>
      <div className="gpu-nodes-list">
        {nodes.map(node => {
          const dotClass = !node.online
            ? 'offline'
            : (!node.enabled || !node.schedulable ? 'degraded' : (node.busy ? 'busy' : 'ready'));
          return (
            <div key={node.id} className="gpu-node-card">
              <div className="gpu-node-row">
                <div className="gpu-node-name-group">
                  <span className={`gpu-dot is-${dotClass}`} aria-hidden="true" />
                  <span className="gpu-node-label">{node.label}</span>
                  {node.is_local && <span className="gpu-node-tag">本机</span>}
                </div>
                {!node.is_local && (
                  <Switch
                    size="small"
                    checked={node.enabled}
                    loading={togglingId === node.id}
                    onChange={checked => void handleToggle(node, checked)}
                    aria-label={`启用或暂停 ${node.label}`}
                  />
                )}
              </div>
              <div className="gpu-node-reason">{node.reason}</div>
              {node.online && node.vram_total_mb > 0 && (
                <div className="gpu-node-metrics">
                  <span>可支配 {formatGb(node.usable_vram_mb)} / {formatGb(node.vram_total_mb)}</span>
                  {node.comfyui_torch_mb > 256 && (
                    <span>缓存 {formatGb(node.comfyui_torch_mb)}</span>
                  )}
                  {node.external_used_mb > 512 && !node.is_local && (
                    <span>外部 {formatGb(node.external_used_mb)}</span>
                  )}
                  {typeof node.gpu_util_pct === 'number' && (
                    <span>负载 {node.gpu_util_pct}%</span>
                  )}
                </div>
              )}
              {node.online && !node.is_local && (
                <div className="gpu-node-actions">
                  <Button
                    size="small"
                    type="text"
                    icon={<ClearOutlined />}
                    disabled={node.busy || freeingId === node.id}
                    loading={freeingId === node.id}
                    onClick={() => void handleFreeVram(node)}
                  >
                    释放显存缓存
                  </Button>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );

  return (
    <Popover
      content={content}
      trigger="click"
      placement={collapsed ? 'rightBottom' : 'topLeft'}
      open={open}
      onOpenChange={handleOpenChange}
    >
      <Button
        type="text"
        className={`gpu-nodes-trigger ${collapsed ? 'is-collapsed' : ''}`}
        aria-label={`GPU 节点状态：${summary.label}`}
      >
        <span className={`gpu-dot is-${summary.tone}`} aria-hidden="true" />
        {collapsed ? (
          <ThunderboltOutlined className="gpu-trigger-icon" aria-hidden="true" />
        ) : (
          <span className="gpu-trigger-label">{summary.label}</span>
        )}
      </Button>
    </Popover>
  );
}
