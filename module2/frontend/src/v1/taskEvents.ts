import { getAuthToken } from '../auth';

export type TaskConnection = 'connecting' | 'connected' | 'reconnecting' | 'unavailable';
export interface TaskEvent { runId: string; sequence: number; attempt: number; type: string;
  phase: string; createdAt: string; payload: Record<string, unknown> }
export interface TaskSnapshot { runId: string; workflow: 'EXPLORATION' | 'DOCUMENT'; status: string;
  phase: string; attempt: number; changeSetId: string | null; errorCode: string | null;
  cursor: number; queuedMillis: number; executionMillis: number | null; recovery: string | null }

interface Frame { id?: number; event?: string; data?: string }
export function parseTaskFrames(buffer: string): { frames: Frame[]; remaining: string } {
  const normalized = buffer.replace(/\r\n/g, '\n');
  const parts = normalized.split('\n\n');
  const remaining = parts.pop() ?? '';
  const frames = parts.map(part => {
    const frame: Frame = {};
    const data: string[] = [];
    for (const line of part.split('\n')) {
      if (line.startsWith('id:')) frame.id = Number(line.slice(3).trim());
      if (line.startsWith('event:')) frame.event = line.slice(6).trim();
      if (line.startsWith('data:')) data.push(line.slice(5).trimStart());
    }
    if (data.length) frame.data = data.join('\n');
    return frame;
  });
  return { frames, remaining };
}

/** Authenticated fetch stream supports Bearer tokens and a durable Last-Event-ID cursor. */
export function watchTask(graphId: string, runId: string, onSignal: (event: TaskEvent | TaskSnapshot) => void,
  onConnection: (status: TaskConnection) => void): () => void {
  const base = import.meta.env.VITE_API_URL ?? '/api/graph';
  const controller = new AbortController();
  let cursor = 0;
  let stopped = false;
  let retries = 0;
  const run = async () => {
    onConnection(retries ? 'reconnecting' : 'connecting');
    while (!stopped) {
      try {
        const token = getAuthToken();
        if (!token) throw new Error('No authenticated session');
        const response = await fetch(`${base}/v1/${encodeURIComponent(graphId)}/tasks/${encodeURIComponent(runId)}/events`, {
          headers: { Accept: 'text/event-stream', Authorization: `Bearer ${token}`, 'Last-Event-ID': String(cursor) },
          signal: controller.signal,
        });
        if (response.status === 401 || response.status === 403 || response.status === 404) {
          onConnection('unavailable'); return;
        }
        if (!response.ok || !response.body) throw new Error(`Task events unavailable: ${response.status}`);
        onConnection('connected'); retries = 0;
        const reader = response.body.getReader();
        const decoder = new TextDecoder(); let buffer = '';
        while (!stopped) {
          const result = await reader.read();
          if (result.done) break;
          buffer += decoder.decode(result.value, { stream: true });
          if (buffer.length > 256_000) throw new Error('Task event frame exceeded limit');
          const parsed = parseTaskFrames(buffer); buffer = parsed.remaining;
          for (const frame of parsed.frames) {
            if (!frame.data) continue;
            if (frame.event === 'SNAPSHOT') {
              const snapshot = JSON.parse(frame.data) as TaskSnapshot;
              if (snapshot.recovery) cursor = snapshot.cursor;
              onSignal(snapshot);
            } else if (frame.id !== undefined && Number.isSafeInteger(frame.id) && frame.id > cursor) {
              cursor = frame.id;
              onSignal(JSON.parse(frame.data) as TaskEvent);
            }
          }
        }
      } catch { if (stopped || controller.signal.aborted) return; }
      if (stopped) return;
      onConnection('reconnecting');
      const delay = Math.min(10_000, 500 * 2 ** Math.min(5, retries++));
      await new Promise(resolve => window.setTimeout(resolve, delay));
    }
  };
  void run();
  return () => { stopped = true; controller.abort(); };
}
