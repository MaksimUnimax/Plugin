"""Verify the language regression and branch boundaries without contacting the QA service."""
import csv, json, subprocess
from collections import Counter
from pathlib import Path
p=Path(__file__).resolve().parent
def git(*args):
    return subprocess.check_output(['git',*args],cwd=p, text=True).strip()
def rows(file):
    return [json.loads(row) for row in (p/file).read_text().splitlines()]
installed='95e977e1ca5a1e01ae72c4c071c8ad2e99615d02'
fixed='9f24c828379f165b839930da6872b63b4c42a2bc'
current='49d428f739b6b737cea8de203e2aa4c123da8072'
assert git('rev-parse',current+'^{tree}')=='8014f0a2bbe1ba007fe11fe2610d7436e9a0a3cc'
assert git('rev-parse',current+'^')==fixed
assert set(git('diff','--name-only',fixed,current).splitlines())=={
    'tools/'+k+'.py' for k in ('check_manager_preview','manager_preview','test_manager_core','test_manager_shell')}
assert set(git('diff','--name-only',installed,fixed,'--',':(top)seller_plugin',':(top)sellrum_core',':(top)runtime').splitlines())=={
    'seller_plugin/templates/seller_plugin/'+k+'.html' for k in ('cabinet','cabinet_navigation')}
original=json.loads((p/'../95e977e/public/language.json').read_text())
assert original['candidate']==installed
seen=set()
for name in ['before','fixed','mutation','clean','final']:
    events=original['observations'] if name=='before' else rows(name+'.jsonl')
    run=events[0]['run']
    assert run not in seen and all(e['run']==run for e in events)
    seen.add(run)
    expected_fail=name in ('before','mutation')
    assert events[-1]['status']==('FAIL' if expected_fail else 'PASS')
    tests=[e for e in events if e['step']=='roundtrip']
    expected={(b,l) for b in ['/usr/bin/google-chrome','/usr/bin/opera'] for l in ['ru','kk']}
    assert len(tests)==4 and {(e['browser'],e['lang']) for e in tests}==expected
    assert {(e['browser'],e['lang']) for e in events if e['step']=='catalog' and e['checked']==8}==expected
    for e in tests:
        failed=e['lang']=='kk' and expected_fail
        target='ru' if failed else e['lang']
        assert all(e[k]==target for k in ['article','back','disk','connection'])
        assert e['route']==('/kk/about/' if target=='kk' else '/about/')
        wrong=['route','article','back','disk','connection'] if failed else []
        if failed and name=='before':wrong=['toggle','support']+wrong
        assert e['wrong']==wrong
    print(name,run,events[-1]['status'])
assert json.loads((p/'occupied.json').read_text())['server']=='Error: That port is already in use.'
ui=json.loads((p/'ui.json').read_text())
assert ui['baseline']==fixed and len(ui['observations'])==36 and all(v['status']=='PASS' for v in ui['observations'])
log=(p/'ui.log').read_text().split('server-0.log')
assert '"GET /about/ HTTP/1.1" 200' in log[0] and '"GET /about/ HTTP/1.1" 404' in log[1]
obs=list(csv.DictReader((p/'observations.tsv').open(),delimiter='\t'))
assert all(v['status']=='PASS' for v in obs)
assert Counter(v['run'] for v in obs)=={'shell-free':36,'core-free':58}
trials=rows('preview.jsonl')
assert len(trials)==4 and {(v['suite'],v['occupied']) for v in trials}=={(s,b) for s in ('shell','core') for b in (True,False)}
for v in trials:
    assert v['base']==current and v['result']=='PASS'
    if v['occupied']:
        assert v['connections_to_reserved_port']==0 and 'before binding' in v['startup_failure'] and v['exit_code']==1
    else:
        assert v['exit_code']==0 and v['checks']==(36 if v['suite']=='shell' else 58)
print('UI-P1 36, MGR-P2 58, busy port 2/2. Full release not assessed here.')
