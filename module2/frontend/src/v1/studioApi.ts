import { getAuthToken } from '../auth';

export class StudioError extends Error {
  readonly code?: string;
  readonly seconds: number;
  readonly retryable: boolean;
  readonly minute: boolean;
  constructor(message: string, code?: string, seconds = 0, retryable = false, minute = false) {
    super(message);
    this.code = code;
    this.seconds = seconds;
    this.retryable = retryable;
    this.minute = minute;
  }
}

export async function studioApi<T>(url: string, options: { body?: object; signal?: AbortSignal; answerRetry?:boolean } = {}): Promise<T> {
  const response = await fetch(url, {
    method: options.body ? 'POST' : 'GET', signal: options.signal,
    headers: { Authorization: `Bearer ${getAuthToken() ?? ''}`, 'Content-Type': 'application/json',
      ...(options.answerRetry ? {'X-Studio-Answer-Retry':'1'} : {}) },
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  if (!response.ok) {
    const failure = await response.json().catch(() => null);
    throw new StudioError(typeof failure?.detail === 'string' ? failure.detail : `请求失败（${response.status}）`, failure?.code,
      failure?.retry_after, response.status === 429 && failure?.retryable === true, failure?.minute_limit === true);
  }
  return response.json();
}
