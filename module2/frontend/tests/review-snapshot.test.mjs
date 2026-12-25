import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'vite';

const server = await createServer({ configFile: false, optimizeDeps: { noDiscovery: true, include: [] },
  server: { middlewareMode: true, hmr: false } });
after(async () => server.close());
const { expectedSnapshot, singleDecisionRequest, bulkDecisionRequest, canReviewAll,
  hasCandidateSnapshot } = await server.ssrLoadModule('/src/v1/reviewSnapshot.ts');

const operation = (id, status = 'PENDING') => ({ id, status, candidateRevision: 3,
  candidateHash: 'a'.repeat(64), candidateHashVersion: 2,
  hashAlgorithm: 'SHA-256', canonicalizationVersion: 2 });
const detail = operations => ({ id: 'set-1', graphId: 'graph-1', operations });

test('single APPROVED and REJECTED decisions use all five fields from the displayed operation', () => {
  const row = operation('one');
  const expected = expectedSnapshot(row);
  assert.deepEqual(expected, { operationId: 'one', expectedCandidateRevision: 3,
    expectedCandidateHash: 'a'.repeat(64), expectedCandidateHashVersion: 2,
    expectedHashAlgorithm: 'SHA-256', expectedCanonicalizationVersion: 2 });
  for (const decision of ['APPROVED', 'REJECTED']) {
    assert.deepEqual(singleDecisionRequest(row, decision, 'human review'), {
      decision, rationale: 'human review', expectedCandidateRevision: 3,
      expectedCandidateHash: 'a'.repeat(64), expectedCandidateHashVersion: 2,
      expectedHashAlgorithm: 'SHA-256', expectedCanonicalizationVersion: 2 });
  }
});

test('bulk request includes every non-APPLIED operation exactly once', () => {
  const result = bulkDecisionRequest(detail([operation('a'), operation('done', 'APPLIED'),
    operation('b', 'BLOCKED')]), 'APPROVED');
  assert.equal(result.decision, 'APPROVED');
  assert.deepEqual(result.operations.map(item => item.operationId), ['a', 'b']);
  assert.equal(result.operations.every(item => item.expectedCandidateHashVersion === 2), true);
});

test('missing or unsupported metadata disables approval without V1 fallback', () => {
  for (const broken of [{ candidateHash: undefined }, { candidateHash: 'bad' },
    { candidateRevision: null }, { candidateHashVersion: 1 }, { hashAlgorithm: 'MD5' },
    { canonicalizationVersion: 1 }]) {
    const row = { ...operation('a'), ...broken };
    assert.equal(hasCandidateSnapshot(row), false);
    assert.throws(() => singleDecisionRequest(row, 'REJECTED'), /快照不完整/);
    assert.equal(canReviewAll(detail([operation('good'), row])), false);
    assert.throws(() => bulkDecisionRequest(detail([operation('good'), row]), 'APPROVED'), /快照不完整/);
  }
});

test('bulk refuses duplicate IDs and empty reviewable set', () => {
  assert.equal(canReviewAll(detail([operation('a'), operation('a')])), false);
  assert.throws(() => bulkDecisionRequest(detail([operation('a'), operation('a')]), 'APPROVED'), /ID 重复/);
  assert.equal(canReviewAll(detail([operation('done', 'APPLIED')])), false);
  assert.throws(() => bulkDecisionRequest(detail([operation('done', 'APPLIED')]), 'APPROVED'), /没有可审核/);
});

test('complete Assertion V2 review uses the same observed metadata and rejects missing facts', () => {
  const assertion = { ...operation('assertion'), operationType: 'CREATE_ASSERTION',
    proposedFields: { participants: [], relations: [], evidenceBindings: [] },
    assertionReview: { assertionTarget: null, participants: [], evidence: [] } };
  assert.equal(hasCandidateSnapshot(assertion), true);
  assert.equal(singleDecisionRequest(assertion, 'APPROVED').expectedCandidateHash, 'a'.repeat(64));
  assert.equal(singleDecisionRequest(assertion, 'REJECTED').expectedCandidateRevision, 3);
  assert.equal(canReviewAll(detail([operation('concept'), assertion])), true);
  assert.deepEqual(bulkDecisionRequest(detail([operation('concept'), assertion]), 'APPROVED')
    .operations.map(item => item.operationId), ['concept', 'assertion']);
  const missing = { ...assertion, assertionReview: undefined };
  assert.equal(hasCandidateSnapshot(missing), false);
  assert.throws(() => singleDecisionRequest(missing, 'APPROVED'), /快照不完整/);
});
