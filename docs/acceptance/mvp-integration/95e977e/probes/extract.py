from pathlib import Path
import sys,json,re,hashlib
root=Path(sys.argv[1])
for nm in ['recovery','recovery_4s','full_qa','race','atomic']:
    text=(root/(nm+'.log')).read_text().splitlines()
    ref,tr,utc,run=text[0].split()
    code=int((root/(nm+'.rc')).read_text())
    assert code==int(nm=='recovery')
    rows=[json.JSONDecoder().raw_decode(i[m.start():])[0] for i in text for m in re.finditer(r'\{"time": "',i)]
    if nm=='recovery_4s':
        assert sum(r['step']=='run_plugin_calculation' for r in rows)==48 and sum(r['step']=='tick' for r in rows)==24
    if nm=='atomic':
        assert sum(r['step']=='rollback' for r in rows)==2 and sum(r['step']=='tick' for r in rows)==8
        assert [r['exit_code'] for r in rows if r['step']=='crash']==[73]
    if nm=='race':
        assert sum(r['step']=='conflict' for r in rows)==sum(r['step']=='committed' for r in rows)==sum(r['step']=='roundtrip' for r in rows)==3
    assert len({r['run'] for r in rows})==1
    assert ([i for i in rows if i['step']!='shutdown'][-1]['step']=='complete' if not code else any(i.get('status')=='limit' for i in rows))
    if nm=='full_qa':
        journal=(root/'full.receipts').read_text()
        ids=[r['receipt'] for r in rows if 'receipt' in r]
        assert len(set(ids))==len(ids)==19 and ids==re.findall('request_id=([a-f0-9]{32})',journal)
    if nm=='recovery':
        assert sum(r.get('status')=='limit' for r in rows)==2
    data=dict(candidate=ref,tree=tr,time=utc,run_id=run,exit_code=code,observations=rows)
    s=json.dumps(data,ensure_ascii=False,indent=2)+'\n'
    assert not re.search(r'(?i)bearer |sessionid|authorization:|download_url|[?&#](ticket|token|key|code)=|@example|client_secret|password',s)
    (root/'public'/(nm+'.json')).write_text(s)
    print(nm,code,len(rows))
