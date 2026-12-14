const PARAM = 'live2d';
const PROJECT_ID = /^l2d_[0-9a-f]{24}$/, JOB_ID = /^l2j_[0-9a-f]{24}$/;

export interface StudioLink { open: boolean; projectId: string | null; jobId: string | null }

/** 链接里的 `?live2d=`：有这个参数就打开 Studio，值是工程编号时直接打开那个工程，是任务编号时接着看那个任务。 */
export function readStudioLink(href: string): StudioLink {
  try {
    const value = new URL(href).searchParams.get(PARAM);
    return { open: value !== null, projectId: value && PROJECT_ID.test(value) ? value : null, jobId: value && JOB_ID.test(value) ? value : null };
  } catch {
    return { open: false, projectId: null, jobId: null };
  }
}

/** 地址栏跟着当前的工程或任务走，刷新后回到原处；open 为 false 表示关掉了 Studio。 */
export function studioLink(href: string, id: string | null, open: boolean): string {
  const url = new URL(href);
  if (open) url.searchParams.set(PARAM, id ?? '');
  else url.searchParams.delete(PARAM);
  return `${url.pathname}${url.search}${url.hash}`;
}
