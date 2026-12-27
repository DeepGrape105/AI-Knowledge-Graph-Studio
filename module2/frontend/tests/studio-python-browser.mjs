import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { execFile, spawn } from 'node:child_process';
import { mkdir, mkdtemp, rm } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { promisify } from 'node:util';
import { createServer } from 'vite';
import { runHistoryReview } from './scenarios/studio-history-review.mjs';
import { runGraphCutover } from './scenarios/studio-graph-cutover.mjs';

const { AKGS_TEST_STUDIO_ORIGIN: origin,
  AKGS_TEST_PASSWORD: password, AKGS_CHROME_PATH: chromePath,
  AKGS_TEST_COMPOSE_PROJECT: composeProject, AKGS_TEST_COMPOSE_EXE: dockerCompose = 'docker-compose' } = process.env;
const backend = origin ?? process.env.AKGS_TEST_BACKEND_URL;
const python = origin ?? process.env.AKGS_TEST_PYTHON_URL;
for (const url of [backend, python]) assert.ok(url && new URL(url).hostname === '127.0.0.1');
assert.ok(password, 'Use the synthetic account and an isolated PostgreSQL database');
const login = await fetch(`${backend}/api/auth/login`, { method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ usernameOrEmail: 'demo', password }), signal: AbortSignal.timeout(5000) });
assert.equal(login.status, 200);
const { token } = await login.json();
const request = async (path, body) => {
  const response = await fetch(backend + path, { method: body ? 'POST' : 'GET',
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
    body: body && JSON.stringify(body), signal: AbortSignal.timeout(5000) });
  assert.equal(response.ok, true, `${path}: ${response.status}`);
  return response.json();
};
const pythonRequest = async (path, method, body) => {
  const response = await fetch(python + path, { method,
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
    body: body && JSON.stringify(body), signal: AbortSignal.timeout(5000) });
  const text = await response.text();
  assert.equal(response.ok, true, `${path}: ${response.status} ${text}`);
  return text ? JSON.parse(text) : null;
};

const title = `Python 端到端 ${Date.now()}`;
const { graph } = await request('/api/graph/v1', { title, clientRequestId: randomUUID() });
const path = `/api/graph/v1/${graph.id}`;
const existingLabel = origin ? '代理验收既有概念' : 'Java 既有概念';
await request(`${path}/concepts`, { label: existingLabel, expectedKnowledgeRevision: 0 });

const waitFor = async (name, check, timeout = 12000) => {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    if (await check()) return;
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  throw new Error(`Timed out waiting for ${name}`);
};

