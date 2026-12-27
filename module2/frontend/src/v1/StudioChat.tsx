import { RefreshCw, TriangleAlert, Sparkles, ArrowLeft, Plus, Paperclip, ArrowUp, X, History, ListChecks, Compass, Network, BookOpen, Activity, Check, Ellipsis, LocateFixed, Undo2 } from 'lucide-react';
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { getAuthToken } from '../auth';
import { MaterialPicker, SourceComparison, type Material } from './StudioMaterials';
import { studioApi as api, StudioError } from './studioApi';
import { StudioAssertionHistory, type AssertionSnapshot } from './StudioAssertionHistory';
import { StudioRunDiagnostics } from './StudioRunDiagnostics';
import { reviewExecution, type Decision } from './studioReviewState';
import type { StudioRestoreTarget } from './historyTypes';
import { parseTaskFrames } from './taskEvents';
import './studioChat.css';
import { ChatGraph, type ChatGraphData } from './ChatGraph';

export interface StudioOperation {
  id: string;
  kind: 'CREATE_CONCEPT' | 'CREATE_RELATION' | 'DELETE_CONCEPT' | 'DELETE_RELATION' | 'BIND_CONCEPT' | 'BIND_RELATION'
    | 'RESTORE_CONCEPT' | 'RESTORE_RELATION'
    | 'CREATE_ASSERTION' | 'UPDATE_ASSERTION' | 'DELETE_ASSERTION';
  label: string;
  definition?: string;
  source?: string;
  target?: string;
  entity_id?: string;
  evidence?: StudioCitation[];
  fact_type?: string;
  participants?: { id: string; role: string; mention: string; concept_operation: string | null; concept_id?: string | null }[];
  relations?: { id: string; source: number; target: number; predicate: string; evidence: StudioCitation[] }[];
  base_assertion?: AssertionSnapshot;
  restore?: AssertionSnapshot;
  restore_dependencies?: { evidence: Record<string, { source_name: string | null }> };
  blockers?: string[];
  depends_on?: string[];
  history_revision?: number;
  history_before?: { label: string; entityVersion: number; deleted: boolean };
  conflicts?: { id: string; label: string; category: string }[];
}

interface StudioCitation { document_id: string; chunk_id: string; quote: string; filename: string;
  page: number | null; section: string; start: number; end: number }
interface Chat { id: string; title: string }
interface ChatMessage { id: string; role: 'user' | 'assistant'; content: string; filename?: string | null }
type TaskStatus = 'WORKING' | 'REVIEW' | 'FAILED' | 'FINALIZED' | 'RESPONDED';
interface Task {
  id: string;
  run_id: string | null;
  intent: string;
  status: TaskStatus;
  outcome?: 'CANDIDATES' | 'NO_CHANGE' | 'NEED_CLARIFICATION' | 'INSUFFICIENT_EVIDENCE' | null;
  outcome_message?: string | null;
  revision: number;
  deferred_revision: number | null;
  base_knowledge_revision: number | null;
  change_set_id: string | null;
  snapshot_hash: string | null;
  operations: StudioOperation[] | null;
}
interface ChatState { knowledge_revision: number; messages: ChatMessage[]; tasks: Task[]; cursor: string }
type Mode = 'AUTO' | 'STEER' | 'RESTART' | 'DEFER';
const intentLabel: Record<string, string> = {
  BRAINSTORM: '脑暴', DOCUMENT: '文档提取', RESTORE: '恢复', QUESTION: '问答', EXPLORE: '探索',
};
const REVIEW_PAGE_SIZE = 25;
const reviewCategories = { ALL: '全部类型', CONCEPT: '概念', RELATION: '关系', ASSERTION: '断言' } as const;
type ReviewCategory = keyof typeof reviewCategories;

const taskStatus: Record<TaskStatus, string> = {
  WORKING: '执行中', REVIEW: '待审核', FAILED: '执行失败', FINALIZED: '已终结', RESPONDED: '已答复',
};

function Citations({ evidence }: { evidence?: StudioCitation[] }) {
  if (!evidence?.length) return null;
  return <details>
    <summary>来源引文 ({evidence.length})</summary>
    {evidence.map(citation => <blockquote key={`${citation.chunk_id}:${citation.start}:${citation.end}`}>
      <small>{citation.filename}{citation.page && ` · 第 ${citation.page} 页`}
        {citation.section && ` · ${citation.section}`} · {citation.start}–{citation.end}</small>
      {citation.quote}
    </blockquote>)}
  </details>;
}

