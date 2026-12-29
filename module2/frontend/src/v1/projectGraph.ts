import { MarkerType, type Edge, type Node } from 'reactflow';
import type { Concept, GraphSnapshot, ProjectionOptions, Relation } from './types';

export interface GraphProjection {
  nodes: Node[];
  edges: Edge[];
  blockedCollapseIds: string[];
  invalidRelationIds: string[];
  totalConcepts: number;
  totalRelations: number;
}

const relationColor = (category: string): string => ({
  HAS_SUBTYPE: '#2563eb', HAS_PART: '#059669', DEPENDS_ON: '#9333ea', USES: '#0e7490',
  APPLIED_TO: '#0369a1', PRODUCES: '#b45309', TRANSFORMS_INTO: '#be185d', HAS_PROPERTY: '#4f46e5', INFLUENCES: '#c2410c',
  IS_A: '#2563eb', PART_OF: '#059669', CAUSES: '#dc2626',
  RELATED_TO: '#7c3aed', SUPPORTS: '#0891b2', CONTRADICTS: '#ea580c',
} as Record<string, string>)[category] ?? '#64748b';

/** Deterministic SCC layering: cycles share a rank; edges between ranks point right. */
export function leftToRightLayout(concepts: readonly Pick<Concept, 'id'>[],
  relations: readonly Pick<Relation, 'sourceConceptId' | 'targetConceptId'>[]): Map<string, { x: number; y: number }> {
  const ids = concepts.map(c => c.id).sort();
  const known = new Set(ids);
  const outgoing = new Map(ids.map(id => [id, [] as string[]]));
  for (const edge of relations) if (known.has(edge.sourceConceptId) && known.has(edge.targetConceptId))
    outgoing.get(edge.sourceConceptId)!.push(edge.targetConceptId);
  for (const targets of outgoing.values()) targets.sort();

  const index = new Map<string, number>();
  const low = new Map<string, number>();
  const stack: string[] = [];
  const onStack = new Set<string>();
  const groups: string[][] = [];
  const visit = (id: string) => {
    const number = index.size;
    index.set(id, number); low.set(id, number); stack.push(id); onStack.add(id);
    for (const target of outgoing.get(id)!) {
      if (!index.has(target)) { visit(target); low.set(id, Math.min(low.get(id)!, low.get(target)!)); }
      else if (onStack.has(target)) low.set(id, Math.min(low.get(id)!, index.get(target)!));
    }
    if (low.get(id) === index.get(id)) {
      const group: string[] = [];
      let member: string;
      do { member = stack.pop()!; onStack.delete(member); group.push(member); } while (member !== id);
      groups.push(group.sort());
    }
  };
  ids.forEach(id => { if (!index.has(id)) visit(id); });

  const groupOf = new Map(groups.flatMap((group, i) => group.map(id => [id, i] as const)));
  const next = groups.map(() => new Set<number>());
  const indegree = groups.map(() => 0);
  for (const edge of relations) {
    const from = groupOf.get(edge.sourceConceptId), to = groupOf.get(edge.targetConceptId);
    if (from === undefined || to === undefined || from === to || next[from].has(to)) continue;
    next[from].add(to); indegree[to]++;
  }
  const rank = groups.map(() => 0);
  const ready = groups.map((_, i) => i).filter(i => indegree[i] === 0).sort((a, b) => groups[a][0].localeCompare(groups[b][0]));
  while (ready.length) {
    const source = ready.shift()!;
    for (const target of next[source]) {
      rank[target] = Math.max(rank[target], rank[source] + 1);
      if (--indegree[target] === 0) ready.push(target);
    }
    ready.sort((a, b) => groups[a][0].localeCompare(groups[b][0]));
  }
  const columns = new Map<number, string[]>();
  for (const id of ids) {
    const level = rank[groupOf.get(id)!];
    columns.set(level, [...(columns.get(level) ?? []), id]);
  }
  const positions = new Map<string, { x: number; y: number }>();
  for (const [level, column] of columns) column.sort().forEach((id, row) =>
    positions.set(id, { x: level * 250, y: row * 100 }));
  return positions;
}

function collapseVisibility(concepts: readonly Concept[], relations: readonly Relation[], roots: ReadonlySet<string>) {
  const ids = new Set(concepts.map(c => c.id));
  const hidden = new Set<string>();
  const counts = new Map<string, number>();
  const blocked: string[] = [];
  for (const root of roots) {
    if (!ids.has(root)) continue;
    const descendants = new Set<string>();
    const queue = [root];
    for (let i = 0; i < queue.length; i++) for (const edge of relations) {
      if (edge.sourceConceptId !== queue[i] || !ids.has(edge.targetConceptId)) continue;
      if (edge.targetConceptId === root) { blocked.push(root); queue.length = 0; break; }
      if (!descendants.has(edge.targetConceptId)) {
        descendants.add(edge.targetConceptId); queue.push(edge.targetConceptId);
      }
    }
    if (blocked.includes(root)) continue;
    const shared = new Set<string>();
    const sharedQueue = [...descendants].filter(id => relations.some(edge =>
      edge.targetConceptId === id && edge.sourceConceptId !== root && !descendants.has(edge.sourceConceptId)));
    for (let i = 0; i < sharedQueue.length; i++) {
      const id = sharedQueue[i];
      if (shared.has(id)) continue;
      shared.add(id);
      for (const edge of relations) if (edge.sourceConceptId === id && descendants.has(edge.targetConceptId))
        sharedQueue.push(edge.targetConceptId);
    }
    const owned = [...descendants].filter(id => !shared.has(id));
    if (!owned.length) { blocked.push(root); continue; }
    counts.set(root, owned.length);
    owned.forEach(id => hidden.add(id));
  }
  return { hidden, counts, blocked };
}

