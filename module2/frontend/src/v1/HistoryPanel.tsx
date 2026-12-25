import { useEffect, useState } from 'react';
import { getApiErrorMessage, graphV1Api, pythonGraphService } from '../services/api';
import { privateStorageKey } from '../utils/privateStorage';
import type { GraphChangeSet } from './changeSetTypes';
import type { AnnotationCheckpoint, HistoryDomain, HistoryItem, KnowledgeDiff,
  HistoryEvidence, RestoreObject, StudioRestoreTarget, ViewCheckpoint } from './historyTypes';
import type { GraphSnapshot } from './types';

interface Props {
  graphId: string;
  current: GraphSnapshot;
  canRestore: boolean;
  onPreview: (snapshot: GraphSnapshot | null, revision: number | null) => void;
  onCandidate: (changeSet: GraphChangeSet | StudioRestoreTarget) => void;
  onRestored: () => void;
  onClose: () => void;
}

const domainNames: Record<HistoryDomain, string> = {
  KNOWLEDGE: '知识', ANNOTATION: '笔记', VIEW: '布局',
};

export function HistoryPanel({ graphId, current, canRestore, onPreview, onCandidate,
  onRestored, onClose }: Props) {
  const [domain, setDomain] = useState<HistoryDomain>('KNOWLEDGE');
  const [items, setItems] = useState<HistoryItem[]>([]);
  const [revision, setRevision] = useState<number | null>(null);
  const [diff, setDiff] = useState<KnowledgeDiff | null>(null);
  const [evidence, setEvidence] = useState<HistoryEvidence[] | null>(null);
  const [annotations, setAnnotations] = useState<AnnotationCheckpoint | null>(null);
  const [view, setView] = useState<ViewCheckpoint | null>(null);
  const [busy, setBusy] = useState(false);
  const [hasMore, setHasMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [picked, setPicked] = useState<{ revision: number | null; objects: RestoreObject[] }>({ revision: null, objects: [] });
  const [historyNames, setHistoryNames] = useState<Record<string, string>>({});
  const chosen = picked.revision === revision ? picked.objects : [];

  useEffect(() => {
    let active = true;
    setItems([]); setRevision(null); setError(null); setHasMore(false); onPreview(null, null);
    graphV1Api.historyList(graphId, domain).then(value => {
      if (!active) return;
      setItems(value);
      setHasMore(value.length === 50);
      const currentRevision = domain === 'KNOWLEDGE' ? current.graph.knowledgeRevision
        : domain === 'ANNOTATION' ? current.graph.annotationRevision : current.graph.viewRevision;
      setRevision(value.find(item => item.revision < currentRevision)?.revision
        ?? value[0]?.revision ?? null);
    }).catch(reason => { if (active) setError(getApiErrorMessage(reason)); });
    return () => { active = false; };
  }, [graphId, domain, current.graph.knowledgeRevision, current.graph.annotationRevision,
    current.graph.viewRevision, onPreview]);

  useEffect(() => {
    if (revision === null) return;
    let active = true;
    setError(null); setDiff(null); setEvidence(null); setAnnotations(null); setView(null);
    if (domain === 'KNOWLEDGE') {
      void Promise.all([graphV1Api.historyPreview(graphId, revision), graphV1Api.historyDiff(graphId, revision)])
        .then(([preview, changes]) => { if (active) {
          onPreview(preview.snapshot, revision); setDiff(changes); setEvidence(preview.evidence);
          setHistoryNames(Object.fromEntries([
            ...[...preview.snapshot.concepts, ...preview.snapshot.relations].map(item => [item.id, item.label]),
            ...(preview.assertionHistory?.assertions ?? []).map(item => [item.id, item.description ?? item.id]),
          ]));
        } }).catch(reason => { if (active) setError(getApiErrorMessage(reason)); });
    } else {
      onPreview(null, null);
      const query = domain === 'ANNOTATION'
        ? graphV1Api.annotationCheckpoint(graphId, revision).then(value => { if (active) setAnnotations(value); })
        : graphV1Api.viewCheckpoint(graphId, revision).then(value => { if (active) setView(value); });
      void query.catch(reason => { if (active) setError(getApiErrorMessage(reason)); });
    }
    return () => { active = false; };
  }, [graphId, domain, revision, onPreview]);

  const intent = (keySuffix: string, expectedRevision: number) => {
    const key = privateStorageKey(`v1-history-restore-${graphId}-${keySuffix}`);
    const raw = localStorage.getItem(key);
    const prior: unknown = raw ? JSON.parse(raw) : null;
    if (prior && typeof prior === 'object' && 'id' in prior && 'expectedRevision' in prior
      && typeof prior.id === 'string' && typeof prior.expectedRevision === 'number')
      return { key, id: prior.id, expectedRevision: prior.expectedRevision };
    if (raw) throw new Error('历史恢复请求身份损坏；请先核对服务端状态。');
    const request = { key, id: crypto.randomUUID(), expectedRevision };
    localStorage.setItem(key, JSON.stringify({ id: request.id, expectedRevision }));
    return request;
  };

  const restoreKnowledge = async (kind: 'CONCEPT' | 'RELATION', id: string) => {
    if (revision === null || !canRestore || busy) return;
    if (!window.confirm(`将 ${kind === 'CONCEPT' ? '概念' : '关系'} ${id.slice(0, 8)} 的历史状态提交为候选审核？`)) return;
    setBusy(true); setError(null);
    try {
      const request = intent(`knowledge-${revision}-${kind}-${id}`, current.graph.knowledgeRevision);
      const candidate = await graphV1Api.restoreCandidate(graphId, revision, kind, id,
        request.expectedRevision, request.id);
      localStorage.removeItem(request.key);
      onCandidate(candidate);
    } catch (reason) { setError(`恢复候选创建结果未确认；请求身份已保留，可重试核对。${getApiErrorMessage(reason)}`); }
    finally { setBusy(false); }
  };

  const restoreSelection = async () => {
    if (revision === null || !chosen.length || !canRestore || busy) return;
    setBusy(true); setError(null);
    try {
      const objects = [...chosen].sort((a, b) => a.entityId.localeCompare(b.entityId));
      const request = intent(`joint-${revision}-${objects.map(item => item.entityId).join('-')}`, current.graph.knowledgeRevision);
      const candidate = await graphV1Api.restoreObjects(graphId, revision, objects, request.expectedRevision, request.id);
      localStorage.removeItem(request.key);
      onCandidate(candidate);
    } catch (reason) { setError(getApiErrorMessage(reason)); }
    finally { setBusy(false); }
  };

  const restoreAnnotation = async (conceptId: string) => {
    if (revision === null || !canRestore || busy) return;
    if (!window.confirm('恢复该时刻的笔记内容？这会创建新的笔记修订。')) return;
    setBusy(true); setError(null);
    try {
      const request = intent(`annotation-${revision}-${conceptId}`, current.graph.annotationRevision);
      await graphV1Api.restoreAnnotation(graphId, revision, conceptId,
        request.expectedRevision, request.id);
      localStorage.removeItem(request.key); onRestored();
    } catch (reason) { setError(`笔记恢复结果未确认；请求身份已保留，可重试核对。${getApiErrorMessage(reason)}`); }
    finally { setBusy(false); }
  };

  const restoreView = async () => {
    if (revision === null || !canRestore || busy) return;
    if (!window.confirm('用此布局检查点替换当前所有人工坐标？当前布局会保留在历史中。')) return;
    setBusy(true); setError(null);
    try {
      const request = intent(`view-${revision}`, current.graph.viewRevision);
      await graphV1Api.restoreView(graphId, revision, request.expectedRevision, request.id);
      localStorage.removeItem(request.key); onRestored();
    } catch (reason) { setError(`布局恢复结果未确认；请求身份已保留，可重试核对。${getApiErrorMessage(reason)}`); }
    finally { setBusy(false); }
  };

  const selected = items.find(item => item.revision === revision);
  const knowledgeIds = diff ? [
    ...new Set([...diff.concepts.added, ...diff.concepts.removed, ...diff.concepts.changed]),
  ] : [];
  const relationIds = diff ? [
    ...new Set([...diff.relations.added, ...diff.relations.removed, ...diff.relations.changed]),
  ] : [];
  const assertionIds = diff?.assertions?.facts ?
    [...new Set([...diff.assertions.facts.added, ...diff.assertions.facts.removed, ...diff.assertions.facts.changed])] : [];
  const candidates: { kind: RestoreObject['entityKind']; label: string; ids: string[] }[] = [
    { kind: 'CONCEPT', label: '概念', ids: knowledgeIds },
    { kind: 'RELATION', label: '关系', ids: relationIds },
    { kind: 'ASSERTION', label: '断言', ids: assertionIds },
  ];

  return <aside className="v1-inspector v1-history-panel" aria-label="知识历史">
    <div className="v1-history-head"><h2>历史与恢复</h2><button type="button" onClick={onClose}>返回编辑</button></div>
    <div className="v1-history-domains" role="group" aria-label="版本域">
      {(['KNOWLEDGE', 'ANNOTATION', 'VIEW'] as const).map(value => <button key={value} type="button"
        aria-pressed={domain === value} onClick={() => setDomain(value)}>{domainNames[value]}</button>)}
    </div>
    <label htmlFor="v1-history-revision">{domainNames[domain]}修订</label>
    <select id="v1-history-revision" value={revision ?? ''}
      onChange={event => setRevision(Number(event.target.value))} disabled={!items.length}>
      {items.map(item => <option key={item.revision} value={item.revision}>
        V{item.revision} · {new Date(item.createdAt).toLocaleString()} · {item.summary}
      </option>)}
    </select>
    {hasMore && <button type="button" disabled={busy} onClick={() => {
      const before = items.at(-1)?.revision;
      if (before === undefined) return;
      setBusy(true);
      graphV1Api.historyList(graphId, domain, before).then(older => {
        setItems(currentItems => [...currentItems, ...older]); setHasMore(older.length === 50);
      }).catch(reason => setError(getApiErrorMessage(reason))).finally(() => setBusy(false));
    }}>加载更早修订</button>}
    {!items.length && <p>当前版本域暂无历史检查点。</p>}
    {selected && <p className="v1-history-summary">{selected.summary}
      {selected.changeSetId && <> · ChangeSet {selected.changeSetId.slice(0, 8)}</>}</p>}
    {error && <p role="alert">{error}</p>}
    {!canRestore && <p>存在未同步编辑或本标签页只读；恢复操作已暂停。</p>}
    {domain === 'KNOWLEDGE' && revision !== null && <>
      <p>左侧画布为知识 V{revision} 的只读预览；坐标使用当前 View 布局。</p>
      {evidence && <details><summary>该修订关联证据 {evidence.length} 条</summary>
        {evidence.map(item => <p key={item.id}>
          {item.locator || item.sourceId} · {item.verificationStatus}
          {item.conceptId && ` · 概念 ${item.conceptId.slice(0, 8)}`}
          {item.relationId && ` · 关系 ${item.relationId.slice(0, 8)}`}
        </p>)}
      </details>}
      {diff && <>
        <h3>相对于当前版本的差异</h3>
        <p>概念：当前新增 {diff.concepts.added.length}、历史中存在但当前缺失 {diff.concepts.removed.length}、字段变化 {diff.concepts.changed.length}</p>
        <p>关系：当前新增 {diff.relations.added.length}、历史中存在但当前缺失 {diff.relations.removed.length}、字段变化 {diff.relations.changed.length}</p>
        {pythonGraphService ? <>
          {candidates.filter(group => group.ids.length).map(group => <fieldset key={group.kind}>
            <legend>{group.label} · {group.ids.length}</legend>
            {group.ids.map(id => {
              const title = current.concepts.find(item => item.id === id)?.label
                || current.relations.find(item => item.id === id)?.label || historyNames[id] || id.slice(0, 8);
              const checked = chosen.some(item => item.entityId === id && item.entityKind === group.kind);
              return <label key={id} className="v1-history-restore">
                <input type="checkbox" aria-label={`选择${group.label} ${title}`} checked={checked} disabled={!canRestore || busy}
                  onChange={event => setPicked({ revision, objects: event.target.checked
                    ? [...chosen, { entityId: id, entityKind: group.kind }]
                    : chosen.filter(item => item.entityId !== id || item.entityKind !== group.kind) })} />
                {title}
              </label>;
            })}
          </fieldset>)}
          <button type="button" disabled={!canRestore || busy || !chosen.length}
            onClick={() => void restoreSelection()}>生成联合恢复候选</button>
        </> : <>{knowledgeIds.map(id => <button className="v1-history-restore" key={id} type="button"
          disabled={!canRestore || busy} onClick={() => void restoreKnowledge('CONCEPT', id)}>
          恢复概念 {current.concepts.find(item => item.id === id)?.label ?? id.slice(0, 8)}
        </button>)}
        {relationIds.map(id => <button className="v1-history-restore" key={id} type="button"
          disabled={!canRestore || busy} onClick={() => void restoreKnowledge('RELATION', id)}>
          恢复关系 {current.relations.find(item => item.id === id)?.label || id.slice(0, 8)}
        </button>)}</>}
      </>}
    </>}
    {domain === 'ANNOTATION' && annotations && <>
      <p>笔记历史独立于知识修订。选择概念可恢复该时刻的内容，空内容表示清空。</p>
      {current.concepts.map(concept => {
        const historical = annotations.annotations.find(item => item.conceptId === concept.id);
        return <div className="v1-history-note" key={concept.id}>
          <strong>{concept.label}</strong><pre>{historical?.content ?? '（空笔记）'}</pre>
          <button type="button" disabled={!canRestore || busy}
            onClick={() => void restoreAnnotation(concept.id)}>恢复此笔记</button>
        </div>;
      })}
    </>}
    {domain === 'VIEW' && view && <>
      <p>此检查点包含 {view.positions.length} 个坐标。恢复会替换当前默认 View 的全部人工坐标，知识修订保持不变。</p>
      <button type="button" disabled={!canRestore || busy} onClick={() => void restoreView()}>恢复布局检查点</button>
    </>}
  </aside>;
}
