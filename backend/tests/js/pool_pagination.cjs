const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

async function main() {
  const calls = [], notifications = [], events = [], total = 1773;
  const node = () => ({textContent:'', value:'', dataset:{}, classList:{toggle(){}}, querySelectorAll:()=>[]});
  const body = node(), table = {...node(),scrollTop:350,addEventListener(){throw Error('Paging must not bind scroll loading');}};
  const pager = node();
  Object.defineProperty(pager, 'innerHTML', {get(){return this.html||'';},set(value){
    this.html=value;
    this.buttons=[...value.matchAll(/data-page="(\d+)"/g)].map(match=>({...node(),dataset:{page:match[1]}}));
    this.prev=node();this.next=node();this.size=node();this.jump=node();
  }});
  const elements = {'#orders':body,'#poolPager':pager,'#pool .tablebox':table};
  const document = {querySelector:selector=>elements[selector]||(selector==='#poolPageSize'?pager.size:selector==='#poolPageJump'?pager.jump:null),querySelectorAll:()=>[],addEventListener(){}};
  pager.querySelector=selector=>({'.pool-page-prev':pager.prev,'.pool-page-next':pager.next,'#poolPageSize':pager.size,'#poolPageJump':pager.jump}[selector]||null);
  pager.querySelectorAll=selector=>selector==='.pool-page'?pager.buttons:[];
  const store=new Map();
  const window = {
    localStorage:{getItem:key=>store.get(key)||null,removeItem:key=>store.delete(key)},
    sessionStorage:{getItem:()=>null,removeItem(){}},
    location:{hostname:'localhost',port:'8001',protocol:'http:',origin:'http://localhost:8001'},
    addEventListener(){},dispatchEvent:event=>events.push(event),setTimeout(){},
    toast:message=>notifications.push(message),
  };
  const row = index=>({c_order_id:'ORDER-'+index,c_order_no:'ORDER-'+index,c_product_id:'P-'+index,c_product_name:'MODEL-'+index,c_route_process_path:'印刷 → 包装',c_route_process_code_path:'A1 → 0082 → <X & "复检">',c_customer_id:'C-1',n_order_quantity:1,c_material_ready_status:'UNKNOWN',c_order_status:'pending_schedule',n_plan_sequence:index});
  const result = params=>({items:Array.from({length:Math.max(0,Math.min(params.page_size,total-(params.page-1)*params.page_size))},(_,i)=>({...row((params.page-1)*params.page_size+i+1),b_locked:params.lock_status==='locked'})),total,overallTotal:total,unlockedTotal:total,lockedTotal:0});
  const context=vm.createContext({window,document,console,URLSearchParams,CustomEvent:class {constructor(type,options){this.type=type;this.detail=options.detail;}}});
  if (process.argv[2]) {
    window.BZ_API_BASE=process.argv[2];store.set('bz.accessToken','offline-pagination-test');
    context.fetch=async(url,options)=>{calls.push(Object.fromEntries(new URL(url).searchParams));return fetch(url,options);};
    vm.runInContext(fs.readFileSync('js/api-client.js','utf8'),context);
  } else {
    window.BZApi={orders:async params=>{calls.push({...params});return result(params);}};
  }
  const source=fs.readFileSync('js/app.js','utf8');
  const method=name=>source.match(new RegExp('function '+name+'\\([^\\n]+'))[0];
  const pagerSource=source.slice(source.indexOf('function renderPoolPager('),source.indexOf('\nfunction renderOrders('));
  const renderSource=source.slice(source.indexOf('function renderOrders('),source.indexOf('\nfunction renderDevices('));
  const begin=source.indexOf('window.BZPrototypeState={'),end=source.indexOf('\n};',begin)+3;
  vm.runInContext(`
    const $=(selector,root=document)=>root.querySelector(selector),$$=(selector,root=document)=>[...root.querySelectorAll(selector)];
    const orders=[],poolMeta={};let poolSequenceOrder=[],poolPage=1,poolPageSize=20;
    let lockFilter='unlocked';const stageFilter='',poolEditMode=false,poolSort='default';
    const sortPool=rows=>rows,poolStageOf=id=>poolMeta[id]?.locked?'locked':'unlocked',poolStageCounts=()=>({unlocked:orders.filter(o=>!poolMeta[poolKey(o)].locked).length,locked:orders.filter(o=>poolMeta[poolKey(o)].locked).length}),poolSequence=()=>1;
    const materialState=()=> '缺料',poolReadable=value=>value,updatePoolSortUI=()=>{};
    ${method('poolEscape')}${method('poolKey')}${method('poolDisplayNo')}${method('poolProductName')}${method('poolAuditPageButtons')}
    ${pagerSource}${renderSource}${source.slice(begin,end)}
    window.poolTest={orders,page:()=>poolPage,pageSize:()=>poolPageSize,setLockFilter:value=>lockFilter=value};
  `,context);
  vm.runInContext(fs.readFileSync('js/backend-hydration.js','utf8'),context);
  const loader=window.BZPoolLoader;
  const click=async action=>{action();for(let i=0;loader.state.loading&&i<500;i++)await new Promise(resolve=>setTimeout(resolve,5));assert.equal(loader.state.loading,false);};
  const pageCall=(page,size=20)=>{assert.equal(Number(calls.at(-1).page),page);assert.equal(Number(calls.at(-1).page_size),size);};
  const visible=(page,size,count)=>{
    assert.equal(loader.state.page,page);assert.equal(window.poolTest.page(),page);
    assert.equal(window.poolTest.orders.length,count);
    assert.equal(window.poolTest.orders[0]?.[0],'ORDER-'+((page-1)*size+1));
    assert.equal((body.innerHTML.match(/<tr data-order=/g)||[]).length,count);
    if (!process.argv[2]) {
      assert.equal((body.innerHTML.match(/class="pool-route-cell">A1 → 0082 → &lt;X &amp; &quot;复检&quot;&gt;/g)||[]).length,count);
      assert(!body.innerHTML.includes('<X'));assert(!body.innerHTML.includes('class="pool-route-cell">印刷'));
      assert(body.innerHTML.includes('MODEL-'+((page-1)*size+1)+'</td><td class="pool-route-cell">'));
    }
    assert(pager.innerHTML.includes(`当前显示 ${(page-1)*size+1}-${Math.min(page*size,total)} / ${total} 条`));
  };
  await loader.reset();pageCall(1);visible(1,20,20);
  let count=calls.length;
  await loader.goToPage(89);assert.equal(calls.length,count+1);pageCall(89);visible(89,20,13);assert.equal(table.scrollTop,0);
  // Actual pager buttons, previous/next and jump input call the same direct navigation.
  count=calls.length;await click(()=>pager.prev.onclick());assert.equal(calls.length,count+1);pageCall(88);visible(88,20,20);
  await click(()=>pager.next.onclick());pageCall(89);visible(89,20,13);
  pager.jump.value='5';await click(()=>pager.jump.onkeydown({key:'Enter'}));pageCall(5);visible(5,20,20);
  const sixth=pager.buttons.find(button=>button.dataset.page==='6');await click(()=>sixth.onclick());pageCall(6);visible(6,20,20);
  // Going backwards still works after a response on the last page (hasMore=false).
  await loader.goToPage(89);await loader.goToPage(5);visible(5,20,20);
  pager.size.value='50';await click(()=>pager.size.onchange());pageCall(1,50);visible(1,50,50);
  await loader.goToPage(999);pageCall(36,50);visible(36,50,23);
  await loader.setSearch('MODEL');pageCall(1,50);assert.equal(calls.at(-1).search,'MODEL');
  window.poolTest.setLockFilter('locked');await loader.setLockStatus('locked');assert.equal(calls.at(-1).lock_status,'locked');assert.equal(calls.at(-1).search,'MODEL');
  await Promise.all([loader.goToPage(5),loader.goToPage(6)]);visible(6,50,50);
  // Two in-flight navigations: a late response or failure must never restore the older page.
  const original=window.BZApi.orders,pending=[];
  window.BZApi.orders=params=>new Promise((resolve,reject)=>pending.push({params,resolve,reject}));
  const older=loader.goToPage(5),latest=loader.goToPage(6);
  pending[1].resolve(result(pending[1].params));await latest;
  pending[0].resolve(result(pending[0].params));await older;
  assert.equal(loader.state.page,6);assert.equal(window.poolTest.orders[0][0],'ORDER-251');assert.equal(loader.state.loading,false);
  const failure=loader.goToPage(7);pending[2].reject(Error('offline failure'));await failure;
  assert.equal(loader.state.page,6);assert.equal(window.poolTest.orders[0][0],'ORDER-251');assert.equal(notifications.at(-1),'offline failure');
  const stale=loader.goToPage(8),newest=loader.goToPage(9);
  pending[4].resolve(result(pending[4].params));await newest;pending[3].reject(Error('obsolete failure'));await stale;
  assert.equal(loader.state.page,9);assert.equal(notifications.at(-1),'offline failure');
  window.BZApi.orders=original;
  // Bridge login must not fetch all pages and replace the paginated snapshot.
  let loginListeners=0;
  window.addEventListener=type=>{if(type==='bz:login-success')loginListeners++;};
  vm.runInContext(fs.readFileSync('js/backend-bridge.js','utf8'),context);
  assert.equal(loginListeners,0);
  window.poolTest.setLockFilter('');
  window.BZPrototypeState.hydrateOrders([
    {...row(1),c_route_process_path:null,c_route_process_code_path:null,c_route_id:'R'},
    {...row(2),c_route_process_path:null,c_route_process_code_path:null},
  ]);
  assert(body.innerHTML.includes('class="pool-route-cell">待补充工序编号</td>'));
  assert(body.innerHTML.includes('class="pool-route-cell">未维护路线</td>'));
  console.log(JSON.stringify({pagination:'passed',http:!!process.argv[2],requests:calls.length,lateResponses:'ignored',range:'verified'}));
}
main().catch(error=>{console.error(error);process.exitCode=1;});
