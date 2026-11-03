"""Check live validation without mutating a real order; positive tests use a private schema."""
import argparse
import getpass
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import tempfile
import urllib.request

BASE='http://127.0.0.1:8001/api/v1'


def run(token):
    cli=shutil.which('postman') or str(Path.home()/'.local/bin/postman')
    results=[]
    with tempfile.TemporaryDirectory(prefix='aps-material-arrival-') as directory:
        env=Path(directory)/'environment.json'
        env.write_text(json.dumps({'name':'local','values':[{'key':'token','value':token,'enabled':True}]}));env.chmod(0o600)
        for arrival,code in [(None,'MATERIAL_EXPECTED_ARRIVAL_REQUIRED'),('2026-11-03T10:30','MATERIAL_EXPECTED_ARRIVAL_INVALID')]:
            body=Path(directory)/'body.json'
            body.write_text(json.dumps({'enabled':True,'reason':'validation only','expectedArrivalTime':arrival}));body.chmod(0o600)
            script="pm.test('HTTP 422',()=>pm.response.to.have.status(422));pm.test('arrival error code',()=>pm.expect(pm.response.json().detail.code).to.eql("+json.dumps(code)+"));"
            r=subprocess.run([cli,'request','POST',BASE+'/aps/orders/__ARRIVAL_VALIDATION_ONLY__/material-exception','--body',body.read_text(),'-H','Content-Type:application/json','-e',str(env),'--auth-bearer-token','{{token}}','--script-post-request',script],capture_output=True,text=True,timeout=40)
            passed=bool(re.search(r'tests[^\n]*2 passed',r.stdout)) and 'failed' not in r.stdout and '422 Unprocessable Entity' in r.stdout
            results.append({'case':code,'assertions':2,'exitCode':r.returncode,'expectedHttpStatus':422,'passed':passed})
            # This CLI returns 1 for an expected HTTP 422 even when both
            # assertions pass. Inspect the assertions and expected status.
            if r.returncode not in (0,1) or not passed:
                # Report no request headers or environment contents.
                raise RuntimeError(f'{code}: Postman returned {r.returncode}')
    return results


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--username',default='admin');args=parser.parse_args()
    password=os.environ.get('APS_LOCAL_VERIFY_PASSWORD') or getpass.getpass('Local APS password: ')
    request=urllib.request.Request(BASE+'/auth/login',data=json.dumps({'username':args.username,'password':password}).encode(),headers={'Content-Type':'application/json'})
    result=run(json.load(urllib.request.urlopen(request))['accessToken'])
    print(json.dumps(result))
