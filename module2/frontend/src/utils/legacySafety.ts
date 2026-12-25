import type { Edge, Node } from 'reactflow';

export function uniqueGraphId(items: ReadonlyArray<{ id: string }>, prefix = 'n'): string {
  const used = new Set(items.map(item => item.id));
  let id: string;
  do {
    const uuid = crypto.randomUUID?.() || Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('');
    id = `${prefix}_${uuid}`;
  } while (used.has(id));
  return id;
}

export function descendantIds(rootId: string, edges: ReadonlyArray<Pick<Edge, 'source' | 'target'>>): string[] {
  const seen = new Set([rootId]);
  const queue = [rootId];
  const descendants: string[] = [];
  for (let i = 0; i < queue.length; i++) {
    for (const edge of edges) {
      if (edge.source !== queue[i] || seen.has(edge.target)) continue;
      seen.add(edge.target);
      descendants.push(edge.target);
      queue.push(edge.target);
    }
  }
  return descendants;
}

/** Only descendants owned by this branch move with it. Shared nodes stay put. */
export function movableDescendantIds(rootId: string, edges: ReadonlyArray<Pick<Edge, 'source' | 'target'>>): string[] {
  const descendants = new Set(descendantIds(rootId, edges));
  if (edges.some(edge => descendants.has(edge.source) && edge.target === rootId)) return [];
  const shared = new Set<string>();
  const queue = [...descendants].filter(id => edges.some(edge => edge.target === id && edge.source !== rootId && !descendants.has(edge.source)));
  while (queue.length) {
    const id = queue.shift()!;
    if (shared.has(id)) continue;
    shared.add(id);
    for (const edge of edges) if (edge.source === id && descendants.has(edge.target)) queue.push(edge.target);
  }
  return [...descendants].filter(id => !shared.has(id));
}

export function persistableGraph(nodes: Node[], edges: Edge[]): { nodes: Node[]; edges: Edge[] } {
  return {
    nodes: nodes.map(node => {
      const clean = { ...node, data: { ...node.data, collapsed: false, childCount: undefined } };
      delete clean.hidden;
      return clean;
    }),
    edges: edges.map(edge => {
      const clean = { ...edge };
      delete clean.hidden;
      return clean;
    }),
  };
}

function stableData(items: ReadonlyArray<Node | Edge>): string {
  return JSON.stringify(items, (key, value) => key === 'selected' || key === 'dragging' ? undefined : value);
}

export function sameGraph(nodes: Node[], edges: Edge[], savedNodes: Node[], savedEdges: Edge[]): boolean {
  const current = persistableGraph(nodes, edges);
  const saved = persistableGraph(savedNodes, savedEdges);
  return stableData(current.nodes) === stableData(saved.nodes) && stableData(current.edges) === stableData(saved.edges);
}

export interface AsyncGraphState {
  sequence: number;
  session: string;
  epoch: number;
  graphId: string | null;
  boxType: string | null;
  nodes: Node[];
  edges: Edge[];
}

export function canApplyAsyncGraphResult(request: AsyncGraphState, current: AsyncGraphState): boolean {
  return request.sequence === current.sequence
    && request.session === current.session
    && request.epoch === current.epoch
    && request.graphId === current.graphId
    && request.boxType === current.boxType
    && sameGraph(current.nodes, current.edges, request.nodes, request.edges);
}

export function hasUsablePositions(nodes: Node[]): boolean {
  return nodes.length > 0 && nodes.every(node => Number.isFinite(node.position?.x) && Number.isFinite(node.position?.y));
}
