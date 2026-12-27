import assert from 'node:assert/strict';

export async function runHistoryReview({ page, click, waitFor, send, request, path }) {
  const select = (selector, value) => page(`(() => {
    const element = document.querySelector(${JSON.stringify(selector)});
    element.value = ${JSON.stringify(String(value))};
    element.dispatchEvent(new Event('change', { bubbles: true }));
  })()`);
  const attach = async (name, content, instruction, timeout) => {
    await waitFor('attachment input', () => page("!!document.querySelector('input[aria-label=\"文档附件\"]')"));
    await page(`(() => {
      const input = document.querySelector('input[aria-label="文档附件"]');
      const data = new DataTransfer();
      data.items.add(new File([${JSON.stringify(content)}], ${JSON.stringify(name)}, {type: 'text/markdown'}));
      input.files = data.files;
      input.dispatchEvent(new Event('change', { bubbles: true }));
    })()`);
    await send(instruction);
    await waitFor(name, () => page(`document.querySelector('.studio-review')
      ?.textContent.includes(${JSON.stringify(name)})`), timeout);
  };
  const committed = revision => waitFor(`knowledge revision ${revision}`, () => page(`document.querySelector('.v1-version')
    ?.textContent.includes('知识 ${revision}') && !document.querySelector('.studio-review')`));

  const large = Array.from({ length: 27 }, (_, i) => `# Part ${i}\nUnit ${i} supports storage`).join('\n');
  await attach('bulk-review.md', large, '抽取设备和用途', 45000);
  await click('批量操作');
  await click('全部拒绝');
  await select('[aria-label="候选操作类型"]', 'RELATION');
  await page("document.querySelector('.studio-review li [data-choice=APPROVED]').click()");
  await waitFor('approval blocked by rejected dependencies', () => page(`document.querySelector('.studio-review li[data-execution="BLOCKED"] [data-choice=APPROVED]')
    ?.getAttribute('aria-pressed') === 'true' && Array.from(document.querySelectorAll('.studio-review button'))
      .find(b => b.textContent === '应用审核结果')?.disabled`));
  assert.equal((await request(path)).graph.knowledgeRevision, 1);
  await page("document.querySelector('.studio-review li [data-choice=REJECTED]').click()");

  await select('[aria-label="候选操作类型"]', 'CONCEPT');
  await click('选中本页');
  await click('下一页');
  assert.ok(await page("document.querySelector('.studio-review-count').textContent.includes('已选 25')"));
  await page("document.querySelector('.studio-review li input[type=checkbox]').click()");
  await click('批准所选');
  assert.equal(await page("document.querySelector('.studio-review li [data-choice=APPROVED]').getAttribute('aria-pressed')"), 'true');
  await click('上一页');
  assert.equal(await page("document.querySelector('.studio-review li [data-choice=APPROVED]').getAttribute('aria-pressed')"), 'true');
  assert.ok(await page("document.querySelector('.studio-review-count').textContent.includes('已选 26')"));
  assert.equal((await request(path)).concepts.length, 1);
  const finalizeRequests = () => page("performance.getEntriesByType('resource').filter(r => r.name.endsWith('/finalize')).length");
  assert.equal(await finalizeRequests(), 0);
  await click('应用审核结果');
  await committed(2);
  assert.equal(await finalizeRequests(), 1);
  const formallyApproved = await request(path);
  assert.equal(formallyApproved.concepts.length, 27);
  assert.equal(formallyApproved.relations.length, 0);

  await attach('source-one.md', '# First\n功率转换器用于电能转换。', '抽取过程断言');
  await click('全部批准');
  await click('应用审核结果');
  await committed(3);
  await attach('source-two.md', '# Second\n功率转换器用于电能转换。', '抽取过程断言');
  await click('全部批准');
  await click('应用审核结果');
  await committed(4);
  const beforeRestore = await request(`${path}/history/knowledge/4`);
  assert.equal(beforeRestore.assertions[0].entityVersion, 2);
  assert.equal(beforeRestore.assertionBindings.length, 4);

  await click('断言历史');
  const id = beforeRestore.assertions[0].id;
  await waitFor('assertion list', () => page(`!!document.querySelector('[aria-label="历史断言"] option[value="${id}"]')`));
  await select('[aria-label="历史断言"]', id);
  await waitFor('version list', () => page(`!!document.querySelector('[aria-label="断言历史版本"] option[value="1"]')`));
  await select('[aria-label="断言历史版本"]', '1');
  await waitFor('historical aggregate', () => page(`document.querySelector('.studio-history-detail')
    ?.textContent.includes('恢复目标 · 断言版本 1') && document.querySelector('.studio-history-detail')
    ?.textContent.includes('source-one.md')`));
  const selected = await page(`(() => {
    const binding = Array.from(document.querySelectorAll('.studio-history-detail fieldset label'))
      .find(label => label.textContent.includes('内部关系'));
    binding.querySelector('input').click();
    return document.querySelectorAll('.studio-history-detail input:checked').length;
  })()`);
  assert.equal(selected, 1);
  await click('生成恢复候选');
  await waitFor('restore candidate', () => page(`document.querySelector('.studio-assertion-preview')
    ?.textContent.includes('恢复自版本 1 · 所选证据 1 条')`));
  assert.equal((await request(path)).graph.knowledgeRevision, 4);
  await click('全部批准');
  await click('应用审核结果');
  await committed(5);
  const restored = await request(`${path}/history/knowledge/5`);
  assert.equal(restored.assertions[0].entityVersion, 3);
  assert.equal(restored.assertionParticipants.length, 2);
  assert.equal(restored.participantRelations.length, 1);
  assert.equal(restored.assertionBindings.length, 1);
  assert.ok(restored.assertionBindings[0].participantRelationId);
  assert.equal((await request(`${path}/history/knowledge/3`)).assertionBindings.length, 2);
  assert.equal((await request(`${path}/history/knowledge/4`)).assertionBindings.length, 4);
  console.log('PASS cross-page approvals, dependency blocking, selected Assertion evidence restore, append-only revisions');
}
