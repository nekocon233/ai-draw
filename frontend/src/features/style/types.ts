/** 风格迁移接口的数据，和 server/style/views.py 一一对应。图片路径都相对工程目录（base_url）。 */

export interface Align { s: number; dx: number; dy: number; iou: number }

export interface Example {
  id: string;
  old: string;
  new: string;
  raw: string;
  lines: string;
  size: [number, number];
  align: Align;
  enabled: boolean;
  line_width: number | null;
  ink_old: number[] | null;
  ink_new: number[] | null;
  /** upload：上传的样例；target：从转好的目标「设为样例」 */
  source: 'upload' | 'target';
}

export interface Group {
  id: string;
  name: string;
  notes: string;
  examples: Example[];
  /** 这组的倍数（按旧线宽算，或用工程设置） */
  scale: number;
  /** 启用的样例里每次实际会带上的对数（最多 3） */
  usable: number;
}

export interface Flag { code: 'shifted' | 'lost' | 'cut' | 'extra' | 'unchanged' | 'large' | string; text: string }

export interface Metrics {
  iou: number;
  line_shift: number | null;
  kept: number | null;
  shift: [number, number];
  ink: string | null;
  line_width: number | null;
  cut_ink: number | null;
  extra_area: number;
  area: number;
  ink_to_new: number | null;
  ink_to_old: number | null;
  examples_gap: number | null;
}

export type CandidateStatus = 'queued' | 'running' | 'done' | 'failed' | 'cancelled';

export interface Candidate {
  candidate_id: string;
  status: CandidateStatus;
  file: string | null;
  thumbnail: string | null;
  metrics: Metrics | null;
  flags: Flag[];
  request: { scale?: number; group_id?: string; examples?: string[]; prompt_version?: number; notes?: boolean };
  error: string | null;
  retry_at: string | null;
  created_at: string | null;
  finished_at: string | null;
}

export interface Target {
  target_id: string;
  name: string;
  file: string;
  thumbnail: string | null;
  lines: string | null;
  width: number;
  height: number;
  has_alpha: boolean;
  group_id: string | null;
  picked_id: string | null;
  auto_id: string | null;
  manual: string | null;
  position: number;
  scale: number | null;
  candidates: Candidate[];
}

export interface Counts { queued: number; running: number; done: number; failed: number; targets: number; converted: number }

export interface Queue { parallel: number; seconds: number; paused: boolean; reason: string; resume_in: number; ahead?: number }

export interface Settings { count: number; scale: number | null }

export interface ProjectDetail {
  project_id: string;
  name: string;
  revision: number;
  base_url: string;
  settings: Settings;
  groups: Group[];
  targets: Target[];
  counts: Counts;
  queue: Queue;
  updated_at: string | null;
}

export interface ProjectSummary {
  project_id: string;
  name: string;
  base_url: string;
  thumbnail: string | null;
  groups: number;
  counts: Counts;
  updated_at: string | null;
}

export interface UploadResult extends ProjectDetail {
  added: string[];
  skipped: { name: string; reason: string }[];
}

/** WebSocket 推送 style_job 的内容。 */
export interface StyleEvent {
  project_id: string;
  name: string;
  revision: number;
  counts: Counts;
  queue: Queue;
  targets: Target[];
}
