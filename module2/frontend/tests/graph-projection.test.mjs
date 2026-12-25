import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'vite';

const server = await createServer({ configFile: false, optimizeDeps: { noDiscovery: true, include: [] },
  server: { middlewareMode: true, hmr: false } });
after(async () => server.close());
const { projectGraph, leftToRightLayout } = await server.ssrLoadModule('/src/v1/projectGraph.ts');

const concept = (id, label = id) => ({ id, label, definition: null, disambiguation: null, entityVersion: 1 });
const relation = (id, sourceConceptId, targetConceptId) => ({
  id, sourceConceptId, targetConceptId, label: id, category: 'OTHER', entityVersion: 1,
});
const snapshot = (concepts, relations, positions = []) => ({
  graph: { id: 'graph-1', title: 'synthetic', boxState: 'DRAFT',
    knowledgeRevision: 1, annotationRevision: 0, viewRevision: 0 },
  concepts, relations, defaultViewId: 'view-1', positions,
  view: { id: 'view-1', layoutDirection: 'LR', collapsedConceptIds: [], filterSpec: {} },
});

test('projection preserves complete facts, parallel relations and manual coordinates', () => {
  const source = snapshot(
    [concept('a', 'same'), concept('b', 'same'), concept('c')],
    [relation('ac1', 'a', 'c'), relation('ac2', 'a', 'c'), relation('bc', 'b', 'c')],
    [{ conceptId: 'a', x: 733.25, y: -18.5, manuallyPositioned: true }],
  );
  const before = structuredClone(source);
  const result = projectGraph(source);
  assert.deepEqual(result.nodes.map(node => node.id), ['a', 'b', 'c']);
  assert.deepEqual(result.edges.map(edge => edge.id), ['ac1', 'ac2', 'bc']);
  assert.deepEqual(result.nodes.find(node => node.id === 'a').position, { x: 733.25, y: -18.5 });
  assert.equal(result.nodes.find(node => node.id === 'b').data.label, 'same');
  assert.deepEqual(source, before);
});

test('directed cycles and multi-parent layout terminate without changing relation direction', () => {
  const concepts = ['a', 'b', 'c', 'd'].map(id => concept(id));
  const relations = [relation('ac', 'a', 'c'), relation('bc', 'b', 'c'),
    relation('cd', 'c', 'd'), relation('da', 'd', 'a')];
  const positions = leftToRightLayout(concepts, relations);
  assert.equal(positions.size, 4);
  assert.ok(positions.get('b').x < positions.get('c').x);
  const source = snapshot(concepts, relations);
  const result = projectGraph(source, { collapsedConceptIds: new Set(['a']) });
  assert.deepEqual(result.blockedCollapseIds, ['a']);
  assert.equal(result.nodes.length, 4);
  assert.deepEqual(result.edges.find(edge => edge.id === 'da') && [
    result.edges.find(edge => edge.id === 'da').source,
    result.edges.find(edge => edge.id === 'da').target,
  ], ['d', 'a']);
});

test('collapse, focus and filter alter visible arrays only', () => {
  const source = snapshot(['a', 'b', 'c', 'd', 'e'].map(id => concept(id)),
    [relation('ac', 'a', 'c'), relation('bc', 'b', 'c'), relation('cd', 'c', 'd'),
      relation('ae', 'a', 'e')]);
  const collapsed = projectGraph(source, { collapsedConceptIds: new Set(['a']) });
  assert.deepEqual(collapsed.nodes.map(node => node.id), ['a', 'b', 'c', 'd']);
  assert.deepEqual(collapsed.edges.map(edge => edge.id), ['ac', 'bc', 'cd']);
  assert.equal(source.concepts.length, 5);
  assert.equal(source.relations.length, 4);
  const focused = projectGraph(source, { focusConceptId: 'c' });
  assert.deepEqual(focused.nodes.map(node => node.id), ['a', 'b', 'c', 'd']);
  const filtered = projectGraph(source, { filterConceptIds: new Set(['b', 'c']) });
  assert.deepEqual(filtered.nodes.map(node => node.id), ['b', 'c']);
  assert.deepEqual(filtered.edges.map(edge => edge.id), ['bc']);
});

test('invalid endpoints never enter the canvas but are reported', () => {
  const source = snapshot([concept('a')], [relation('broken', 'a', 'missing')]);
  const result = projectGraph(source);
  assert.deepEqual(result.invalidRelationIds, ['broken']);
  assert.deepEqual(result.edges, []);
  assert.equal(result.totalRelations, 1);
});

test('relation category color is computed in the view without changing free label', () => {
  const source = snapshot([concept('a'), concept('b')],
    [{ ...relation('ab', 'a', 'b'), category: 'CAUSES', label: '促成' }]);
  const result = projectGraph(source);
  assert.equal(result.edges[0].data.label, '促成');
  assert.equal(result.edges[0].data.color, '#dc2626');
  assert.equal(source.relations[0].category, 'CAUSES');
});

test('parallel edges, self loops and prior node positions remain distinguishable', () => {
  const source = snapshot([concept('a'), concept('b'), concept('c')],
    [relation('r1', 'a', 'b'), relation('r2', 'a', 'b'), relation('loop', 'b', 'b')]);
  const result = projectGraph(source, { priorPositions: new Map([
    ['a', { x: 820, y: -120 }], ['b', { x: 1090, y: -120 }],
  ]) });
  assert.deepEqual(result.nodes.find(node => node.id === 'a').position, { x: 820, y: -120 });
  assert.deepEqual(result.nodes.find(node => node.id === 'b').position, { x: 1090, y: -120 });
  assert.notDeepEqual(result.nodes.find(node => node.id === 'c').position,
    result.nodes.find(node => node.id === 'a').position);
  assert.notEqual(result.edges.find(edge => edge.id === 'r1').data.parallelIndex,
    result.edges.find(edge => edge.id === 'r2').data.parallelIndex);
  assert.equal(result.edges.find(edge => edge.id === 'loop').data.selfLoop, true);
  assert.deepEqual(source.relations.map(item => item.id), ['r1', 'r2', 'loop']);
});
