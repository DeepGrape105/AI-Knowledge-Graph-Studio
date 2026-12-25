export type ChangeSetSourceType = 'FIXTURE' | 'KEYWORD_AGENT' | 'TEXT_AGENT' | 'MANUAL_IMPORT' | 'HISTORY_RESTORE';
export type ChangeSetStatus = 'PENDING' | 'IN_REVIEW' | 'READY' | 'PARTIALLY_APPLIED' | 'APPLIED' | 'CONFLICT' | 'REJECTED';
export type ChangeOperationType =
  | 'CREATE_CONCEPT' | 'UPDATE_CONCEPT' | 'DELETE_CONCEPT' | 'RESTORE_CONCEPT' | 'BIND_CONCEPT'
  | 'CREATE_RELATION' | 'UPDATE_RELATION' | 'DELETE_RELATION' | 'RESTORE_RELATION' | 'RELATION_ENDPOINT_REBIND'
  | 'CREATE_ASSERTION' | 'UPDATE_ASSERTION' | 'DELETE_ASSERTION';
export type ReviewDecision = 'PENDING' | 'APPROVED' | 'REJECTED';
export type ChangeOperationStatus = 'PENDING' | 'APPROVED' | 'REJECTED' | 'BLOCKED' | 'CONFLICT' | 'APPLIED';

export interface EntityDependency {
  entityKind: 'CONCEPT' | 'RELATION' | 'ASSERTION';
  entityId: string;
  expectedEntityVersion: number;
  readFields: string[];
  baseSnapshot: Record<string, unknown>;
}

export interface ChangeOperation {
  id: string;
  ordinal: number;
  operationType: ChangeOperationType;
  reviewDecision: ReviewDecision;
  status: ChangeOperationStatus;
  targetEntityId: string | null;
  tempEntityId: string | null;
  label: string | null;
  definition: string | null;
  disambiguation: string | null;
  sourceRefId: string | null;
  targetRefId: string | null;
  relationLabel: string | null;
  relationCategory: string | null;
  baseEntityVersion: number | null;
  proposedFields: Record<string, unknown>;
  dependsOn: string[];
  entityDependencies: EntityDependency[];
  reviewerConflict: boolean;
  reviewerFinding: Record<string, unknown>;
  conflictReason: string | null;
  appliedEntityId: string | null;
}

/** The detail GET returns display fields and the server's observed V2 snapshot together. */
export interface CandidateReviewSnapshotMetadata {
  candidateRevision: number;
  candidateHash: string;
  candidateHashVersion: 2;
  hashAlgorithm: 'SHA-256';
  canonicalizationVersion: 2;
}

export interface AssertionReviewContext {
  assertionTarget: Record<string, unknown> | null;
  participants: Array<{ participantId: string; kind: string; plannedConceptId: string | null;
    tempEntityId: string | null; producerOperationId: string | null;
    conceptFact: Record<string, unknown> | null }>;
  evidence: Array<{ evidenceId: string; evidenceScope: string; participantRelationId: string | null;
    relationType: string; evidenceFact: Record<string, unknown> }>;
}

export interface OperationDetail extends ChangeOperation, CandidateReviewSnapshotMetadata {
  assertionReview?: AssertionReviewContext;
}

export interface ExpectedCandidateSnapshotRequest {
  operationId: string;
  expectedCandidateRevision: number;
  expectedCandidateHash: string;
  expectedCandidateHashVersion: 2;
  expectedHashAlgorithm: 'SHA-256';
  expectedCanonicalizationVersion: 2;
}

export interface SingleDecisionRequest extends Omit<ExpectedCandidateSnapshotRequest, 'operationId'> {
  decision: ReviewDecision;
  rationale?: string;
}

export interface BulkDecisionRequest {
  decision: ReviewDecision;
  rationale?: string;
  operations: ExpectedCandidateSnapshotRequest[];
}

export interface GraphChangeSet {
  id: string;
  graphId: string;
  sourceType: ChangeSetSourceType;
  sourceRef: string | null;
  sourceContext: Record<string, unknown>;
  status: ChangeSetStatus;
  baseKnowledgeRevision: number;
  reviewerReport: Record<string, unknown>;
  createdAt: string;
  updatedAt: string;
  operations: ChangeOperation[];
}

export interface ChangeSetDetail extends Omit<GraphChangeSet, 'operations'> {
  operations: OperationDetail[];
}

export interface ChangeOperationEdit {
  operationType?: ChangeOperationType;
  label?: string | null;
  definition?: string | null;
  disambiguation?: string | null;
  targetEntityId?: string | null;
  sourceRefId?: string | null;
  targetRefId?: string | null;
  relationLabel?: string | null;
  relationCategory?: string | null;
  proposedFields?: Record<string, unknown>;
}

export interface SemanticReviewFinding {
  operationId: string;
  conflict: boolean;
  conflictPoints: string[];
  suggestedChanges: string[];
  evidence: string[];
  requiresHumanConfirmation: string[];
}

export interface SemanticReviewReport {
  reviewer: string;
  findings: SemanticReviewFinding[];
  summary: string;
}

export interface ChangeSetApplyResult {
  changeSetId: string;
  knowledgeRevision: number;
  applied: { operationId: string; operationType: ChangeOperationType; entityId: string }[];
  blockedCount: number;
  conflictCount: number;
  replayed: boolean;
}