process.env.VITE_STUDIO_PYTHON = '1';
process.env.VITE_API_PROXY_TARGET = backend;
process.env.VITE_PYTHON_PROXY_TARGET = python;
const vite = origin ? null : await createServer({ server: { host: '127.0.0.1', port: 13334, strictPort: true } });
const browserData = resolve('../python-backend/data');
let chrome, profile, socket, page;
try {
  await vite?.listen();
  await mkdir(browserData, { recursive: true });
  profile = await mkdtemp(resolve(browserData, 'studio-python-chrome-'));
  chrome = spawn(chromePath ?? 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
    ['--headless=new', '--disable-gpu', '--disable-extensions', '--no-first-run', '--no-default-browser-check',
      '--remote-debugging-port=19233', `--user-data-dir=${profile}`, 'about:blank'],
    { windowsHide: true, stdio: 'ignore' });
  let browserError;
  chrome.on('error', error => { browserError = error; });
  const debug = 'http://127.0.0.1:19233';
  await waitFor('Chrome', async () => {
    if (browserError) throw browserError;
    return (await fetch(debug + '/json/version', { signal: AbortSignal.timeout(1000) })
      .catch(() => null))?.ok;
  });
  const target = await (await fetch(debug + '/json/new?about:blank', { method: 'PUT' })).json();
  socket = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((open, reject) => { socket.onopen = open; socket.onerror = reject; });
  let sequence = 0;
  const pending = new Map();
  const duplicateKeys = [];
  const apiRequests = [];
  const eventResponses = new Set();
  socket.onmessage = event => {
    const response = JSON.parse(event.data);
    if (response.method === 'Runtime.consoleAPICalled' &&
        response.params.args.some(arg => String(arg.value ?? '').includes('Encountered two children with the same key'))) {
      duplicateKeys.push(response.params.args[0].value);
    }
    if (response.method === 'Network.requestWillBeSent') {
      const { request, requestId } = response.params;
      const url = new URL(request.url);
      if (url.pathname.startsWith('/api/')) apiRequests.push({ url, request, requestId });
    }
    if (response.method === 'Network.responseReceived' && response.params.response.status === 200 &&
        response.params.response.mimeType === 'text/event-stream') {
      eventResponses.add(response.params.requestId);
    }
    pending.get(response.id)?.(response);
  };
  const call = (method, params = {}) => new Promise((resolve, reject) => {
    const id = ++sequence;
    const timeout = setTimeout(() => { pending.delete(id); reject(new Error(method + ' timed out')); }, 5000);
    pending.set(id, response => {
      pending.delete(id);
      clearTimeout(timeout);
      if (response.error) reject(new Error(response.error.message));
      else resolve(response.result);
    });
    socket.send(JSON.stringify({ id, method, params }));
  });
  page = async expression => {
    const result = await call('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception.description);
    return result.result.value;
  };
  const button = (label, scope = 'document') =>
    `Array.from(${scope}.querySelectorAll('button')).find(b => !b.disabled && b.textContent.trim() === ${JSON.stringify(label)})`;
  async function click(label, scope) {
    const target = button(label, scope);
    await waitFor(label, () => page(`!!(${target})`));
    await page(`(${target}).click()`);
  }
  const fill = (selector, constructor, value) => page(`(() => {
    const field = document.querySelector(${JSON.stringify(selector)});
    Object.getOwnPropertyDescriptor(${constructor}.prototype, 'value').set.call(field, ${JSON.stringify(value)});
    field.dispatchEvent(new Event('input', { bubbles: true }));
  })()`);
  if (['history-review', 'graph-cutover'].includes(process.env.STUDIO_BROWSER_SCENARIO)) await call('Runtime.enable');
  if (origin || process.env.STUDIO_BROWSER_SCENARIO === 'runtime-diagnostics') await call('Network.enable');
  await call('Page.navigate', { url: origin ?? 'http://127.0.0.1:13334/' });
  await waitFor('login form', () => page("!!document.querySelector('input[type=password]')"));
  await fill('form input:not([type=password])', 'HTMLInputElement', 'demo');
  await fill('form input[type=password]', 'HTMLInputElement', password);
  await click('登录');
  await waitFor('graph selector', () => page(`!!Array.from(document.querySelectorAll('.v1-graph-list button'))
    .find(b => b.textContent.includes(${JSON.stringify(title)}))`));
  await page(`Array.from(document.querySelectorAll('.v1-graph-list button'))
    .find(b => b.textContent.includes(${JSON.stringify(title)})).click()`);
  await click('AI 聊天');
  await click('新建会话');
  const send = async text => {
    await waitFor('chat input', () => page("!!document.querySelector('textarea[aria-label=\"AI 消息\"]')"));
    await fill('textarea[aria-label="AI 消息"]', 'HTMLTextAreaElement', text);
    await click('发送');
  };
  if (process.env.STUDIO_BROWSER_SCENARIO === 'runtime-diagnostics') {
    await send('脑暴：运行诊断验收');
    await waitFor('candidate review', () => page("!!document.querySelector('.studio-review')"));
    await click('执行诊断');
    const panel = `document.querySelector('section[aria-label="执行诊断"]')`;
    await waitFor('persisted Run timeline', () => page(`${panel}?.querySelector('ol')?.textContent.includes('候选已发布')`));
    const call = apiRequests.find(({ url }) => /\/runs\/[^/]+\/diagnostics$/.test(url.pathname));
    assert.ok(call, 'Chrome loaded diagnostics on the selected Run');
    const diagnosis = await pythonRequest(call.url.pathname, 'GET');
    const rendered = await page(`${panel}.innerText`);
    assert.match(rendered, /Worker 领取/);
    assert.match(rendered, /Generation 1/);
    assert.ok(rendered.includes(diagnosis.run.id));
    assert.ok(rendered.includes(diagnosis.run.request_id));
    assert.equal(diagnosis.terminal.event, 'candidate');
    assert.equal(diagnosis.timeline.filter(item => item.event === 'candidate').length, 1);
    const chatPath = call.url.pathname.split('/runs/')[0];
    const trace = await pythonRequest(`${chatPath}/requests/${diagnosis.run.request_id}/diagnostics`, 'GET');
    assert.equal(trace.runs[0].run_id, diagnosis.run.id);
    await click('收起执行诊断');
    assert.equal(await page(`!!${panel}`), false);
    await click('全部批准');
    await click('应用审核结果');
    await waitFor('formal knowledge revision from browser Apply', async () => (await request(path)).graph.knowledgeRevision === 2);
    console.log('PASS Chrome selected Run timeline, request correlation, diagnostic panel, and formal Apply');
  } else if (process.env.STUDIO_BROWSER_SCENARIO === 'history-review') {
    await runHistoryReview({ page, click, waitFor, send, request, path });
    assert.deepEqual(duplicateKeys, [], 'formal and preview entities must have distinct React keys during refresh');
  } else if (process.env.STUDIO_BROWSER_SCENARIO === 'graph-cutover') {
    await runGraphCutover({ page, click, waitFor, request, pythonRequest, fill });
    assert.deepEqual(duplicateKeys, []);
    if (origin) {
      const edits = apiRequests.filter(({ url, request }) => request.method === 'POST' && url.pathname.endsWith('/concepts'));
      assert.equal(edits.length, 2);
      for (const [index, edit] of edits.entries()) {
        const operationId = Object.entries(edit.request.headers)
          .find(([name]) => name.toLowerCase() === 'x-operation-id')?.[1];
        assert.ok(operationId);
        const receipt = await request(`${edit.url.pathname.replace(/\/concepts$/, '')}/operations/${operationId}`);
        assert.equal(receipt.resultRevision, index + 1);
      }
    }
  } else {
  await send('脑暴：区域储能');
  await waitFor('SSE candidate node and relation', () => page(`document.querySelectorAll('.ai-graph .react-flow__node-custom.studio-candidate').length === 4
    && document.querySelectorAll('.ai-graph .react-flow__edge-default').length >= 1`));
  assert.equal((await request(path)).graph.knowledgeRevision, 1);
  if (origin && composeProject) {
    assert.match(composeProject, /^akgs-task100[67](?:-[a-z0-9]+)?$/);
    const observedRequests = apiRequests.length;
    await promisify(execFile)(dockerCompose, ['-p', composeProject, '-f', 'compose.yml', 'restart', 'python-api'],
      { cwd: resolve('../..'), timeout: 30_000 });
    await waitFor('Chrome SSE reconnect with a persisted event ID', () => apiRequests.slice(observedRequests)
      .some(({ url, request, requestId }) => url.pathname.endsWith('/events') && eventResponses.has(requestId) && Object.entries(request.headers)
        .some(([name, value]) => name.toLowerCase() === 'last-event-id' && Number(value) > 0)), 20_000);
    console.log('PASS Chrome reconnected over Nginx with Last-Event-ID after the API container restarted');
  }
  await send('补充当前选中任务的电池回收');
  await waitFor('revision 2 and its replacement preview', () => page(`document.querySelector('.studio-review h2')
    ?.textContent.includes('第 2 版') && document.querySelector('.ai-graph .react-flow__node-custom.studio-candidate')?.textContent.includes('区域储能')`));
  await send('补充当前选中任务的电网调度');
  await waitFor('revision 3', () => page("document.querySelector('.studio-review h2')?.textContent.includes('第 3 版')"));
  await click('全部批准');
  assert.equal((await request(path)).concepts.length, 1);
  await click('应用审核结果');
  await waitFor('formal reload after finalize', () => page(`document.querySelector('.v1-version')
    ?.textContent.includes('知识 2') && !document.querySelector('.studio-review')`));
  const committed = await request(path);
  assert.equal(committed.graph.knowledgeRevision, 2);
  assert.ok(committed.concepts.some(item => item.label === existingLabel));
  assert.ok(committed.concepts.some(item => item.label.includes('电池回收')));
  assert.ok(committed.concepts.some(item => item.label.includes('电网调度')));
  assert.equal(committed.relations.length, 2);

  await page(`(() => {
    const input = document.querySelector('input[aria-label="文档附件"]');
    const data = new DataTransfer();
    data.items.add(new File([${JSON.stringify('# 设备\n功率转换器用于能量转换。')}], 'synthetic-source.md', {type: 'text/markdown'}));
    input.files = data.files;
    input.dispatchEvent(new Event('change', {bubbles: true}));
  })()`);
  await send('提取附件中的设备、关系和过程断言');
  await waitFor('document citations in the review panel', () => page(`document.querySelector('.studio-review')
    ?.textContent.includes('synthetic-source.md') && document.querySelector('.studio-review')
    ?.textContent.includes('功率转换器用于能量转换。') && !!document.querySelector('.studio-assertion-preview')
    && document.querySelector('.studio-assertion-preview').textContent.includes('ACTOR')
    && document.querySelector('.studio-assertion-preview').textContent.includes('COMPLEMENTS')`));
  assert.equal((await request(path)).graph.knowledgeRevision, 2);
  await click('全部批准');
  await click('应用审核结果');
  await waitFor('formal document apply', () => page(`document.querySelector('.v1-version')
    ?.textContent.includes('知识 3') && !document.querySelector('.studio-review')`));
  const snapshot = await request(`${path}/history/knowledge/3`);
  assert.ok(snapshot.evidence.some(item => item.conceptId && item.excerpt === '功率转换器用于能量转换。'));
  assert.ok(snapshot.evidence.some(item => item.relationId && item.excerpt === '功率转换器用于能量转换。'));
  assert.ok(snapshot.assertions.some(item => item.factType === 'PROCESS'));
  assert.equal(snapshot.assertionParticipants.length, 2);
  assert.equal(snapshot.participantRelations.length, 1);
  assert.equal(snapshot.assertionBindings.length, 2);
  if (origin) {
    const apply = apiRequests.findLast(({ url }) => url.pathname.endsWith('/finalize'));
    assert.ok(apply?.request.postData, 'Chrome captured the Assertion Apply request');
    const body = JSON.parse(apply.request.postData);
    await pythonRequest(apply.url.pathname, 'POST', body);
    const duplicate = await fetch(apply.url, { method: 'POST', signal: AbortSignal.timeout(5000),
      headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...body, request_id: randomUUID() }) });
    assert.equal(duplicate.status, 409);
    assert.equal((await request(path)).graph.knowledgeRevision, 3);
  }
  console.log('PASS browser brainstorm, refinements, attachment, complete Assertion review, Apply and native history proof');
  }
  if (origin) {
    assert.ok(apiRequests.some(({ url }) => url.pathname === '/api/auth/login'));
    assert.deepEqual(apiRequests.filter(({ url }) => url.origin !== new URL(origin).origin ||
      !/^\/api\/(?:auth\/(?:login|me|eval-status)$|studio\/|graph\/v1(?:$|\/[0-9a-f-]{36}(?:$|\/(?:concepts|relations|positions|annotations|operations|history)(?:\/|$))))/i
        .test(url.pathname)).map(({ url }) => url.pathname), []);
    console.log('PASS Chrome business traffic uses the Nginx origin and the Python route allowlist');
  }
} catch (error) {
  const state = await page?.(`document.body.innerText.slice(-2400)`).catch(() => null);
  if (state) console.error(state);
  throw error;
} finally {
  socket?.close();
  if (chrome?.exitCode === null) {
    chrome.kill();
    await Promise.race([new Promise(resolve => chrome.once('close', resolve)),
      new Promise(resolve => setTimeout(resolve, 2000))]);
  }
  await vite?.close();
  if (profile && dirname(profile) === browserData) {
    await rm(profile, { recursive: true, force: true, maxRetries: 2 }).catch(() => {});
  }
}
