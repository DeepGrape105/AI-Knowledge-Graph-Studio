import { startTransition, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { getApiErrorMessage, graphV1Api } from '../services/api';
import { privateStorageKey } from '../utils/privateStorage';
import { applyCommand, coalesceUnsentMove, errorCategory, expectedRevisionFor, inverseCommand,
  revisionField, type EditCommand, type QueuedCommand } from './commands';
import type { GraphSnapshot } from './types';
import { outboxKey, readOutbox, writeOutbox } from './outbox';

type Status = 'loading' | 'saved' | 'pending' | 'saving' | 'failed' | 'conflict' | 'readonly';
function missingEndpoint(snapshot: GraphSnapshot, command: EditCommand) {
  if (command.kind !== 'createRelation') return false;
  const { sourceConceptId, targetConceptId } = command.relation;
  return [sourceConceptId, targetConceptId].some(id => !snapshot.concepts.some(c => c.id === id));
}

interface HistoryEntry { forward: EditCommand; inverse: EditCommand; cancelled?: boolean }
const pendingKey = (graphId: string) => privateStorageKey(`v1-pending-${graphId}`);

function readPending(graphId: string): QueuedCommand[] {
    const raw = localStorage.getItem(pendingKey(graphId));
    const value: unknown = raw ? JSON.parse(raw) : [];
    if (!Array.isArray(value)) throw new Error('Invalid local draft');
    return value.map(item => {
      if (item && typeof item.expectedRevision === 'number' && item.command?.kind)
        return [{ ...(item as QueuedCommand), operationId: item.operationId ?? crypto.randomUUID() }];
      // Earlier local drafts have no durable revision. Preserve them, but require manual conflict resolution.
      if (item && typeof item.kind === 'string') return [{ operationId: crypto.randomUUID(),
        command: item as EditCommand, expectedRevision: -1, attempted: true }];
      throw new Error('Unrecognized local draft');
    }).flat();
}

function writePending(graphId: string, commands: QueuedCommand[]) {
  if (commands.length) localStorage.setItem(pendingKey(graphId), JSON.stringify(commands));
  else localStorage.removeItem(pendingKey(graphId));
}

function increment(snapshot: GraphSnapshot, command: EditCommand): GraphSnapshot {
  const next = applyCommand(snapshot, command);
  const field = revisionField(command);
  return { ...next, graph: { ...next.graph, [field]: next.graph[field] + 1 } };
}

async function send(graphId: string, snapshot: GraphSnapshot, command: EditCommand, operationId: string): Promise<void> {
  const knowledge = snapshot.graph.knowledgeRevision;
  const annotation = snapshot.graph.annotationRevision;
  const view = snapshot.graph.viewRevision;
  switch (command.kind) {
    case 'createConcept': await graphV1Api.createConcept(graphId, command.concept, knowledge, operationId); break;
    case 'updateConcept': await graphV1Api.updateConcept(graphId, command.concept, knowledge, operationId); break;
    case 'deleteConcept': await graphV1Api.deleteConcept(graphId, command.id, knowledge, operationId); break;
    case 'restoreConcept': await graphV1Api.restoreConcept(graphId, command.concept.id, knowledge, operationId); break;
    case 'createRelation': await graphV1Api.createRelation(graphId, command.relation, knowledge, operationId); break;
    case 'updateRelation': await graphV1Api.updateRelation(graphId, command.relation, knowledge, operationId); break;
    case 'deleteRelation': await graphV1Api.deleteRelation(graphId, command.id, knowledge, operationId); break;
    case 'restoreRelation': await graphV1Api.restoreRelation(graphId, command.relation.id, knowledge, operationId); break;
    case 'moveConcept': await graphV1Api.savePosition(graphId, command.position.conceptId,
      command.position.x, command.position.y, view, operationId); break;
    case 'layoutPositions': await graphV1Api.saveLayout(graphId, command.positions,
      command.removeIds, view, operationId); break;
    case 'updateAnnotation': await graphV1Api.saveAnnotation(graphId, command.conceptId, command.content, annotation, operationId); break;
  }
}

function statusForError(error: unknown): Status {
  const code = typeof error === 'object' && error !== null && 'response' in error
    ? (error as { response?: { status?: number } }).response?.status : undefined;
  return errorCategory(code) === 'conflict' ? 'conflict' : 'failed';
}

function describeError(error: unknown): string {
  const code = typeof error === 'object' && error !== null && 'response' in error
    ? (error as { response?: { status?: number } }).response?.status : undefined;
  const label = code === 400 ? '请求校验失败' : code === 403 ? '无访问权限' : code === 404 ? '图谱或实体不存在'
    : code === 409 ? '版本冲突' : code && code >= 500 ? '服务端保存失败' : '网络或请求失败';
  return `${label}：${getApiErrorMessage(error)}`;
}

/** One serial writer per mounted graph. Pending commands are held per account and graph. */
export function useGraphEdits(graphId: string | null, reloadKey: number) {
  const [confirmed, setConfirmed] = useState<GraphSnapshot | null>(null);
  const [pending, setPending] = useState<QueuedCommand[]>([]);
  const [status, setStatus] = useState<Status>('loading');
  const [error, setError] = useState<string | null>(null);
  const [writer, setWriter] = useState(false);
  const writerRef = useRef(false);
  const persistRef = useRef<Promise<void>>(Promise.resolve());
  const confirmedRef = useRef<GraphSnapshot | null>(null);
  const pendingRef = useRef<QueuedCommand[]>([]);
  const runningRef = useRef<number | null>(null);
  const sessionRef = useRef(0);
  const requestRef = useRef(0);
  const undoRef = useRef<HistoryEntry[]>([]);
  const redoRef = useRef<HistoryEntry[]>([]);
  const draftReadErrorRef = useRef(false);
  const recoveryNeededRef = useRef(false);
  const [, historyChanged] = useState(0);

  const persist = useCallback((id: string, queue: QueuedCommand[], snapshot: GraphSnapshot | null) => {
    const result = persistRef.current.then(() => writeOutbox(id, queue, snapshot));
    persistRef.current = result.catch(() => undefined);
    return result;
  }, []);

  useEffect(() => {
    writerRef.current = false;
    setWriter(false);
    if (!graphId) return;
    let active = true;
    let release: (() => void) | null = null;
    if (!navigator.locks) {
      setStatus('readonly'); setError('浏览器不支持 Web Locks；为避免多标签页重复写入，当前图谱只读。');
      return;
    }
    void navigator.locks.request(outboxKey(graphId), { ifAvailable: true }, async lock => {
      if (!active) return;
      if (!lock) {
        setStatus('readonly'); setError('另一标签页正在编辑此图谱；当前标签页只读。');
        return;
      }
      writerRef.current = true; setWriter(true);
      await new Promise<void>(resolve => { release = resolve; });
    }).catch(() => {
      if (active) { setStatus('readonly'); setError('无法取得图谱写入协调权限；当前标签页只读。'); }
    });
    return () => { active = false; writerRef.current = false; release?.(); };
  }, [graphId]);

  const setQueue = useCallback((id: string, value: QueuedCommand[], phase: 'enqueue' | 'ack' = 'enqueue',
    deferRender = false) => {
    try {
      writePending(id, value);
    } catch {
      setStatus('failed');
      setError(phase === 'ack'
        ? '服务端操作结果需要核对，但本地草稿状态更新失败；请检查浏览器存储后重试核对。'
        : '本地草稿写入失败；本次操作未安全入队。请检查浏览器存储空间或权限后重试。');
      return false;
    }
    pendingRef.current = value;
    if (deferRender) startTransition(() => setPending(value));
    else setPending(value);
    return true;
  }, []);

  useEffect(() => {
    const session = ++sessionRef.current;
    const request = ++requestRef.current;
    const controller = new AbortController();
    confirmedRef.current = null;
    setConfirmed(null);
    setError(null);
    undoRef.current = [];
    redoRef.current = [];
    recoveryNeededRef.current = false;
    historyChanged(value => value + 1);
    if (!graphId) { setPending([]); pendingRef.current = []; setStatus('saved'); return; }
    let saved: QueuedCommand[] = [];
    draftReadErrorRef.current = false;
    try { saved = readPending(graphId); }
    catch {
      draftReadErrorRef.current = true;
      setError('本地草稿无法读取；请检查浏览器存储。为保护已有草稿，当前图谱已暂停写入。');
    }
    pendingRef.current = saved;
    setPending(saved);
    setStatus('loading');
    void readOutbox(graphId).then(record => {
      if (session !== sessionRef.current || request !== requestRef.current) return;
      if (record?.confirmed?.graph.id === graphId) {
        confirmedRef.current = record.confirmed;
        setConfirmed(record.confirmed);
      }
      // The synchronous local draft is the crash-safe bridge until IndexedDB commits.
      const restored = saved.length ? saved : record?.queue ?? [];
      pendingRef.current = restored; setPending(restored);
      recoveryNeededRef.current = restored.length > 0;
      if (record && !saved.length && restored.length) writePending(graphId, restored);
      if (record?.confirmed && restored.length) setStatus('pending');
    }).catch(() => {
      if (session !== sessionRef.current) return;
      draftReadErrorRef.current = true;
      setStatus('failed');
      setError('IndexedDB 队列无法读取；为保护未同步操作，当前图谱暂停写入。');
    }).finally(() => { if (session === sessionRef.current) void graphV1Api.load(graphId, controller.signal).then(snapshot => {
      if (session !== sessionRef.current || request !== requestRef.current || snapshot.graph.id !== graphId) return;
      confirmedRef.current = snapshot;
      setConfirmed(snapshot);
      setStatus(draftReadErrorRef.current ? 'failed' : !writerRef.current ? 'readonly'
        : pendingRef.current.length ? 'pending' : 'saved');
      if (writerRef.current) void persist(graphId, pendingRef.current, snapshot).catch(() => {
        setStatus('failed'); setError('服务端已读取，但 IndexedDB 快照保存失败。');
      });
    }).catch(reason => {
      if (session === sessionRef.current && request === requestRef.current && !controller.signal.aborted) {
        setError(`服务端读取失败；若有本机快照，仅供恢复草稿：${getApiErrorMessage(reason)}`); setStatus('failed');
      }
    }); });
    return () => { controller.abort(); if (sessionRef.current === session) sessionRef.current = session + 1; };
  }, [graphId, reloadKey, persist]);

  const flush = useCallback(async (id: string, session: number) => {
    if (!writerRef.current || draftReadErrorRef.current || runningRef.current === session) return;
    runningRef.current = session;
    try {
      while (session === sessionRef.current && pendingRef.current.length && confirmedRef.current) {
        const { command, expectedRevision, operationId } = pendingRef.current[0];
        const field = revisionField(command);
        if (confirmedRef.current.graph[field] !== expectedRevision) {
          setStatus('conflict'); setError('服务端版本已变化；草稿保留，不能自动覆盖。'); return;
        }
        if (!setQueue(id, [{ ...pendingRef.current[0], attempted: true }, ...pendingRef.current.slice(1)],
          'enqueue', command.kind === 'moveConcept')) return;
        try { await persist(id, pendingRef.current, confirmedRef.current); }
        catch { setStatus('failed'); setError('操作未能写入 IndexedDB；本次请求没有发送。'); return; }
        if (command.kind === 'moveConcept') startTransition(() => setStatus('saving'));
        else setStatus('saving');
        setError(null);
        try {
          await send(id, confirmedRef.current, command, operationId);
        } catch (reason) {
          if (session === sessionRef.current) {
            setStatus(statusForError(reason));
            setError(describeError(reason));
          }
          return;
        }
        if (session !== sessionRef.current) return;
        const next = increment(confirmedRef.current, command);
        confirmedRef.current = next;
        setConfirmed(next);
        if (!setQueue(id, pendingRef.current.slice(1), 'ack')) return;
        try { await persist(id, pendingRef.current, next); }
        catch { setStatus('failed'); setError('服务端已提交，但 IndexedDB 确认记录失败；请核对服务端。'); return; }
      }
      if (session === sessionRef.current) setStatus('saved');
    } finally { if (runningRef.current === session) runningRef.current = null; }
  }, [persist, setQueue]);

  const draft = useMemo(() => confirmed ? pending.reduce((current, item) =>
    applyCommand(current, item.command), confirmed) : null, [confirmed, pending]);

  const enqueue = useCallback((command: EditCommand, record = true, priorNote = '') => {
    if (!graphId || !confirmedRef.current || draftReadErrorRef.current || !writerRef.current) return false;
    const current = pendingRef.current.reduce((state, item) => applyCommand(state, item.command), confirmedRef.current);
    if (missingEndpoint(current, command)) {
      setError('请先将连线两端的概念应用到正式图谱，再进行连线。');
      return false;
    }
    const inverse = inverseCommand(current, command, priorNote);
    const coalesced = record && undoRef.current.at(-1)?.forward === pendingRef.current.at(-1)?.command
      ? coalesceUnsentMove(pendingRef.current, command) : null;
    const expectedRevision = expectedRevisionFor(confirmedRef.current, pendingRef.current, command);
    const next = coalesced ?? [...pendingRef.current,
      { operationId: crypto.randomUUID(), command, expectedRevision }];
    const deferRender = command.kind === 'moveConcept';
    if (!setQueue(graphId, next, 'enqueue', deferRender)) return false;
    if (coalesced && undoRef.current.length) {
      undoRef.current[undoRef.current.length - 1].forward = command;
      redoRef.current = [];
    } else if (record && inverse) {
      undoRef.current.push({ forward: command, inverse });
      redoRef.current = [];
      if (deferRender) startTransition(() => historyChanged(value => value + 1));
      else historyChanged(value => value + 1);
    }
    if (deferRender) startTransition(() => setStatus('pending'));
    else setStatus('pending');
    const session = sessionRef.current;
    void persist(graphId, next, confirmedRef.current).then(() => {
      if (session === sessionRef.current) void flush(graphId, session);
    }).catch(() => { if (session === sessionRef.current) {
      setStatus('failed'); setError('操作未能写入 IndexedDB；请求没有发送，localStorage 草稿仍保留。');
    } });
    return true;
  }, [graphId, flush, persist, setQueue]);

  const undo = useCallback(() => {
    if (!graphId || !confirmedRef.current || runningRef.current === sessionRef.current) return;
    const entry = undoRef.current.pop();
    if (!entry) return;
    const queue = pendingRef.current;
    if (queue.length && queue.at(-1)?.command === entry.forward && queue.at(-1)?.attempted) {
      undoRef.current.push(entry);
      setStatus('failed'); setError('该操作结果尚未确认，请先核对服务端，再进行撤销。');
      return;
    }
    if (queue.length && queue.at(-1)?.command === entry.forward) {
      if (!setQueue(graphId, queue.slice(0, -1))) { undoRef.current.push(entry); return; }
      void persist(graphId, pendingRef.current, confirmedRef.current).catch(() => {
        setStatus('failed'); setError('撤销的本地队列状态未能写入 IndexedDB，请刷新后核对。');
      });
      setStatus(queue.length > 1 ? 'pending' : 'saved');
      entry.cancelled = true;
    } else if (!enqueue(entry.inverse, false)) { undoRef.current.push(entry); return; }
    redoRef.current.push(entry);
    historyChanged(value => value + 1);
  }, [graphId, enqueue, persist, setQueue]);

  const redo = useCallback(() => {
    if (runningRef.current === sessionRef.current) return;
    const entry = redoRef.current.pop();
    if (!entry) return;
    const forward = !entry.cancelled && entry.forward.kind === 'createConcept'
      ? { kind: 'restoreConcept' as const, concept: entry.forward.concept, relations: [] }
      : !entry.cancelled && entry.forward.kind === 'createRelation'
        ? { kind: 'restoreRelation' as const, relation: entry.forward.relation }
        : entry.forward;
    if (!enqueue(forward, false)) { redoRef.current.push(entry); return; }
    entry.cancelled = false;
    undoRef.current.push(entry);
    historyChanged(value => value + 1);
  }, [enqueue]);

  const retry = useCallback(async () => {
    if (!graphId || !confirmedRef.current || !pendingRef.current.length || draftReadErrorRef.current || !writerRef.current) return;
    const session = sessionRef.current;
    setStatus('loading');
    try {
      const fresh = await graphV1Api.load(graphId);
      if (session !== sessionRef.current || fresh.graph.id !== graphId) return;
      const { command, expectedRevision, operationId } = pendingRef.current[0];
      const field = revisionField(command);
      const receipt = await graphV1Api.editReceipt(graphId, operationId);
      if (session !== sessionRef.current) return;
      if (receipt && receipt.resultRevision !== expectedRevision + 1) {
        setStatus('conflict'); setError('操作回执与草稿版本不一致；请人工核对。'); return;
      }
      if (!receipt && fresh.graph[field] !== expectedRevision) {
        setStatus('conflict'); setError('服务端版本已变化；草稿已保留，请人工核对后重新读取。'); return;
      }
      confirmedRef.current = fresh; setConfirmed(fresh);
      if (receipt) {
        if (!setQueue(graphId, pendingRef.current.slice(1), 'ack')) return;
        await persist(graphId, pendingRef.current, fresh);
      }
      if (pendingRef.current.length) void flush(graphId, session);
      else { setStatus('saved'); setError(null); }
    } catch (reason) {
      if (session === sessionRef.current) { setStatus(statusForError(reason)); setError(getApiErrorMessage(reason)); }
    }
  }, [graphId, flush, persist, setQueue]);

  useEffect(() => {
    if (writer && status === 'readonly' && confirmedRef.current && !draftReadErrorRef.current)
      setStatus(pendingRef.current.length ? 'pending' : 'saved');
  }, [writer, status]);

  useEffect(() => {
    if (writer && graphId && confirmedRef.current && pendingRef.current.length
      && recoveryNeededRef.current && !draftReadErrorRef.current) {
      recoveryNeededRef.current = false;
      void retry();
    }
  }, [writer, graphId, confirmed, retry]);

  const brokenLink = status === 'failed' && confirmed && !draftReadErrorRef.current &&
    pending.length === 1 && missingEndpoint(confirmed, pending[0].command) ? pending[0] : null;
  const discardConflict = useCallback(async () => {
    if (!graphId || !writerRef.current || (!brokenLink && status !== 'conflict') ||
        runningRef.current === sessionRef.current || draftReadErrorRef.current) return;
    const queue = pendingRef.current;
    if (brokenLink && (queue.length !== 1 || queue[0] !== brokenLink)) return;
    if (!window.confirm(brokenLink ? '放弃这条未保存的连线并重新读取图谱？候选审核的勾选会保留。'
      : '放弃此图谱全部未同步操作并重新读取服务端？本机草稿将被清除。')) return;
    const session = sessionRef.current;
    try {
      const fresh = await graphV1Api.load(graphId);
      if (session !== sessionRef.current || fresh.graph.id !== graphId) return;
      if (queue !== pendingRef.current || !writerRef.current || runningRef.current === session) return;
      if (brokenLink && !missingEndpoint(fresh, brokenLink.command)) {
        setError('连线端点已恢复，请重试保存。'); return;
      }
      if (!setQueue(graphId, [], 'ack')) return;
      await persist(graphId, [], fresh);
      confirmedRef.current = fresh; setConfirmed(fresh);
      undoRef.current = []; redoRef.current = []; historyChanged(value => value + 1);
      setStatus('saved'); setError(null);
    } catch (reason) { if (session === sessionRef.current) {
      setStatus('failed'); setError(`冲突草稿未能安全清理：${getApiErrorMessage(reason)}`);
    } }
  }, [graphId, status, persist, setQueue, brokenLink]);

  return { snapshot: draft, confirmed, pending, status, error, writer, enqueue, undo, redo, retry, discardConflict, brokenLink,
    canUndo: undoRef.current.length > 0 && runningRef.current !== sessionRef.current &&
      !(pendingRef.current.at(-1)?.command === undoRef.current.at(-1)?.forward && pendingRef.current.at(-1)?.attempted),
    canRedo: redoRef.current.length > 0 && runningRef.current !== sessionRef.current };
}