function AssertionPreview({ operation, byId }: { operation: StudioOperation; byId: Map<string, StudioOperation> }) {
  const previous = operation.base_assertion;
  return <div className="studio-assertion-preview">
    <strong>断言 · {operation.fact_type}</strong>
    {previous && <details>
      <summary>正式版本 {previous.entityVersion}</summary>
      <p>{previous.description}</p>
      {previous.participants.map(member => <small key={member.id}>{member.role} · {member.mentionText}</small>)}
      {previous.relations.map(relation => <small key={relation.id}>
        {previous.participants.find(member => member.id === relation.fromParticipantId)?.mentionText} ·
        {relation.predicate} · {previous.participants.find(member => member.id === relation.toParticipantId)?.mentionText}
      </small>)}
      {previous.evidenceBindings.map((citation, index) => <blockquote key={`${citation.evidenceId}:${index}`}>
        <small>{citation.locator}</small>{citation.excerpt}
      </blockquote>)}
    </details>}
    {operation.participants?.map(member => <small key={member.id}>{member.role} · {member.mention}
      {member.concept_operation ? ` · ${byId.get(member.concept_operation)?.label}`
        : member.concept_id ? ' · 已绑定概念' : ' · 未绑定概念'}</small>)}
    {operation.relations?.map(relation => <div key={relation.id}>
      <small>{operation.participants?.[relation.source]?.mention} · {relation.predicate} ·
        {operation.participants?.[relation.target]?.mention}</small>
      <Citations evidence={relation.evidence} />
    </div>)}
    {operation.restore && <details open>
      <summary>恢复自版本 {operation.restore.entityVersion} · 所选证据 {operation.restore.evidenceBindings.length} 条</summary>
      {operation.restore.evidenceBindings.map(binding => <blockquote key={binding.bindingId}>
        <small>{binding.participantRelationId ? '内部关系' : '断言事实'} · {binding.relationType}</small>
        <small>{operation.restore_dependencies?.evidence[binding.evidenceId]?.source_name} {binding.locator}</small>
        {binding.excerpt}
      </blockquote>)}
    </details>}
  </div>;
}

