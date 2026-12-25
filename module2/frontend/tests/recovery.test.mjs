import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'vite';

function storage() {
  const values = {};
  return Object.assign(Object.create({
    getItem(key) { return Object.hasOwn(values, key) ? values[key] : null; },
    setItem(key, value) { values[key] = String(value); this[key] = String(value); },
    removeItem(key) { delete values[key]; delete this[key]; },
  }), {});
}

globalThis.localStorage = storage();
globalThis.sessionStorage = storage();
globalThis.window = Object.assign(new EventTarget(), {
  location: { search: '?token=untrusted-url-token', pathname: '/' },
});

process.env.VITE_RECOVERY_MODE = 'true';
const server = await createServer({
  configFile: false,
  server: { middlewareMode: true },
  define: { 'import.meta.env.VITE_RECOVERY_MODE': JSON.stringify('true') },
});
after(async () => { await server.close(); });

const { authStorage } = await server.ssrLoadModule('/src/auth.ts');
const { setVerifiedUserId, privateStorageKey } = await server.ssrLoadModule('/src/utils/privateStorage.ts');
const notes = await server.ssrLoadModule('/src/utils/localStorageNotes.ts');

test('recovery token ignores URL and legacy persistent token', () => {
  localStorage.setItem('knote_auth_token', 'legacy-token');
  assert.equal(authStorage.getToken(), null);
  authStorage.setToken('session-only');
  assert.equal(authStorage.getToken(), 'session-only');
  assert.equal(localStorage.getItem('knote_auth_token'), 'legacy-token');
  authStorage.removeToken();
  assert.equal(authStorage.getToken(), null);
  assert.equal(localStorage.getItem('knote_auth_token'), 'legacy-token');
});

test('no private key can be opened before /me supplies a verified user', () => {
  assert.throws(() => privateStorageKey('knowledge-graph-backup'));
});

test('Alice and Bob have separate drafts and node notes; old keys remain untouched', () => {
  localStorage.setItem('knowledge-graph-backup', 'legacy-draft');
  localStorage.setItem('node_notes_temp_new_n1', 'legacy-note');
  setVerifiedUserId('alice');
  localStorage.setItem(privateStorageKey('knowledge-graph-backup'), 'alice-draft');
  notes.setNote('temp_new_n1', 'alice-note');
  setVerifiedUserId('bob');
  assert.equal(localStorage.getItem(privateStorageKey('knowledge-graph-backup')), null);
  assert.equal(notes.getNote('temp_new_n1'), '');
  notes.setNote('temp_new_n1', 'bob-note');
  setVerifiedUserId('alice');
  assert.equal(notes.getNote('temp_new_n1'), 'alice-note');
  assert.equal(localStorage.getItem('knowledge-graph-backup'), 'legacy-draft');
  assert.equal(localStorage.getItem('node_notes_temp_new_n1'), 'legacy-note');
  setVerifiedUserId(null);
});

test('temp_new note IDs migrate to a real graph without claiming other IDs', () => {
  assert.deepEqual(notes.remapGraphNotes('temp_new', 'graph-1', {
    temp_new_n1: 'first', temp_new_n2: 'second', other_n3: 'untouched',
  }), { 'graph-1_n1': 'first', 'graph-1_n2': 'second' });
});

test('successful temp note save sends real graph IDs and removes only current user temp keys', async () => {
  setVerifiedUserId('alice');
  notes.setNote('temp_new_n7', 'alice-new-note');
  let submitted;
  const result = await notes.persistGraphNotes('graph-7', async (graphId, payload) => {
    submitted = { graphId, payload };
  }, 'temp_new', new Set(['n7']));
  assert.equal(result, true);
  assert.deepEqual(submitted, { graphId: 'graph-7', payload: { 'graph-7_n7': 'alice-new-note' } });
  assert.equal(notes.getNote('temp_new_n7'), '');
  assert.equal(notes.getNote('temp_new_n1'), 'alice-note');
  setVerifiedUserId('bob');
  assert.equal(notes.getNote('temp_new_n1'), 'bob-note');
  setVerifiedUserId(null);
});

