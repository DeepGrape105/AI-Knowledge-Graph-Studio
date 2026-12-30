import { privateStorageKey } from '../utils/privateStorage';

type Point = { x: number; y: number };
type Layout = Map<string, Point>;
const key = (id: string) => privateStorageKey('v1-preview-layout-' + id);

// Best-effort browser cache, never a graph edit. Explicitly saved positions take precedence.
export function loadPreviewLayout(graphId: string | null): Layout {
  const memory: Layout = new Map();
  if (graphId) try {
    for (const [id, p] of JSON.parse(localStorage.getItem(key(graphId)) ?? '[]')) {
      if (typeof id === 'string' && Number.isFinite(p?.x) && Number.isFinite(p?.y))
        memory.set(id, {x:p.x,y:p.y});
    }
  } catch { /* Storage unavailable or invalid. Recompute missing coordinates. */ }
  return memory;
}

export function storePreviewLayout(graphId: string, memory: Layout) {
  try { localStorage.setItem(key(graphId), JSON.stringify([...memory].slice(-5000))); }
  catch { /* Quota limits do not prevent review. */ }
}

export function placePreview(memory: Layout, formal: {position: Point}[], candidates: {id:string}[],
  computed: Layout, origin: number) {
  const placed: Layout = new Map();
  const occupied = formal.map(n => n.position);
  const overlaps = (p: Point) => occupied.some(q => Math.abs(q.x-p.x)<168 && Math.abs(q.y-p.y)<72);
  for (const {id} of candidates) {
    const prior = memory.get(id);
    if (!prior || overlaps(prior)) continue;
    placed.set(id, prior);
    occupied.push(prior);
  }
  for (const {id} of candidates) {
    if (placed.has(id)) continue;
    const initial = computed.get(id)!;
    const point = {x:origin + initial.x, y:initial.y};
    while (overlaps(point)) point.y += 100;
    placed.set(id,point);
    occupied.push(point);
  }
  return placed;
}
