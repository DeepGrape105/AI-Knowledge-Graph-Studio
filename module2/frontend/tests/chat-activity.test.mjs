import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'vite';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

const server = await createServer({
  server: { middlewareMode: true, hmr: false },
  optimizeDeps: { noDiscovery: true },
});
after(() => server.close());
const { Answer, ChatActivity, highlight } = await server.ssrLoadModule('/src/v1/ChatActivity.tsx');
const render = (Component, props) => renderToStaticMarkup(React.createElement(Component, props));

test('AI answers support formatted blocks without embedded HTML, images or script links', () => {
  const html = render(Answer, {
    content:
      '# 小结\n\n- **重点**\n\n|列|\n|---|\n|值|\n\n~~~js\nlet a=1\n~~~\n\n<img src=x> ![x](https://example.org) [x](javascript:alert(1))',
  });
  for (const tag of ['h1', 'li', 'strong', 'table', 'pre']) assert.ok(html.includes('<' + tag + '>'));
  assert.doesNotMatch(html, /<img|href="javascript:/);
});
test('retry schedule is visible while working, collapsed after review', () => {
  const items = [
    {
      id: '1',
      at: new Date().toISOString(),
      label: '等待继续处理',
      status: 'waiting',
      retry_at: new Date(Date.now() + 60000).toISOString(),
    },
  ];
  assert.match(render(ChatActivity, { items, status: 'WORKING' }), /预计/);
  assert.doesNotMatch(render(ChatActivity, { items, status: 'REVIEW' }), /预计/);
  items[0].retry_at = new Date(Date.now() - 1000).toISOString();
  assert.match(render(ChatActivity, { items, status: 'WORKING' }), /等待调度/);
});

test('public live draft is plain text and disappears into one completed event', () => {
  const draft = {
    overview: '太阳能',
    concepts: [['光伏', '<script>bad</script>']],
    relations: [['太阳能', '转为', '电能']],
  };
  const items = ['generating', 'validating', 'summary'].map((stage) => ({
    stage,
    label: stage,
    id: stage,
    at: new Date().toISOString(),
  }));
  const html = render(ChatActivity, { items: items.slice(0, 1), draft, status: 'WORKING' });
  assert.match(html, /太阳能/);
  assert.doesNotMatch(html, /<script>/);
  const done = render(ChatActivity, { items, draft, status: 'REVIEW' });
  assert.match(done, /1 步/);
  assert.doesNotMatch(done, /太阳能/);
});

test('summary uses resolved operations, never draft identifiers', () => {
  const ops = [
    { kind: 'CREATE_CONCEPT', id: 'a', label: '水流' },
    { kind: 'CREATE_CONCEPT', id: 'b', label: '水轮机' },
    { kind: 'CREATE_RELATION', source: 'a', target: 'b', label: '驱动' },
  ];
  assert.equal(highlight(ops), '水流 → 驱动 → 水轮机');
  assert.equal(highlight(ops.slice(2)), '');
});

test('relation labels keep natural verbs and hide category codes in old drafts', async () => {
  const { relationTypes, isCategoryCode } = await server.ssrLoadModule('/src/v1/relationTypes.ts');
  for (const category of Object.keys(relationTypes)) assert.equal(isCategoryCode(category), true);
  for (const label of ['isA', 'PART_OF', 'HasSubtype']) assert.equal(isCategoryCode(label), true);
  for (const label of ['是一种', '通过反射改变', 'uses', 'is a']) assert.equal(isCategoryCode(label), false);
  const nodes = ['工具','设备'].map((label,id)=>({id,kind:'CREATE_CONCEPT',label}));
  const edge = {source:0,target:1,kind:'CREATE_RELATION',label:'IS_A'};
  assert.equal(highlight([...nodes,edge]), '工具 → 关系待修正 → 设备');
  assert.equal(highlight([...nodes,{...edge,label:'可用于修复'}]), '工具 → 可用于修复 → 设备');
});
