import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'vite';

const server = await createServer({ configFile: false, optimizeDeps: { noDiscovery: true, include: [] },
  server: { middlewareMode: true, hmr: false } });
after(async () => server.close());
const { applyCommand, inverseCommand, commandDomain, expectedRevisionFor, errorCategory,
  containsRichMedia, coalesceUnsentMove } =
  await server.ssrLoadModule('/src/v1/commands.ts');

test('only an unsent move of the same Concept coalesces without changing operation identity', () => {
  const first = { kind: 'moveConcept', position: { conceptId: 'a', x: 1, y: 2, manuallyPositioned: true } };
  const second = { kind: 'moveConcept', position: { conceptId: 'a', x: 3, y: 4, manuallyPositioned: true } };
  const queue = [{ operationId: 'stable', command: first, expectedRevision: 7 }];
  assert.deepEqual(coalesceUnsentMove(queue, second),
    [{ operationId: 'stable', command: second, expectedRevision: 7 }]);
  assert.equal(coalesceUnsentMove([{ ...queue[0], attempted: true }], second), null);
  assert.equal(coalesceUnsentMove(queue, { ...second,
    position: { ...second.position, conceptId: 'b' } }), null);
  assert.deepEqual(queue[0].command, first);
});

const concept = (id, label = id) => ({ id, label, definition: null, disambiguation: null, entityVersion: 0 });
const relation = (id, sourceConceptId, targetConceptId) => ({ id, sourceConceptId, targetConceptId,
  label: '', category: 'OTHER', entityVersion: 0 });
const snapshot = () => ({ graph: { id: 'g', title: 'G', boxState: 'DRAFT', knowledgeRevision: 0,
  annotationRevision: 0, viewRevision: 0 }, concepts: [], relations: [], positions: [], defaultViewId: 'v', view: null });

test('same-label concepts stay separate; create, edit, delete, restore preserve identities and relations', () => {
  const original = snapshot();
  let current = applyCommand(original, { kind: 'createConcept', concept: concept('a', 'same') });
  current = applyCommand(current, { kind: 'createConcept', concept: concept('b', 'same') });
  assert.deepEqual(current.concepts.map(item => item.id), ['a', 'b']);
  const beforeEdit = current;
  current = applyCommand(current, { kind: 'updateConcept', concept: { ...concept('a', 'renamed'), definition: 'D' } });
  current = applyCommand(current, inverseCommand(beforeEdit, { kind: 'updateConcept', concept: concept('a', 'renamed') }));
  assert.equal(current.concepts[0].label, 'same');
  current = applyCommand(current, { kind: 'createRelation', relation: relation('r', 'a', 'b') });
  const inverse = inverseCommand(current, { kind: 'deleteConcept', id: 'a' });
  const deleted = applyCommand(current, { kind: 'deleteConcept', id: 'a' });
  assert.deepEqual(deleted.concepts.map(item => item.id), ['b']);
  assert.equal(deleted.relations.length, 0);
  const restored = applyCommand(deleted, inverse);
  assert.deepEqual(restored.relations.map(item => item.id), ['r']);
  assert.equal(restored.concepts.find(item => item.id === 'a').label, 'same');
  assert.deepEqual(original.concepts, []);
});

test('relation edits, reconnect, delete and inverse keep parallel identity', () => {
  let current = { ...snapshot(), concepts: [concept('a'), concept('b'), concept('c')],
    relations: [relation('r1', 'a', 'b'), relation('r2', 'a', 'b')] };
  const inverse = inverseCommand(current, { kind: 'updateRelation',
    relation: { ...relation('r1', 'b', 'c'), category: 'CAUSES', label: 'causes' } });
  current = applyCommand(current, { kind: 'updateRelation',
    relation: { ...relation('r1', 'b', 'c'), category: 'CAUSES', label: 'causes' } });
  assert.equal(current.relations.find(item => item.id === 'r1').targetConceptId, 'c');
  assert.equal(current.relations.find(item => item.id === 'r2').targetConceptId, 'b');
  current = applyCommand(current, inverse);
  assert.equal(current.relations.find(item => item.id === 'r1').sourceConceptId, 'a');
  const restore = inverseCommand(current, { kind: 'deleteRelation', id: 'r1' });
  current = applyCommand(current, { kind: 'deleteRelation', id: 'r1' });
  assert.equal(current.relations.length, 1);
  assert.deepEqual(applyCommand(current, restore).relations.map(item => item.id), ['r2', 'r1']);
});

test('move and annotation commands remain outside knowledge facts', () => {
  const current = { ...snapshot(), concepts: [concept('a')], relations: [] };
  const point = { conceptId: 'a', x: 44, y: -5, manuallyPositioned: true };
  const moved = applyCommand(current, { kind: 'moveConcept', position: point });
  assert.deepEqual(moved.positions, [point]);
  assert.deepEqual(moved.concepts, current.concepts);
  assert.equal(commandDomain({ kind: 'moveConcept', position: point }), 'view');
  assert.equal(commandDomain({ kind: 'updateAnnotation', conceptId: 'a', content: '<p>x</p>' }), 'annotation');
  assert.equal(commandDomain({ kind: 'deleteConcept', id: 'a' }), 'knowledge');
  assert.deepEqual(applyCommand(current, { kind: 'updateAnnotation', conceptId: 'a', content: 'x' }), current);
});

test('batch layout is one View undo unit and can remove newly created positions', () => {
  const current = { ...snapshot(), concepts: [concept('a'), concept('b')],
    positions: [{ conceptId: 'a', x: 20, y: 40, manuallyPositioned: true }] };
  const layout = { kind: 'layoutPositions', positions: [
    { conceptId: 'a', x: 0, y: 0, manuallyPositioned: false },
    { conceptId: 'b', x: 250, y: 0, manuallyPositioned: false },
  ], removeIds: [] };
  const inverse = inverseCommand(current, layout);
  const rearranged = applyCommand(current, layout);
  assert.equal(commandDomain(layout), 'view');
  assert.deepEqual(rearranged.concepts, current.concepts);
  assert.deepEqual(applyCommand(rearranged, inverse).positions, current.positions);
});

test('queued writes advance only their own expected domain revision', () => {
  const base = snapshot();
  const knowledge = { kind: 'createConcept', concept: concept('a') };
  const view = { kind: 'moveConcept', position: { conceptId: 'a', x: 1, y: 2, manuallyPositioned: true } };
  const annotation = { kind: 'updateAnnotation', conceptId: 'a', content: '<p>note</p>' };
  const queued = [{ command: knowledge, expectedRevision: 0 }, { command: view, expectedRevision: 0 }];
  assert.equal(expectedRevisionFor(base, queued, knowledge), 1);
  assert.equal(expectedRevisionFor(base, queued, view), 1);
  assert.equal(expectedRevisionFor(base, queued, annotation), 0);
  assert.equal(expectedRevisionFor(base, [{ command: knowledge, expectedRevision: 0 }], view), 0);
});

test('HTTP failures remain distinct, especially version conflicts', () => {
  assert.deepEqual([400, 403, 404, 409, 500, undefined].map(errorCategory),
    ['invalid', 'forbidden', 'missing', 'conflict', 'server', 'network']);
});

test('media in a rich note is detected before an editor can silently strip it', () => {
  assert.equal(containsRichMedia('<p><img src="https://example.invalid/image.png"></p>'), true);
  assert.equal(containsRichMedia('<span data-attachment="file-1">file</span>'), true);
  assert.equal(containsRichMedia('<p>plain text</p>'), false);
});
