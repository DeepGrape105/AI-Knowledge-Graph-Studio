import { useEffect, useRef, useState, type FormEvent } from 'react';
import { studioApi } from './studioApi';

interface Binding {
  bindingId?: string;
  evidenceId: string;
  excerpt: string | null;
  locator: string;
  participantRelationId: string | null;
  relationType: string;
}

export interface AssertionSnapshot {
  id: string;
  entityVersion: number;
  knowledgeRevision?: number;
  description: string | null;
  deleted: boolean;
  participants: { id: string; role: string; mentionText: string }[];
  relations: { id: string; fromParticipantId: string; toParticipantId: string; predicate: string }[];
  evidenceBindings: Binding[];
}

interface Assertion {
  id: string;
  description: string | null;
  entity_version: number;
  deleted: boolean;
}

interface Version { entity_version: number; knowledge_revision: number }
interface Changes {
  description?: { from: string | null; to: string | null };
  deleted?: { from: boolean; to: boolean };
  participants: Delta;
  relations: Delta;
  evidenceBindings: Delta;
}
interface Delta { added: unknown[]; removed: unknown[]; modified: unknown[] }
interface Preview {
  current: AssertionSnapshot;
  target: AssertionSnapshot;
  changes: Changes;
  preview_hash: string;
  dependencies: {
    blockers: { message: string; concept_id?: string; binding_id?: string }[];
    evidence: Record<string, { source_name: string | null }>;
  };
}

function DeltaSummary({ title, delta }: { title: string; delta: Delta }) {
  return <p>{title} · 新增 {delta.added.length} · 移除 {delta.removed.length} · 修改 {delta.modified.length}</p>;
}

function Aggregate({ value, title, showBindings = false }: {
  value: AssertionSnapshot; title: string; showBindings?: boolean;
}) {
  const mentions = new Map(value.participants.map(item => [item.id, item.mentionText]));
  return <details open>
    <summary>{title} · 断言版本 {value.entityVersion}{value.deleted && ' · 已删除'}</summary>
    <p>{value.description || '无说明'}</p>
    {value.participants.map(item => <small key={item.id}>{item.role} · {item.mentionText}</small>)}
    {value.relations.map(item => <small key={item.id}>
      {mentions.get(item.fromParticipantId)} · {item.predicate} · {mentions.get(item.toParticipantId)}
    </small>)}
    {showBindings && value.evidenceBindings.map((binding, index) =>
      <blockquote key={`${binding.evidenceId}:${index}`}>
        <small>{binding.participantRelationId ? '内部关系' : '断言事实'} · {binding.relationType} · {binding.locator}</small>
        {binding.excerpt}
      </blockquote>)}
  </details>;
}

