import { useEffect, useMemo, useState } from 'react';
import { studioApi } from './studioApi';
import type { StudioOperation } from './StudioChat';
import type { GraphSnapshot } from './types';
import { leftToRightLayout } from './projectGraph';

type Layout = Map<string, {x:number; y:number}>;
interface Branch { base_knowledge_revision:number; operations:StudioOperation[] }
interface ReviewScene { revision:number; branches:Branch[]; last:(Branch & {skipped:string[]}) | null }

// Reconstruct an uncached initial canvas using the same UUID ordering and shared
// endpoints as the original candidate layout. Never move manually saved nodes.
export function originalLayout(scene: ReviewScene): Layout {
  if (!scene.last || scene.last.base_knowledge_revision !== 0) return new Map();
  const operations = [...scene.last.operations, ...scene.branches
    .filter(b => b.base_knowledge_revision === scene.last?.base_knowledge_revision)
    .flatMap(b => b.operations)];
  const names = new Map<string,string>();
  const aliases = new Map<string,string>();
  for (const op of operations) {
    if (op.kind !== 'CREATE_CONCEPT' && op.kind !== 'CREATE_ASSERTION') continue;
    const key = op.kind === 'CREATE_ASSERTION' ? op.id : op.label.normalize('NFKC').trim().replace(/\s+/g,' ').toLowerCase();
    if (!names.has(key)) names.set(key,op.id);
    aliases.set(op.id,names.get(key)!);
  }
  const edges = operations.flatMap(op => {
    if (op.kind === 'CREATE_RELATION' && op.source && op.target)
      return [{sourceConceptId:aliases.get(op.source) ?? op.source,targetConceptId:aliases.get(op.target) ?? op.target}];
    return (op.participants ?? []).flatMap(p => p.concept_operation ?
      [{sourceConceptId:op.id,targetConceptId:aliases.get(p.concept_operation) ?? p.concept_operation}] : []);
  });
  return leftToRightLayout([...names.values()].map(id=>({id})),edges);
}

export function useReviewScene(graphId:string|null, snapshot:GraphSnapshot|null, cache:Layout) {
  const revision = snapshot?.graph.id === graphId ? snapshot?.graph.knowledgeRevision : undefined;
  const [data,setData] = useState<{id:string;scene:ReviewScene}>();
  const [hidden,setHidden] = useState(false);
  useEffect(() => {
    if (!graphId || revision == null || import.meta.env.VITE_STUDIO_PYTHON !== '1') return;
    const controller = new AbortController();
    studioApi<ReviewScene>('/api/studio/graphs/'+graphId+'/review-scene',{signal:controller.signal})
      .then(scene => {
        if (!controller.signal.aborted && scene.revision === revision) setData({id:graphId,scene});
      }).catch(e => { if (!controller.signal.aborted) console.warn('无法读取审核前视图',e); });
    return () => controller.abort();
  },[graphId,revision]);
  const scene = data && data.id === graphId && data.scene.revision === revision ? data.scene : undefined;
  const layoutMemory = useMemo(() => {
    if (!scene?.last) return cache;
    const positions = originalLayout(scene);
    if (!positions.size) return cache;
    return new Map([...cache,...positions]);
  },[cache,scene]);
  const historyEdges = useMemo(() => {
    if (!scene?.last) return [];
    const skipped = new Set(scene.last.skipped);
    const bindings = new Map(scene.last.operations.map(o=>[o.id,o.entity_id ?? o.id]));
    return scene.last.operations.flatMap(op =>
      op.kind === 'CREATE_RELATION' && skipped.has(op.id) && op.source && op.target &&
      !skipped.has(op.source) && !skipped.has(op.target)
        ? [{...op,source:bindings.get(op.source),target:bindings.get(op.target)}] : []);
  },[scene]);
  return {scene,layoutMemory,historyEdges,showHistory:!hidden,toggleHistory:()=>setHidden(h=>!h)};
}
