import { Network, ScanText } from 'lucide-react';
import './draftPreview.css';

export interface Draft {
  task_id: string;
  run_id: string;
  revision: number;
  format: 'draft';
  overview?: string;
  concepts?: [string, string][];
  relations?: [string, string, string][];
  assertions?: [string][];
  concepts_count?: number;
  relations_count?: number;
}

export function DraftPreview({ draft }: { draft: Draft }) {
  const edge = draft.relations?.at(-1);
  const concept = draft.concepts?.at(-1);
  const fact = draft.assertions?.at(-1)?.[0];
  return (
    <section className="kn-draft" aria-label="正在生成的草稿" aria-live="off">
      <header>
        <ScanText size={15} />
        {fact ? '梳理事实' : edge ? '连接概念' : concept ? '提炼概念' : '确定整理重点'}
        <small>草稿 · 待核对</small>
      </header>
      {draft.overview && <div className="kn-intro">{draft.overview}</div>}
      {concept && (
        <div className="kn-term">
          <strong>{concept[0]}</strong>
          {concept[1] && <div>{concept[1]}</div>}
        </div>
      )}
      {edge && (
        <div className="kn-edge">
          <Network size={14} />
          <b>{edge[0]}</b>
          {edge[1] && <span>{edge[1]} →</span>}
          {edge[2] && <b>{edge[2]}</b>}
        </div>
      )}
      {fact && <div className="kn-fact">{fact}</div>}
      <footer>
        {!!draft.concepts_count && <span>{draft.concepts_count} 个概念</span>}
        {!!draft.relations_count && <span>{draft.relations_count} 条关系</span>}
      </footer>
    </section>
  );
}
