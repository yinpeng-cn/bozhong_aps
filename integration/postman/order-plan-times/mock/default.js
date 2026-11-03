const http = require('http');
const send=(res,code,value)=>{res.writeHead(code,{'Content-Type':'application/json'});res.end(JSON.stringify(value));};
http.createServer(async(req,res)=>{
  try {
    let raw=''; for await (const chunk of req) raw+=chunk;
    const body=raw?JSON.parse(raw):{};
    if(req.method!=='POST') return send(res,501,{error:'unmodeled method'});
    if(req.url.endsWith('UserService.ValidateLoginInfo.common.kdsvc')) return send(res,200,{LoginResultType:1,Context:{UserToken:'offline-token'}});
    if(req.url.endsWith('UserService.BuildSessionWithHtml5.common.kdsvc')) return send(res,200,{KDSVCSessionId:'offline-session'});
    if(req.url.endsWith('DynamicFormService.ExecuteBillQuery.common.kdsvc')) {
      if(req.headers['kdservice-sessionid']!=='offline-session') return send(res,400,{error:'missing K3 session'});
      const query=JSON.parse(body.ap0);
      if(query.FormId!=='PRD_MO') return send(res,200,[]);
      if(JSON.stringify(query.FieldKeys.split(',').slice(-3))!==JSON.stringify(['FStatus','FBillType.FNumber','FBillType.FName'])||query.FilterString!=="FBillType.FNumber IN ('SCDD03_SYS','SCDD031_SYS') AND FStatus NOT IN ('5','6','7') AND FQty >= 500") return send(res,400,{error:'wrong business status query contract'});
      const rows=Array.from({length:7},(_,index)=>{const i=index+1;return [i,'MO-'+i,'2026-11-02','C','501000006873'+i,'TXKRM0687S-'+i,1000,'2026-10-31T00:00:00',i%2?'2026-11-25T16:05:13':'2027-01-10T17:30:00',null,'C-1','客户','','18*23*10',String(i),i%2?'SCDD03_SYS':'SCDD031_SYS',i%2?'直接入库-半成品普通生产':'直接入库-包装普通生产'];});
      rows.push([99,'MO-OTHER','2026-11-02','C','P-OTHER','其他型号',10,'2026-10-31T00:00:00','2026-11-25T16:05:13',null,'C-1','客户','','18*23*10','4','OTHER','其他生产类型']);
      for(const [i,qty] of [[10,499],[11,499.9],[12,500],[13,501]]) rows.push([i,'MO-'+i,'2026-11-02','C','P-'+i,'型号-'+i,qty,'2026-10-31T00:00:00','2027-01-10T17:30:00',null,'C-1','客户','','18*23*10','4','SCDD03_SYS','直接入库-半成品普通生产']);
      return send(res,200,rows.filter(row=>['SCDD03_SYS','SCDD031_SYS'].includes(row[15])&&!['5','6','7'].includes(row[14])&&Number(row[6])>=500).slice(0,query.Limit));
    }
    return send(res,501,{error:'unmodeled endpoint'});
  } catch(error) {return send(res,500,{error:String(error)});}
}).listen(process.env.PORT||4500);
