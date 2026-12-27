import assert from 'node:assert/strict';

export async function runGraphCutover({ page, click, waitFor, request, pythonRequest, fill }) {
  const title = `Python Graph Cutover ${Date.now()}`;
  await fill('#v1-graph-title', 'HTMLInputElement', title);
  await click('创建空图谱');
  await waitFor('graph created through React', () => page(`document.querySelector('.v1-toolbar-title')
    ?.textContent===${JSON.stringify(title)}`));
  const graphs = await request('/api/graph/v1');
  const graph = graphs.find(row => row.title === title);
  assert.ok(graph, 'The API must read the graph created in the workbench');
  const path = `/api/graph/v1/${graph.id}`;
  const revision = (number) => waitFor(`knowledge revision ${number}`, () => page(`document.querySelector('.v1-version')
    ?.textContent.includes('知识 ${number} ·') && document.querySelector('.v1-save-status')?.textContent === '已保存'`));

  await click('新增概念');
  await revision(1);
  await click('新增概念');
  await revision(2);
  const formal = await request(path);
  assert.equal(formal.concepts.length, 2);
  const [actor, target] = formal.concepts;
  const relation = await pythonRequest(path + '/relations', 'POST', {
    expectedKnowledgeRevision: 2, sourceConceptId: actor.id, targetConceptId: target.id,
    label: '连接', category: 'RELATED_TO',
  });
  await pythonRequest(`${path}/concepts/${actor.id}`, 'DELETE', { expectedKnowledgeRevision: 3 });
  await click('重新读取');
  await revision(4);
  assert.equal((await request(path)).concepts.length, 1);
  await click('知识历史');
  await waitFor('Python history preview and diff', () => page(`document.querySelector('.v1-history-panel')
    ?.querySelectorAll('input[type=checkbox]').length === 2`));
  await page(`document.querySelectorAll('.v1-history-panel input[type=checkbox]').forEach(item => item.click())`);
  await click('生成联合恢复候选');
  await waitFor('joint candidate in the existing review', () => page(`document.querySelector('.studio-review')
    ?.textContent.includes('恢复 ·') && document.querySelector('.studio-review').textContent.includes('依赖')`));
  assert.equal((await request(path)).graph.knowledgeRevision, 4);
  await click('全部批准');
  await click('应用审核结果');
  await revision(5);
  await waitFor('review closed', () => page("!document.querySelector('.studio-review')"));
  const restored = await request(path);
  assert.equal(restored.graph.knowledgeRevision, 5);
  assert.deepEqual(new Set(restored.concepts.map(item => item.id)), new Set([actor.id, target.id]));
  assert.equal(restored.relations[0].id, relation.id);
  const checkpoints = await request(`${path}/history/knowledge/4`);
  assert.equal(checkpoints.concepts.length, 1);
  assert.equal(checkpoints.relations.length, 0);
  console.log('PASS login, React graph creation/manual Outbox, Python history and joint restore in one Apply');
}
