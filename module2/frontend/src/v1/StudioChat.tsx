import { relationTypes, isCategoryCode } from './relationTypes';
import './topics.css';
import type { Draft } from './DraftPreview';
import { Answer, ChatActivity, highlight, type Activity } from './ChatActivity';
import { RefreshCw, TriangleAlert, Sparkles, ArrowLeft, Plus, Paperclip, ArrowUp, X, History, ListChecks, Compass, Network, BookOpen, Check, Ellipsis, LocateFixed, Undo2 } from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { privateStorageKey } from '../utils/privateStorage';
import { maxRetries, sendMessage, type WaitingAnswer } from './answerRetry';
import { getAuthToken } from '../auth';
import { MaterialPicker, SourceComparison, type Material } from './StudioMaterials';
import { studioApi as api, StudioError } from './studioApi';
import { StudioAssertionHistory, type AssertionSnapshot } from './StudioAssertionHistory';
import { reviewExecution, reviewSubmission, type Decision } from './studioReviewState';
import type { StudioRestoreTarget } from './historyTypes';
import { parseTaskFrames } from './taskEvents';
import './studioChat.css';
import { ChatGraph, type ChatGraphData } from './ChatGraph';

type NodeReference = {id:string; kind:'formal'|'candidate'|'history'; task_id?:string; version:number; label:string};
type Pending = {fallback?:boolean;text:string; refs:NodeReference[]; messages:string[]; topic?:string; base?:number; versions:Record<string,string>};
function readPending(url:string):Pending|undefined {
  try {return JSON.parse(sessionStorage.getItem('clarify:'+url) ?? 'null') ?? undefined} catch {return undefined}
}
export interface StudioOperation {
  category?: string;
  semantic_review?: {status:string;reason:string;proposed:string};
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
interface ChatMessage { task_id?: string; revision?: number; context?: {topic_id?:string; base_revision?:number}; format?: 'text' | 'markdown'; id: string; role: 'user' | 'assistant'; content: string; filename?: string | null }
type TaskStatus = 'WORKING' | 'REVIEW' | 'FAILED' | 'FINALIZED' | 'RESPONDED';
function topic(item:Task) {
  return item.topic?.replace(/^(脑暴|探索|新任务|新话题)\s*[:：]\s*/, '') || intentLabel[item.intent] || '未命名话题';
}
interface Task {
  stopped?:boolean;
  topic?:string;
  versions?:number[];
  activity?: Activity[];
  draft?: Draft;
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
interface Branch {base_knowledge_revision:number;task_id:string;revision:number;operations:StudioOperation[]}
interface ChatState { network?:Branch[]; knowledge_revision: number; messages: ChatMessage[]; tasks: Task[]; cursor: string }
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

function Review({ holdPreview, onRemove, url, task, applyBlock, onApplied, onLocate, showSources, onCollapse, onPreview, stale, onStale, refresh }: {
  holdPreview: (revision: number | null) => void;
  onRemove?:(e:FormEvent,o:StudioOperation)=>void;
  stale: boolean; onStale: () => void; refresh: () => Promise<void>;
  onPreview: (operations: StudioOperation[]) => void;
  onCollapse: () => void;
  showSources: boolean;
  url: string; task: Task; applyBlock: React.ReactNode; onApplied: (revision:number) => void; onLocate: () => void;
}) {
  const operations = task.operations ?? [];
  const byId = new Map(operations.map(operation => [operation.id, operation]));
  const [regenerating, setRegenerating] = useState(false);
  const [decisions, setDecisions] = useState<Record<string, Decision>>({});
  useEffect(() => {
    if (stale) { onPreview([]); return; }
    // Keep the whole draft visible until review starts, then show the actual write set.
    if (Object.keys(decisions).length) {
      const result = reviewSubmission(task.operations ?? [], decisions);
      onPreview((task.operations ?? []).filter(op => result.decisions[op.id] === 'APPROVED'));
      return;
    }
    onPreview((task.operations ?? []).filter(operation => {
      const { status } = reviewExecution(operation, decisions);
      return status === 'WAITING' || status === 'READY';
    }));
    return () => onPreview([]);
  }, [task.operations, decisions, onPreview, stale]);
  const [more, setMore] = useState(false);
  const [undo, setUndo] = useState<Record<string, Decision> | null>(null);
  const list = useRef<HTMLUListElement>(null);
  const [category, setCategory] = useState<ReviewCategory>('ALL');
  const [page, setPage] = useState(1);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [completed, setCompleted] = useState(false);
  const lastRequest = useRef<{ snapshot: string; id: string } | null>(null);
  const filtered = category === 'ALL' ? operations : operations.filter(op => op.kind.endsWith(`_${category}`));
  const pageCount = Math.max(1, Math.ceil(filtered.length / REVIEW_PAGE_SIZE));
  const visible = filtered.slice((page - 1) * REVIEW_PAGE_SIZE, page * REVIEW_PAGE_SIZE);
  const submission = reviewSubmission(operations, decisions);
  const statuses = new Map(operations.map(op => [op.id,
    submission.blocked.get(op.id) ?? reviewExecution(op, decisions)]));
  const pending = operations.filter(op => !decisions[op.id]);
  const pendingInFilter = filtered.filter(op => !decisions[op.id]);
  const approved = operations.filter(op => decisions[op.id] === 'APPROVED');
  const choose = (ids: Iterable<string>, decision: Decision, toggle = false) => {
    const next = { ...decisions };
    let skipped = 0;
    for (const id of ids) {
      const op = byId.get(id);
      if (decision === 'APPROVED' && op?.kind === 'CREATE_RELATION' && task.intent !== 'RESTORE'
          && (isCategoryCode(op.label) || (!toggle && op.semantic_review))) {
        if (!next[id]) skipped++;
        continue;
      }
      if (toggle && next[id] === decision) delete next[id];
      else next[id] = decision;
    }
    setUndo(decisions);
    setDecisions(next);
    setError(skipped ? '已跳过 ' + skipped + ' 条需要单独核对的关系，请查看关系列表。' : '');
  };
  const jump = (id: string) => {
    const index = operations.findIndex(op => op.id === id);
    if (index < 0) return;
    setCategory('ALL');
    setPage(Math.floor(index / REVIEW_PAGE_SIZE) + 1);
    requestAnimationFrame(() => {
      const row = list.current?.children[index % REVIEW_PAGE_SIZE] as HTMLElement | undefined;
      row?.focus({ preventScroll: true });
      row?.scrollIntoView({ block: 'center' });
    });
  };
  useEffect(() => { list.current?.scrollTo(0, 0); }, [category, page]);
  const ready = !stale && !applyBlock && (submission.count > 0 || submission.rejectAll) && !busy && !completed;
  const apply = async () => {
    if (!task.change_set_id || !task.snapshot_hash || !ready) return;
    if (submission.count && task.base_knowledge_revision != null) holdPreview(task.base_knowledge_revision + 1);
    const snapshot = JSON.stringify(submission.decisions);
    if (lastRequest.current?.snapshot !== snapshot) lastRequest.current = { snapshot, id: crypto.randomUUID() };
    setBusy(true);
    setError('');
    try {
      const receipt = await api<{knowledge_revision:number}>(`${url}/changesets/${task.change_set_id}/finalize`, {
        body: { request_id: lastRequest.current.id, snapshot_hash: task.snapshot_hash, decisions: submission.decisions },
      });
      setCompleted(true);
      onApplied(receipt.knowledge_revision);
    } catch (reason) {
      holdPreview(null);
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
  const allVisibleSelected = visible.length > 0 && visible.every(op => decisions[op.id] === 'APPROVED');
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
          setCategory(event.target.value as ReviewCategory); setPage(1);
        }}>
          {categories.map(({value, text, count}) => <option key={value} value={value}>{text} ({count})</option>)}
        </select>}
        {pendingInFilter.length > 0 && filtered.length > 1 &&
          <button className="review-all" onClick={() => choose(pendingInFilter.map(op => op.id), 'APPROVED')}>
            {category !== 'ALL' ? '批准本类待审' : pending.length === operations.length ? '全部批准' : '批准剩余'}
          </button>}
        {approved.length > 0 && <button onClick={() => {
          setUndo(decisions); setDecisions({}); setError('');
        }}>清空选择</button>}
        {category === 'ALL' && <button onClick={() => choose(operations.map(op => op.id), 'REJECTED')}>全部拒绝</button>}
      </div>
      {pageCount > 1 && <div className="review-batch">
        <button onClick={() => choose(visible.map(op => op.id), 'APPROVED', allVisibleSelected)}>
          {allVisibleSelected ? '取消本页选择' : '选中本页'}
        </button>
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
          const invalidLabel = task.intent !== 'RESTORE' && operation.kind === 'CREATE_RELATION' && isCategoryCode(operation.label);
          const predicate = invalidLabel ? '关系待修正' : operation.label;
          const name = endpoints ? `${endpoints} · ${predicate}` : operation.label;
          const needs = (operation.depends_on ?? (relation ? [operation.source, operation.target]
            : operation.participants?.map(member => member.concept_operation) ?? []))
            .filter((id): id is string => !!id && byId.has(id) && decisions[id] !== 'APPROVED');
          const decision = decisions[operation.id];
          return <li key={operation.id} tabIndex={-1} data-execution={status?.status} data-action={action}>
            <div className="review-item">
              <input type="checkbox" aria-label={`选择 ${name}`} checked={decision === 'APPROVED'}
                disabled={invalidLabel} onChange={() => choose([operation.id], 'APPROVED', true)} />
              <div>
                <small>{action} · {type}{relation && operation.category && ` · ${relationTypes[operation.category] ?? operation.category}`}</small>
                <strong>{endpoints ? `${source} → ${predicate} → ${target}` : operation.label}</strong>
              </div>
              <div className="review-choice">
                <button disabled={invalidLabel} aria-label={`批准 ${name}`} title={decision === 'APPROVED' ? '取消批准' : '批准'}
                  aria-pressed={decision === 'APPROVED'} data-choice="APPROVED"
                  onClick={() => choose([operation.id], 'APPROVED', true)}><Check size={14}/>批准</button>
                <button aria-label={`拒绝 ${name}`} title={decision === 'REJECTED' ? '取消拒绝' : '拒绝'}
                  aria-pressed={decision === 'REJECTED'} data-choice="REJECTED"
                  onClick={() => choose([operation.id], 'REJECTED', true)}><X size={14}/>拒绝</button>
              </div>
            </div>
            {onRemove && !stale && !completed && ['CREATE_RELATION','CREATE_ASSERTION'].includes(operation.kind) &&
              <button type="button" disabled={busy} onClick={e=>onRemove(e,operation)}>从候选中移除此项</button>}
            {invalidLabel && <p className="topic-warning">旧候选使用了内部类别作为名称。请拒绝此关系或重新生成候选。</p>}
            {operation.semantic_review && <p className="topic-warning">请单独核对 · {operation.semantic_review.reason}
              {operation.semantic_review.proposed !== operation.category && `（原类别为${relationTypes[operation.semantic_review.proposed] ?? operation.semantic_review.proposed}）`}</p>}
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
          <span className="studio-review-count">已选 {approved.length} 项 · 将应用 {submission.count} 项</span>
          {blocked && <button onClick={() => jump(blocked.id)}>{submission.blocked.size} 项冲突将跳过 · 查看</button>}
          {undo && <button aria-label="撤销上一步审核" onClick={() => { setDecisions(undo); setUndo(null); setError(''); }}><Undo2 size={14}/>撤销</button>}
        </div>
        {applyBlock || (!submission.rejectAll && <p>本轮将跳过 {operations.length - submission.count} 项。提交后本轮审核结束，其他话题保留为候选。</p>)}
        {error && <p role="alert">{error}</p>}
        <button className="kn-primary ai-apply" onClick={() => void apply()} disabled={!ready}>
          {busy ? '正在应用…' : completed ? '已完成审核' : submission.rejectAll ? '结束审核，不写入图谱' : '应用审核结果'}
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

function Conversation({ holdPreview, nodeRef, clearNode, url, graphUrl, open, applyBlock, onApplied, onPreview, onLocate, initialTask, knowledgeRevision, onStaleChange }: {
  nodeRef?: {id:string;label:string;version?:number};
  clearNode: () => void;
  holdPreview: (revision: number | null) => void;
  onStaleChange: (stale: boolean) => void;
  knowledgeRevision?: number;
  url: string; graphUrl: string; open: boolean; applyBlock: React.ReactNode; onApplied: () => void;
  onPreview: (operations: StudioOperation[]) => void; onLocate: () => void;
  initialTask?: string;
}) {
  const [state, setState] = useState<ChatState | null>(null);
  const [liveRevision, setLiveRevision] = useState(0);
  const [invalidated, setInvalidated] = useState<string | null>(null);
  const [pending,setPending]=useState(()=>readPending(url));
  const [quoted,setQuoted]=useState<string[]>(pending?.messages??[]);
  const [refs,setRefs]=useState<NodeReference[]>(pending?.refs??[]);
  const [selection, setSelection] = useState(pending?.topic??initialTask);
  const submittingLock=useRef(false);
  const waitKey = privateStorageKey('answer-wait-' + url);
  const controller = useRef<AbortController | null>(null);
  const [waiting,setWaiting] = useState<{seconds:number;attempt:number;minute:boolean}|null>(null);
  const [paused,setPaused] = useState<WaitingAnswer | null>(() => {
    try {
      const saved = JSON.parse(sessionStorage.getItem(waitKey) ?? 'null');
      if (saved?.body?.request_id && typeof saved.body.content === 'string' &&
          Number.isInteger(saved.attempt) && saved.attempt >= 1 && saved.attempt <= maxRetries &&
          saved.due >= Date.now()-300000 && saved.due <= Date.now()+300000) return saved;
      sessionStorage.removeItem(waitKey);
    } catch { /* Storage is optional. */ }
    return null;
  });
  function storeWait(record:WaitingAnswer|null) {
    try {
      if (record) sessionStorage.setItem(waitKey,JSON.stringify(record));
      else sessionStorage.removeItem(waitKey);
    } catch { /* In-memory countdown remains usable. */ }
  }
  useEffect(()=>()=>controller.current?.abort(),[]);
  function cancelWait() {
    storeWait(null);
    setPaused(null);
    controller.current?.abort();
  }
  function clearPending(){
    sessionStorage.removeItem('clarify:'+url);
    setPending(undefined);setClarifying(false);
  }
  function quote(id:string){
    setQuoted(old=>old.includes(id)?old.filter(v=>v!==id):[...old,id].slice(-12));
  }
  function pin(ref:NodeReference){
    setRefs(old=>old.some(r=>r.id===ref.id)?old:[...old,ref].slice(-12))
  }
  const [picker,setPicker]=useState(!!pending);
  const [clarifying,setClarifying]=useState(!!pending);
  const [pinned,setPinned]=useState(false);
  const [version,setVersion]=useState<{task:string; number:number; operations:StudioOperation[]}>();
  const [input, setInput] = useState(paused?.body.content ?? pending?.text??'');
  const [shared,setShared] = useState<Material[]>([]);
  const [attachment, setAttachment] = useState<File | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const [mode, setMode] = useState<Mode>('AUTO');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [collapsedReview, setCollapsedReview] = useState<string | null>(null);
  const [mobileReview, setMobileReview] = useState('');
  const thread = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const composer = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    if (open && thread.current) thread.current.scrollTop = thread.current.scrollHeight;
  }, [open, state?.messages.length]);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [connection, setConnection] = useState('连接中');
  const [submitting, setSubmitting] = useState(false);
  const retry = useRef<{ key: string; file: File | null; id: string } | null>(null);
  const restoreRetry = useRef<{ candidate: string; id: string } | null>(null);
  const documentRetry = useRef<{ task: string; id: string } | null>(null);
  const refresh = useRef<() => Promise<void>>(async () => {});
  const taskId = selection ?? [...(state?.messages ?? [])].reverse().find(m=>state?.tasks.some(t=>t.id===m.task_id && t.intent!=='RESTORE'))?.task_id ?? state?.tasks.find(t=>t.intent!=='RESTORE')?.id ?? '';
  const task = state?.tasks.find(item => item.id === taskId);
  const startChoice = !!state && !refs.length && !quoted.length && !version && !shared.length && !attachment;
  useEffect(() => {
    if (follow.current && thread.current) thread.current.scrollTop = thread.current.scrollHeight;
  }, [task?.activity?.at(-1)?.id, task?.draft, submitting, task?.status]);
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
    if (open && !applyBlock && knowledgeRevision != null && knowledgeRevision < latestRevision &&
        reloaded.current < latestRevision) {
      reloaded.current = latestRevision;
      onApplied();
    }
  }, [open, applyBlock, knowledgeRevision, latestRevision, onApplied]);
  // Older snapshots remain visual context only. The server still checks every write.
  const olderBranches = state?.network?.filter(b => b.base_knowledge_revision < latestRevision) ?? [];
  const siblings = useMemo(() => state
    ? (state.network ?? []).filter(branch=>branch.task_id!==taskId || task?.status!=='REVIEW' || stale).flatMap(branch=>branch.operations)
    : [], [state?.network, stale, taskId, task?.status]);
  const renderNetwork = useCallback((operations:StudioOperation[])=>{
    onPreview([...operations,...siblings]);
  },[onPreview,siblings]);
  useEffect(()=>{
    if(state && task?.status!=='REVIEW') renderNetwork(task?.status==='FINALIZED'?[]:task?.operations??[]);
    return ()=>onPreview([]);
  },[!!state,task?.status,task?.operations,renderNetwork,onPreview]);
  useEffect(()=>()=>onPreview([]),[onPreview]);

  useEffect(() => {
    const controller = new AbortController();
    const signal = controller.signal;
    let cursor: string | null = null;
    let networkRevision: string | undefined;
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
                if (frame.event === 'network_revision') {
                  if (networkRevision !== frame.data && frame.data !== '0') await refresh.current();
                  networkRevision = frame.data;
                  continue;
                }
                if (frame.event === 'knowledge_revision') {
                  const revision = Number(frame.data);
                  if (Number.isSafeInteger(revision)) setLiveRevision(previous => Math.max(previous, revision));
                  continue;
                }
                if (frame.event === 'draft' && frame.data) {
                  const draft: Draft = JSON.parse(frame.data);
                  if (draft.format === 'draft') setState(previous => !previous ? previous : ({
                    ...previous, tasks: previous.tasks.map(t =>
                      t.id === draft.task_id && t.revision === draft.revision && t.run_id === draft.run_id &&
                      t.status === 'WORKING' && !['summary','validating','graph_refresh','graph_busy','reference_changed'].includes(t.activity?.at(-1)?.stage ?? '')
                        ? {...t,draft} : t),
                  }));
                  continue;
                }
                if (!frame.data || !frame.id) continue;
                if (frame.event === 'progress') {
                  const item: Activity = JSON.parse(frame.data);
                  if (item.format === 'activity') setState(previous => !previous ? previous : ({
                    ...previous, tasks: previous.tasks.map(t => {
                      if (t.id !== item.task_id || t.run_id !== item.run_id || t.revision !== item.revision ||
                          t.status !== 'WORKING' || Number(item.id) <= Number(t.activity?.at(-1)?.id ?? 0)) return t;
                      return {...t, draft: ['waiting','repair','validating','summary','graph_refresh','graph_busy','reference_changed'].includes(item.stage) ? undefined : t.draft,
                        activity: [...(t.activity ?? []), item].slice(-32)};
                    }),
                  }));
                }
                else if (frame.event !== 'step') await refresh.current();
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
  }, [url]);

  function chooseTopic(id:string) {
    setSelection(id);setMode('AUTO');setPinned(false);setPicker(false);setVersion(undefined);
    setHistoryOpen(false);setError('');clearPending();setRefs([]);clearNode();
    composer.current?.focus();
  }
  async function viewVersion(item:Task,n:number) {
    setBusy(true);
    try{
      const detail = await api<{operations:StudioOperation[]}>(url+'/tasks/'+item.id+'/versions/'+n);
      chooseTopic(item.id);setPinned(true);
      setVersion({task:item.id,number:n,operations:detail.operations});
    }catch(e){setError((e as Error).message)}finally{setBusy(false)}
  }
  useEffect(()=>{
    if(!nodeRef)return;
    const owner=state?.tasks.find(t=>t.operations?.some(o=>o.id===nodeRef.id));
    const op=owner?.operations?.find(o=>o.id===nodeRef.id && o.kind==='CREATE_CONCEPT');
    if(!busy && !attachment && !version){
      if(nodeRef.version!=null) pin({id:nodeRef.id,label:nodeRef.label,kind:'formal',version:nodeRef.version});
      else if(op && owner && !olderBranches.some(b=>b.task_id===owner.id)){
        if(owner.id!==taskId){setSelection(owner.id);setRefs([]);setPinned(false);clearPending()}
        pin({id:op.id,label:op.label,kind:'candidate',task_id:owner.id,version:owner.revision});
      }
      else if(state?.network?.some(b=>b.operations.some(o=>o.id===nodeRef.id && o.kind==='CREATE_CONCEPT'))){
        setInput(old=>old?old+' '+nodeRef.label:nodeRef.label);setError('');
      }
      else setError('只能引用当前图谱中的概念节点');
    }
    clearNode();composer.current?.focus()
  },[nodeRef])
  async function stop(){
    if(!task?.run_id || busy)return;
    setBusy(true);
    try{await api(url+'/tasks/'+task.id+'/stop?run_id='+task.run_id+'&revision='+task.revision,{body:{}});
      await refresh.current()}catch(e){setError((e as Error).message)}finally{setBusy(false)}
  }
  const send = async (event: Pick<FormEvent,'preventDefault'>, choice?:string,operation?:'delete'|'define'|'expand'|'explain'|'brainstorm'|'answer'|'retry',remove?:StudioOperation, resume?:WaitingAnswer) => {
    event.preventDefault();
    const selectedRefs:NodeReference[]=remove && task ? [{kind:'candidate',task_id:task.id,version:task.revision,id:remove.id,label:remove.label}]:refs;
    const content = operation==='retry'?'重新执行上次失败的请求':operation==='delete'?'移除候选「'+selectedRefs[0].label+'」':input.trim() || (operation==='expand'?'扩展引用节点':operation==='explain'?'解释引用节点':'');
    if ((!content && !attachment) || busy || submittingLock.current || (paused && !resume)) return;
    const target=choice??(task?.intent==='RESTORE'?'':taskId);
    const selected=state?.tasks.find(t=>t.id===target);
    if (choice && pending && selected && pending.versions[choice]!==selected.revision+'/'+selected.status){
      setError('话题状态已变化，请核对最新候选后重新发送');clearPending();setPicker(false);return;
    }
    if(!resume && selectedRefs.some(r=>r.task_id && r.task_id!==target)){
      setError('候选引用属于其他话题，请先移除该引用');return;
    }
    if(operation==='define' && !input.trim()){setError('请在输入框填写完整的新定义');return}
    if((operation==='delete'||operation==='define') && !window.confirm((operation==='delete'?'从候选中移除':'修改候选定义')+'「'+selectedRefs[0].label+'」？将生成新版本供审核。'))return;
    const base=version?.task===target?version.number:pending?.topic===target?pending?.base:undefined;
    const body = {content,task_id:target||null,operation,expected_revision:selected?.revision,expected_status:selected?.status,
      references:selectedRefs.map(({label,...ref})=>ref),message_ids:quoted,
      routing: target && (choice!==undefined || pinned || base) ? 'reference' : (choice??selection)===''?'new':'auto',
      ...(base?{base_revision:base}:{}),
      ...(!taskId && !attachment && shared.length ? { shared_attachment_ids: shared.map(m => m.message_id) } : {}),
      mode: target===taskId && task?.status === 'WORKING' ? mode : 'AUTO' };
    submittingLock.current=true;
    const requestController = new AbortController();
    controller.current = requestController;
    const key = JSON.stringify(body);
    if (retry.current?.key !== key || retry.current.file !== attachment) {
      retry.current = { key, file: attachment, id: crypto.randomUUID() };
    }
    setBusy(true);
    follow.current = true;
    setSubmitting(true);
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
        const envelope = resume?.body ?? {...body,request_id:retry.current.id};
        let saved:WaitingAnswer|null = null;
        result = await sendMessage(url+'/messages',envelope,requestController.signal,(record,seconds)=>{
          if (record && record!==saved) { saved=record; storeWait(record); }
          setWaiting(record ? {seconds,attempt:record.attempt,minute:record.minute} : null);
        },resume);
      }
      setInput('');
      setAttachment(null);
      setShared([]);
      if (fileInput.current) fileInput.current.value = '';
      setMode('AUTO');
      retry.current = null;
      setPicker(false);setClarifying(false);setPinned(false);setVersion(undefined);clearNode();
      clearPending();setRefs([]);setQuoted([]);if(result.task_id)setSelection(result.task_id);
      await refresh.current();
    } catch (reason) {
      if (requestController.signal.aborted) {
        setError('自动重试已取消，原问题已保留。');
      } else if(reason instanceof StudioError && ['PLANNER_PROTOCOL_ERROR','INTENT_ACTION_REQUIRED'].includes(reason.code??'') &&
          !attachment && !refs.length && !quoted.length && !shared.length && !version){
        const next:Pending={fallback:true,text:content,refs:[],messages:[],topic:target,versions:{}};
        sessionStorage.setItem('clarify:'+url,JSON.stringify(next));setPending(next);
        setClarifying(true);setPicker(true);retry.current=null;setError('');
      }else if(reason instanceof StudioError && (reason.code==='INTENT_CLARIFICATION_REQUIRED' ||
        (reason.code==='INTENT_ACTION_REQUIRED' && !state?.tasks.length && !refs.length && !shared.length && !attachment))){
        const next={text:content,refs,messages:quoted,topic:target,base,versions:Object.fromEntries((state?.tasks??[]).map(t=>[t.id,t.revision+'/'+t.status]))};
        sessionStorage.setItem('clarify:'+url,JSON.stringify(next));setPending(next);
        setClarifying(true);setPicker(true);retry.current=null;setError('请在原消息中补充要探索的概念或希望修改的内容。');
        await refresh.current();
      }else if (reason instanceof StudioError && reason.code === 'ANSWER_RATE_LIMITED' && reason.retryable) {
        setError('已达到自动重试上限，原问题已保留。' + reason.message);
      }else setError((reason as Error).message);
    } finally {
      if (!requestController.signal.aborted) storeWait(null);
      controller.current=null;
      setWaiting(null);
      submittingLock.current=false;setSubmitting(false);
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
  useEffect(()=>{
    if (!paused || !state || submittingLock.current || !open) return;
    setPaused(null);
    void send({preventDefault(){}},undefined,undefined,undefined,paused);
  },[paused,!!state,open]);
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
        <small><Network size={14}/> 全图联动 · 输入已有概念即可扩展</small>
        <button type="button" onClick={() => setHistoryOpen(value => !value)}><History size={15}/>断言历史</button>
      </div>
      <div className="ai-scroll" ref={thread} onScroll={({currentTarget: el})=>{
        follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 64;
      }}>
      <div className="ai-thread">
      {olderBranches.length > 0 && <p className="topic-warning">{olderBranches.length} 组旧版候选仍以虚线预览，需重新生成后才能应用。</p>}
      {state && !state.messages.length && !task && <div className="ai-empty">
        <Sparkles size={32}/><h2>今天想探索什么？</h2>
        <p>输入一个主题，或上传文档，提取概念与它们之间的关系。</p>
        {([[Compass, '发散思路', '脑暴：光伏发电'], [Network, '梳理关系', '梳理机器学习和深度学习的关系'], [BookOpen, '理解概念', '什么是知识图谱？']] as const).map(([Icon, title, prompt]) =>
          <button key={title} type="button" onClick={() => { setInput(prompt); composer.current?.focus(); }}>
            <Icon size={18}/>{title}<small>{prompt}</small>
          </button>)}
      </div>}
      <div className="studio-messages" role="log" aria-label="会话消息">
        {state?.messages.map(message => message.role === 'assistant' && message.format === 'markdown'
          ? <article className="kn-assistant" key={message.id}><b>Knote AI</b><Answer content={message.content}/><button type="button" disabled={busy||!!attachment} aria-pressed={quoted.includes(message.id)} onClick={()=>quote(message.id)}>引用回答</button></article>
          : <p key={message.id} data-role={message.role}><b>{message.role === 'user' ? '我' : 'Knote AI'}</b>{message.content}
          {message.task_id && <button type="button" disabled={busy} className="topic-link" onClick={()=>chooseTopic(message.task_id!)}>
            <Compass size={13}/>{state.tasks.find(t=>t.id===message.task_id)?.topic?.slice(0,24) || '查看话题'} · 第 {message.revision} 版</button>}
          {message.context?.base_revision && <small>基于第 {message.context.base_revision} 版</small>}
          <button className="topic-link" type="button" disabled={busy||!!attachment} onClick={()=>quote(message.id)}>引用消息</button>
          {message.filename && <small className="studio-attachment-name">{message.filename}</small>}</p>)}
      </div>
      {submitting && !waiting && <div role="status" className="kn-pending"><RefreshCw size={14} className="kn-spinning"/>
        {attachment ? '正在提交附件…' : '正在处理你的请求…'}</div>}
      {task && <section className="ai-result">
      <strong><Sparkles size={17}/>{topic(task)}</strong>
      <ChatActivity key={task.run_id + task.status} status={task.status} items={task.activity ?? []} draft={task.draft} summary={stale ? undefined : highlight(task.operations)}/>
      {stale ? <h3 className="ai-stale-label">候选已过期</h3> : task.status === 'REVIEW' && <h3>已整理出 {task.operations?.length ?? 0} 项候选变更</h3>}
      {!stale && <p role="status">{task.stopped?"已停止":taskStatus[task.status]} · 第 {task.revision} 版
        {task.deferred_revision && ` · 已排入第 ${task.deferred_revision} 版`}
      </p>}
      {task.status === 'REVIEW' && !stale && task.operations && <p className="kn-counts">
        {(['CONCEPT','RELATION','ASSERTION'] as const).map(kind=>{
          const n=task.operations!.filter(op=>op.kind.endsWith(kind)).length;
          return n ? <span key={kind}>{reviewCategories[kind]} {n}</span> : null;
        })}
      </p>}
      {task.status === 'REVIEW' && task.activity?.at(-1)?.notice &&
        <p role="note" className="ai-partial-notice">{task.activity.at(-1)?.notice}</p>}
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
        {task.outcome_message && !state?.messages.some(m => m.role === 'assistant' && m.content === task.outcome_message) && <Answer content={task.outcome_message}/>}
        <button type="button" disabled={busy || !!attachment} onClick={()=>task && chooseTopic(task.id)}>继续完善</button>
      </section>}
      {task?.status === 'FINALIZED' && task.intent !== 'RESTORE' && task.change_set_id
        && <button disabled={busy} onClick={() => void restore()}>生成撤回候选</button>}
      {task?.status === 'FAILED' && !task.stopped && task.intent === 'BRAINSTORM' &&
        <button type="button" className="kn-primary" disabled={busy || !!attachment || !!shared.length || !!refs.length || !!quoted.length || !!version || !!pending || (!!input.trim() && input.trim()!==task.topic)}
          onClick={e=>void send(e,task.id,'retry')}>重试上次请求</button>}
      {task?.status === 'FAILED' && task.intent === 'DOCUMENT'
        && <button disabled={busy} onClick={() => void retryChunks()}>重试未完成分块</button>}
      </div></div>
      <form className="ai-compose" onSubmit={event => void send(event)}>
        {!attachment && <div className="topic-area">
          <div className="topic-bar">
          <button type="button" disabled={busy} aria-expanded={picker} onClick={()=>setPicker(!picker)}>
            <Compass size={14}/><span>自动关联图谱</span></button>
          {pinned && <button type="button" disabled={busy} onClick={()=>{setPinned(false);setVersion(undefined);setRefs([]);clearPending()}}>取消引用</button>}
          {refs.map(r=><button type="button" key={r.id} onClick={()=>setRefs(old=>old.filter(v=>v.id!==r.id))}><span>节点 · {r.label} · {r.kind==='formal'?'正式':'第 '+r.version+' 版'}</span><X size={13}/></button>)}
          {quoted.map(id=><button type="button" key={id} onClick={()=>quote(id)}><span>引用 · {state?.messages.find(m=>m.id===id)?.content.slice(0,18)}</span><X size={13}/></button>)}
          {refs.length>0 && <>
            <button type="button" disabled={busy} onClick={e=>void send(e,undefined,'explain')}>解释节点</button>
            <button type="button" disabled={busy||!!input.trim()} title="有文字需求时请使用发送按钮" onClick={e=>void send(e,undefined,'expand')}>扩展节点</button>
          </>}
          {refs.length===1 && refs[0].kind!=='formal' && <>
            <button type="button" disabled={busy} onClick={e=>void send(e,undefined,'define')}>用输入内容修改定义</button>
            <button type="button" disabled={busy||!!input.trim()} onClick={e=>void send(e,undefined,'delete')} title="关联此节点的关系需要先移除">移除候选</button>
          </>}
          {task?.status==='WORKING' && <button type="button" disabled={busy} onClick={()=>void stop()}>停止运行</button>}
          </div>
          {pending?.fallback ? <div className="topic-options node-actions">
            <b>还没提交这条消息。请选择操作，或修改后重发。</b>
            <div>
              <button type="button" disabled={busy} onClick={e=>void send(e,'','answer')}>只回答问题</button>
              <button type="button" disabled={busy} onClick={e=>void send(e,'','brainstorm')}>按新主题生成候选</button>
              <button type="button" disabled={busy} onClick={()=>{clearPending();setPicker(false)}}>取消</button>
            </div>
          </div> : picker && startChoice ?
            <div className="topic-options">
              <b>{input.trim() ? "这次想怎么处理？" : "输入内容后可选择发送方式"}</b>
              <button type="button" disabled={busy||!input.trim()} onClick={e=>void send(e,'','brainstorm')}>按主题生成候选</button>
              <button type="button" disabled={busy||!input.trim()} onClick={e=>void send(e,'','answer')}>只回答问题</button>
            </div> : null}
          {task && task.status!=='FINALIZED' && !!task.versions?.length && <details className="topic-past"><summary>历史候选 · {task.versions.length} 版</summary>
            {task.versions.map(n=><button key={n} type="button" disabled={busy} onClick={()=>void viewVersion(task,n)}>第 {n} 版</button>)}</details>}
          {version && version.task===taskId && <div className="topic-version"><b>基于第 {version.number} 版继续 · 将生成新版供审核</b>
          {version.operations.map(o=><div key={o.id}>{o.label} {o.definition} {o.kind==='CREATE_CONCEPT'&&<button type="button" onClick={()=>pin({id:o.id,label:o.label,kind:'history',version:version.number,task_id:version.task})}>引用节点</button>}</div>)}</div>}
        </div>}
        {waiting && <div className="answer-wait">
          <span role="status">{waiting.minute ? '模型每分钟额度已用完' : '模型服务正在限流'}，{waiting.seconds} 秒后自动重试（{waiting.attempt}/{maxRetries}）。原问题已保留。</span>
          <button type="button" onClick={cancelWait}>取消重试</button>
        </div>}
        {error && <p role="alert">{error}</p>}
        {task?.status === 'WORKING' && !attachment && <label>补充方式 <select value={mode}
          onChange={event => setMode(event.target.value as Mode)}>
          <option value="AUTO">自动</option><option value="STEER">立即调整</option>
          <option value="RESTART">重新开始</option><option value="DEFER">完成后继续</option>
        </select></label>}
        <textarea ref={composer} aria-label="AI 消息" onKeyDown={event => {
          if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing && !event.repeat) {
            event.preventDefault();
            if (state) event.currentTarget.form?.requestSubmit();
          }
        }} placeholder='输入概念继续扩展，或直接提问'
          disabled={busy || !!paused} maxLength={16000} value={input} onChange={event => {setInput(event.target.value);if(clarifying){clearPending();setPicker(false);setError('')}}} />
        {state && !taskId && !attachment && <MaterialPicker url={graphUrl} selected={shared}
          change={items => { setSelection(''); setShared(items); }} busy={busy} />}
        <div className="ai-send">
          <label className="ai-file" title="支持 TXT、Markdown 和 PDF">
            <Paperclip size={16}/><span>{attachment?.name ?? '文档附件'}</span>
            <input type="file" ref={fileInput} aria-label="文档附件" accept=".txt,.md,.markdown,.pdf"
              onChange={event => setAttachment(event.target.files?.[0] ?? null)} disabled={busy || shared.length > 0 || !!refs.length || !!quoted.length || !!version || clarifying} />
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
      hidden={!open || !reviewing}><Review holdPreview={holdPreview} onRemove={!busy && !version && !input && !refs.length && !quoted.length && !attachment && !pending?(e,o)=>void send(e,undefined,'delete',o):undefined} onCollapse={() => { setCollapsedReview(task.id); setMobileReview(''); }}
      key={task.change_set_id} url={url} task={task} stale={stale}
      onStale={() => setInvalidated(task.change_set_id)} refresh={() => refresh.current()}
      showSources={open && collapsedReview !== task.id && !historyOpen && connection !== '会话连接不可用'}
      applyBlock={applyBlock} onApplied={revision => {
        // The receipt and SSE may arrive in either order. Reload once per revision.
        setLiveRevision(current => Math.max(current, revision));
        void refresh.current().catch(() => {});
      }}
      onPreview={renderNetwork} onLocate={() => { setMobileReview(''); onLocate(); }} /></div>}
    {historyOpen && open && <StudioAssertionHistory graphUrl={graphUrl} chatUrl={url} onClose={() => setHistoryOpen(false)}
      onCreated={id => {
        setSelection(id);
        setHistoryOpen(false);
        void refresh.current().catch(reason => setError(reason.message));
      }} />}
  </>;
}

