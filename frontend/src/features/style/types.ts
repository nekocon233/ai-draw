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

/** 成品是怎么处理的（server/style/compose.py）。restored：原图的线里按原图补上的比例；dropped：丢掉的模型线条像素。 */
export interface PostInfo { mode: PostSettings['mode']; ink?: string; restored?: number; dropped?: number }

export interface Candidate {
  candidate_id: string;
  status: CandidateStatus;
  /** 成品：按工程的「成品处理」设置做好的图 */
  file: string | null;
  thumbnail: string | null;
  metrics: Metrics | null;
  flags: Flag[];
  request: {
    scale?: number; group_id?: string; examples?: string[]; prompt_version?: number; notes?: boolean;
    /** 模型画的图，切回原尺寸，没有再处理。2026-12-17 以前转的是当时的成品 */
    raw?: string;
    post_info?: PostInfo;
  };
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

export interface Counts {
  queued: number; running: number; done: number; failed: number; targets: number; converted: number;
  /** 改了成品处理设置或样例后，还没按新的重新处理的候选 */
  refining?: number;
}

export interface Queue { parallel: number; seconds: number; paused: boolean; reason: string; resume_in: number; ahead?: number }

/** 成品处理：compose 只取模型画的线、轮廓和透明边回到原图，颜色按 colors；raw 直接用模型的图（只套原图的透明通道）。 */
export interface PostSettings {
  mode: 'compose' | 'raw';
  /** examples 按参考图（样例）的「旧色 → 新色」换色，参考图里没有的颜色用模型画的（默认）；model 全用模型画的；original 保持原图颜色 */
  colors: 'examples' | 'model' | 'original';
  /** 0 纯平涂，1 把模型画在填色里的纹理原样加回来 */
  texture: number;
  /** 模型漏掉的线按原图补回 */
  restore: boolean;
}

export interface Settings { count: number; scale: number | null; post?: PostSettings }

/** 一个参考组的样例里学到的换色（按面积排序，只列变化明显的）和描线色。 */
export interface Palette { group_id: string; changes: { old: string; new: string; delta: number }[]; ink: string | null; ink_old: string | null }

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
