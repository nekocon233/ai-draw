/** antd 图标里没有的几个，线宽和它们保持一致。 */
import Icon from '@ant-design/icons';
import type { ComponentProps } from 'react';

type Props = Omit<ComponentProps<typeof Icon>, 'component'>;
const draw = (path: string) => function Glyph() {
  return <svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={path} /></svg>;
};

const Cursor = draw('M5 3l14 8-6 1.6L10 19z');
const BoneGlyph = draw('M7.5 13.5l6-6M8.2 12.8a2.6 2.6 0 1 0-3.4 3.4 2.6 2.6 0 1 0 3.4 3.4 2.6 2.6 0 0 0 .5-3l6.6-6.6a2.6 2.6 0 1 0 3.4-3.4 2.6 2.6 0 1 0-3.4-3.4 2.6 2.6 0 0 0-.5 3z');
const MeshGlyph = draw('M12 3l8 4.5v9L12 21l-8-4.5v-9zM12 3v18M4 7.5l8 4.5 8-4.5M4 16.5l8-4.5 8 4.5');
const HandGlyph = draw('M8 12V5.5a1.5 1.5 0 0 1 3 0V11m0-6.5a1.5 1.5 0 0 1 3 0V11m0-4.5a1.5 1.5 0 0 1 3 0V14c0 4-2 7-6 7s-5-2-7-5.5l-1.3-2.2a1.5 1.5 0 0 1 2.5-1.6L8 14');
const SoloGlyph = draw('M4 8V5a1 1 0 0 1 1-1h3M16 4h3a1 1 0 0 1 1 1v3M20 16v3a1 1 0 0 1-1 1h-3M8 20H5a1 1 0 0 1-1-1v-3M9 12a3 3 0 1 0 6 0 3 3 0 1 0-6 0');
const UndoGlyph = draw('M8.5 5L4 9.5 8.5 14M4 9.5h10.5a5.5 5.5 0 0 1 0 11H11');
const RedoGlyph = draw('M15.5 5L20 9.5 15.5 14M20 9.5H9.5a5.5 5.5 0 0 0 0 11H13');
const StudioGlyph = draw('M12 3l8.5 6.2-3.2 10.1H6.7L3.5 9.2zM12 3v8m0 0L3.5 9.2M12 11l8.5-1.8M12 11l-5.3 8.3M12 11l5.3 8.3');

// 缓动的曲线形状：左下的关键帧到右上的关键帧
const EASE = { none: draw('M4 19C9 17 15 8 20 5'), in: draw('M4 19C8 10 13 5 20 5'), out: draw('M4 19C11 19 16 14 20 5'), both: draw('M4 19C12 19 12 5 20 5') };

export const CursorIcon = (props: Props) => <Icon component={Cursor} {...props} />;
export const BoneIcon = (props: Props) => <Icon component={BoneGlyph} {...props} />;
export const MeshIcon = (props: Props) => <Icon component={MeshGlyph} {...props} />;
export const HandIcon = (props: Props) => <Icon component={HandGlyph} {...props} />;
export const SoloIcon = (props: Props) => <Icon component={SoloGlyph} {...props} />;
export const StudioIcon = (props: Props) => <Icon component={StudioGlyph} {...props} />;
export const UndoIcon = (props: Props) => <Icon component={UndoGlyph} {...props} />;
export const RedoIcon = (props: Props) => <Icon component={RedoGlyph} {...props} />;
export const EaseIcon = ({ mode, ...props }: Props & { mode: keyof typeof EASE }) => <Icon component={EASE[mode]} {...props} />;
