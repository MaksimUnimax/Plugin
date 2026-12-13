"""Cross-check the submission draft against the observed MCP contract. No network."""
from pathlib import Path
import json, hashlib, sys
root=Path(__file__).resolve().parents[1]
def read(name):return json.loads((root/name).read_text())
wire=read("public/wire.json")
records=wire['observations']
tools={r["name"] for r in records if r["step"]=="wire" and not r["missing"]}
paths=next(r['paths'] for r in records if r['step']=='oauth')
plugin=read("catalog-draft/plugin.json")
server=read("catalog-draft/mcp.json")['mcpServers'][plugin['name']]
origin="https://sellerrum.kz"
assert plugin["homepage"]==origin and server["url"]==origin+"/mcp"
auth=server["extensions"]["com.openai"]["auth"]
assert auth['client']=={'mode':'dcr'}
for key,route in paths.items():
    assert auth[key.split("_")[0]+"Url"]==origin+route
assert len(paths)==3
app=plugin["extensions"]["com.openai"]
assert set(app["publication"]["translations"])=={"ru-KZ","kk-KZ"}
assert app["publication"]["countries"]==["KZ"] and app["review"]["commerce"] is False
cases=app['review']['test_cases']
assert len(cases["positive"])==5 and len(cases["negative"])==3
assert len({r['prompt'] for r in cases["positive"]+cases["negative"]})==8
for item in cases["positive"]:
    for name in item['tools_triggered'].split(', '): assert name in tools,name
print("Candidate",wire['candidate'],"observed contract",wire['run_id'])
print("KZ RU KK DCR",paths,"tools",len(tools),"positive 5 negative 3")
print("Draft consistency only. Submission, review, TLS and execution of review scenarios pending.")
