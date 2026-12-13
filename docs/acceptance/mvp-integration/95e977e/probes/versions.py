from pathlib import Path
import json
doc=Path("docs/WORKSPACE-CONTRACT.md").read_text()
x=dict(text=doc)
v='result = data'
v2='result = {"bytes": len(data["text"])}'
def call(tool,show='',save='last',**args):
 print(json.dumps({'tool':tool,'args':args,'show':show.split(),'as':save},ensure_ascii=False))
call("get_telegram_connection_status","linked configured")
call("create_custom_tool","id","a",slot=1,label="WORKSPACE-CONTRACT.md")
call("create_custom_tool","id","b",slot=2,label="PRODUCT-MVP.md")
call("create_custom_tool",slot=2,label="RELEASE-PLAN.md")
call("run_plugin_calculation","result calls files",source=v,data=x)
t={'script_id':'$a.id'}
def read():
 call('read_user_tool','active_version draft_version backup_version version_counter last_run_version last_run_result',**t)
def save(s,expected=0):
 call("update_user_tool_draft","version",source=s,expected_draft=expected,**t)
def run(i):
 call("run_plugin_saved_calculation","result calls files",version=i,data=x,**t)
save(v)
run(1)
save('result = data["text"]')
call('preview_user_tool',version=2,data=x,**t)
read()
save(v2,2)
run(3)
read()
call('restore_user_tool_version','version',backup_version=1,**t)
call('preview_user_tool','result files calls',version=4,data=x,**t)
run(4)
read()
call('schedule_saved_calculation',version=4,interval_seconds=10,inputs=x,notify_telegram=True,**t)
call('list_scheduled_calculations','schedules')
call('get_cloud_event_status','event subscriptions deliveries')
call('delete_user_tool',expected_version=3,confirm_label='WORKSPACE-CONTRACT.md',**t)
read()
call('delete_user_tool','deleted',expected_version=4,confirm_label='WORKSPACE-CONTRACT.md',**t)
call('delete_user_tool','deleted',script_id='$b.id',expected_version=0,confirm_label='PRODUCT-MVP.md')
call('get_storage_usage','used_bytes remaining_bytes')
print('{"finish":true}')
