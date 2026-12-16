const PARAM = 'style';
const PROJECT_ID = /^stp_[0-9a-f]{24}$/;

export interface StyleLink { open: boolean; projectId: string | null }

/** 链接里的 `?style=`：有这个参数就打开风格迁移，值是工程编号时直接打开那个工程。 */
export function readStyleLink(href: string): StyleLink {
  try {
    const value = new URL(href).searchParams.get(PARAM);
    return { open: value !== null, projectId: value && PROJECT_ID.test(value) ? value : null };
  } catch {
    return { open: false, projectId: null };
  }
}

/** 地址栏跟着当前工程走，刷新后回到原处；open 为 false 表示关掉了。 */
export function styleLink(href: string, id: string | null, open: boolean): string {
  const url = new URL(href);
  if (open) url.searchParams.set(PARAM, id ?? '');
  else url.searchParams.delete(PARAM);
  return `${url.pathname}${url.search}${url.hash}`;
}
