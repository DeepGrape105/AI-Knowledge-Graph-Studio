import React, { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Activity, Download, RefreshCw, Search, X } from 'lucide-react';
import { studioApi as api } from './studioApi';
import './developer.css';

type Run = {
  id: string | null;
  request_id: string;
  chat_id: string;
  title: string;
  created_at: string;
  status: string;
  revision: number;
  failures: number;
};
type List = { items: Run[]; more: boolean; capture: boolean };
type Step = {
  started_at: string;
  finished_at: string | null;
  step_key: string;
  attempt_no: number;
  status: string;
  error_code?: string;
  model?: string;
  http_status?: number;
  http_ms?: number;
  duration_ms: number;
  total_tokens?: number;
  tokens_estimated?: boolean;
  trace_id?: string;
};
type Payload = {
  application_error?: { status: number; code: string; detail: string };
  input: unknown;
  output: unknown;
  error: string | null;
  retry_after: string | null;
};
type Event = {
  id: string;
  event: string;
  created_at: string;
  stage?: string;
  step_key?: string;
  error_code?: string;
  reason?: string;
  scheduled_wait_ms?: number;
};
type Report = {
  run: { status: string; available_at: string };
  timeline: Event[];
  next_cursor?: string;
  terminal?: { error_code?: string };
  attention_steps: { step_key: string; status: string; error_code?: string; blocked_by?: unknown }[];
};
const names: Record<string, string> = {
  DONE: '已完成',
  RUNNING: '执行中',
  FAILED: '失败',
  ABANDONED: '已放弃',
  QUEUED: '排队中',
  SUCCEEDED: '成功',
  PLAN: '仅规划',
  SUPERSEDED: '已替换',
  DEFERRED: '已延后',
  BLOCKED: '依赖阻塞',
  RETRY_WAIT: '等待重试',
  queued: '入队',
  progress: '进度',
  run_claimed: '领取任务',
  run_yielded: '暂停等待',
  run_finished: '运行结束',
  candidate: '候选就绪',
  failed: '失败',
  step: '步骤',
  researching: '检索',
  generating: '生成',
  validating: '校验',
  retrieving: '读取图谱',
};
const label = (s: string) => names[s] || s;
const title = (k: string) =>
  (
    ({
      'planner/model': '意图规划',
      'prepare/graph-seed': '检索图谱节点',
      'prepare/subgraph': '加载子图',
      'generate/model': '生成候选',
      'validate/candidate': '校验候选',
      'publish/candidate': '发布候选',
    }) as Record<string, string>
  )[k] ||
  (k.startsWith('research/')
    ? '第 ' + k.split('/')[1] + ' 轮 · ' + (k.includes('/tool/') ? '工具调用' : '模型研究')
    : k);
const time = (s: string) => new Date(s).toLocaleTimeString('zh-CN', { hour12: false });
const ms = (n: number) =>
  n < 1000
    ? Math.round(n) + ' ms'
    : n < 60000
      ? (n / 1000).toFixed(2) + ' s'
      : Math.floor(n / 60000) + ' 分 ' + Math.floor((n % 60000) / 1000) + ' 秒';
const pretty = (v: unknown) => (typeof v === 'string' ? v : JSON.stringify(v, null, 2));
const key = (r: Run) => r.id || r.request_id;
const rowKey = (s: Step) => s.started_at + s.step_key + s.attempt_no;

function BodyView({ value, input }: { value: unknown; input: boolean }) {
  const data = value as {
    messages?: { role: string; content?: unknown; tool_calls?: unknown }[];
    choices?: { message: { content?: string; tool_calls?: unknown } }[];
  };
  const messages = input
    ? data?.messages
    : Array.isArray(data?.choices)
      ? data.choices.map((c) => c?.message).filter(Boolean)
      : undefined;
  function format(v: unknown) {
    if (typeof v !== 'string') return pretty(v);
    try {
      return pretty(JSON.parse(v));
    } catch {
      return v;
    }
  }
  if (!Array.isArray(messages) || !messages.length) return <pre>{pretty(value)}</pre>;
  return (
    <>
      {messages.map((m, i) => (
        <div key={i}>
          <b>{'role' in m ? String(m.role) : '模型回复'}</b>
          <pre>{format(m.content ?? m.tool_calls)}</pre>
        </div>
      ))}
      <details>
        <summary>{input ? '完整请求体' : '完整响应体'}（已过滤）</summary>
        <pre>{pretty(value)}</pre>
      </details>
    </>
  );
}

