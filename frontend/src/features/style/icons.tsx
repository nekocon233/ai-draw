import Icon from '@ant-design/icons';
import type { ComponentProps } from 'react';

type Props = Omit<ComponentProps<typeof Icon>, 'component'>;

/** 旧画风的方块经过箭头变成新画风的方块。线宽和 antd 图标一致。 */
function StyleGlyph() {
  return (
    <svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M3.5 3.5h7v7h-7zM13.5 13.5h7v7h-7zM7 13.5v1.5a3 3 0 0 0 3 3h1.5M10 16l1.5 2-1.5 2M17 10.5V9a3 3 0 0 0-3-3h-1.5" />
    </svg>
  );
}

export const StyleIcon = (props: Props) => <Icon component={StyleGlyph} {...props} />;
