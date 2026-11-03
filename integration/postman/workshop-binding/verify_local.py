"""Read-only Postman checks against the running local APS. No stored token."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import urllib.request

BASE='http://127.0.0.1:8001/api/v1'
CHECKS={
 '/aps/process-workshops':[
  "pm.expect(body.workshops).to.include.members(['印刷车间','机械车间','制袋车间','包装车间']);",
  "pm.expect(body.items.find(x=>x.c_process_code==='A1').c_workshop_code).to.equal('印刷车间');",
  "pm.expect(body.items.find(x=>x.c_process_code==='I').c_status).to.equal('pending');"],
 '/aps/resources':[
  "pm.expect(body.workshops).to.include.members(['印刷车间','机械车间','制袋车间','包装车间']);",
  "const sim=body.items.filter(x=>x.j_capability_data?.sourceSystem==='APS_SIM'); pm.expect(sim.length).to.equal(34);",
  "pm.expect(body.items.find(x=>x.c_resource_code==='SIM-EQ-0082').c_workshop_code).to.equal('制袋车间');",
  "pm.expect(body.items.find(x=>x.c_resource_code==='SIM-EQ-J').c_workshop_code).to.equal('机械车间');"],
 '/aps/tooling':[
  "const sim=body.items.filter(x=>x.j_extra_data?.sourceSystem==='APS_SIM'); pm.expect(sim.length).to.equal(68);",
  "pm.expect(body.items.find(x=>x.c_tool_code==='SIM-TOOL-A1-01').c_workshop_code).to.equal('印刷车间');",
  "pm.expect(body.items.find(x=>x.c_tool_code==='SIM-TOOL-A1-01').instance_count).to.equal(1);"],
 '/integration/calendar':[
  "pm.expect(body.items.filter(x=>x.j_exception_data?.simulated===true).length).to.be.at.least(480);",
  "const r=body.items.find(x=>x.c_workshop_code==='印刷车间'&&x.d_calendar_date==='2026-11-07');pm.expect(r.b_working_day).to.equal(false);",
  "pm.expect(body.items.find(x=>x.c_workshop_code==='机械车间'&&x.d_calendar_date==='2026-11-02').j_work_periods).to.deep.equal([{start:'08:00',end:'17:00'}]);"]
}

def run(token):
    fd,name=tempfile.mkstemp(prefix='aps-workshop-postman-',suffix='.json')
    try:
        with os.fdopen(fd,'w') as f:json.dump({'name':'local','values':[{'key':'token','value':token,'enabled':True}]},f)
        results=[]
        for path,checks in CHECKS.items():
            script="const body=pm.response.json();pm.test('HTTP 200',()=>pm.response.to.have.status(200));"+''.join(
                f"pm.test('workshop contract {i+1}',()=>{{{check}}});" for i,check in enumerate(checks))
            r=subprocess.run(['postman','request',BASE+path,'-e',name,'--auth-bearer-token','{{token}}','--script-post-request',script],capture_output=True,text=True,timeout=40)
            results.append({'path':path,'assertions':len(checks)+1,'exit_code':r.returncode})
            if r.returncode:
                # Response bodies can be large; never print auth or raw logs.
                print(json.dumps(results,ensure_ascii=False));raise SystemExit(r.returncode)
        print(json.dumps(results,ensure_ascii=False))
    finally:Path(name).unlink(missing_ok=True)

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--username',default='admin');args=parser.parse_args()
    import getpass
    password=os.environ.get('APS_LOCAL_VERIFY_PASSWORD') or getpass.getpass('Local APS password: ')
    request=urllib.request.Request(BASE+'/auth/login',data=json.dumps({'username':args.username,'password':password}).encode(),headers={'Content-Type':'application/json'})
    run(json.load(urllib.request.urlopen(request))['accessToken'])
