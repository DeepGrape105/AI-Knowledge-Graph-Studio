import { useMemo, useState } from 'react';
import type { AgentRun, AgentToolObservation } from './agentTypes';
import type { ChangeSetStatus } from './changeSetTypes';
import type { TaskConnection, TaskSnapshot } from './taskEvents';

interface Props {
  run: AgentRun;
  observations: AgentToolObservation[];
  busy: boolean;
  connection?: TaskConnection;
  task?: TaskSnapshot | null;
  reviewStatus?: ChangeSetStatus | null;
  applyUnknown?: boolean;
  onCancel: () => void;
  onRetry: () => void;
  onClarify: (choice: string, freeText: string) => void;
  onOpenReview: () => void;
  onDismiss: () => void;
}

const statusText: Record<AgentRun['status'], string> = {
  CREATED: '任务已创建', EXPLORING: '正在探索', TOOL_RUNNING: '工具执行中', VALIDATING: '正在校验知识',
  WAITING_CLARIFICATION: '等待概念含义确认', CANDIDATES_READY: '候选已就绪，等待审核',
  FAILED: '探索失败', CANCELLED: '探索已取消', TIMED_OUT: '探索超时',
};

const stepText: Record<AgentRun['step'], string> = {
  RESOLVE_INTENT: '理解目标', BUILD_GRAPH_CONTEXT: '读取图谱上下文', PLAN_EXPLORATION: '规划探索',
  SELECT_AND_EXECUTE_TOOLS: '选择并执行工具', EVALUATE_OBSERVATIONS: '评估观察结果',
  BUILD_CANDIDATE_GRAPH: '构建候选知识', RESOLVE_CANDIDATE_IDENTITY: '解析候选身份',
  VALIDATE_KNOWLEDGE: '校验结构与证据', PERSIST_GRAPH_CHANGE_SET: '保存候选 ChangeSet',
  AWAIT_HUMAN_REVIEW: '等待人工审核',
};

export function ExplorationAgentPanel({ run, observations, busy, connection, task, onCancel, onRetry, onClarify,
  reviewStatus, applyUnknown, onOpenReview, onDismiss }: Props) {
  const [choice, setChoice] = useState('');
  const [freeText, setFreeText] = useState('');
  const sources = useMemo(() => {
    const result = new Map<string, AgentToolObservation['sources'][number]>();
    observations.flatMap(item => item.sources).forEach(source => result.set(source.sourceId, source));
    return [...result.values()];
  }, [observations]);
  const active = run.status === 'CREATED' || run.status === 'EXPLORING'
    || run.status === 'TOOL_RUNNING' || run.status === 'VALIDATING';
  const retryable = (run.status === 'FAILED' || run.status === 'CANCELLED' || run.status === 'TIMED_OUT')
    && run.errorCode !== 'MODEL_HTTP_402';
  const reviewText = applyUnknown ? '应用结果未确认，请从服务端核对'
    : reviewStatus === 'APPLIED' ? '候选已全部应用'
      : reviewStatus === 'PARTIALLY_APPLIED' ? '候选已部分应用'
        : reviewStatus === 'CONFLICT' ? '审核存在冲突'
          : reviewStatus === 'REJECTED' ? '候选已拒绝'
            : reviewStatus ? '候选已就绪，等待审核' : '正在读取审核状态';
  const reviewComplete = reviewStatus === 'APPLIED' || reviewStatus === 'PARTIALLY_APPLIED';

  return <section className="v1-agent-panel" aria-live="polite">
    <header><div><strong>关键词探索 Agent</strong><small>{run.id.slice(0, 8)}</small></div>
      {!active && <button type="button" onClick={onDismiss} aria-label="关闭探索状态">×</button>}</header>
    <p className={`v1-agent-status v1-agent-status--${run.status.toLowerCase()}`}>
      {run.status === 'CANDIDATES_READY' ? reviewText : statusText[run.status]}</p>
    <p className="v1-agent-metrics" role="status">事件连接：{connection === 'connected' ? '实时' : connection === 'reconnecting'
      ? '重连中，使用状态回读' : connection === 'unavailable' ? '不可用，使用状态回读' : '连接中'}
      {task && ` · Attempt ${task.attempt} · ${reviewComplete ? '审核结果以 ChangeSet 为准'
        : task.status === 'RETRY_WAIT' ? '等待自动重试' : task.phase}`}</p>
    <p><strong>{run.query}</strong> · {reviewComplete ? reviewText : stepText[run.step]}</p>
    <p className="v1-agent-metrics">轮次 {run.roundsUsed} · 工具 {run.toolCallsUsed} · Token {run.usage.totalTokens}
      {run.usage.estimatedCostUsd != null && ` · 估算 $${run.usage.estimatedCostUsd}`}</p>

    {run.status === 'WAITING_CLARIFICATION' && <form onSubmit={event => {
      event.preventDefault(); onClarify(choice, freeText);
    }}>
      <p>{run.clarification.question}</p>
      <div className="v1-agent-options">{run.clarification.options?.map(option =>
        <label key={option}><input type="radio" name="agent-meaning" value={option}
          checked={choice === option} onChange={() => setChoice(option)} />{option}</label>)}</div>
      <label htmlFor="v1-agent-clarification">补充说明（可选）</label>
      <input id="v1-agent-clarification" value={freeText} maxLength={500}
        onChange={event => setFreeText(event.target.value)} />
      <button type="submit" disabled={busy || !choice}>确认并继续</button>
    </form>}

    {!!observations.length && <details><summary>工具执行记录（{observations.length}）</summary>
      <ol className="v1-agent-tools">{observations.map(item => <li key={item.id}>
        <span>{item.toolName}</span><small>{item.status} · {item.durationMs} ms</small>
      </li>)}</ol>
    </details>}
    {!!sources.length && <details open><summary>候选来源与证据（{sources.length}）</summary>
      <ul className="v1-agent-sources">{sources.map(source => <li key={source.sourceId}>
        <a href={source.url} target="_blank" rel="noreferrer">{source.title}</a>
        <span className={`v1-evidence v1-evidence--${source.verificationStatus.toLowerCase()}`}>
          {source.verificationStatus === 'VERIFIED' ? '已检索来源' : source.verificationStatus === 'CONFLICTED' ? '来源冲突' : '未验证'}
        </span><p>{source.excerpt}</p>
      </li>)}</ul>
    </details>}
    {run.errorSummary && <p className="v1-agent-error">{run.errorSummary}（{run.errorCode}）</p>}
    <footer>
      {active && <button type="button" onClick={onCancel} disabled={busy || run.cancelRequested}>
        {run.cancelRequested ? '正在取消…' : '取消探索'}</button>}
      {retryable && <button type="button" onClick={onRetry} disabled={busy || run.attempt >= 3}>
        {run.attempt >= 3 ? '已达重试上限' : '重试探索'}</button>}
      {run.status === 'CANDIDATES_READY' && <button type="button" onClick={onOpenReview}
        disabled={!reviewStatus || applyUnknown}>{reviewComplete ? '查看审核记录' : '打开候选审核'}</button>}
    </footer>
  </section>;
}
