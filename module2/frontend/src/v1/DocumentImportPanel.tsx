import { useState, type ChangeEvent } from 'react';
import type { DocumentDetails, DocumentFormat, DocumentRun } from './documentTypes';
import type { TaskConnection, TaskSnapshot } from './taskEvents';

interface Props {
  run: DocumentRun | null;
  details: DocumentDetails | null;
  busy: boolean;
  connection?: TaskConnection;
  task?: TaskSnapshot | null;
  onUpload: (file: File) => void;
  onPaste: (title: string, format: Exclude<DocumentFormat, 'PDF'>, content: string) => void;
  onCancel: () => void;
  onRetry: () => void;
  onOpenReview: () => void;
  onClose: () => void;
}

const labels: Record<string, string> = {
  RECEIVED: '文件已接收', PARSING: '正在解析', CHUNKING: '正在分块', EXTRACTING: '正在抽取',
  NORMALIZING: '正在进行实体归一', VALIDATING_EVIDENCE: '正在验证证据',
  CANDIDATES_READY: '候选已生成，等待审核', FAILED: '处理失败', CANCELLED: '已取消', TIMED_OUT: '已超时',
};

export function DocumentImportPanel({ run, details, busy, connection, task, onUpload, onPaste, onCancel, onRetry,
  onOpenReview, onClose }: Props) {
  const [title, setTitle] = useState('粘贴文档');
  const [format, setFormat] = useState<'TXT' | 'MARKDOWN'>('MARKDOWN');
  const [content, setContent] = useState('');
  const choose = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]; if (file) onUpload(file); event.target.value = '';
  };
  const failed = details?.chunks.filter(chunk => chunk.status === 'FAILED') ?? [];
  const active = run && ['RECEIVED', 'PARSING', 'CHUNKING', 'EXTRACTING', 'NORMALIZING', 'VALIDATING_EVIDENCE'].includes(run.status);
  return <section className="v1-document-panel" aria-label="文档结构化">
    <div className="v1-review-heading"><h2>文档结构化</h2><button type="button" onClick={onClose}>关闭</button></div>
    <p>支持 UTF-8 TXT、Markdown 和可提取文字的 PDF。候选必须经过现有 ChangeSet 审核。</p>
    <label className="v1-document-upload">上传文档
      <input type="file" accept=".txt,.md,.markdown,.pdf,text/plain,text/markdown,application/pdf"
        onChange={choose} disabled={busy || !!active} />
    </label>
    <details>
      <summary>或粘贴长文本</summary>
      <label htmlFor="v1-document-title">文档名称</label>
      <input id="v1-document-title" value={title} onChange={event => setTitle(event.target.value)} maxLength={180} />
      <label htmlFor="v1-document-format">格式</label>
      <select id="v1-document-format" value={format} onChange={event => setFormat(event.target.value as 'TXT' | 'MARKDOWN')}>
        <option value="MARKDOWN">Markdown</option><option value="TXT">TXT</option>
      </select>
      <label htmlFor="v1-document-content">原文</label>
      <textarea id="v1-document-content" className="v1-document-text" value={content}
        onChange={event => setContent(event.target.value)} placeholder="粘贴需要结构化的完整文档" />
      <button type="button" disabled={busy || !!active || !content.trim()}
        onClick={() => onPaste(title, format, content)}>开始结构化</button>
    </details>
    {run && <div className="v1-document-run">
      <h3>{run.originalFilename}</h3>
      <p role="status">{labels[run.status]} · Provider {run.provider}/{run.model}</p>
      <p>事件连接：{connection === 'connected' ? '实时' : connection === 'reconnecting'
        ? '重连中，使用状态回读' : connection === 'unavailable' ? '不可用，使用状态回读' : '连接中'}
        {task && ` · Attempt ${task.attempt} · ${task.status === 'RETRY_WAIT' ? '等待自动重试' : task.phase}`}</p>
      <progress max={Math.max(1, run.totalChunks)} value={run.completedChunks + run.failedChunks} />
      <p>Chunk：完成 {run.completedChunks} / 总计 {run.totalChunks} · 失败 {run.failedChunks}</p>
      <p>Token：{run.usage.totalTokens} · 尝试 {run.attempt}</p>
      {run.errorSummary && <p className="v1-alert">{run.errorCode}：{run.errorSummary}</p>}
      {active && <button type="button" onClick={onCancel} disabled={busy}>取消</button>}
      {(run.status === 'FAILED' || run.status === 'CANCELLED' || run.status === 'TIMED_OUT'
        || run.status === 'CANDIDATES_READY' && run.failedChunks > 0)
        && <button type="button" onClick={onRetry} disabled={busy || run.attempt >= 3}>重试失败部分</button>}
      {run.status === 'CANDIDATES_READY' && run.changeSetId
        && <button type="button" onClick={onOpenReview}>审核文档候选</button>}
    </div>}
    {!!failed.length && <details open><summary>失败或未完成的片段 ({failed.length})</summary><ol>
      {failed.map(chunk => <li key={chunk.id}>#{chunk.sequence + 1} {chunk.sectionPath || '无章节'}：
        {chunk.errorCode} {chunk.errorSummary}</li>)}
    </ol></details>}
    {details?.payloadPurged && <p role="status">原始文档已按保留策略清理；任务与来源身份记录仍保留。</p>}
    {details?.parsedPreview && <details><summary>解析原文预览</summary>
      <pre className="v1-document-preview">{details.parsedPreview}</pre></details>}
  </section>;
}
