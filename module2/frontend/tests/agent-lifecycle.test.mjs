import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'vite';

const server = await createServer({ configFile: false, optimizeDeps: { noDiscovery: true, include: [] },
  server: { middlewareMode: true, hmr: false } });
after(async () => server.close());
const { activeAgentStatus } = await server.ssrLoadModule('/src/v1/agentTypes.ts');

test('only genuinely running lifecycle states are polled', () => {
  for (const status of ['CREATED', 'EXPLORING', 'TOOL_RUNNING', 'VALIDATING'])
    assert.equal(activeAgentStatus(status), true, status);
  for (const status of ['WAITING_CLARIFICATION', 'CANDIDATES_READY', 'FAILED', 'CANCELLED', 'TIMED_OUT'])
    assert.equal(activeAgentStatus(status), false, status);
});
