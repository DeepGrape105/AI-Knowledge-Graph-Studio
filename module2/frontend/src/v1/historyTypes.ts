import type { GraphSnapshot } from './types';

export type HistoryDomain = 'KNOWLEDGE' | 'ANNOTATION' | 'VIEW';
export interface HistoryItem {
  domain: HistoryDomain;
  revision: number;
  createdAt: string;
  summary: string;
  changeSetId: string | null;
}
export interface EntityDiff { added: string[]; removed: string[]; changed: string[] }
export interface KnowledgeDiff {
  historicalRevision: number;
  currentRevision: number;
  concepts: EntityDiff;
  relations: EntityDiff;
  assertions?: { facts: EntityDiff };
}
export interface StudioRestoreTarget { id: string; chat_id: string; task_id: string; change_set_id: string }
export interface RestoreObject { entityKind: 'CONCEPT' | 'RELATION' | 'ASSERTION'; entityId: string }
export interface HistoryPreview {
  snapshot: GraphSnapshot;
  evidence: HistoryEvidence[];
  currentViewFallback: boolean;
  assertionHistory?: { assertions: { id: string; description: string | null }[] };
}
export interface HistoryEvidence {
  id: string;
  sourceId: string;
  conceptId: string | null;
  relationId: string | null;
  locator: string | null;
  verificationStatus: string;
}
export interface AnnotationCheckpoint { annotations: { conceptId: string; content: string; noteRevision: number }[] }
export interface ViewCheckpoint { positions: { conceptId: string; x: number; y: number; manuallyPositioned: boolean }[] }
