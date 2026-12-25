import { useCallback, useEffect, useRef, useState } from 'react';
import { studioApi } from './studioApi';

interface Attempt {
  attempt_no: number;
  generation: number;
  provider_kind?: string | null;
  provider_model?: string | null;
  provider_latency_ms?: number | null;
  provider_http_status?: number | null;
  total_tokens?: number | null;
  tokens_estimated?: boolean;
  budget_state?: string | null;
  duration_ms?: number | null;
}

interface TimelineEntry {
  id: string;
  created_at: string;
  event: string;
  generation?: number;
  worker_id?: string;
  stage?: string;
  research_stop?: string;
  research_delta?: { shadow_stop: boolean; warning?: string; tools: {
    tool: string; status: string; warning?: string; delta: Record<string,number> }[] };
  status?: string;
  step_key?: string;
  error_code?: string | null;
  reason?: string;
  delay_ms?: number;
  scheduled_wait_ms?: number;
  publication_ms?: number | null;
  next_attempt_at?: string | null;
  attempt?: Attempt | null;
}

interface Diagnosis {
  admission?: { waits: number; wait_ms: number; expired: number; rate_limited: number;
    admission_ms: number; lock_ms: number; unknown_reserved_tokens: number;
    quotas: { active: number; concurrency_limit: number; rpm_left: number; tpm_left: number; cooldown_seconds: number }[] };
  run: { id: string; request_id: string | null; generation: number; claim_count: number; takeover_count: number;
    status: string; lease_expired: boolean; available_at: string };
  terminal: { event: string; status?: string; error_code: string | null } | null;
  waiting: { reason: string } | null;
  budget: { model_calls: number; charged_tokens: number; max_tokens: number } | null;
  attempt_totals: { attempts: number; abandoned: number; unknown_usage: number; reported_tokens: number };
  attention_steps: { id: string; step_key: string; status: string; error_code: string | null;
    next_attempt_at: string | null; blocked_by: Record<string, string | { code: string }> | null }[];
  timeline: TimelineEntry[];
  next_cursor: string | null;
}

const title: Record<string, string> = { queued: '入队', deferred: '安排后续版本', run_claimed: 'Worker 领取',
  run_yielded: '等待下次领取', run_finished: '运行结束', progress: '进度', step: '步骤',
  candidate: '候选已发布', failed: '运行失败' };
const status: Record<string, string> = { RUNNING: '执行中', QUEUED: '排队中', DONE: '成功', FAILED: '失败',
  SUPERSEDED: '已被替换', RETRY_WAIT: '等待重试', BLOCKED: '依赖阻塞', SUCCEEDED: '成功',
  PENDING: '待执行', SLICE_PENDING: '等待下一批', DEFERRED: '已安排后续版本' };

function localTime(value: string) {
  return new Date(value).toLocaleString();
}

