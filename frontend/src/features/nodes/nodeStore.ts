import { create } from 'zustand';
import type { GpuNodeStatus } from '../../types/api';
import { apiService } from '../../api/services';

interface NodeStoreState {
  nodes: GpuNodeStatus[];
  loaded: boolean;
  togglingId: string | null;
  freeingId: string | null;
  setNodes: (nodes: GpuNodeStatus[]) => void;
  loadNodes: (refresh?: boolean) => Promise<void>;
  toggleNode: (nodeId: string, enabled: boolean, freeVram?: boolean) => Promise<boolean>;
  freeNodeVram: (nodeId: string) => Promise<boolean>;
  reset: () => void;
}

export const useNodeStore = create<NodeStoreState>(set => ({
  nodes: [],
  loaded: false,
  togglingId: null,
  freeingId: null,
  setNodes: nodes => set({ nodes: Array.isArray(nodes) ? nodes : [], loaded: true }),
  loadNodes: async (refresh = false) => {
    try {
      const response = await apiService.getServiceNodes(refresh);
      set({ nodes: response.nodes ?? [], loaded: true });
    } catch {
      // Single-node or unauthenticated setups silently skip node status.
    }
  },
  toggleNode: async (nodeId, enabled, freeVram = false) => {
    set({ togglingId: nodeId });
    try {
      const response = await apiService.toggleServiceNode(nodeId, enabled, freeVram);
      set({ nodes: response.nodes ?? [], loaded: true });
      return true;
    } finally {
      set({ togglingId: null });
    }
  },
  freeNodeVram: async nodeId => {
    set({ freeingId: nodeId });
    try {
      const response = await apiService.freeServiceNodeVram(nodeId);
      set({ nodes: response.nodes ?? [], loaded: true });
      return response.freed;
    } finally {
      set({ freeingId: null });
    }
  },
  reset: () => set({ nodes: [], loaded: false, togglingId: null, freeingId: null }),
}));
