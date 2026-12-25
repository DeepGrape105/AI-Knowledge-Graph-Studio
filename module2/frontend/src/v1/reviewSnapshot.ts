import type { BulkDecisionRequest, ChangeSetDetail, ExpectedCandidateSnapshotRequest,
  OperationDetail, ReviewDecision, SingleDecisionRequest } from './changeSetTypes';

const sha256 = /^[0-9a-f]{64}$/;

export function isAssertionOperation(operation: { operationType: string }): boolean {
  return typeof operation.operationType === 'string' && operation.operationType.endsWith('_ASSERTION');
}

export function hasCandidateSnapshot(operation: OperationDetail): boolean {
  const completeAssertion = !isAssertionOperation(operation) || (!!operation.assertionReview
    && Array.isArray(operation.assertionReview.participants)
    && Array.isArray(operation.assertionReview.evidence)
    && (operation.operationType === 'DELETE_ASSERTION' || (
      Array.isArray(operation.proposedFields.participants)
      && Array.isArray(operation.proposedFields.relations)
      && Array.isArray(operation.proposedFields.evidenceBindings))));
  return completeAssertion && Number.isSafeInteger(operation.candidateRevision) && operation.candidateRevision >= 1
    && typeof operation.candidateHash === 'string' && sha256.test(operation.candidateHash)
    && operation.candidateHashVersion === 2 && operation.hashAlgorithm === 'SHA-256'
    && operation.canonicalizationVersion === 2;
}

export function expectedSnapshot(operation: OperationDetail): ExpectedCandidateSnapshotRequest {
  if (!hasCandidateSnapshot(operation)) throw new Error('候选审批快照不完整，请重新读取详情。');
  return {
    operationId: operation.id,
    expectedCandidateRevision: operation.candidateRevision,
    expectedCandidateHash: operation.candidateHash,
    expectedCandidateHashVersion: operation.candidateHashVersion,
    expectedHashAlgorithm: operation.hashAlgorithm,
    expectedCanonicalizationVersion: operation.canonicalizationVersion,
  };
}

export function singleDecisionRequest(operation: OperationDetail, decision: ReviewDecision,
  rationale?: string): SingleDecisionRequest {
  const snapshot = expectedSnapshot(operation);
  return { decision, rationale,
    expectedCandidateRevision: snapshot.expectedCandidateRevision,
    expectedCandidateHash: snapshot.expectedCandidateHash,
    expectedCandidateHashVersion: snapshot.expectedCandidateHashVersion,
    expectedHashAlgorithm: snapshot.expectedHashAlgorithm,
    expectedCanonicalizationVersion: snapshot.expectedCanonicalizationVersion };
}

export function bulkDecisionRequest(detail: ChangeSetDetail, decision: ReviewDecision,
  rationale?: string): BulkDecisionRequest {
  const reviewable = detail.operations.filter(operation => operation.status !== 'APPLIED');
  if (!reviewable.length) throw new Error('没有可审核的候选操作。');
  const ids = new Set(reviewable.map(operation => operation.id));
  if (ids.size !== reviewable.length) throw new Error('候选操作 ID 重复，请重新读取详情。');
  return { decision, rationale, operations: reviewable.map(expectedSnapshot) };
}

export function canReviewAll(detail: ChangeSetDetail): boolean {
  const reviewable = detail.operations.filter(operation => operation.status !== 'APPLIED');
  return reviewable.length > 0 && new Set(reviewable.map(operation => operation.id)).size === reviewable.length
    && reviewable.every(hasCandidateSnapshot);
}