function Review({ url, task, canApply, onApplied, onLocate, showSources, onCollapse, onPreview, stale, onStale, refresh }: {
  stale: boolean; onStale: () => void; refresh: () => Promise<void>;
  onPreview: (operations: StudioOperation[]) => void;
  onCollapse: () => void;
  showSources: boolean;
  url: string; task: Task; canApply: boolean; onApplied: () => void; onLocate: () => void;
}) {
  const operations = task.operations ?? [];
  const byId = new Map(operations.map(operation => [operation.id, operation]));
  const [regenerating, setRegenerating] = useState(false);
  const [decisions, setDecisions] = useState<Record<string, Decision>>({});
  useEffect(() => {
    if (stale) { onPreview([]); return; }
    onPreview((task.operations ?? []).filter(operation => {
      const { status } = reviewExecution(operation, decisions);
      return status === 'WAITING' || status === 'READY';
    }));
    return () => onPreview([]);
  }, [task.operations, decisions, onPreview, stale]);
  const [batch, setBatch] = useState(false);
  const [more, setMore] = useState(false);
  const [undo, setUndo] = useState<Record<string, Decision> | null>(null);
  const list = useRef<HTMLUListElement>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [category, setCategory] = useState<ReviewCategory>('ALL');
  const [page, setPage] = useState(1);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [completed, setCompleted] = useState(false);
  const lastRequest = useRef<{ snapshot: string; id: string } | null>(null);
  const filtered = category === 'ALL' ? operations : operations.filter(op => op.kind.endsWith(`_${category}`));
  const pageCount = Math.max(1, Math.ceil(filtered.length / REVIEW_PAGE_SIZE));
  const visible = filtered.slice((page - 1) * REVIEW_PAGE_SIZE, page * REVIEW_PAGE_SIZE);
  const statuses = new Map(operations.map(operation => [operation.id, reviewExecution(operation, decisions)]));
  const blockedApproved = operations.filter(operation => decisions[operation.id] === 'APPROVED'
    && statuses.get(operation.id)?.status === 'BLOCKED').length;
  const pending = operations.filter(op => !decisions[op.id]);
  const pendingInFilter = filtered.filter(op => !decisions[op.id]);
  const approved = operations.filter(op => decisions[op.id] === 'APPROVED');
  const rejectedCount = operations.length - pending.length - approved.length;
  const choose = (ids: Iterable<string>, decision: Decision, toggle = false) => {
    const next = { ...decisions };
    for (const id of ids) {
      if (toggle && next[id] === decision) delete next[id];
      else next[id] = decision;
    }
    setUndo(decisions);
    setDecisions(next);
    setError('');
  };
  const jump = (id: string) => {
    const index = operations.findIndex(op => op.id === id);
    if (index < 0) return;
    if (category !== 'ALL') setSelected(new Set());
    setCategory('ALL');
    setPage(Math.floor(index / REVIEW_PAGE_SIZE) + 1);
    requestAnimationFrame(() => {
      const row = list.current?.children[index % REVIEW_PAGE_SIZE] as HTMLElement | undefined;
      row?.focus({ preventScroll: true });
      row?.scrollIntoView({ block: 'center' });
    });
  };
  useEffect(() => { list.current?.scrollTo(0, 0); }, [category, page]);
  const select = (ids: string[], checked: boolean) => setSelected(previous => {
    const next = new Set(previous);
    for (const id of ids) {
      if (checked) next.add(id);
      else next.delete(id);
    }
    return next;
  });
  const ready = !stale && canApply && operations.length > 0 && !pending.length && !blockedApproved && !busy && !completed;
  const apply = async () => {
    if (!task.change_set_id || !task.snapshot_hash || !ready) return;
    const snapshot = JSON.stringify(decisions);
    if (lastRequest.current?.snapshot !== snapshot) lastRequest.current = { snapshot, id: crypto.randomUUID() };
    setBusy(true);
    setError('');
    try {
      await api(`${url}/changesets/${task.change_set_id}/finalize`, {
        body: { request_id: lastRequest.current.id, snapshot_hash: task.snapshot_hash, decisions },
      });
      setCompleted(true);
      onApplied();
    } catch (reason) {
      if (reason instanceof StudioError && reason.code === 'STALE_KNOWLEDGE') {
        onStale();
        void refresh().catch(() => {});
        return;
      }
      setError((reason as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const regenerate = async () => {
    if (!stale || !task.change_set_id || regenerating || busy) return;
    setRegenerating(true);
    setError('');
    try {
      await api(`${url}/changesets/${task.change_set_id}/regenerate`, { body: {} });
      await refresh();
    } catch (reason) {
      setError((reason as Error).message);
    } finally {
      setRegenerating(false);
    }
  };
  const blocked = approved.find(op => statuses.get(op.id)?.status === 'BLOCKED');
  const categories = Object.entries(reviewCategories).map(([value, text]) => ({
    value, text, count: value === 'ALL' ? operations.length : operations.filter(op => op.kind.endsWith('_' + value)).length,
  })).filter(item => item.count);
  const allVisibleSelected = visible.length > 0 && visible.every(op => selected.has(op.id));
  return <aside className="studio-review review-panel" data-stale={stale} aria-label="AI 候选审核">
    <header>
      <h2>候选审核 <small>第 {task.revision} 版</small></h2>
      {!stale && <button aria-label="更多审核工具" title="更多审核工具" aria-expanded={more}
        onClick={() => setMore(!more)}><Ellipsis size={18}/></button>}
      <button aria-label="收起审核" title="收起审核" onClick={onCollapse}><X size={17}/></button>
    </header>
    {stale && <div className="stale-notice" role="alert">
      <strong><TriangleAlert size={16}/>正式图谱已有新修订</strong>
      当前候选已过期。重新生成后，请重新审核。
    </div>}
    {!stale && more && <div className="review-more">
      <button onClick={() => { setMore(false); onLocate(); }}><LocateFixed size={15}/>定位候选</button>
      {showSources && !completed && <SourceComparison url={url + '/changesets/' + task.change_set_id + '/references'} />}
    </div>}
    <fieldset disabled={busy || completed || stale}>
      <div className="review-tools">
        {categories.length > 2 && <select aria-label="候选操作类型" value={category} onChange={event => {
          setCategory(event.target.value as ReviewCategory); setPage(1); setSelected(new Set());
        }}>
          {categories.map(({value, text, count}) => <option key={value} value={value}>{text} ({count})</option>)}
        </select>}
        {!batch && pendingInFilter.length > 0 && filtered.length > 1 &&
          <button className="review-all" onClick={() => choose(pendingInFilter.map(op => op.id), 'APPROVED')}>
            {category !== 'ALL' ? '批准本类待审' : pending.length === operations.length ? '全部批准' : '批准剩余'}
          </button>}
        {operations.length > 1 && <button aria-pressed={batch} onClick={() => {
          setBatch(!batch); setSelected(new Set());
        }}>{batch ? '退出批量' : '批量操作'}</button>}
      </div>
      {batch && <div className="review-batch">
        <button onClick={() => select(visible.map(op => op.id), !allVisibleSelected)}>
          {allVisibleSelected ? '取消本页选择' : '选中本页'}
        </button>
        {selected.size ? <>
          <button onClick={() => choose(selected, 'APPROVED')}>批准所选</button>
          <button onClick={() => choose(selected, 'REJECTED')}>拒绝所选</button>
          <button onClick={() => setSelected(new Set())}>清空选择</button>
          <span className="studio-review-count">已选 {selected.size} 项</span>
        </> : category === 'ALL' && <>
          <button onClick={() => choose(operations.map(op => op.id), 'APPROVED')}>全部批准</button>
          <button onClick={() => choose(operations.map(op => op.id), 'REJECTED')}>全部拒绝</button>
        </>}
      </div>}
      <ul ref={list}>
        {visible.map(operation => {
          const status = statuses.get(operation.id);
          const relation = operation.kind.endsWith('_RELATION');
          const type = relation ? '关系' : operation.kind.endsWith('_ASSERTION') ? '断言' : '概念';
          const action = operation.kind.startsWith('DELETE') ? '移除' : operation.kind.startsWith('BIND')
            ? (operation.evidence?.length ? '绑定证据' : '引用')
            : operation.restore || operation.kind.startsWith('RESTORE') ? '恢复'
            : operation.kind.startsWith('UPDATE') ? '更新' : '新增';
          const source = byId.get(operation.source ?? '')?.label ?? '现有概念';
          const target = byId.get(operation.target ?? '')?.label ?? '现有概念';
          const endpoints = relation && operation.source && operation.target ? `${source} → ${target}` : '';
          const name = endpoints ? `${endpoints} · ${operation.label}` : operation.label;
          const needs = (operation.depends_on ?? (relation ? [operation.source, operation.target]
            : operation.participants?.map(member => member.concept_operation) ?? []))
            .filter((id): id is string => !!id && byId.has(id) && decisions[id] !== 'APPROVED');
          const decision = decisions[operation.id];
          return <li key={operation.id} tabIndex={-1} data-execution={status?.status} data-action={action}>
            <div className="review-item">
              {batch && <input type="checkbox" aria-label={`选择 ${name}`} checked={selected.has(operation.id)}
                onChange={event => select([operation.id], event.target.checked)} />}
              <div>
                <small>{action} · {type}{endpoints && ` · ${operation.label}`}</small>
                <strong>{endpoints || operation.label}</strong>
              </div>
              <div className="review-choice">
                <button aria-label={`批准 ${name}`} title={decision === 'APPROVED' ? '取消批准' : '批准'}
                  aria-pressed={decision === 'APPROVED'} data-choice="APPROVED"
                  onClick={() => choose([operation.id], 'APPROVED', true)}><Check size={14}/>批准</button>
                <button aria-label={`拒绝 ${name}`} title={decision === 'REJECTED' ? '取消拒绝' : '拒绝'}
                  aria-pressed={decision === 'REJECTED'} data-choice="REJECTED"
                  onClick={() => choose([operation.id], 'REJECTED', true)}><X size={14}/>拒绝</button>
              </div>
            </div>
            {operation.definition && operation.definition !== operation.label && <p>{operation.definition}</p>}
            {status?.status === 'BLOCKED' && <div className="review-warning">
              {needs.length ? <>请先批准{needs.map(id =>
                <button key={id} onClick={() => jump(id)}>「{byId.get(id)?.label}」</button>)}，或拒绝此项。</>
                : status.reasons.join('、')}
            </div>}
            {operation.conflicts?.map(conflict => <div className="review-warning" key={conflict.id}>
              需核对 · {conflict.category} · {conflict.label}
            </div>)}
            {(operation.history_revision !== undefined || !!operation.depends_on?.length) &&
              <details><summary>变更详情</summary>
                {operation.history_revision !== undefined && <small>目标知识修订 {operation.history_revision}
                  {operation.history_before && ` · 当前版本 ${operation.history_before.entityVersion}${operation.history_before.deleted ? '（已删除）' : ''}`}</small>}
                {!!operation.depends_on?.length && <small>依赖 {operation.depends_on.map(id => byId.get(id)?.label ?? id).join('、')}</small>}
              </details>}
            {operation.kind.endsWith('_ASSERTION') && <AssertionPreview operation={operation} byId={byId} />}
            <Citations evidence={operation.evidence} />
          </li>;
        })}
      </ul>
      {pageCount > 1 && <nav className="review-pages" aria-label="候选操作分页">
        <button disabled={page === 1} onClick={() => setPage(page - 1)}>上一页</button>
        <span>第 {page}/{pageCount} 页</span>
        <button disabled={page >= pageCount} onClick={() => setPage(page + 1)}>下一页</button>
      </nav>}
      {!stale && <footer>
        <div className="review-summary" role="status">
          {blocked ? <button onClick={() => jump(blocked.id)}>{blockedApproved} 项冲突 · 查看</button>
            : pending.length ? <button onClick={() => jump(pending[0].id)}>还有 {pending.length} 项待审核</button>
            : <span>批准 {approved.length} 项 · 拒绝 {rejectedCount} 项</span>}
          {undo && <button aria-label="撤销上一步审核" onClick={() => { setDecisions(undo); setUndo(null); setError(''); }}><Undo2 size={14}/>撤销</button>}
        </div>
        {!canApply && !pending.length && <p>请先返回图谱，确认已保存且可编辑。</p>}
        {error && <p role="alert">{error}</p>}
        <button className="kn-primary ai-apply" onClick={() => void apply()} disabled={!ready}>
          {busy ? '正在应用…' : completed ? '已完成审核' : !pending.length && !approved.length ? '结束审核，不写入图谱' : '应用审核结果'}
        </button>
      </footer>}
    </fieldset>
    {stale && <footer>
      {error && <p role="alert">{error}</p>}
      <button className="kn-primary ai-apply" disabled={regenerating || busy} onClick={() => void regenerate()}>
        <RefreshCw size={16}/>{regenerating ? '正在重新生成…' : '重新生成候选'}
      </button>
    </footer>}
  </aside>;
}

function Conversation({ url, graphUrl, open, canApply, onApplied, onPreview, onLocate, initialTask, knowledgeRevision, onStaleChange }: {
  onStaleChange: (stale: boolean) => void;
  knowledgeRevision?: number;
  url: string; graphUrl: string; open: boolean; canApply: boolean; onApplied: () => void;
  onPreview: (operations: StudioOperation[]) => void; onLocate: () => void;
  initialTask?: string;
}) {
  const [state, setState] = useState<ChatState | null>(null);
  const [liveRevision, setLiveRevision] = useState(0);
  const [invalidated, setInvalidated] = useState<string | null>(null);
  const [selection, setSelection] = useState(initialTask);
  const [input, setInput] = useState('');
  const [shared,setShared] = useState<Material[]>([]);
  const [attachment, setAttachment] = useState<File | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const [mode, setMode] = useState<Mode>('AUTO');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [collapsedReview, setCollapsedReview] = useState<string | null>(null);
  const [mobileReview, setMobileReview] = useState('');
  const thread = useRef<HTMLDivElement>(null);
  const composer = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    if (open && thread.current) thread.current.scrollTop = thread.current.scrollHeight;
  }, [open, state?.messages.length]);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [diagnosticsOpen, setDiagnosticsOpen] = useState(false);
  const [connection, setConnection] = useState('连接中');
  const [progress, setProgress] = useState<{ task_id: string; revision: number; stage: string;
    chunk?: number; total?: number } | null>(null);
  const retry = useRef<{ key: string; file: File | null; id: string } | null>(null);
  const restoreRetry = useRef<{ candidate: string; id: string } | null>(null);
  const documentRetry = useRef<{ task: string; id: string } | null>(null);
  const refresh = useRef<() => Promise<void>>(async () => {});
  const taskId = selection ?? state?.tasks.find(item => item.status !== 'FINALIZED')?.id ?? '';
  const task = state?.tasks.find(item => item.id === taskId);
  useEffect(() => { if (taskId || !open) setShared([]); }, [taskId,open]);
  const latestRevision = Math.max(liveRevision, state?.knowledge_revision ?? 0, knowledgeRevision ?? 0);
  const stale = task?.status === 'REVIEW' && !!task.change_set_id &&
    (task.change_set_id === invalidated ||
      (task.base_knowledge_revision != null && task.base_knowledge_revision < latestRevision));
  useEffect(() => {
    onStaleChange(stale);
    if (stale) setCollapsedReview(null);
    return () => onStaleChange(false);
  }, [stale, onStaleChange]);
  const reloaded = useRef(-1);
  useEffect(() => {
    if (open && canApply && knowledgeRevision != null && knowledgeRevision < latestRevision &&
        reloaded.current < latestRevision) {
      reloaded.current = latestRevision;
      onApplied();
    }
  }, [open, canApply, knowledgeRevision, latestRevision, onApplied]);
  const preview = task?.status !== 'REVIEW' && task?.status !== 'FINALIZED' ? task?.operations : undefined;
  const stages: Record<string, string> = { retrieving: '检索图谱', parsing: '解析附件',
    researching: '执行图谱工具', generating: '生成候选', validating: '校验候选和证据' };
  const currentStage = task?.status === 'WORKING' && progress?.task_id === task.id && progress.revision === task.revision
    ? (progress.stage === 'extracting' ? `抽取分块 ${progress.chunk}/${progress.total}` : stages[progress.stage]) : null;

  useEffect(() => {
    if (!preview) return;
    onPreview(preview);
    return () => onPreview([]);
  }, [preview, onPreview]);

  useEffect(() => {
    const controller = new AbortController();
    const signal = controller.signal;
    let cursor: string | null = null;
    let request = 0;
    refresh.current = async () => {
      const current = ++request;
      const next = await api<ChatState>(url, { signal });
      if (!signal.aborted && current === request) setState(next);
      cursor ??= next.cursor;
    };
    const watch = async () => {
      while (!signal.aborted) {
        try {
          if (cursor === null) await refresh.current();
          const response = await fetch(`${url}/events`, {
            headers: { Authorization: `Bearer ${getAuthToken() ?? ''}`, Accept: 'text/event-stream',
              'Last-Event-ID': cursor ?? '0' }, signal,
          });
          if ([401, 403, 404].includes(response.status)) {
            setConnection('会话连接不可用');
            return;
          }
          if (!response.ok || !response.body) throw new Error('会话连接失败');
          setConnection('实时连接');
          const reader = response.body.getReader();
          try {
            const decoder = new TextDecoder();
            let buffer = '';
            while (!signal.aborted) {
              const { value, done } = await reader.read();
              if (done) break;
              buffer += decoder.decode(value, { stream: true });
              if (buffer.length > 2_000_000) throw new Error('会话事件超出大小限制');
              const { frames, remaining } = parseTaskFrames(buffer);
              buffer = remaining;
              for (const frame of frames) {
                if (frame.event === 'knowledge_revision') {
                  const revision = Number(frame.data);
                  if (Number.isSafeInteger(revision)) setLiveRevision(previous => Math.max(previous, revision));
                  continue;
                }
                if (!frame.data || !frame.id) continue;
                if (frame.event === 'progress') setProgress(JSON.parse(frame.data));
                else if (frame.event !== 'step') await refresh.current();
                if (frame.event === 'finalized') onApplied();
                cursor = String(frame.id);
              }
            }
          } finally {
            await reader.cancel().catch(() => {});
          }
        } catch {
          if (signal.aborted) return;
          setConnection('正在重新连接');
        }
        if (!signal.aborted) await new Promise(resolve => window.setTimeout(resolve, 500));
      }
    };
    void watch();
    return () => controller.abort();
  }, [url, onApplied]);

  const send = async (event: FormEvent) => {
    event.preventDefault();
    const content = input.trim();
    if ((!content && !attachment) || busy) return;
    const body = { content, task_id: task?.id ?? null,
      ...(!taskId && !attachment && shared.length ? { shared_attachment_ids: shared.map(m => m.message_id) } : {}),
      mode: task?.status === 'WORKING' ? mode : 'AUTO' };
    const key = JSON.stringify(body);
    if (retry.current?.key !== key || retry.current.file !== attachment) {
      retry.current = { key, file: attachment, id: crypto.randomUUID() };
    }
    setBusy(true);
    setError('');
    try {
      let result: { task_id?: string };
      if (attachment) {
        const form = new FormData();
        form.append('attachment', attachment);
        form.append('content', content);
        form.append('request_id', retry.current.id);
        const response = await fetch(`${url}/attachments`, { method: 'POST', body: form,
          headers: { Authorization: `Bearer ${getAuthToken() ?? ''}` } });
        const payload = await response.json();
        if (!response.ok) throw new Error(typeof payload.detail === 'string' ? payload.detail : '附件提交失败');
        result = payload;
      } else {
        result = await api(`${url}/messages`, { body: { ...body, request_id: retry.current.id } });
      }
      setInput('');
      setAttachment(null);
      setShared([]);
      if (fileInput.current) fileInput.current.value = '';
      setMode('AUTO');
      retry.current = null;
      if (result.task_id) setSelection(result.task_id);
      await refresh.current();
    } catch (reason) {
      setError((reason as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const restore = async () => {
    const candidate = task?.change_set_id;
    if (!candidate || busy) return;
    if (restoreRetry.current?.candidate !== candidate) {
      restoreRetry.current = { candidate, id: crypto.randomUUID() };
    }
    setBusy(true);
    setError('');
    try {
      const result = await api<{ task_id: string }>(
        `${url}/restore/${candidate}?request_id=${restoreRetry.current.id}`, { body: {} });
      setSelection(result.task_id);
      restoreRetry.current = null;
      await refresh.current();
    } catch (reason) {
      setError((reason as Error).message);
    } finally { setBusy(false); }
  };
  const retryChunks = async () => {
    if (!task || busy) return;
    if (documentRetry.current?.task !== task.id) documentRetry.current = { task: task.id, id: crypto.randomUUID() };
    setBusy(true);
    setError('');
    try {
      await api(`${url}/tasks/${task.id}/retry?request_id=${documentRetry.current.id}`, { body: {} });
      documentRetry.current = null;
      await refresh.current();
    } catch (reason) {
      setError((reason as Error).message);
    } finally { setBusy(false); }
  };
  const reviewing = task?.status === 'REVIEW' && collapsedReview !== task.id && !historyOpen;
  return <>
    {open && <main className="ai-center">
      <div className="ai-tools">
        <small role="status" data-connected={connection === '实时连接'}>{connection}</small>
        <label>任务 <select value={taskId} onChange={event => { setSelection(event.target.value); setMode('AUTO'); }}>
          <option value="">新任务 / 问答</option>
          {state?.tasks.map((item, index) => <option key={item.id} value={item.id}>
            {state.tasks.length - index} · {intentLabel[item.intent] ?? item.intent} · {taskStatus[item.status]}
          </option>)}
        </select></label>
        <button type="button" onClick={() => setHistoryOpen(value => !value)}><History size={15}/>断言历史</button>
        {task && !attachment && <button type="button" disabled={busy}
          onClick={() => { setSelection(''); setMode('AUTO'); }}>新任务选共享资料</button>}
      </div>
      <div className="ai-scroll" ref={thread}>
      <div className="ai-thread">
      {state && !state.messages.length && !task && <div className="ai-empty">
        <Sparkles size={32}/><h2>今天想探索什么？</h2>
        <p>输入一个主题，或上传文档，提取概念与它们之间的关系。</p>
        {([[Compass, '发散思路', '脑暴：光伏发电'], [Network, '梳理关系', '梳理机器学习和深度学习的关系'], [BookOpen, '理解概念', '什么是知识图谱？']] as const).map(([Icon, title, prompt]) =>
          <button key={title} type="button" onClick={() => { setInput(prompt); composer.current?.focus(); }}>
            <Icon size={18}/>{title}<small>{prompt}</small>
          </button>)}
      </div>}
      <div className="studio-messages" role="log" aria-label="会话消息">
        {state?.messages.map(message => <p key={message.id} data-role={message.role}><b>{message.role === 'user' ? '我' : 'Knote AI'}</b>{message.content}
          {message.filename && <small className="studio-attachment-name">{message.filename}</small>}</p>)}
      </div>
      {task && <section className="ai-result">
      <strong><Sparkles size={17}/>Knote AI</strong>
      {stale ? <h3 className="ai-stale-label">候选已过期</h3> : task.status === 'REVIEW' && <h3>已整理出 {task.operations?.length ?? 0} 项候选变更</h3>}
      {!stale && <p role="status">{taskStatus[task.status]} · 第 {task.revision} 版
        {task.deferred_revision && ` · 已排入第 ${task.deferred_revision} 版`}
        {currentStage && ` · ${currentStage}`}</p>}
      {task.status === 'REVIEW' && <>
        <p>{stale ? '正式图谱已更新，请在审核面板重新生成候选。' : '仅批准的内容会在应用后写入图谱。'}</p>
        <button className={reviewing ? 'ai-review-link mobile-only' : 'ai-review-link'} onClick={() => {
          setCollapsedReview(null); setHistoryOpen(false); setMobileReview(task.id);
        }}><ListChecks size={16}/>查看候选审核</button>
      </>}
      </section>}
      {task?.status === 'RESPONDED' && <section aria-label="任务答复">
        <strong>{task.outcome === 'NO_CHANGE' ? '无需变更' :
          task.outcome === 'NEED_CLARIFICATION' ? '需要澄清' : '证据不足'}</strong>
        <p>{task.outcome_message}</p>
        <button type="button" disabled={busy || !!attachment} onClick={() =>
          setInput(text => text.startsWith('补充当前选中的任务，') ? text : '补充当前选中的任务，' + text)}>
          补充当前任务
        </button>
      </section>}
      {task?.run_id && <>
        <button type="button" aria-expanded={diagnosticsOpen} onClick={() => setDiagnosticsOpen(value => !value)}>
          <Activity size={14}/>{diagnosticsOpen ? '收起执行诊断' : '执行诊断'}
        </button>
        {diagnosticsOpen && <StudioRunDiagnostics key={`${task.run_id}:${task.revision}`} chatUrl={url} runId={task.run_id} />}
      </>}
      {task?.status === 'FINALIZED' && task.intent !== 'RESTORE' && task.change_set_id
        && <button disabled={busy} onClick={() => void restore()}>生成撤回候选</button>}
      {task?.status === 'FAILED' && task.intent === 'DOCUMENT'
        && <button disabled={busy} onClick={() => void retryChunks()}>重试未完成分块</button>}
      </div></div>
      <form className="ai-compose" onSubmit={event => void send(event)}>
        {error && <p role="alert">{error}</p>}
        {task?.status === 'WORKING' && !attachment && <label>补充方式 <select value={mode}
          onChange={event => setMode(event.target.value as Mode)}>
          <option value="AUTO">自动</option><option value="STEER">Steer · 调整当前运行</option>
          <option value="RESTART">Restart · 启动新运行</option><option value="DEFER">Defer · 当前运行后安排</option>
        </select></label>}
        <textarea ref={composer} aria-label="AI 消息" onKeyDown={event => {
          if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing && !event.repeat) {
            event.preventDefault();
            if (state) event.currentTarget.form?.requestSubmit();
          }
        }} placeholder={task ? '输入问题，或以“补充”开头改进任务' : '输入问题或脑暴主题'}
          maxLength={16000} value={input} onChange={event => setInput(event.target.value)} />
        {state && !taskId && !attachment && <MaterialPicker url={graphUrl} selected={shared}
          change={items => { setSelection(''); setShared(items); }} busy={busy} />}
        <div className="ai-send">
          <label className="ai-file" title="支持 TXT、Markdown 和 PDF">
            <Paperclip size={16}/><span>{attachment?.name ?? '文档附件'}</span>
            <input type="file" ref={fileInput} aria-label="文档附件" accept=".txt,.md,.markdown,.pdf"
              onChange={event => setAttachment(event.target.files?.[0] ?? null)} disabled={busy || shared.length > 0} />
          </label>
          {attachment && <button type="button" aria-label="移除附件" disabled={busy} onClick={() => {
            setAttachment(null); if (fileInput.current) fileInput.current.value = '';
          }}><X size={15}/></button>}
          <small>Enter 发送 · Shift + Enter 换行</small>
          <button className="kn-primary" type="submit" disabled={!state || (!input.trim() && !attachment) || busy}>
            <ArrowUp size={16}/>发送
          </button>
        </div>
      </form>
    </main>}
    {task?.status === 'REVIEW' && <div className="ai-review-wrap" data-mobile={mobileReview === task.id}
      hidden={!open || !reviewing}><Review onCollapse={() => { setCollapsedReview(task.id); setMobileReview(''); }}
      key={task.change_set_id} url={url} task={task} stale={stale}
      onStale={() => setInvalidated(task.change_set_id)} refresh={() => refresh.current()}
      showSources={open && collapsedReview !== task.id && !historyOpen && connection !== '会话连接不可用'}
      canApply={canApply} onApplied={() => { void refresh.current().catch(() => {}); onApplied(); }}
      onPreview={onPreview} onLocate={() => { setMobileReview(''); onLocate(); }} /></div>}
    {historyOpen && open && <StudioAssertionHistory graphUrl={graphUrl} chatUrl={url} onClose={() => setHistoryOpen(false)}
      onCreated={id => {
        setSelection(id);
        setHistoryOpen(false);
        void refresh.current().catch(reason => setError(reason.message));
      }} />}
  </>;
}

export function StudioChat({ graphId, canApply, onApplied, onPreview, nodes, edges, initialTarget, knowledgeRevision }: ChatGraphData & {
  knowledgeRevision?: number;
  graphId: string; canApply: boolean; onApplied: () => void;
  onPreview: (graphId: string, operations: StudioOperation[]) => void;
  initialTarget?: StudioRestoreTarget;
}) {
  const graphUrl = `/api/studio/graphs/${graphId}`;
  const url = `${graphUrl}/chats`;
  const [open, setOpen] = useState(!!initialTarget);
  const [chats, setChats] = useState<Chat[] | null>(null);
  const [chatId, setChatId] = useState(initialTarget?.chat_id ?? '');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const { current: chatRequest } = useRef({ id: '' });
  const preview = useCallback((operations: StudioOperation[]) => onPreview(graphId, operations), [graphId, onPreview]);
  useEffect(() => {
    if (!open || chats) return;
    const controller = new AbortController();
    void api<Chat[]>(url, { signal: controller.signal }).then(items => {
      setChats(items);
      setChatId(previous => previous || (items[0]?.id ?? ''));
      setError('');
    }).catch(reason => { if (!controller.signal.aborted) setError(reason.message); });
    return () => controller.abort();
  }, [open, chats, url]);
  const create = async () => {
    setBusy(true);
    setError('');
    chatRequest.id ||= crypto.randomUUID();
    try {
      const next = await api<Chat>(url, { body: { id: chatRequest.id, title: `会话 ${(chats?.length ?? 0) + 1}` } });
      setChats(previous => [...(previous ?? []), next]);
      setChatId(next.id);
      chatRequest.id = '';
    } catch (reason) {
      setError((reason as Error).message);
    } finally { setBusy(false); }
  };
  const [hasStale, setHasStale] = useState(false);
  const [graphMode, setGraphMode] = useState<'split' | 'expanded' | 'hidden'>('split');
  const [focus, setFocus] = useState(0);
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    if (open) dialog.current?.showModal();
    else dialog.current?.close();
  }, [open]);
  return <>
    <button className="kn-chat-toggle kn-primary" aria-label="AI 聊天" data-stale={hasStale} aria-expanded={open} onClick={() => setOpen(true)}>
      <Sparkles size={17}/>AI 聊天{hasStale && <span role="status">候选已过期</span>}
    </button>
    <dialog ref={dialog} className="studio-chat" data-graph={graphMode} aria-label="AI 聊天" onCancel={() => setOpen(false)}>
      <aside className="ai-sessions">

        <button className="kn-primary" disabled={busy || !chats} onClick={() => void create()}><Plus size={17}/>新建会话</button>

        {!!chats?.length && <select aria-label="会话" value={chatId} onChange={event => setChatId(event.target.value)}>
          {chats.map(item => <option key={item.id} value={item.id}>{item.title}</option>)}
        </select>}
        {error && <p role="alert">{error}</p>}
      </aside>
      <header className="ai-header">
        <button onClick={() => setOpen(false)}><ArrowLeft size={17}/>返回图谱</button>
        <strong><Sparkles size={18}/>AI 聊天</strong>
        {graphMode === 'hidden' && <button className="ai-show-map" onClick={() => setGraphMode('split')}>
          <Network size={16}/>显示图谱</button>}
      </header>
      {open && graphMode !== 'hidden' && <ChatGraph nodes={nodes} edges={edges} focus={focus}
        expanded={graphMode === 'expanded'} onHide={() => setGraphMode('hidden')}
        onExpand={() => setGraphMode(graphMode === 'expanded' ? 'split' : 'expanded')}/>}
      {!chatId && <div className="ai-empty">
        <Sparkles size={36}/><h2>{chats ? '从一次对话开始' : error ? '会话读取失败' : '正在读取会话…'}</h2>
        {chats && <><p>和 AI 一起梳理想法，审核后再将内容加入图谱。</p>
          <button className="kn-primary" disabled={busy} onClick={() => void create()}><Plus size={16}/>开始对话</button></>}
      </div>}
      {chatId && <Conversation key={chatId} url={`${url}/${chatId}`} graphUrl={graphUrl} open={open} canApply={canApply}
        knowledgeRevision={knowledgeRevision} onStaleChange={setHasStale} initialTask={chatId === initialTarget?.chat_id ? initialTarget.task_id : undefined}
        onPreview={preview} onApplied={onApplied} onLocate={() => {
          setGraphMode('split'); setFocus(value => value + 1);
        }} />}
    </dialog>
  </>;
}
