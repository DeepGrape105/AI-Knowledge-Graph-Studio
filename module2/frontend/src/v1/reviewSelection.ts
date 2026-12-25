import type { ChangeSetDetail, GraphChangeSet } from './changeSetTypes';

export interface ReviewActionContext {
  graphId: string | null;
  changeSetId: string | null;
  requestId: number;
  detail: ChangeSetDetail | null;
  phase: 'idle' | 'loading' | 'ready' | 'error';
  active: boolean;
}

/** An explicit target must never resolve to a different ChangeSet. */
export function selectReviewChangeSet(items: readonly GraphChangeSet[], explicitId: string | null | undefined,
  previousId: string | null): GraphChangeSet | null {
  if (explicitId != null) return items.find(item => item.id === explicitId) ?? null;
  return items.find(item => item.id === previousId)
    ?? items.find(item => item.status !== 'APPLIED' && item.status !== 'REJECTED')
    ?? items[0] ?? null;
}

export function canUseReviewDetail(context: ReviewActionContext, currentGraphId: string | null,
  capturedGraphId: string | null, detail: ChangeSetDetail | null, requestId?: number): boolean {
  return !!detail && !!capturedGraphId && context.active && context.phase === 'ready'
    && context.graphId === capturedGraphId && currentGraphId === capturedGraphId
    && context.changeSetId === detail.id && detail.graphId === capturedGraphId
    && context.detail === detail && (requestId === undefined || context.requestId === requestId);
}
