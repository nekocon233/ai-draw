import { useEffect, useState } from 'react';
import { PartPainterModal } from '../../components/FrameExtractionModal';
import '../../components/ResultGrid.css';
import { setPartTexture } from './edits';
import { useStudio } from './store';
import { MOVED, openProject, uploadPart } from './textureUpload';
import { canvasOf, inkColor, loadBitmap } from './textures';
import type { Character, Part } from './types';

/** 在网页里直接擦、补一个部件。底下垫原图，能看出该画到哪里。 */
export default function PartPainter({ part, character, baseUrl, sourceUrl, onClose }: { part: Part; character: Character; baseUrl: string; sourceUrl: string | null; onClose: () => void }) {
  const page = character.source, url = baseUrl + part.texture, [ink, setInk] = useState<string | null>(null);
  // 多半是来补墨线的，画笔先备好这件自己的墨色
  useEffect(() => {
    let alive = true;
    loadBitmap(url).then(image => {
      const [canvas, context] = canvasOf(image.naturalWidth, image.naturalHeight);
      context.drawImage(image, 0, 0);
      return inkColor(context.getImageData(0, 0, canvas.width, canvas.height).data);
    }).catch(() => inkColor([])).then(color => { if (alive) setInk(current => current ?? color); });
    return () => { alive = false; };
  }, [url]);
  const save = async (image: string) => {
    const projectId = openProject(), [canvas, context] = canvasOf(part.rect[2], part.rect[3]);
    context.drawImage(await loadBitmap(image), 0, 0);
    const result = await uploadPart(projectId, part, canvas, part.rect);
    if (!useStudio.getState().editIn(projectId, `修${part.label}的贴图`, document => setPartTexture(document, part.id, result.texture, result.rect))) throw new Error(MOVED);
    return { image_url: baseUrl + result.texture, width: canvas.width, height: canvas.height };
  };
  if (!ink) return null;
  return (
    <PartPainterModal
      open imageUrl={url} ink={ink} label={part.label} onClose={onClose} onSave={save}
      underlay={sourceUrl && page ? { url: sourceUrl, left: -part.rect[0], top: -part.rect[1], width: page.width, height: page.height } : undefined}
    />
  );
}
