/**
 * 节点笔记 localStorage 管理模块
 * 用于在笔记保存到数据库前，临时存储在本地
 */

import { privateStorageKey } from './privateStorage';
import { normalizeNoteContent } from './noteContent';

const NOTES_PREFIX = 'node_notes_';
const notesPrefix = () => privateStorageKey(NOTES_PREFIX);

/**
 * 获取指定节点的笔记
 * @param nodeId 完整节点ID（格式：graphId_nodeId）
 */
export function getNote(nodeId: string): string {
  try {
    return localStorage.getItem(notesPrefix() + nodeId) || '';
  } catch {
    return '';
  }
}

/** A present empty value is a pending deletion, not a missing local draft. */
export function hasLocalNoteDraft(nodeId: string): boolean {
  try { return localStorage.getItem(notesPrefix() + nodeId) !== null; }
  catch { return false; }
}

/**
 * 保存笔记到 localStorage
 * @param nodeId 完整节点ID
 * @param note 笔记内容
 */
export function setNote(nodeId: string, note: string): void {
  try {
    localStorage.setItem(notesPrefix() + nodeId, normalizeNoteContent(note));
  } catch (e) {
    console.warn('localStorage 保存笔记失败:', e);
  }
}

/**
 * 删除指定节点的笔记
 * @param nodeId 完整节点ID
 */
export function removeNote(nodeId: string): void {
  try {
    localStorage.removeItem(notesPrefix() + nodeId);
  } catch (e) {
    console.warn('localStorage 删除笔记失败:', e);
  }
}

/**
 * 批量保存笔记到 localStorage
 * @param notes 笔记映射 { nodeId: note }
 */
export function setNotes(notes: Record<string, string>): boolean {
  try {
    Object.entries(notes).forEach(([nodeId, note]) => {
      if (!hasLocalNoteDraft(nodeId)) {
        localStorage.setItem(notesPrefix() + nodeId, normalizeNoteContent(note));
      }
    });
    return true;
  } catch (e) {
    console.warn('localStorage 批量保存笔记失败:', e);
    return false;
  }
}

/**
 * 清理指定图谱的所有本地笔记
 * @param graphId 图谱ID
 */
export function clearGraphNotes(graphId: string): void {
  try {
    const keys = Object.keys(localStorage);
    keys.forEach(key => {
      if (key.startsWith(notesPrefix() + graphId + '_')) {
        localStorage.removeItem(key);
      }
    });
  } catch (e) {
    console.warn('localStorage 清理笔记失败:', e);
  }
}

/**
 * 获取图谱的所有本地笔记
 * @param graphId 图谱ID
 * @returns 笔记映射
 */
export function getGraphNotes(graphId: string): Record<string, string> {
  const result: Record<string, string> = {};
  try {
    const prefix = notesPrefix() + graphId + '_';
    const keys = Object.keys(localStorage);
    keys.forEach(key => {
      if (key.startsWith(prefix)) {
        const nodeId = key.substring(notesPrefix().length);
        const note = localStorage.getItem(key);
        if (note !== null) {
          result[nodeId] = note;
        }
      }
    });
  } catch (e) {
    console.warn('localStorage 获取图谱笔记失败:', e);
  }
  return result;
}

/** Re-key temp_new notes for a graph after its save response returns an ID. */
export function remapGraphNotes(sourceGraphId: string, graphId: string, notes: Record<string, string>): Record<string, string> {
  const result: Record<string, string> = {};
  for (const [nodeId, note] of Object.entries(notes)) {
    if (nodeId.startsWith(`${sourceGraphId}_`)) {
      result[graphId + nodeId.slice(sourceGraphId.length)] = note;
    }
  }
  return result;
}

/** Keep the only local copy until the server accepts every note. */
export async function persistGraphNotes(
  graphId: string,
  save: (graphId: string, notes: Record<string, string>) => Promise<void>,
  sourceGraphId?: string,
  allowedNodeIds?: ReadonlySet<string>,
): Promise<boolean> {
  if (!graphId || graphId.startsWith('temp_')) return false;
  const sourceNotes = sourceGraphId && allowedNodeIds
    ? Object.fromEntries(Object.entries(getGraphNotes(sourceGraphId)).filter(([nodeId]) =>
        allowedNodeIds.has(nodeId.slice(sourceGraphId.length + 1))))
    : {};
  const remapped = sourceGraphId ? remapGraphNotes(sourceGraphId, graphId, sourceNotes) : {};
  const notes = Object.fromEntries(Object.entries({ ...remapped, ...getGraphNotes(graphId) })
    .filter(([nodeId]) => !allowedNodeIds || allowedNodeIds.has(nodeId.slice(graphId.length + 1)))
    .map(([nodeId, note]) => [nodeId, normalizeNoteContent(note)]));
  if (Object.keys(notes).length === 0) return true;
  try {
    await save(graphId, notes);
    Object.keys(notes).forEach(removeNote);
    if (sourceGraphId) Object.keys(sourceNotes).forEach(removeNote);
    return true;
  } catch {
    // The graph may have been saved already. Copy before removing temp notes;
    // if local storage fails, the original temp copy remains intact.
    if (sourceGraphId && setNotes(remapped)) Object.keys(sourceNotes).forEach(removeNote);
    return false;
  }
}

/**
 * 检查节点是否有本地笔记
 * @param nodeId 完整节点ID
 */
export function hasLocalNote(nodeId: string): boolean {
  try {
    const note = localStorage.getItem(notesPrefix() + nodeId);
    return !!note && note.trim().length > 0;
  } catch {
    return false;
  }
}