/** Pure projection. The input snapshot remains the complete, authoritative knowledge set. */
export function projectGraph(snapshot: GraphSnapshot, options: ProjectionOptions = {}): GraphProjection {
  const concepts = snapshot.concepts;
  const byId = new Map(concepts.map(concept => [concept.id, concept]));
  const validRelations = snapshot.relations.filter(relation =>
    byId.has(relation.sourceConceptId) && byId.has(relation.targetConceptId));
  const invalidRelationIds = snapshot.relations.filter(relation =>
    !byId.has(relation.sourceConceptId) || !byId.has(relation.targetConceptId)).map(relation => relation.id);
  const layout = leftToRightLayout(concepts, validRelations);
  const saved = new Map(snapshot.positions.filter(position =>
    Number.isFinite(position.x) && Number.isFinite(position.y)).map(position =>
    [position.conceptId, { x: position.x, y: position.y }]));
  const positioned = new Map(saved);
  for (const concept of concepts) {
    const prior = options.priorPositions?.get(concept.id);
    if (prior && Number.isFinite(prior.x) && Number.isFinite(prior.y) && !positioned.has(concept.id))
      positioned.set(concept.id, prior);
  }
  for (const concept of concepts) {
    if (positioned.has(concept.id)) continue;
    const parent = validRelations.find(relation => relation.targetConceptId === concept.id
      && positioned.has(relation.sourceConceptId));
    const anchor = parent ? positioned.get(parent.sourceConceptId)! : layout.get(concept.id) ?? { x: 0, y: 0 };
    const point = { x: parent ? anchor.x + 250 : anchor.x, y: anchor.y };
    while ([...positioned.values()].some(other => Math.abs(other.x - point.x) < 170
      && Math.abs(other.y - point.y) < 76)) point.y += 100;
    positioned.set(concept.id, point);
  }
  const { hidden, counts, blocked } = collapseVisibility(concepts, validRelations,
    options.collapsedConceptIds ?? new Set());
  if (options.focusConceptId && byId.has(options.focusConceptId)) {
    const focus = new Set([options.focusConceptId]);
    for (const relation of validRelations) {
      if (relation.sourceConceptId === options.focusConceptId) focus.add(relation.targetConceptId);
      if (relation.targetConceptId === options.focusConceptId) focus.add(relation.sourceConceptId);
    }
    concepts.forEach(concept => { if (!focus.has(concept.id)) hidden.add(concept.id); });
  }
  if (options.filterConceptIds) concepts.forEach(concept => {
    if (!options.filterConceptIds!.has(concept.id)) hidden.add(concept.id);
  });
  const nodes: Node[] = concepts.filter(concept => !hidden.has(concept.id)).map(concept => ({
    id: concept.id, type: 'custom', position: positioned.get(concept.id) ?? { x: 0, y: 0 },
    data: { label: concept.label, collapsed: counts.has(concept.id), childCount: counts.get(concept.id),
      hasChildren: validRelations.some(relation => relation.sourceConceptId === concept.id),
      readOnly: !options.editable, v1Editable: !!options.editable, onToggleCollapse: options.onToggleCollapse },
    draggable: !!options.editable, connectable: !!options.editable,
  }));
  const parallel = new Map<string, Relation[]>();
  for (const relation of validRelations) {
    const key = `${relation.sourceConceptId}:${relation.targetConceptId}`;
    parallel.set(key, [...(parallel.get(key) ?? []), relation]);
  }
  for (const group of parallel.values()) group.sort((a, b) => a.id.localeCompare(b.id));
  const edges: Edge[] = validRelations.filter(relation =>
    !hidden.has(relation.sourceConceptId) && !hidden.has(relation.targetConceptId)).map(relation => ({
    id: relation.id, source: relation.sourceConceptId, target: relation.targetConceptId,
    type: 'custom', sourceHandle: 'right', targetHandle: 'left',
    data: { label: relation.label, readOnly: true, color: relationColor(relation.category),
      category: relation.category, v1Graph: true,
      parallelIndex: (parallel.get(`${relation.sourceConceptId}:${relation.targetConceptId}`)?.findIndex(item =>
        item.id === relation.id) ?? 0) - ((parallel.get(`${relation.sourceConceptId}:${relation.targetConceptId}`)?.length ?? 1) - 1) / 2,
      selfLoop: relation.sourceConceptId === relation.targetConceptId,
      onSelect: options.onSelectRelation },
    label: relation.label,
    style: { stroke: relationColor(relation.category) }, markerEnd: { type: MarkerType.ArrowClosed },
  }));
  return { nodes, edges, blockedCollapseIds: blocked, invalidRelationIds,
    totalConcepts: concepts.length, totalRelations: snapshot.relations.length };
}
