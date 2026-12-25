import { useEffect, useState } from 'react';
import { studioApi } from './studioApi';

export interface Material {
  message_id: string; document_id: string; filename: string; title: string; chat_id: string; sha256: string;
}

function useRead<T>(url: string) {
  const [result, setResult] = useState<{ url: string; data?: T; error?: string }>();
  useEffect(() => {
    if (!url) { setResult(undefined); return; }
    let controller: AbortController;
    function refresh() {
      controller?.abort();
      setResult(undefined);
      if (document.hidden) return;
      controller = new AbortController();
      const { signal } = controller;
      studioApi<T>(url, { signal }).then(data => {
        if (!signal.aborted) setResult({ url, data });
      }).catch(error => {
        if (!signal.aborted) setResult({ url, error: error.message });
      });
    }
    refresh();
    window.addEventListener('focus', refresh);
    document.addEventListener('visibilitychange', refresh);
    const timer = window.setInterval(refresh, 60000);
    return () => {
      window.clearInterval(timer);
      controller?.abort();
      window.removeEventListener('focus', refresh);
      document.removeEventListener('visibilitychange', refresh);
    };
  }, [url]);
  return result?.url === url ? result : undefined;
}

const origin = (m: Material) => m.filename + ' · ' + m.title + ' #' + m.chat_id.slice(0,6) + ' · ' + m.sha256.slice(0,10);

export function MaterialPicker({ url, selected, change, busy }: {
  url: string; selected: Material[]; change: (items: Material[]) => void; busy: boolean;
}) {
  const [open,setOpen] = useState(false);
  const [offset,setOffset] = useState(0);
  const page = useRead<Material[]>(open ? url + '/shared-materials?offset=' + offset : '');
  const remove = (m: Material) => change(selected.filter(v => v.message_id !== m.message_id));
  return <div className="studio-materials">
    <button type="button" aria-expanded={open} onClick={() => setOpen(!open)}>共享资料 ({selected.length}/8)</button>
    {selected.map(m => <div key={m.message_id}>{origin(m)} <button type="button" disabled={busy}
      onClick={() => remove(m)}>移除</button></div>)}
    {open && <>
      <small>仅用于单个新建任务。版本显示 SHA-256 前十位，同一文档只选一个来源。</small>
      <div className="studio-catalog">
        {!page && '正在读取…'}
        {page?.error && <p role="alert">{page.error}</p>}
        {page?.data?.length === 0 && '本页没有可用资料'}
        {page?.data?.map(m => {
          const checked = selected.some(v => v.message_id === m.message_id);
          return <label key={m.message_id}><input type="checkbox" checked={checked}
            disabled={busy || (!checked && (selected.length >= 8 || selected.some(v => v.document_id === m.document_id)))}
            onChange={() => checked ? remove(m) : change([...selected,m])} />{origin(m)} · 已就绪</label>;
        })}
      </div>
      {offset > 0 && <button type="button" onClick={() => setOffset(offset-25)}>上一页</button>}
      {page?.data?.length === 25 && <button type="button" onClick={() => setOffset(offset+25)}>下一页</button>}
    </>}
  </div>;
}

interface References {
  unavailable: boolean; unread: string[];
  hints: { operation: string; label: string; field: string; basis: string }[];
  windows: { id: string; original_filename: string; document_sha256: string; title?: string; chat_id?: string;
    page_start?: number; start_offset: number; end_offset: number; offset: number; preview: string }[];
}

export function SourceComparison({ url }: { url: string }) {
  const [open,setOpen] = useState(false);
  const result = useRead<References>(open ? url : '');
  const data = result?.data;
  return <div className="studio-materials">
    <button type="button" aria-expanded={open} onClick={() => setOpen(!open)}>原文对照与待核实字段</button>
    {open && <div className="studio-catalog">
      <small>候选尚未确认。操作下的来源引文需经审核入图。共享窗口仅供参考，不能作为正式 Evidence。</small>
      {!result && '正在核验来源…'}
      {result?.error && <p role="alert">{result.error}</p>}
      {data?.hints.map((h,i) => <p key={i}>UNKNOWN · {h.label} · {h.field === 'definition' ? '定义' : h.field}
        {' '}待核实（{h.basis}）</p>)}
      {data?.unavailable && <p role="alert">部分来源已失效或版本变化，请重新核实。</p>}
      {data?.unread.map((name,i) => <small key={i}>{name} · 无可对照窗口</small>)}
      {data && !data.windows.length && <small>无有效共享原文。未列出提示的字段仍需人工核实。</small>}
      {data?.windows.map(w => <blockquote key={w.id + ':' + w.offset}>
        <small>共享参考 · {w.original_filename} · {w.title ?? '历史来源会话未记录'} {w.chat_id?.slice(0,6)}
          {' · '}{w.document_sha256.slice(0,10)} {w.page_start && '第 ' + w.page_start + ' 页'}
          {' · '}块 {w.start_offset}–{w.end_offset} · 块内字符 +{w.offset}</small>
        {w.preview}
      </blockquote>)}
    </div>}
  </div>;
}
