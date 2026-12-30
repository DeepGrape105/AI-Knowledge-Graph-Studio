import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'vite';

const server = await createServer({server:{middlewareMode:true,hmr:false},optimizeDeps:{noDiscovery:true}});
after(() => server.close());
const {retryPlan, maxRetries} = await server.ssrLoadModule('/src/v1/answerRetry.ts');
const {StudioError} = await server.ssrLoadModule('/src/v1/studioApi.ts');
const original = {request_id:'one',content:'Explain a concept',message_ids:['quoted']};
test('answer retries respect cooldown and preserve original request identity',()=>{
  const error = new StudioError('quota','ANSWER_RATE_LIMITED',61,true,true);
  const retry = retryPlan(error,original,0,1000);
  assert.equal(retry.due,62000);
  assert.equal(retry.body,original);
  assert.equal(retry.attempt,1);
  assert.equal(retryPlan(error,original,maxRetries,1000),null);
});
test('only approved question retries with bounded delays are scheduled',()=>{
  for (const failure of [
    new StudioError('compound','ANSWER_RATE_LIMITED',60,false),
    new StudioError('planner','PLANNER_RATE_LIMITED',60,true),
    new StudioError('busy','ANSWER_RATE_LIMITED',301,true),
    new StudioError('bad delay','ANSWER_RATE_LIMITED',NaN,true),
    new Error('network')
  ]) assert.equal(retryPlan(failure,original,0,0),null);
});
