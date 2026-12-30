import { studioApi, StudioError } from './studioApi';

export type WaitingAnswer = {
  body: { content:string; request_id:string };
  attempt:number;
  due:number;
  minute:boolean;
};
export const maxRetries = 3;

export function retryPlan(error:unknown, body:WaitingAnswer['body'], completed:number, now:number):WaitingAnswer|null {
  if (!(error instanceof StudioError) || error.code !== 'ANSWER_RATE_LIMITED' ||
      !error.retryable || completed >= maxRetries || !Number.isFinite(error.seconds) ||
      error.seconds < 1 || error.seconds > 300) return null;
  const delay = Math.max(error.seconds, 2 ** completed);
  return {body, attempt:completed+1, due:now+delay*1000, minute:error.minute};
}

function waitUntil(due:number, signal:AbortSignal, tick:(seconds:number)=>void) {
  return new Promise<void>((resolve,reject)=>{
    let timer:number;
    const cancel=()=>{window.clearTimeout(timer);reject(new DOMException('已取消','AbortError'))};
    const update=()=>{
      const remaining=due-Date.now();
      if (remaining<=0) {
        signal.removeEventListener('abort',cancel);
        resolve();
        return;
      }
      tick(Math.ceil(remaining/1000));
      timer=window.setTimeout(update, Math.min(1000,remaining));
    };
    if (signal.aborted) return cancel();
    signal.addEventListener('abort',cancel,{once:true});
    update();
  });
}

// Retain one immutable envelope across retries. Never replay an upload or a mixed write plan.
export async function sendMessage(url:string, body:WaitingAnswer['body'], signal:AbortSignal,
  update:(pending:WaitingAnswer|null, seconds:number)=>void, resume?:WaitingAnswer) {
  let next = resume;
  let attempt = 0;
  for (;;) {
    if (next) {
      const pending = next;
      await waitUntil(pending.due,signal,s=>update(pending,s));
      attempt = pending.attempt;
      update(null,0);
    }
    signal.throwIfAborted();
    try {
      return await studioApi<{task_id?:string}>(url,{body,answerRetry:attempt>0,signal});
    } catch(error) {
      const plan=retryPlan(error,body,attempt,Date.now());
      if (!plan) throw error;
      next=plan;
    }
  }
}
