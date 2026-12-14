import { createContext, useContext, useState, type CSSProperties, type ReactNode } from 'react';
import { Image } from 'antd';
import type { Layer } from './plan';

const Viewer = createContext<(url: string) => void>(() => undefined);

/** 里面的缩略图点一下都在同一个大图预览里打开。 */
export function PictureViewer({ children }: { children: ReactNode }) {
  const [url, setUrl] = useState<string | null>(null);
  return (
    <Viewer.Provider value={setUrl}>
      {children}
      {url && <Image src={url} alt="" style={{ display: 'none' }} preview={{ open: true, src: url, onOpenChange: open => { if (!open) setUrl(null); } }} />}
    </Viewer.Provider>
  );
}

/** 图层和原图一样大，缩略图只显示有内容的那一块；很小的东西最多放大到三倍。 */
export default function Picture({ src, alt, box, size, height = 148 }: { src: string; alt: string; box?: Layer['box']; size?: Layer['size']; height?: number }) {
  const view = useContext(Viewer);
  let picture = <img src={src} alt={alt} loading="lazy" />;
  if (box && size && box[2] > 0 && box[3] > 0) {
    const [x, y, w, h] = box, frame: CSSProperties = { width: `min(100%, ${Math.round(Math.min(height * w / h, w * 3))}px)`, aspectRatio: `${w} / ${h}` };
    picture = <span className="l2d-crop" style={frame}><img src={src} alt={alt} loading="lazy" style={{ width: `${size[0] / w * 100}%`, left: `${-x / w * 100}%`, top: `${-y / h * 100}%` }} /></span>;
  }
  return <button type="button" aria-label={`放大看${alt}`} onClick={() => view(src)}>{picture}</button>;
}
