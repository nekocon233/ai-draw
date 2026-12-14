/** 跨面板共用的编辑动作：读当前播放头和临时数值，写进工程。 */
import { clock } from './clock';
import { channelValues, findAction } from './document';
import { updateAction } from './edits';
import { MeshPlayer } from './engine';
import { currentAction, currentDocument, useStudio } from './store';
import { frameAt, isRows, moveKey, removeKey, setKey, wavesToRows } from './timeline';
import type { Action, Character } from './types';

/** 波形通道先转成关键帧，之后才能单独改。 */
function ready(action: Action, character: Character, channel: string): Action {
  const value = action.channels[channel];
  if (value === undefined || isRows(value)) return action;
  const rows = wavesToRows(action, channel, character.controls[channel].fields.length, frame => MeshPlayer.evaluate(action, frame)[channel]);
  return { ...action, channels: { ...action.channels, [channel]: rows } };
}

/** 把临时调的参数写成关键帧；没有临时调过时，给当前参数钉一个。 */
export function addKeys(): void {
  const { overrides, field, edit, clearOverrides, setPlaying } = useStudio.getState(), document = currentDocument(), action = currentAction();
  if (!document || !action) return;
  const { character } = document, { time, values } = clock.get(), channels = Object.keys(overrides).length ? Object.keys(overrides) : field ? [field[0]] : [];
  if (!channels.length) return;
  const frame = frameAt(action, time), label = channels.length === 1 ? `关键帧：${character.controls[channels[0]].label}` : `关键帧：${channels.length} 项`;
  setPlaying(false);
  edit(label, current => updateAction(current, action.id, item => channels.reduce((next, channel) => {
    const keyed = ready(next, character, channel);
    return setKey(keyed, channel, frame, overrides[channel] ?? channelValues(character, values, channel), channelValues(character, {}, channel));
  }, item)));
  clearOverrides();
}

const editAction = (label: string, change: (action: Action) => Action, mergeKey?: string) => {
  const document = currentDocument();
  if (document) useStudio.getState().edit(label, current => updateAction(current, findAction(current.actions, current.active).id, change), mergeKey);
};

export const deleteKey = (channel: string, frame: number) => editAction('删除关键帧', action => removeKey(action, channel, frame));
export const dragKey = (channel: string, frame: number, target: number, gesture: string) => editAction('移动关键帧', action => moveKey(action, channel, frame, target), gesture);
export const changeKeys = (label: string, change: (action: Action) => Action, mergeKey?: string) => editAction(label, change, mergeKey);
