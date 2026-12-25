import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'vite';

const server = await createServer({ configFile: false, optimizeDeps: { noDiscovery: true, include: [] },
  server: { middlewareMode: true, hmr: false } });
after(async () => server.close());
const { activeDocumentStatus } = await server.ssrLoadModule('/src/v1/documentTypes.ts');

test('document polling reflects real processing states and stops for review or failure', () => {
  for (const status of ['RECEIVED', 'PARSING', 'CHUNKING', 'EXTRACTING', 'NORMALIZING', 'VALIDATING_EVIDENCE'])
    assert.equal(activeDocumentStatus(status), true, status);
  for (const status of ['CANDIDATES_READY', 'FAILED', 'CANCELLED', 'TIMED_OUT'])
    assert.equal(activeDocumentStatus(status), false, status);
});