test('failed note save preserves a retryable graph-scoped copy', async () => {
  setVerifiedUserId('alice');
  notes.setNote('temp_new_n8', 'pending-note');
  const failed = await notes.persistGraphNotes('graph-8', async () => { throw new Error('simulated failure'); }, 'temp_new', new Set(['n8']));
  assert.equal(failed, false);
  assert.equal(notes.getNote('graph-8_n8'), 'pending-note');
  const retried = await notes.persistGraphNotes('graph-8', async () => {});
  assert.equal(retried, true);
  assert.equal(notes.getNote('graph-8_n8'), '');
  setVerifiedUserId(null);
});

test('cleared note remains a pending deletion across node switches and refresh', async () => {
  setVerifiedUserId('alice');
  notes.setNote('graph-9_n1', 'old note');
  notes.setNote('graph-9_n1', '');
  assert.equal(notes.getNote('graph-9_n1'), '');
  assert.equal(notes.hasLocalNoteDraft('graph-9_n1'), true);
  notes.setNotes({ 'graph-9_n1': 'stale server note' });
  assert.equal(notes.getNote('graph-9_n1'), '');
  let payload;
  assert.equal(await notes.persistGraphNotes('graph-9', async (_graphId, submitted) => { payload = submitted; }), true);
  assert.deepEqual(payload, { 'graph-9_n1': '' });
  setVerifiedUserId(null);
});

test('saving after node removal defers its note while syncing active nodes', async () => {
  setVerifiedUserId('alice');
  notes.setNote('graph_removed', '<p>keep for undo</p>');
  notes.setNote('graph_active', '<p>sync now</p>');
  let sent;
  const ok = await notes.persistGraphNotes('graph', async (_graphId, payload) => { sent = payload; },
    undefined, new Set(['active']));
  assert.equal(ok, true);
  assert.deepEqual(sent, { graph_active: '<p>sync now</p>' });
  assert.equal(notes.getNote('graph_removed'), '<p>keep for undo</p>');
  assert.equal(notes.hasLocalNoteDraft('graph_active'), false);
  setVerifiedUserId(null);
});

test('Auth client sends expected login DTO and validates with /me using Bearer', async () => {
  const axios = (await import('axios')).default;
  const previousAdapter = axios.defaults.adapter;
  const visited = [];
  axios.defaults.adapter = async config => {
    visited.push(config);
    if (config.url === '/login') {
      assert.deepEqual(JSON.parse(config.data), { usernameOrEmail: 'synthetic.invalid', password: 'only-in-memory' });
      return { data: { token: 'mock-token', user: { id: 'alice' } }, status: 200, statusText: 'OK', headers: {}, config };
    }
    assert.equal(config.url, '/me');
    assert.equal(config.headers.get('Authorization'), 'Bearer mock-token');
    return { data: { id: 'alice', username: 'Alice', email: 'synthetic.invalid' }, status: 200, statusText: 'OK', headers: {}, config };
  };
  try {
    const auth = await server.ssrLoadModule('/src/services/recoveryAuth.ts');
    const result = await auth.login('synthetic.invalid', 'only-in-memory');
    assert.equal(result.token, 'mock-token');
    assert.equal((await auth.getCurrentUser(result.token)).id, 'alice');
    assert.equal(visited.length, 2);
  } finally {
    axios.defaults.adapter = previousAdapter;
  }
});

test('node detail memory cache clears on account transition', async () => {
  const { nodeDetailCache } = await server.ssrLoadModule('/src/services/nodeDetailCache.ts');
  nodeDetailCache.set('temp_new_n1', 'same', '', { note: 'private' });
  assert.equal(nodeDetailCache.get('temp_new_n1', 'same', '')?.note, 'private');
  nodeDetailCache.clear();
  assert.equal(nodeDetailCache.get('temp_new_n1', 'same', ''), null);
});

test('401 for current token expires session; late 401 for old user does not', async () => {
  const { expireRecoverySessionIfCurrent } = await server.ssrLoadModule('/src/services/api.ts');
  let expirations = 0;
  window.addEventListener('knote:auth-expired', () => { expirations += 1; });
  authStorage.setToken('bob-token');
  expireRecoverySessionIfCurrent('Bearer alice-token');
  assert.equal(authStorage.getToken(), 'bob-token');
  assert.equal(expirations, 0);
  expireRecoverySessionIfCurrent('Bearer bob-token');
  assert.equal(authStorage.getToken(), null);
  assert.equal(expirations, 1);
});
