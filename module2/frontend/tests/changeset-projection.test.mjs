import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'vite';

const server = await createServer({ configFile: false, optimizeDeps: { noDiscovery: true, include: [] },
  server: { middlewareMode: true, hmr: false } });
after(async () => server.close());
const { projectGraph } = await server.ssrLoadModule('/src/v1/projectGraph.ts');
const { projectChangeSet } = await server.ssrLoadModule('/src/v1/projectChangeSet.ts');

const snapshot = {
  graph: { id: 'graph-1', title: 'synthetic', boxState: 'DRAFT', knowledgeRevision: 7,
    annotationRevision: 0, viewRevision: 0 },
  concepts: [
    { id: 'formal-a', label: '同名', definition: 'A', disambiguation: 'first', entityVersion: 1 },
    { id: 'formal-b', label: '同名', definition: 'B', disambiguation: 'second', entityVersion: 1 },
  ],
  relations: [], defaultViewId: null, positions: [], view: null,
};
const operation = (value) => ({ ordinal: 0, reviewDecision: 'PENDING', status: 'PENDING',
  targetEntityId: null, tempEntityId: null, label: null, definition: null, disambiguation: null,
  sourceRefId: null, targetRefId: null, relationLabel: null, relationCategory: null,
  baseEntityVersion: null, proposedFields: {}, dependsOn: [], entityDependencies: [], reviewerConflict: false,
  reviewerFinding: {}, conflictReason: null, appliedEntityId: null, ...value });
const changeSet = operations => ({ id: 'set-1', graphId: 'graph-1', sourceType: 'FIXTURE', sourceRef: 'test',
  sourceContext: {}, status: 'IN_REVIEW', baseKnowledgeRevision: 7, reviewerReport: {}, createdAt: '', updatedAt: '', operations });

test('candidate overlay stays outside the authoritative graph and keeps same-label concepts distinct', () => {
  const set = changeSet([operation({ id: 'create-c', operationType: 'CREATE_CONCEPT', tempEntityId: 'temp-c',
    label: '同名', status: 'APPROVED', reviewDecision: 'APPROVED' })]);
  const before = structuredClone(snapshot);
  const result = projectChangeSet(snapshot, projectGraph(snapshot), set);
  assert.deepEqual(snapshot, before);
  assert.deepEqual(result.nodes.map(node => node.id), ['formal-a', 'formal-b', 'temp-c']);
  assert.equal(result.nodes.find(node => node.id === 'temp-c').data.candidateOperationId, 'create-c');
  assert.equal(result.totalConcepts, 2);
});

test('binding remaps dependent relation preview to the chosen formal identity', () => {
  const set = changeSet([
    operation({ id: 'bind-c', operationType: 'BIND_CONCEPT', tempEntityId: 'temp-c',
      targetEntityId: 'formal-b', label: '同名', status: 'APPROVED', reviewDecision: 'APPROVED' }),
    operation({ id: 'rel-c', ordinal: 1, operationType: 'CREATE_RELATION', tempEntityId: 'temp-r',
      sourceRefId: 'formal-a', targetRefId: 'temp-c', relationLabel: '关联', relationCategory: 'RELATED_TO',
      status: 'APPROVED', reviewDecision: 'APPROVED', dependsOn: ['bind-c'] }),
  ]);
  const result = projectChangeSet(snapshot, projectGraph(snapshot), set);
  const edge = result.edges.find(item => item.id === 'candidate:rel-c');
  assert.deepEqual([edge.source, edge.target], ['formal-a', 'formal-b']);
  assert.equal(result.candidateEdgeIds.has(edge.id), true);
});

test('rejected concept does not leak an invalid dependent relation into the canvas', () => {
  const set = changeSet([
    operation({ id: 'create-c', operationType: 'CREATE_CONCEPT', tempEntityId: 'temp-c',
      label: 'C', status: 'REJECTED', reviewDecision: 'REJECTED' }),
    operation({ id: 'rel-c', ordinal: 1, operationType: 'CREATE_RELATION', tempEntityId: 'temp-r',
      sourceRefId: 'formal-a', targetRefId: 'temp-c', relationCategory: 'OTHER', status: 'BLOCKED',
      reviewDecision: 'APPROVED', dependsOn: ['create-c'], conflictReason: 'Rejected candidate dependency' }),
  ]);
  const result = projectChangeSet(snapshot, projectGraph(snapshot), set);
  assert.equal(result.nodes.some(node => node.id === 'temp-c'), false);
  assert.equal(result.edges.some(edge => edge.id === 'candidate:rel-c'), false);
  assert.equal(set.operations[1].status, 'BLOCKED');
});

test('conflicts and deletions remain explicit visual review items', () => {
  const set = changeSet([
    operation({ id: 'delete-a', operationType: 'DELETE_CONCEPT', targetEntityId: 'formal-a',
      status: 'CONFLICT', reviewDecision: 'APPROVED', conflictReason: 'Concurrent dependency modification' }),
  ]);
  const result = projectChangeSet(snapshot, projectGraph(snapshot), set);
  const node = result.nodes.find(item => item.id === 'candidate:delete-a');
  assert.match(node.data.label, /^删除：/);
  assert.equal(node.data.candidateStatus, 'CONFLICT');
  assert.equal(result.nodes.filter(item => item.id === 'formal-a').length, 1);
});
