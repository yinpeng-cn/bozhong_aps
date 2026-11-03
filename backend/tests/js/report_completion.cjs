// Execute the actual UI functions; no application login or business-data writes.
const fs=require('node:fs');
const vm=require('node:vm');
const assert=require('node:assert/strict');
const source=fs.readFileSync('js/result-v19.js','utf8');
const functionSource=name=>source.match(new RegExp('function '+name+'\\([^\\n]+'))[0];
const context=vm.createContext({});
vm.runInContext(`${functionSource('status')}\n${functionSource('rolling')}\n${functionSource('pruneActualSelection')}`,context);
for(const [actual,expectedStatus,expectedRemaining] of [
  [null,'未报工',0],[699,'未完成',301],[699.999999,'未完成',300.000001],
  [700,'按计划完成',0],[701,'按计划完成',0],[1000,'按计划完成',0],
]){
  context.row={plan:1000,actual};
  assert.equal(vm.runInContext('status(row)',context),expectedStatus);
  assert(Math.abs(vm.runInContext('rolling(row)',context)-expectedRemaining)<1e-9);
}
context.row={plan:200,actual:null};
assert.equal(vm.runInContext('status(row)',context),'未报工');
context.row={plan:1000,actual:100,completed:true};
assert.equal(vm.runInContext('rolling(row)',context),0);
context.actualTasks=[{id:'DONE',plan:1000,actual:700},{id:'OPEN',plan:1000,actual:699},
  {id:'PAUSED',plan:1000,actual:699,paused:true},{id:'WAIT',plan:1000,actual:null}];
context.selected=new Set(['DONE','OPEN','PAUSED','WAIT','OLD']);
vm.runInContext('pruneActualSelection()',context);
assert.deepEqual([...context.selected],['OPEN']);

// Also exercise the fallback renderer used before the result module hydrates.
const fallback=fs.readFileSync('js/backend-hydration.js','utf8');
const begin=fallback.indexOf('function renderTasks(');
const end=fallback.indexOf('\n  let auditItems',begin);
const actual={innerHTML:''};
const fallbackContext=vm.createContext({document:{querySelector:selector=>selector==='#actualRows'?actual:null},
  esc:String,fmt:String});
vm.runInContext(fallback.slice(begin,end),fallbackContext);
for(const [actualQuantity,hasReport,expected] of [[0,false,'待报工'],[699,true,'未完成'],[700,true,'按计划完成']]){
  fallbackContext.tasks=[{c_task_id:'T',n_plan_quantity:1000}];
  fallbackContext.items=[{c_task_id:'T',n_plan_quantity:1000,actual_quantity:actualQuantity,has_report:hasReport}];
  vm.runInContext('renderTasks(tasks,null,items)',fallbackContext);
  assert(actual.innerHTML.includes(`<td>${expected}</td>`));
  if(expected!=='未完成')assert(actual.innerHTML.includes('disabled'));
}
console.log('Report completion UI boundaries and fallback renderer passed');
