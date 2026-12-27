import { getAuthToken } from '../auth';

export class StudioError extends Error {
  readonly code?: string;
  constructor(message: string, code?: string) {
    super(message);
    this.code = code;
  }
}

export async function studioApi<T>(url: string, options: { body?: object; signal?: AbortSignal } = {}): Promise<T> {
  const response = await fetch(url, {
    method: options.body ? 'POST' : 'GET', signal: options.signal,
    headers: { Authorization: `Bearer ${getAuthToken() ?? ''}`, 'Content-Type': 'application/json' },
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  if (!response.ok) {
    const failure = await response.json().catch(() => null);
    throw new StudioError(typeof failure?.detail === 'string' ? failure.detail : `请求失败（${response.status}）`, failure?.code);
  }
  return response.json();
}
