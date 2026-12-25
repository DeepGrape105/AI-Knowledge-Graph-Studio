import { getAuthToken } from '../auth';

export async function studioApi<T>(url: string, options: { body?: object; signal?: AbortSignal } = {}): Promise<T> {
  const response = await fetch(url, {
    method: options.body ? 'POST' : 'GET', signal: options.signal,
    headers: { Authorization: `Bearer ${getAuthToken() ?? ''}`, 'Content-Type': 'application/json' },
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  if (!response.ok) {
    const failure = await response.json().catch(() => null);
    throw new Error(typeof failure?.detail === 'string' ? failure.detail : `请求失败（${response.status}）`);
  }
  return response.json();
}