export function DeveloperCenter({ base, close }: { base: string; close: () => void }) {
  const modal = useRef<HTMLDialogElement>(null);
  const [q, search] = useState(''),
    [offset, page] = useState(0),
    [selected, pick] = useState('');
  const [list, setList] = useState<List>(),
    [err, error] = useState(''),
    [tick, refresh] = useState(0);
  const [status, setStatus] = useState('');
  const [live, auto] = useState(true);
  useEffect(() => {
    const el = modal.current!;
    el.showModal();
    return () => el.close();
  }, []);
  useEffect(() => {
    if (live) {
      const t = setInterval(() => {
        if (!document.hidden) refresh((i) => i + 1);
      }, 5000);
      return () => clearInterval(t);
    }
  }, [live]);
  useEffect(() => {
    const ac = new AbortController();
    const t = setTimeout(
      () =>
        api<List>(
          base +
            '/developer/runs?offset=' +
            offset +
            '&status=' +
            status +
            '&q=' +
            encodeURIComponent(q.trim()),
          {
            signal: ac.signal,
          },
        )
          .then((v) => {
            if (!ac.signal.aborted) {
              setList(v);
              error('');
            }
          })
          .catch((e) => {
            if (!ac.signal.aborted) error(e.message);
          }),
      180,
    );
    return () => {
      clearTimeout(t);
      ac.abort();
    };
  }, [base, q, offset, tick, status]);
  const run = list?.items.find((r) => key(r) === selected) || list?.items[0];
  return createPortal(
    <dialog
      ref={modal}
      className="devx"
      onCancel={(e) => {
        e.stopPropagation();
        close();
      }}
      aria-label="开发者诊断中心"
    >
      <header>
        <Activity size={21} />
        <strong>开发者诊断中心</strong>
        <span className="dx-tag">{list?.capture ? '正文采集开启 · 24 小时' : '正文采集关闭'}</span>
        <label>
          <input type="checkbox" checked={live} onChange={(e) => auto(e.target.checked)} />每 5 秒刷新
        </label>
        <button title="刷新" onClick={() => refresh((i) => i + 1)}>
          <RefreshCw size={16} />
        </button>
        <button aria-label="关闭诊断中心" onClick={close}>
          <X size={18} />
        </button>
      </header>
      <div className="dx-grid">
        <aside>
          <b>当前图谱 · 运行记录</b>
          <div className="dx-search">
            <Search size={15} />
            <input
              value={q}
              maxLength={120}
              placeholder="运行 ID、请求 ID 或会话"
              onChange={(e) => {
                search(e.target.value);
                page(0);
                pick('');
              }}
            />
          </div>
          <select
            aria-label="筛选运行状态"
            value={status}
            onChange={(e) => {
              setStatus(e.target.value);
              page(0);
              pick('');
            }}
          >
            <option value="">所有状态</option>
            <option value="ERRORS">含异常尝试</option>
            <option value="FAILED">最终失败</option>
            <option value="DONE">已完成</option>
            <option value="RUNNING">执行中</option>
            <option value="QUEUED">排队中</option>
            <option value="PLAN">仅规划</option>
          </select>
          {err && <p role="alert">{err}</p>}
          <div className="dx-scroll">
            {!list && !err
              ? '读取中…'
              : list?.items.length === 0
                ? '没有匹配的记录'
                : list?.items.map((r) => (
                    <button
                      className="dx-run"
                      aria-pressed={run === r}
                      key={key(r)}
                      onClick={() => pick(key(r))}
                    >
                      <span>
                        <b>{r.title}</b>
                        <em data-state={r.status}>{label(r.status)}</em>
                      </span>
                      <code>{key(r).slice(0, 13)}…</code>
                      <small>
                        {new Date(r.created_at).toLocaleString('zh-CN')}{' '}
                        {r.failures > 0 && <i>异常 × {r.failures}</i>}
                      </small>
                    </button>
                  ))}
          </div>
          {(offset > 0 || list?.more) && (
            <footer>
              <button disabled={!offset} onClick={() => page(offset - 50)}>
                上一页
              </button>
              {offset / 50 + 1}
              <button disabled={!list?.more} onClick={() => page(offset + 50)}>
                下一页
              </button>
            </footer>
          )}
        </aside>
        {run && <Trace key={key(run)} run={run} tick={tick} url={base + '/chats/' + run.chat_id} />}
      </div>
    </dialog>,
    document.body,
  );
}

