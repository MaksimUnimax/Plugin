"""Collect an allowlist of public observations from the isolated Easyscript run."""
import json,re,sys,hashlib,subprocess
from pathlib import Path
src=Path(sys.argv[1]).resolve()
out=Path(sys.argv[2]).resolve()
out.mkdir(parents=True,exist_ok=True)
sha=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
tree=subprocess.check_output(['git','rev-parse','HEAD^{tree}'],text=True).strip()
relevant=('catalog ','MCP schema check ','MCP store permissions ','receipt verified ','AUTH-02 ','CHECK ','REFRESH ','verified QA imports ','public DCR ','preserved identity ','duplicate or replaced ','key authority ','other owner','existing cabinet ','wire ','files ','scripts ','token 200','RETURN ','REFUSED ','SESSION_CLOSED ','WORKERS_STOPPED ','after revocation ','schedule created ','revoked test connection ','BATCH ','READY','request_id=','run=')
index={}
for name in 'wire parity cutover discovery disk quota shell core binary oauth versions load more cycle verify revoke mutation control'.split():
    f=src/(name+'.log')
    code=int((src/(name+'.rc')).read_text())
    assert code==0,(name,code)
    lines=f.read_text().splitlines()
    ref,tr,utc,run=lines[0].split()
    assert ref==sha and tr==tree
    evidence=[]
    for line in lines[1:]:
        if line.startswith('{'):
            event=json.loads(line)
            if 'step' in event:
                evidence.append(event)
        elif name in ('cutover','quota','control','mutation','more','verify'):
            evidence.append(line)
        elif name in ('shell','core'):
            if line.endswith(' PASS'): evidence.append(line)
        elif line.startswith(relevant):
            if line.startswith('RETURN read_workspace_file '):
                prefix,payload=line.split(' {',1)
                item=json.loads('{'+payload)
                assert hashlib.sha256(item.pop('content').encode()).hexdigest()==item['file.sha256']
                line=prefix+' '+json.dumps(item)
            evidence.append(line)
    assert evidence,name
    index[name]=dict(candidate=sha,tree=tree,time=utc,run_id=run,exit_code=code,observations=evidence)
    if name in ('shell','core'):
        report=json.loads((src/name/'receipt.json').read_text())
        assert report['baseline']==sha
        assert len(evidence)==len(report['observations'])
        index[name]['images']={f.name:hashlib.sha256(f.read_bytes()).hexdigest() for f in (src/name).glob('*.png')}
for name,selected in [('parity_before','run-1d0fb9c7/both_before.log'),('wire_before','run-0a527a42/probe_wire.log')]:
    log=src.parent/selected
    assert int(log.with_suffix('.rc').read_text())==1
    lines=log.read_text().splitlines()
    ref,tr,utc,run=lines[0].split()
    part=[json.loads(line) for line in lines[1:] if line.startswith('{') and json.loads(line).get('step') in ('form','one-shot','wire','contract','preview_user_tool')]
    index[name]=dict(candidate=ref,tree=tr,time=utc,run_id=run,exit_code=1,observations=part)
for key,data in index.items():
    text=json.dumps(data,ensure_ascii=False,indent=2)+'\n'
    assert not re.search(r'(?i)bearer |sessionid|authorization:|download_url|[?&#](ticket|token|key|code)=|@example|client_secret|password|/opt/|/root/',text),key
    (out/(key+'.json')).write_text(text)
print('EVIDENCE',len(index),sha)

