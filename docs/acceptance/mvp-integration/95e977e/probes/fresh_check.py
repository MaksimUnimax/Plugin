"""Verify the document across clients and retain unmatched server receipts."""
import json
from pathlib import Path
from datetime import datetime
import hashlib,sys
here=Path(__file__).resolve().parents[1]
def read(name):
    record=json.loads((here/'public'/f'{name}.json').read_text())
    assert record['candidate']=='95e977e1ca5a1e01ae72c4c071c8ad2e99615d02'
    return record['observations']
def trace(lines, expected, unmatched):
    rows=[r.split() for r in lines]
    assert all(len(r)==4 and r[3]=='ok' for r in rows)
    times=[datetime.fromisoformat(r[0]) for r in rows]
    assert times==sorted(times) and all(t.utcoffset().total_seconds()==0 for t in times)
    assert len(set(r[1] for r in rows))==len(rows)
    assert [r[1] for r in rows if r[1] not in expected]==unmatched
    assert [r[1] for r in rows if r[1] in expected]==expected
    return [r[2] for r in rows]
obs=read('fresh')
x=obs['chat']
original=read('office')['downloads'][x['name']]
for key in ('id','size','revision','sha256'):
    assert x[key]==original[key]
assert x['copy']=='current' and x['sha256']==original['verified_sha256']
assert x['commands']==['search_workspace_files','download_workspace_file']
assert trace(obs['journal'],x['receipts'],obs['unattributed'])==['list','download','download']
assert obs['unattributed']==['430383909151451098fbc5cc579d3f4a']
job=read('cloud')['steps']['auditHistory']['result']
run,=job['runs']
out=read('cloud')['steps']['auditTask']['result']['last_run_result']
assert x['rows']==[['Показатель','Значение'],['Сборка','95e977e'],['Версия',str(run['version'])],
                   ['Запуск',str(out['sequence'])],['Размер в байтах',str(out['bytes'])],
                   ['Плановое время UTC',run['planned_at']],['Статус',run['status']],['Идентификатор запуска',run['run_id']]]
assert x['sheets']==['CLOUD-04'] and x['range']=='A1:B8'
if len(sys.argv)>1:
    import openpyxl
    for folder in sys.argv[1:]:
        p=Path(folder)/x['name']
        assert hashlib.sha256(p.read_bytes()).hexdigest()==x['sha256']
        book=openpyxl.load_workbook(p,read_only=True)
        assert book.sheetnames==x['sheets'] and book.active.calculate_dimension()==x['range']
        assert [list(row) for row in book.active.values]==x['rows']
        book.close()
png=obs['png']
uploaded=png['uploaded']
back=png['returned']
assert uploaded['created'] and back['identical'] and back['size']==53244
for key in ('id','size','revision','sha256'):
    assert uploaded['file'][key]==back[key]
assert back['sha256']=='9fb0acd33eba2152d78645bff775ef5cc8d52b138906dced014f3631af428bdb'
assert trace(png['journal'],[uploaded['request_id'],back['request_id']],[])==['import_attachment','download']
for c,r,n,b in [(obs['after'],x['receipts'][-1],1,x['size']),(png['after'],back['request_id'],2,x['size']+back['size'])]:
    assert c['linked_at']==read('native')['chat']['cabinet']['linked_at'] and c['current_in_cabinet']
    assert c['request_id']==r and c['files']==n and c['quota']['used_bytes']==b
    assert c['stores']==c['scripts']==c['schedules']==0
print('FILE-04 XLSX rows, digest and 2 client receipts match. 1 extra server download. PNG work copy OK.')