function Trace({ run, url, tick }: { run: Run; url: string; tick: number }) {
  const [data, set] = useState<{ steps: Step[]; report?: Report }>(),
    [err, error] = useState('');
  const [chosen, choose] = useState(''),
    [filter, show] = useState('全部'),
    [tab, open] = useState('详情');
  const [payload, load] = useState<{ id: string; body: Payload }>(),
    [bodyErr, warn] = useState('');
  useEffect(() => {
    const ac = new AbortController(),
      opts = { signal: ac.signal };
    async function get() {
      const steps = await api<Step[]>(
        url + '/developer/attempts?' + (run.id ? 'run_id=' + run.id : 'request_id=' + run.request_id),
        opts,
      );
      let report: Report | undefined;
      if (run.id) {
        const path = url + '/runs/' + run.id + '/diagnostics?limit=200&after=';
        report = await api<Report>(path + '0', opts);
        while (report.next_cursor) {
          const next = await api<Report>(path + report.next_cursor, opts);
          report.timeline.push(...next.timeline);
          report.next_cursor = next.next_cursor;
        }
      }
      if (!ac.signal.aborted) {
        set({ steps, report });
        error('');
      }
    }
    get().catch((e) => {
      if (!ac.signal.aborted) error(e.message);
    });
    return () => ac.abort();
  }, [tick, url, run.id, run.request_id]);
  const steps = data?.steps || [],
    report = data?.report,
    events = report?.timeline || [];
  const calls = steps.filter((s) => s.model || s.http_status),
    failures = steps.filter((s) => s.error_code || s.status === 'FAILED');
  const rows = filter === '异常' ? failures : filter === '模型' ? calls : steps;
  const step =
    filter === '事件'
      ? undefined
      : rows.find((s) => rowKey(s) === chosen) ||
        rows.findLast((s) => s.error_code) ||
        rows.findLast((s) => s.trace_id) ||
        rows.at(-1);
  const id = step?.trace_id;
  useEffect(() => {
    const ac = new AbortController();
    warn('');
    load(undefined);
    if (id)
      api<Payload>(url + '/developer/calls/' + id, { signal: ac.signal })
        .then((body) => {
          if (!ac.signal.aborted) load({ id, body });
        })
        .catch((e) => {
          if (!ac.signal.aborted) warn(e.message);
        });
    return () => ac.abort();
  }, [url, id]);
  const body = payload?.id === id ? payload?.body : undefined;
  const state = report?.run.status || run.status;
  const start = Math.min(Date.parse(run.created_at), ...steps.map((s) => Date.parse(s.started_at)));
  const end = Math.max(
    start,
    ...steps.map((s) =>
      s.finished_at ? Date.parse(s.finished_at) : Date.parse(s.started_at) + Number(s.duration_ms),
    ),
    ...events.map((e) => Date.parse(e.created_at)),
    ['RUNNING', 'QUEUED'].includes(state) ? Date.now() : 0,
  );
  const duration = end - start;
  function download() {
    const a = document.createElement('a');
    const file = URL.createObjectURL(
      new Blob([pretty({ run, ...data, selected_call: id, selected_payload: body })], {
        type: 'application/json',
      }),
    );
    a.href = file;
    a.download = 'diagnostics-' + key(run) + '.json';
    a.click();
    setTimeout(() => URL.revokeObjectURL(file), 1000);
  }
  if (!data) return <p>{err || '正在读取执行记录…'}</p>;
  return (
    <main>
      <div className="dx-summary">
        <div>
          <b>
            {run.id ? '运行' : '规划请求'} · {label(state)}
          </b>{' '}
          <code>{key(run)}</code>
          <button title="包含时间线和当前选中的调用正文，请勿公开敏感内容" onClick={download}>
            <Download size={14} />
            导出当前诊断
          </button>
        </div>
        <div className="dx-metrics">
          {[
            ['流程跨度', ms(duration)],
            ['模型请求', calls.length + ' 次'],
            ['模型累计耗时', ms(calls.reduce((n, s) => n + (s.http_ms || 0), 0))],
            ['失败尝试', failures.length + ' 次'],
          ].map(([k, v]) => (
            <div key={k}>
              {k}
              <strong>{v}</strong>
            </div>
          ))}
        </div>
        {err && <p role="alert">{err}</p>}
        {state === 'QUEUED' && report && <p>已排队 · 下次可执行时间 {time(report.run.available_at)}</p>}
        {report?.terminal?.error_code && <p role="alert">运行结束 · {report.terminal.error_code}</p>}
      </div>
      <div className="dx-work">
        <section>
          <nav>
            {['全部', '模型', '异常', '事件'].map((k) => (
              <button
                key={k}
                aria-pressed={filter === k}
                onClick={() => {
                  show(k);
                  choose('');
                  open('详情');
                }}
              >
                {k}
              </button>
            ))}
          </nav>
          <div className="dx-scroll">
            {filter === '事件'
              ? events.map((e) => (
                  <details key={e.id}>
                    <summary>
                      {time(e.created_at)}　{label(e.event)} ·{' '}
                      {label(e.stage || e.step_key || e.reason || e.error_code || '')}
                      {e.scheduled_wait_ms ? ' ' + ms(e.scheduled_wait_ms) : ''}
                    </summary>
                    <pre>{pretty(e)}</pre>
                  </details>
                ))
              : rows.length === 0
                ? '暂无对应步骤'
                : rows.map((s, i) => {
                    const gap = i
                      ? Date.parse(s.started_at) - Date.parse(rows[i - 1].finished_at || s.started_at)
                      : 0;
                    return (
                      <div key={rowKey(s)}>
                        {gap > 1000 && filter === '全部' && <small className="dx-gap">间隔 {ms(gap)}</small>}
                        <button
                          className="dx-step"
                          data-state={s.status}
                          aria-pressed={step === s}
                          onClick={() => {
                            choose(rowKey(s));
                            open('详情');
                          }}
                        >
                          <span>
                            <b>
                              {title(s.step_key)} · #{s.attempt_no}
                            </b>
                            <em data-state={s.status}>{s.error_code || label(s.status)}</em>
                          </span>
                          <small>
                            {time(s.started_at)}　{s.http_status && 'HTTP ' + s.http_status + ' · '}　
                            {ms(s.duration_ms)}
                          </small>
                          <span className="dx-track">
                            <span
                              style={{
                                left:
                                  (100 * (Date.parse(s.started_at) - start)) / Math.max(duration, 1) + '%',
                                width: (100 * s.duration_ms) / Math.max(duration, 1) + '%',
                              }}
                            />
                          </span>
                        </button>
                      </div>
                    );
                  })}
          </div>
        </section>
        <section>
          <nav>
            {['详情', '输入', '输出'].map((k) => (
              <button key={k} aria-pressed={tab === k} onClick={() => open(k)}>
                {k}
              </button>
            ))}
          </nav>
          <div key={(step ? rowKey(step) : 'events') + tab} className="dx-scroll dx-info">
            {step ? (
              <>
                <strong>
                  {title(step.step_key)} · 第 {step.attempt_no} 次
                </strong>
                <code>{step.step_key}</code>
                {tab === '详情' ? (
                  <>
                    {step.error_code && (
                      <div className="dx-error">
                        <b>{step.error_code}</b>
                        {step.http_status === 429 && (
                          <p>供应商限流。查看响应中的错误码和消息，区分请求次数与 Token 限制。</p>
                        )}
                        {body?.application_error && <pre>{pretty(body.application_error)}</pre>}
                        {body && <pre>{pretty(body.error || body.output)}</pre>}
                        {body?.retry_after && <p>Retry-After: {body.retry_after}</p>}
                      </div>
                    )}
                    <dl>
                      {[
                        ['执行状态', label(step.status)],
                        ['开始时间', new Date(step.started_at).toLocaleString('zh-CN')],
                        ['步骤耗时', ms(step.duration_ms)],
                        ['模型', step.model],
                        ['HTTP 状态', step.http_status],
                        ['请求耗时', step.http_ms != null ? ms(step.http_ms) : null],
                        [
                          'Token',
                          step.total_tokens != null
                            ? step.total_tokens + (step.tokens_estimated ? '（预估）' : '')
                            : null,
                        ],
                        ['请求 ID', run.request_id],
                      ].map(
                        ([k, v]) =>
                          v != null && (
                            <div key={k}>
                              <dt>{k}</dt>
                              <dd>{v}</dd>
                            </div>
                          ),
                      )}
                    </dl>
                    {report?.attention_steps
                      .filter((a) => a.blocked_by)
                      .map((a) => (
                        <details key={a.step_key}>
                          <summary>依赖阻塞 · {a.step_key}</summary>
                          <pre>{pretty(a.blocked_by)}</pre>
                        </details>
                      ))}
                  </>
                ) : (
                  body && (
                    <BodyView
                      input={tab === '输入'}
                      value={tab === '输入' ? body.input : (body.output ?? body.error)}
                    />
                  )
                )}
                {bodyErr ||
                  (!id ? (
                    <p>
                      {step.model
                        ? '无调用正文。历史记录、未启用采集或超过 24 小时的请求仅显示已有指标。'
                        : '本步骤没有采集模型正文。'}
                    </p>
                  ) : !body ? (
                    '正在读取调用…'
                  ) : (
                    <small>敏感字段已过滤，仍可能包含业务数据。单侧最多 65,536 字符。</small>
                  ))}
              </>
            ) : (
              <>
                <strong>执行记录</strong>
                <p>按时间顺序展开左侧事件，可查看重试安排、任务领取与候选发布过程。</p>
                <code>{run.request_id}</code>
                {report?.attention_steps.map((a) => <pre key={a.step_key}>{pretty(a)}</pre>)}
              </>
            )}
          </div>
        </section>
      </div>
    </main>
  );
}
