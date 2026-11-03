// Local contract fixture: only the process page's read paths are modeled.
const http=require('http');
const route={c_route_id:'123',c_route_code:'BOM-1',c_route_version:'1',c_product_id:'P-1',c_route_status:'active',j_route_data:{bomUseCode:'99',bomUseName:'通用',bomGroupName:'礼品袋',products:['P-1'],processes:[{processCode:'A1',processName:'印刷4色对开',sequenceNo:1,standardDuration:0},{processCode:'0082',processName:'制袋',sequenceNo:2,standardDuration:0}]}};
const empty={c_route_id:'456',c_route_code:'BOM-2',c_route_version:'1',c_product_id:'P-2',c_route_status:'active',j_route_data:{bomUseName:'通用',bomGroupName:'笔记本',processes:[]}};
const orders=[{c_order_id:'o1',c_order_no:'MO-1',c_order_display_no:'MO-1',c_product_id:'P-1',c_product_name:'TXKRM0687S-1',c_product_display_name:'TXKRM0687S-1',c_route_id:'123',c_route_code:'BOM-1'}, {c_order_id:'o2',c_order_no:'MO-2',c_order_display_no:'MO-2',c_product_id:'P-2',c_product_name:'DIW-62',c_product_display_name:'DIW-62',c_route_id:'456',c_route_code:'BOM-2'}];
http.createServer((req,res)=>{
 res.setHeader('Access-Control-Allow-Origin','*');res.setHeader('Access-Control-Allow-Headers','Content-Type,Authorization');res.setHeader('Access-Control-Allow-Methods','GET,OPTIONS');
 const send=(status,body)=>{res.writeHead(status,{'Content-Type':'application/json'});res.end(JSON.stringify(body));};
 if(req.method==='OPTIONS')return send(204,{});
 if(req.method!=='GET')return send(501,{message:'Unmodeled method'});
 const url=new URL(req.url,'http://localhost');
 if(url.pathname==='/api/v1/aps/routes'&&url.searchParams.get('pool_only')==='true')return send(200,{items:[route,empty],orders,scope:'plan_pool',unmatchedOrderCount:0});
 if(['/api/v1/aps/resources','/api/v1/aps/tooling'].includes(url.pathname))return send(200,{items:[]});
 return send(501,{message:'Unmodeled endpoint: '+req.url});
}).listen(process.env.PORT||4500);