export function StudioChat({ sceneReady, reviewed, historyControl, formal, graphId, applyBlock, onApplied, onPreview, nodes, edges, initialTarget, knowledgeRevision }: ChatGraphData & {
  sceneReady:boolean; reviewed:boolean; historyControl?: React.ReactNode;
  formal: {id:string;entityVersion:number}[];
  knowledgeRevision?: number;
  graphId: string; applyBlock: React.ReactNode; onApplied: () => void;
  onPreview: (graphId: string, operations: StudioOperation[]) => void;
  initialTarget?: StudioRestoreTarget;
}) {
  const graphUrl = `/api/studio/graphs/${graphId}`;
  const url = `${graphUrl}/chats`;
  const [nodeRef,setNodeRef]=useState<{id:string;label:string;version?:number}>();
  const [open, setOpen] = useState(!!initialTarget);
  const [chats, setChats] = useState<Chat[] | null>(null);
  const [chatId, setChatId] = useState(initialTarget?.chat_id ?? '');
  useEffect(()=>setNodeRef(undefined),[chatId]);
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
  // The chat and formal snapshot arrive independently. Don't show a half-refreshed canvas.
  const [held, setHeld] = useState<(ChatGraphData & {revision:number; chat:string}) | null>(null);
  const holdPreview = (revision:number | null) => setHeld(revision == null ? null : {revision,chat:chatId,nodes,edges});
  useEffect(() => {
    if (!held) return;
    if (held.chat !== chatId || (sceneReady && knowledgeRevision != null && knowledgeRevision >= held.revision)) {
      setHeld(null);
      return;
    }
    // A failed reload must not leave the canvas frozen indefinitely.
    const timeout = window.setTimeout(() => setHeld(null), 15000);
    return () => window.clearTimeout(timeout);
  }, [held, knowledgeRevision, chatId, sceneReady]);
  // A revision event may cause a second snapshot reload after finalize resolves.
  // Keep the last complete view while the graph hook has no confirmed snapshot.
  const stableView = useRef<ChatGraphData | null>(null);
  useEffect(() => {
    if (knowledgeRevision != null && !held) stableView.current = { nodes, edges };
  }, [nodes, edges, knowledgeRevision, held]);
  const retained = held ?? (knowledgeRevision == null ? stableView.current : null);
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
    <dialog ref={dialog} className="studio-chat" data-reviewed={reviewed || !!retained} data-graph={graphMode} aria-label="AI 聊天" onCancel={() => setOpen(false)}>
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
      {open && graphMode !== 'hidden' && <ChatGraph graphId={graphId} holding={!!retained} historyControl={historyControl} onReference={chatId?node=>setNodeRef({...node,version:node.candidate?undefined:formal.find(c=>c.id===node.id)?.entityVersion}):undefined} nodes={retained?.nodes ?? nodes} edges={retained?.edges ?? edges} focus={focus}
        expanded={graphMode === 'expanded'} onHide={() => setGraphMode('hidden')}
        onExpand={() => setGraphMode(graphMode === 'expanded' ? 'split' : 'expanded')}/>}
      {!chatId && <div className="ai-empty">
        <Sparkles size={36}/><h2>{chats ? '从一次对话开始' : error ? '会话读取失败' : '正在读取会话…'}</h2>
        {chats && <><p>和 AI 一起梳理想法，审核后再将内容加入图谱。</p>
          <button className="kn-primary" disabled={busy} onClick={() => void create()}><Plus size={16}/>开始对话</button></>}
      </div>}
      {chatId && <Conversation holdPreview={holdPreview} nodeRef={nodeRef} clearNode={()=>setNodeRef(undefined)} key={chatId} url={`${url}/${chatId}`} graphUrl={graphUrl} open={open} applyBlock={applyBlock}
        knowledgeRevision={knowledgeRevision} onStaleChange={setHasStale} initialTask={chatId === initialTarget?.chat_id ? initialTarget.task_id : undefined}
        onPreview={preview} onApplied={onApplied} onLocate={() => {
          setGraphMode('split'); setFocus(value => value + 1);
        }} />}
    </dialog>
  </>;
}
