import { isCategoryCode } from './relationTypes';
import { useEffect, useMemo, useRef, useState } from 'react';
import { Check, ChevronDown, Clock3, LoaderCircle, CircleAlert } from 'lucide-react';
import type { StudioOperation } from './StudioChat';
import { DraftPreview, type Draft } from './DraftPreview';
import MarkdownIt from 'markdown-it';
import './chatActivity.css';

function RetryTime({ at }: { at: string }) {
  const [now, setNow] = useState(Date.now);
  const seconds = Math.ceil((Date.parse(at) - now) / 1000);
  const pending = seconds > 0;
  useEffect(() => {
    if (!pending) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [pending]);
  return <small aria-live="off"> · {pending ? `预计 ${seconds} 秒后重试` : '等待调度'}</small>;
}

export type Activity = {
  id: string;
  task_id: string;
  revision: number;
  run_id: string;
  format: 'activity';
  stage: string;
  label: string;
  at: string;
  status: 'waiting' | 'active' | 'complete';
  retry_at?: string;
  notice?: string;
  completed?: number;
  total?: number;
};

const md = new MarkdownIt({ html: false, breaks: true, linkify: false }).disable(['image']);
md.validateLink = (href) => /^https?:\/\//i.test(href);
md.renderer.rules.link_open = (tokens, i, options, _env, renderer) => {
  tokens[i].attrSet('target', '_blank');
  tokens[i].attrSet('rel', 'noopener noreferrer nofollow');
  return renderer.renderToken(tokens, i, options);
};
export function Answer({ content }: { content: string }) {
  const html = useMemo(() => md.render(content), [content]);
  return <div className="kn-answer" dangerouslySetInnerHTML={{ __html: html }} />;
}

function WorkClock({ at }: { at: string }) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  const seconds = Math.max(0, Math.round((now - Date.parse(at)) / 1000));
  return (
    <small>
      {seconds >= 60 ? Math.floor(seconds / 60) + ' 分 ' : ''}
      {seconds % 60} 秒
    </small>
  );
}

export function highlight(operations: StudioOperation[] | null | undefined) {
  if (!operations?.length) return '';
  const labels = new Map(
    operations.filter((op) => op.kind.endsWith('CONCEPT')).map((op) => [op.id, op.label]),
  );
  const edge = operations.find(
    (op) => op.kind === 'CREATE_RELATION' && labels.has(op.source!) && labels.has(op.target!),
  );
  if (edge) return [labels.get(edge.source!), isCategoryCode(edge.label) ? "关系待修正" : edge.label, labels.get(edge.target!)].join(' → ');
  return Array.from(labels.values()).filter(Boolean).slice(0, 3).join('、');
}

export function ChatActivity({
  items,
  status,
  draft,
  summary,
}: {
  items: Activity[];
  status: string;
  draft?: Draft;
  summary?: string;
}) {
  const active = status === 'WORKING',
    failed = status === 'FAILED';
  const [expanded, toggle] = useState(active || failed);
  const visible = items.filter((item, i) => {
    const next = items[i + 1];
    if (item.stage === 'retrieving' && next?.stage === 'retrieved') return false;
    if (
      item.stage === 'researching' &&
      next?.stage === 'researching' &&
      item.label.split(' · ')[0] === next.label.split(' · ')[0]
    )
      return false;
    if (item.stage === 'validating' && next?.stage === 'summary') return false;
    if (item.stage === 'generating' && items.at(-1)?.stage === 'summary') return false;
    return item.label !== next?.label || item.status !== next?.status;
  });
  const last = visible.at(-1);
  const list = useRef<HTMLOListElement>(null);
  useEffect(() => {
    if (active && list.current) list.current.scrollTop = list.current.scrollHeight;
  }, [active, last?.id, expanded]);
  if (!last && !active) return null;
  const waiting = active && last?.status === 'waiting';
  const Icon = active ? (waiting ? Clock3 : LoaderCircle) : failed ? CircleAlert : Check;
  return (
    <div className="kn-work" data-wait={waiting} data-failed={failed}>
      <button type="button" aria-expanded={expanded} onClick={() => toggle(!expanded)}>
        <Icon size={16} className={active && !waiting ? 'kn-spinning' : ''} />
        <span aria-live="polite">
          {active ? last?.label || '任务已提交，等待开始' : failed ? '处理未完成' : '工作过程'}
        </span>
        {active && last ? <WorkClock at={items[0].at} /> : <small>{visible.length} 步</small>}
        <ChevronDown size={15} />
      </button>
      {expanded && active && draft && !waiting && <DraftPreview draft={draft} />}
      {expanded && (
        <ol ref={list}>
          {visible.map((item, i) => {
            const current = i === visible.length - 1;
            return (
              <li key={item.id} data-current={current && active}>
                <time>{new Date(item.at).toLocaleTimeString('zh-CN', { hour12: false })}</time>
                <span>
                  {item.stage === 'summary' ? item.label.replace('已核对', '已整理 ') : item.label}
                  {item.stage === 'summary' && summary && <small className="kn-example">{summary}</small>}
                  {item.total != null && (
                    <small>
                      {' '}
                      · 已处理 {item.completed}/{item.total} 块
                    </small>
                  )}
                  {current && active && item.retry_at && (
                    <RetryTime at={item.retry_at} />
                  )}
                </span>
              </li>
            );
          })}
          {!last && <li>等待工作进程接收任务</li>}
          {failed && <li>本次处理已停止，可以补充要求后重试。</li>}
        </ol>
      )}
    </div>
  );
}
