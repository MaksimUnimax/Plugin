import sys, subprocess, tempfile, os
from pathlib import Path
src=Path.cwd()
sha=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
with tempfile.TemporaryDirectory(prefix='quota-control-') as name:
    repo=Path(name)/'repo'
    subprocess.run(['git','clone','-q','--no-hardlinks','--local',str(src),str(repo)],check=True)
    assert subprocess.check_output(['git','rev-parse','HEAD'],cwd=repo,text=True).strip()==sha
    ledger=repo/'seller_plugin/disk/ledger.py'
    s=ledger.read_text()
    condition='if after > before and after > capacity(account):'
    assert s.count(condition)==1
    ledger.write_text(s.replace(condition,'if False:'))
    assert subprocess.check_output(['git','diff','--name-only'],cwd=repo,text=True).strip()=='seller_plugin/disk/ledger.py'
    result=subprocess.run([sys.executable,'-B','tools/check_core_quota.py',sha],cwd=repo,env={**os.environ,'PYTHONPATH':str(repo)},capture_output=True,text=True)
    print(result.stdout.strip())
    print(result.stderr.splitlines()[-1] if result.stderr else '')
    assert result.returncode==1 and 'RACE 8 committed 0 refused' in result.stdout
    assert 'AssertionError: last byte must have exactly one writer' in result.stderr
print('PASS: changed copy rejected on the expected assertion')

