import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'vite';

const server = await createServer({ configFile: false, optimizeDeps: { noDiscovery: true, include: [] },
  server: { middlewareMode: true, hmr: false } });
after(async () => server.close());
const { selectReviewChangeSet, canUseReviewDetail } = await server.ssrLoadModule('/src/v1/reviewSelection.ts');

const graphA = 'graph-a';
const graphB = 'graph-b';
const first = { id: 'first', graphId: graphA, status: 'IN_REVIEW', operations: [] };
const target = { id: 'target', graphId: graphA, status: 'IN_REVIEW', operations: [] };

test('explicit target resolves only the exact ChangeSet even when another is reviewable', () => {
  assert.equal(selectReviewChangeSet([first, target], target.id, first.id), target);
  assert.equal(selectReviewChangeSet([first], target.id, first.id), null);
  assert.equal(selectReviewChangeSet([first], target.id, null), null);
  assert.equal(selectReviewChangeSet([first, target], target.id, null), target,
    'a later refresh may open the original requested target');
});

test('unspecified target retains default selection behavior', () => {
  assert.equal(selectReviewChangeSet([first, target], undefined, target.id), target);
  assert.equal(selectReviewChangeSet([first, target], undefined, 'missing'), first);
  assert.equal(selectReviewChangeSet([], undefined, null), null);
});

test('review gate rejects old detail after selection, reload, close or graph switch', () => {
  const ready = { graphId: graphA, changeSetId: target.id, requestId: 3, detail: target,
    phase: 'ready', active: true };
  assert.equal(canUseReviewDetail(ready, graphA, graphA, target, 3), true);
  assert.equal(canUseReviewDetail({ ...ready, changeSetId: first.id }, graphA, graphA, target, 3), false);
  assert.equal(canUseReviewDetail({ ...ready, requestId: 4 }, graphA, graphA, target, 3), false);
  assert.equal(canUseReviewDetail({ ...ready, detail: { ...target } }, graphA, graphA, target, 3), false);
  assert.equal(canUseReviewDetail({ ...ready, phase: 'loading' }, graphA, graphA, target, 3), false);
  assert.equal(canUseReviewDetail({ ...ready, phase: 'error' }, graphA, graphA, target, 3), false);
  assert.equal(canUseReviewDetail({ ...ready, active: false }, graphA, graphA, target, 3), false);
  assert.equal(canUseReviewDetail(ready, graphB, graphA, target, 3), false);
  assert.equal(canUseReviewDetail({ ...ready, graphId: graphB }, graphB, graphA, target, 3), false,
    'identical ChangeSet IDs in different Graphs must not share an action context');
});
