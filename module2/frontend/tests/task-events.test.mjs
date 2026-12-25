import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'vite';

const server = await createServer({ configFile: false, optimizeDeps: { noDiscovery: true, include: [] },
  server: { middlewareMode: true, hmr: false } });
after(async () => server.close());
const { parseTaskFrames } = await server.ssrLoadModule('/src/v1/taskEvents.ts');

test('SSE parser retains an incomplete frame and preserves ordered durable IDs', () => {
  const first = parseTaskFrames('event: SNAPSHOT\r\ndata: {"status":"RUNNING"}\r\n\r\nid: 11\r\nevent: CHUNK_');
  assert.equal(first.frames.length, 1);
  assert.equal(first.frames[0].event, 'SNAPSHOT');
  const second = parseTaskFrames(first.remaining + 'COMPLETED\r\ndata: {"sequence":11}\r\n\r\n');
  assert.equal(second.frames.length, 1);
  assert.deepEqual(second.frames[0], { id: 11, event: 'CHUNK_COMPLETED', data: '{"sequence":11}' });
  assert.equal(second.remaining, '');
});
