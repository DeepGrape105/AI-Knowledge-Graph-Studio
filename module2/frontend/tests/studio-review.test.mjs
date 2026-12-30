import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'vite';
const server = await createServer({ server: { middlewareMode: true, hmr: false }, optimizeDeps: { noDiscovery: true } });
after(() => server.close());
const { reviewSubmission } = await server.ssrLoadModule('/src/v1/studioReviewState.ts');
const ops = [
  {id:'a',kind:'CREATE_CONCEPT'}, {id:'b',kind:'BIND_CONCEPT'},
  {id:'r',kind:'CREATE_RELATION',source:'a',target:'b'},
  {id:'s',kind:'CREATE_ASSERTION',participants:[{concept_operation:'b'}]}
];
test('partial review never promotes unchecked dependencies', () => {
  const result = reviewSubmission(ops,{a:'APPROVED',r:'APPROVED',s:'APPROVED'});
  assert.deepEqual(result.decisions,{a:'APPROVED',b:'REJECTED',r:'REJECTED',s:'REJECTED'});
  assert.equal(result.blocked.size,2);
  assert.equal(result.count,1);
});
test('off-page decisions, explicit rejection and empty selections', () => {
  const rows = Array.from({length:60},(_,i)=>({id:String(i),kind:'CREATE_CONCEPT'}));
  const result = reviewSubmission(rows,{'26':'APPROVED','59':'APPROVED'});
  assert.equal(result.count,2);
  assert.equal(Object.keys(result.decisions).length,60);
  assert.equal(reviewSubmission(rows,{}).rejectAll,false);
  assert.equal(reviewSubmission(rows,Object.fromEntries(rows.map(op=>[op.id,'REJECTED']))).rejectAll,true);
});
test('blocked restore dependencies propagate without blocking independent items',()=>{
  const rows = [{id:'x',depends_on:['y']},{id:'y',depends_on:['z']},{id:'z',blockers:['conflict']},{id:'w'}];
  const result = reviewSubmission(rows.map(op=>({...op,kind:'RESTORE_CONCEPT'})),{x:'APPROVED',y:'APPROVED',z:'APPROVED',w:'APPROVED'});
  assert.equal(result.count,1);
  assert.equal(result.blocked.size,3);
});
