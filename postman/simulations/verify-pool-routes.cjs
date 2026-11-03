// Run against the local simulation; never contacts the production API.
const fs=require('fs'),http=require('http'),path=require('path'),assert=require('assert');
const {chromium}=require('playwright');
const root=path.resolve(__dirname,'../..');
const base=process.argv[2];
if(!base||!/^http:\/\/(127\.0\.0\.1|localhost):\d+\/aps\/api\/v1$/.test(base))throw Error('Expected local simulation API base');
const html=fs.readFileSync(path.join(root,'index.html'),'utf8');
const section=html.slice(html.indexOf('<section class="page" id="process">'),html.indexOf('<section class="page" id="device">'));
const files=new Set(['/css/style.css','/css/process-tooling-v1983.css','/js/api-client.js','/js/process-tooling-v1983.js']);
const server=http.createServer((req,res)=>{
 if(req.url==='/'){
  res.setHeader('Content-Type','text/html; charset=utf-8');
  return res.end('<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/css/style.css"><link rel="stylesheet" href="/css/process-tooling-v1983.css"><style>body{display:block;padding:16px}.page{display:flex!important;flex-direction:column;position:static!important;height:calc(100vh - 32px);width:100%}</style><div id="crumb"></div>'+section+'<script src="/js/api-client.js"></script><script src="/js/process-tooling-v1983.js"></script>');
 }
 if(!files.has(req.url)){res.writeHead(404);return res.end();}
 res.setHeader('Content-Type',req.url.endsWith('.js')?'text/javascript':'text/css');
 res.end(fs.readFileSync(path.join(root,req.url)));
});
(async()=>{
 await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
 const browser=await chromium.launch({headless:true,channel:'chrome'});
 try{
  const page=await browser.newPage({viewport:{width:1440,height:880}});
  const errors=[],requests=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.on('request',req=>{if(req.url().startsWith(base))requests.push(req.url());});
  await page.addInitScript(api=>{window.BZ_API_BASE=api;localStorage.setItem('bz.accessToken','offline-fixture');},base);
  await page.goto('http://127.0.0.1:'+server.address().port);
  await page.waitForFunction(()=>window.BZProcessModel?.routes.length===2);
  await page.waitForSelector('#processRouteRows .process-flow-code');
  assert.equal(await page.locator('#processRouteRows > tr').count(),2);
  assert.equal(await page.locator('.process-route-products .process-source-chip').first().innerText(),'TXKRM0687S-1');
  assert.equal(await page.locator('#processRouteRows .process-flow-code').nth(1).innerText(),'0082');
  assert.equal(await page.locator('#processRouteRows > tr').nth(1).locator('.tag.warn').first().innerText(),'待补充工序');
  const positions=await page.locator('.process-flow-step').first().evaluate(el=>({name:el.querySelector('.process-flow-name').getBoundingClientRect().bottom,code:el.querySelector('small').getBoundingClientRect().top}));
  assert(positions.code>=positions.name);
  await page.locator('#processRouteSearch').fill('P-1');
  assert.equal(await page.locator('#processRouteRows > tr').count(),1);
  await page.locator('#processRouteSearch').fill('');
  assert.equal(await page.locator('#processRouteRows > tr').count(),2);
  await page.screenshot({path:'/tmp/aps-pool-route-list-20261102.png'});
  await page.locator('.process-open-route').first().click();
  await page.waitForSelector('#processModelWorkbench.show');
  assert.equal(await page.locator('#processRouteFlow .process-flow-code').nth(1).innerText(),'0082');
  await page.screenshot({path:'/tmp/aps-pool-route-detail-20261102.png'});
  assert.equal(await page.evaluate(()=>window.BZProcessModel.routes[0].productId),'P-1');
  assert.equal(await page.evaluate(()=>window.BZProcessModel.routes[0].products[0]),'TXKRM0687S-1');
  assert(requests.some(url=>url.endsWith('/aps/routes?pool_only=true')));
  assert(!requests.some(url=>url.includes('/aps/orders')));
  assert.deepEqual(errors,[]);
  console.log(JSON.stringify({result:'passed',routeCount:2,requests:requests.map(url=>new URL(url).pathname+new URL(url).search),browserErrors:errors,screenshots:['/tmp/aps-pool-route-list-20261102.png','/tmp/aps-pool-route-detail-20261102.png']}));
 }finally{await browser.close();await new Promise(resolve=>server.close(resolve));}
})().catch(e=>{console.error(e);server.close();process.exitCode=1;});
