from pathlib import Path
import json
doc=Path('docs/WORKSPACE-CONTRACT.md').read_text()
for w in (1,2,4,8):
 print(json.dumps({'tool':'run_plugin_calculation','args':{'source':'result = data','data':{'source':doc}},'parallel':w},ensure_ascii=False))
 print(json.dumps({'tool':'get_storage_usage','show':['used_bytes']}))
print('{"finish":true}')