export function StudioAssertionHistory({ graphUrl, chatUrl, onClose, onCreated }: {
  graphUrl: string; chatUrl: string; onClose: () => void; onCreated: (taskId: string) => void;
}) {
  const [query, setQuery] = useState('');
  const [search, setSearch] = useState({ q: '', nonce: 0 });
  const [assertions, setAssertions] = useState<Assertion[]>([]);
  const [assertionId, setAssertionId] = useState('');
  const [versions, setVersions] = useState<Version[]>([]);
  const [version, setVersion] = useState('');
  const [preview, setPreview] = useState<Preview | null>(null);
  const [previewNonce, setPreviewNonce] = useState(0);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const request = useRef<{ key: string; id: string } | null>(null);
  const assertionUrl = assertionId && `${graphUrl}/assertions/${assertionId}`;
  const previewUrl = assertionUrl && version && `${assertionUrl}/versions/${version}`;

  useEffect(() => {
    const controller = new AbortController();
    void studioApi<Assertion[]>(`${graphUrl}/assertions?q=${encodeURIComponent(search.q)}`,
      { signal: controller.signal }).then(items => {
      if (!controller.signal.aborted) setAssertions(items);
    }).catch(reason => {
      if (!controller.signal.aborted) setError(reason.message);
    });
    return () => controller.abort();
  }, [graphUrl, search]);

  useEffect(() => {
    if (!assertionUrl) return;
    const controller = new AbortController();
    void studioApi<Version[]>(`${assertionUrl}/versions`, { signal: controller.signal }).then(items => {
      if (!controller.signal.aborted) setVersions(items);
    }).catch(reason => {
      if (!controller.signal.aborted) setError(reason.message);
    });
    return () => controller.abort();
  }, [assertionUrl]);

  useEffect(() => {
    if (!previewUrl) return;
    const controller = new AbortController();
    void studioApi<Preview>(previewUrl, { signal: controller.signal }).then(value => {
      if (!controller.signal.aborted) setPreview(value);
    }).catch(reason => {
      if (!controller.signal.aborted) setError(reason.message);
    });
    return () => controller.abort();
  }, [previewUrl, previewNonce]);

  const clearPreview = (nextVersion: string) => {
    setVersion(nextVersion);
    setPreview(null);
    setSelected(new Set());
    setError('');
  };
  const find = (event: FormEvent) => {
    event.preventDefault();
    setAssertionId('');
    setAssertions([]);
    setVersions([]);
    clearPreview('');
    setSearch(prior => ({ q: query.trim(), nonce: prior.nonce + 1 }));
  };
  const loadOlder = async () => {
    const cursor = versions.at(-1)?.entity_version;
    if (!assertionUrl || !cursor) return;
    // Disable the selectors while extending this Assertion's version list.
    setBusy(true);
    setError('');
    try {
      const older = await studioApi<Version[]>(`${assertionUrl}/versions?before=${cursor}`);
      setVersions(current => [...current, ...older]);
    } catch (reason) {
      setError((reason as Error).message);
    } finally { setBusy(false); }
  };
  const propose = async () => {
    if (!preview || !version || busy) return;
    const payload = { preview_hash: preview.preview_hash, binding_ids: [...selected].sort() };
    const key = JSON.stringify({ assertionId, version, ...payload });
    if (request.current?.key !== key) request.current = { key, id: crypto.randomUUID() };
    setBusy(true);
    setError('');
    try {
      const result = await studioApi<{ task_id: string }>(
        `${chatUrl}/assertions/${assertionId}/versions/${version}/restore`,
        { body: { ...payload, request_id: request.current.id } });
      onCreated(result.task_id);
    } catch (reason) {
      setError((reason as Error).message);
    } finally { setBusy(false); }
  };
  const unavailable = new Set(preview?.dependencies.blockers.flatMap(item => item.binding_id ? [item.binding_id] : []));
  return <aside className="studio-review studio-history" aria-label="断言历史">
    <div className="studio-actions"><h2>断言历史</h2><button type="button" onClick={onClose}>返回审核</button></div>
    <form onSubmit={find}>
      <label>搜索断言<input value={query} maxLength={200} disabled={busy} onChange={event => setQuery(event.target.value)} /></label>
      <button type="submit" disabled={busy}>搜索</button>
    </form>
    <label>断言<select aria-label="历史断言" value={assertionId} disabled={busy} onChange={event => {
      setAssertionId(event.target.value);
      setVersions([]);
      clearPreview('');
    }}>
      <option value="">选择断言</option>
      {assertions.slice(0, 50).map(item => <option key={item.id} value={item.id}>
        {item.description ?? item.id}{item.deleted && ' · 已删除'}
      </option>)}
    </select></label>
    {assertions.length > 50 && <p>请按名称或 ID 缩小范围。</p>}
    {assertionId && <label>历史版本<select aria-label="断言历史版本" value={version} disabled={busy}
      onChange={event => clearPreview(event.target.value)}>
      <option value="">选择版本</option>
      {versions.map(item => <option key={item.entity_version} value={item.entity_version}>
        版本 {item.entity_version} · 知识修订 {item.knowledge_revision}
      </option>)}
    </select></label>}
    {versions.length >= 50 && versions.at(-1)!.entity_version > 1
      && <button type="button" disabled={busy} onClick={() => void loadOlder()}>加载更早版本</button>}
    {version && <button type="button" disabled={busy} onClick={() => {
      clearPreview(version);
      setPreviewNonce(value => value + 1);
    }}>重新读取预览</button>}
    {preview && <div className="studio-history-detail">
      <Aggregate title="当前" value={preview.current} showBindings />
      <Aggregate title="恢复目标" value={preview.target} />
      {preview.changes.description && <p>说明将恢复为「{preview.changes.description.to || '无说明'}」</p>}
      {preview.changes.deleted && <p>{preview.changes.deleted.to ? '将追加删除版本' : '将恢复为生效状态'}</p>}
      <DeltaSummary title="参与实体" delta={preview.changes.participants} />
      <DeltaSummary title="内部关系" delta={preview.changes.relations} />
      <DeltaSummary title="历史证据差异" delta={preview.changes.evidenceBindings} />
      <fieldset disabled={busy}>
        <legend>选择恢复的证据绑定</legend>
        {preview.target.evidenceBindings.map(binding => binding.bindingId && <label key={binding.bindingId}>
          <input type="checkbox" checked={selected.has(binding.bindingId)} disabled={unavailable.has(binding.bindingId)}
            onChange={event => {
              const id = binding.bindingId!;
              const next = new Set(selected);
              if (event.target.checked) next.add(id);
              else next.delete(id);
              setSelected(next);
            }} />
          <span>{binding.participantRelationId ? '内部关系' : '断言事实'} · {binding.relationType}
            <small>{preview.dependencies.evidence[binding.evidenceId]?.source_name} {binding.locator}</small>
            <small>{binding.excerpt}</small>
            {unavailable.has(binding.bindingId) && <small>证据不可用</small>}</span>
        </label>)}
        <small>已选 {selected.size} 条。新版本采用这里的选择，原版本的绑定保留。</small>
      </fieldset>
      {preview.dependencies.blockers.filter(item => !item.binding_id).map(item =>
        <p role="status" key={item.concept_id ?? item.message}>阻塞 · {item.message}</p>)}
      <button type="button" disabled={busy} onClick={() => void propose()}>生成恢复候选</button>
    </div>}
    {error && <p role="alert">{error}</p>}
  </aside>;
}