export function StudioRunDiagnostics({ chatUrl, runId }: { chatUrl: string; runId: string }) {
  const [data, setData] = useState<Diagnosis | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const request = useRef<AbortController | null>(null);
  const load = useCallback(async (after?: string) => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    setError('');
    try {
      const response = await studioApi<Diagnosis>(`${chatUrl}/runs/${runId}/diagnostics?after=${after ?? '0'}`,
        { signal: controller.signal });
      if (!controller.signal.aborted) setData(previous => ({ ...response,
        timeline: after && previous ? [...previous.timeline, ...response.timeline] : response.timeline }));
    } catch (reason) {
      if (!controller.signal.aborted) setError((reason as Error).message);
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }, [chatUrl, runId]);

  useEffect(() => {
    void load();
    return () => request.current?.abort();
  }, [load]);

  return <section className="studio-run-diagnostics" aria-label="执行诊断">
    <header><strong>执行诊断</strong><button type="button" disabled={loading} onClick={() => void load()}>刷新诊断</button></header>
    {loading && <p role="status">正在读取执行记录</p>}
    {error && <p role="alert">{error}</p>}
    {data && <>
      <dl>
        <dt>运行</dt><dd><code>{data.run.id}</code></dd>
        {data.run.request_id && <><dt>请求</dt><dd><code>{data.run.request_id}</code></dd></>}
        <dt>状态</dt><dd>{status[data.terminal?.status ?? data.run.status] ?? data.run.status}
          {data.terminal?.error_code && ` · ${data.terminal.error_code}`}
          {data.run.lease_expired && ' · Worker 租约已过期'}</dd>
        <dt>领取</dt><dd>Generation {data.run.generation} · {data.run.claim_count} 次领取 · {data.run.takeover_count} 次接管</dd>
        <dt>尝试</dt><dd>{data.attempt_totals.attempts} 次 · {data.attempt_totals.abandoned} 次放弃
          {data.attempt_totals.unknown_usage > 0 && ` · ${data.attempt_totals.unknown_usage} 次用量未知`}</dd>
        {data.waiting && <><dt>等待</dt><dd>{status[data.waiting.reason]} · {localTime(data.run.available_at)}</dd></>}
        {data.budget && <><dt>模型与预算</dt><dd>{data.budget.model_calls} 次 · {data.budget.charged_tokens} / {data.budget.max_tokens} Token</dd></>}
        {data.admission && <>
          <dt>用量</dt><dd>已报告 {data.attempt_totals.reported_tokens} · UNKNOWN 预留 {data.admission.unknown_reserved_tokens}</dd>
          {data.admission.quotas.length > 0 && <>
            <dt>准入</dt><dd>等待 {data.admission.waits} 次 · {Math.round(data.admission.wait_ms)} ms ·
              429 × {data.admission.rate_limited} · 回收 {data.admission.expired} 次</dd>
            <dt>判定耗时</dt><dd>{Math.round(data.admission.admission_ms)} ms · 含取锁 {Math.round(data.admission.lock_ms)} ms</dd>
            <dt>共享额度</dt><dd>{data.admission.quotas.map((q,i) => <div key={i}>
              并发 {q.active}/{q.concurrency_limit} · RPM 余 {Math.floor(q.rpm_left)} · TPM 余 {Math.floor(q.tpm_left)} ·
              冷却 {Number(q.cooldown_seconds).toFixed(1)} s</div>)}</dd>
          </>}
        </>}
      </dl>
      {data.attention_steps.length > 0 && <details>
        <summary>该修订的步骤状态与依赖</summary>
        <ul>{data.attention_steps.map(step => <li key={step.id}>
          <code>{step.step_key}</code> · {status[step.status] ?? step.status}
          {step.error_code && ` · ${step.error_code}`}
          {step.next_attempt_at && ` · ${localTime(step.next_attempt_at)}`}
          {step.blocked_by && <ul>{Object.entries(step.blocked_by).map(([key, cause]) => <li key={key}>
            <code>{key}</code> · {typeof cause === 'string' ? cause : cause.code}</li>)}</ul>}
        </li>)}</ul>
      </details>}
      {data.timeline.length ? <ol aria-label="执行时间线">
        {data.timeline.map(entry => <li key={entry.id}>
          <time dateTime={entry.created_at}>{localTime(entry.created_at)}</time>
          {' · '}{title[entry.event] ?? entry.event}
          {entry.step_key && <> · <code>{entry.step_key}</code></>}
          {entry.stage && ` · ${entry.stage}`}
          {entry.research_delta?.tools.map((item,index) => <small key={index}>
            {' · '}{item.tool} {item.status} {Object.entries(item.delta).map(([k,n]) => k + ' +' + n).join(' ')}
            {item.warning === 'EXPECTED_CONCEPT_GOT_CHUNK' ? '文档块 ID 不能用于图谱邻居，请改用 read_document' :
              item.warning === 'EXPECTED_CHUNK_GOT_CONCEPT' ? '读取原文需要文档块 ID，不能使用概念 ID' : item.warning}
          </small>)}
          {entry.research_delta?.warning}
          {entry.research_delta?.shadow_stop && ' · 建议提前停止（仅记录）'}
          {entry.research_stop && ' · Research 停止 ' + entry.research_stop}
          {entry.status && ` · ${status[entry.status] ?? entry.status}`}
          {entry.error_code && ` · ${entry.error_code}`}
          {entry.reason && ` · ${status[entry.reason] ?? entry.reason}`}
          {entry.generation !== undefined && ` · Generation ${entry.generation}`}
          {entry.worker_id && <> · Worker <code>{entry.worker_id}</code></>}
          {entry.delay_ms !== undefined && ` · 领取等待 ${entry.delay_ms.toFixed(1)} ms`}
          {entry.scheduled_wait_ms !== undefined && ` · 计划等待 ${(entry.scheduled_wait_ms / 1000).toFixed(1)} 秒`}
          {entry.publication_ms != null && ` · 发布 ${entry.publication_ms.toFixed(1)} ms`}
          {entry.attempt && <small>尝试 #{entry.attempt.attempt_no} · Generation {entry.attempt.generation}
            {entry.attempt.duration_ms != null && ` · ${entry.attempt.duration_ms.toFixed(1)} ms`}
            {entry.attempt.provider_kind && ` · ${entry.attempt.provider_kind}`}
            {entry.attempt.provider_model && ` · ${entry.attempt.provider_model}`}
            {entry.attempt.provider_http_status && ` · HTTP ${entry.attempt.provider_http_status}`}
            {entry.attempt.provider_latency_ms != null && ` · HTTP ${entry.attempt.provider_latency_ms.toFixed(1)} ms`}
            {entry.attempt.total_tokens != null && ` · ${entry.attempt.total_tokens} Token${entry.attempt.tokens_estimated ? '（估算）' : ''}`}
            {entry.attempt.budget_state === 'UNKNOWN' && ' · 用量未知'}</small>}
        </li>)}
      </ol> : <p>暂无执行事件</p>}
      {data.next_cursor && <button type="button" disabled={loading}
        onClick={() => void load(data.next_cursor ?? undefined)}>加载更多</button>}
    </>}
  </section>;
}
