"""Read-only Postman assertions for a known order's actual process-code path."""
import argparse
import getpass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import urllib.parse
import urllib.request

BASE='http://127.0.0.1:8001/api/v1'


def run(token, order_id, expected_path):
    cli=shutil.which('postman') or str(Path.home()/'.local/bin/postman')
    query=urllib.parse.urlencode({'search':order_id,'page':1,'page_size':100,'include_readiness':'false'})
    script="""
pm.test('HTTP 200',()=>pm.response.to.have.status(200));
const data=pm.response.json();
const rows=data.items.filter(x=>x.c_order_id===ORDER_ID);
pm.test('exact order exists once',()=>pm.expect(rows.length).to.eql(1));
pm.test('actual ordered process-code path',()=>pm.expect(rows[0].c_route_process_code_path).to.eql(EXPECTED_PATH));
pm.test('path contract is nullable text',()=>pm.expect(data.items.every(x=>x.c_route_process_code_path===null||typeof x.c_route_process_code_path==='string')).to.eql(true));
pm.test('internal route snapshot omitted',()=>pm.expect(data.items.every(x=>!Object.hasOwn(x,'_route_structure'))).to.eql(true));
pm.test('pagination contract retained',()=>{pm.expect(data.page).to.eql(1);pm.expect(data.pageSize).to.eql(100);pm.expect(data.total).to.be.at.least(rows.length);});
""".replace('ORDER_ID',json.dumps(order_id)).replace('EXPECTED_PATH',json.dumps(expected_path,ensure_ascii=False))
    with tempfile.TemporaryDirectory(prefix='aps-pool-route-') as directory:
        env=Path(directory)/'environment.json'
        env.write_text(json.dumps({'name':'local','values':[{'key':'token','value':token,'enabled':True}]}))
        env.chmod(0o600)
        result=subprocess.run([cli,'request','GET',BASE+'/aps/orders?'+query,
            '-e',str(env),'--auth-bearer-token','{{token}}','--script-post-request',script],
            capture_output=True,text=True,timeout=40)
        passed=result.returncode==0 and bool(re.search(r'tests[^\n]*6 passed',result.stdout)) and 'failed' not in result.stdout
        if not passed:
            raise RuntimeError(f'Postman route-path assertions failed (exit {result.returncode}); request headers suppressed')
        return {'target':'local APS','orderId':order_id,'assertions':6,'passed':True,'exitCode':result.returncode}


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--username',default='admin')
    parser.add_argument('--order-id',required=True)
    expected=parser.add_mutually_exclusive_group(required=True)
    expected.add_argument('--expected-path')
    expected.add_argument('--expect-missing-steps',action='store_true')
    args=parser.parse_args()
    password=os.environ.get('APS_LOCAL_VERIFY_PASSWORD') or getpass.getpass('Local APS password: ')
    request=urllib.request.Request(BASE+'/auth/login',data=json.dumps({'username':args.username,'password':password}).encode(),headers={'Content-Type':'application/json'})
    token=json.load(urllib.request.urlopen(request))['accessToken']
    print(json.dumps(run(token,args.order_id,args.expected_path),ensure_ascii=False))
