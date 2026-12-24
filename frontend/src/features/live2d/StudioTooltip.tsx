import { cloneElement, useEffect, useState, type ComponentProps, type HTMLAttributes, type ReactElement } from 'react';
import { Tooltip } from 'antd';
import { createTooltipGesture } from './tooltipGesture';

type Props = ComponentProps<typeof Tooltip> & { children: ReactElement<HTMLAttributes<HTMLElement>> };

/** antd 的 hover 会在 touchstart 立即弹出。禁用默认触发器，让鼠标悬停和触屏长按各自计时。 */
export default function StudioTooltip({ children, title, mouseEnterDelay = .1, ...props }: Props) {
  const [open, setOpen] = useState(false);
  const [gesture] = useState(() => createTooltipGesture(setOpen));
  useEffect(() => gesture.dispose, [gesture]);

  // 沿用原元素和 Dropdown 传入的 ref、事件。捕获阶段拦住长按产生的 click，菜单也不会误开。
  return (
    <Tooltip {...props} title={title} trigger={[]} open={open && Boolean(title)}>
      {cloneElement(children, {
        className: `l2d-tip-target ${children.props.className ?? ''}`,
        onPointerEnter: event => gesture.enter(event.pointerType, mouseEnterDelay),
        onPointerLeave: gesture.leave,
        onPointerDownCapture: gesture.down,
        onContextMenuCapture: event => { if (gesture.blockContextMenu()) event.preventDefault(); },
        onClickCapture: event => {
          if (!gesture.blockClick(event.detail)) return;
          event.preventDefault();
          event.stopPropagation();
        },
      })}
    </Tooltip>
  );
}
