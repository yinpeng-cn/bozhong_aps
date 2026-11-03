// Synthetic APS order-list contract. No production source or database is used.
const http = require('node:http');
const TOTAL = 1773;
http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://localhost');
  const send = (status, body) => {res.writeHead(status, {'Content-Type':'application/json'});res.end(JSON.stringify(body));};
  if (req.method !== 'GET' || url.pathname !== '/api/v1/aps/orders') return send(501, {message:'Endpoint not modeled'});
  if (req.headers.authorization !== 'Bearer offline-pagination-test') return send(401, {message:'Offline fixture token required'});
  const page = Number(url.searchParams.get('page'));
  const pageSize = Number(url.searchParams.get('page_size'));
  if (!Number.isInteger(page) || page < 1 || ![10,20,30,50].includes(pageSize)) return send(422, {message:'Invalid pagination'});
  // Make an older page-5 navigation arrive after page 6 in the concurrency check.
  if (page === 5) await new Promise(resolve=>setTimeout(resolve,80));
  const items = Array.from({length:Math.max(0,Math.min(pageSize,TOTAL-(page-1)*pageSize))},(_,i)=>{
    const index=(page-1)*pageSize+i+1;
    return {c_order_id:'ORDER-'+index,c_order_no:'ORDER-'+index,c_product_id:'P-'+index,c_product_name:'MODEL-'+index,c_customer_id:'C-1',n_order_quantity:1,c_material_ready_status:'UNKNOWN',c_order_status:'pending_schedule',n_plan_sequence:index,b_locked:url.searchParams.get('lock_status')==='locked'};
  });
  send(200, {items,total:TOTAL,overallTotal:TOTAL,unlockedTotal:TOTAL,lockedTotal:0,page,pageSize});
}).listen(process.env.PORT || 4500);
