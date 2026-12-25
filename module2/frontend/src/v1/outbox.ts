import { privateStorageKey } from '../utils/privateStorage';
import type { QueuedCommand } from './commands';
import type { GraphSnapshot } from './types';

const DB_NAME = 'akgs-v1-outbox';
const STORE = 'graph-state';
const VERSION = 1;
export interface OutboxState {
  key: string;
  graphId: string;
  queue: QueuedCommand[];
  confirmed: GraphSnapshot | null;
  updatedAt: number;
}

export const outboxKey = (graphId: string) => privateStorageKey(`v1-outbox-${graphId}`);

function openDatabase(): Promise<IDBDatabase> {
  if (!('indexedDB' in window)) return Promise.reject(new Error('IndexedDB unavailable'));
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, VERSION);
    request.onupgradeneeded = () => {
      const database = request.result;
      if (!database.objectStoreNames.contains(STORE)) database.createObjectStore(STORE, { keyPath: 'key' });
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error ?? new Error('IndexedDB open failed'));
    request.onblocked = () => reject(new Error('IndexedDB upgrade blocked by another tab'));
  });
}

export async function readOutbox(graphId: string): Promise<OutboxState | null> {
  const database = await openDatabase();
  try {
    return await new Promise((resolve, reject) => {
      const request = database.transaction(STORE, 'readonly').objectStore(STORE).get(outboxKey(graphId));
      request.onsuccess = () => resolve((request.result as OutboxState | undefined) ?? null);
      request.onerror = () => reject(request.error ?? new Error('IndexedDB read failed'));
    });
  } finally { database.close(); }
}

/** Resolves only after the transaction commits; callers must not send before this resolves. */
export async function writeOutbox(graphId: string, queue: QueuedCommand[], confirmed: GraphSnapshot | null): Promise<void> {
  const database = await openDatabase();
  try {
    await new Promise<void>((resolve, reject) => {
      const transaction = database.transaction(STORE, 'readwrite');
      transaction.objectStore(STORE).put({ key: outboxKey(graphId), graphId, queue, confirmed,
        updatedAt: Date.now() } satisfies OutboxState);
      transaction.oncomplete = () => resolve();
      transaction.onerror = () => reject(transaction.error ?? new Error('IndexedDB write failed'));
      transaction.onabort = () => reject(transaction.error ?? new Error('IndexedDB transaction aborted'));
    });
  } finally { database.close(); }
}
