import json,sys,pathlib
R=pathlib.Path(sys.argv[1])
doc=pathlib.Path('docs/WORKSPACE-CONTRACT.md').read_text()
label="WORKSPACE-CONTRACT.md"
code='result = {"text": file_read(data["doc"])}'
params={"doc":"$doc.file.id"}
def call(tool,show='',save='last',**args):
 return dict(tool=tool,args=args,show=show.split(),**{'as':save})
def stream(name,ops):
 with (R/(name+'.jsonl')).open('w') as f:
  for o in ops: print(json.dumps(o,ensure_ascii=False),file=f)
t="$task.id"
j="$job.schedule_id"
base=[call("get_storage_usage","used_bytes"),call("create_workspace_file","file.id file.size file.sha256","doc",name=label,content=doc),call("create_custom_tool","id","task",label=label,slot=1),call("update_user_tool_draft","version",script_id=t,source=code),call("run_plugin_calculation","result files calls",source=code,data=params),call("run_plugin_saved_calculation","result files calls",script_id=t,version=1,data=params)]
def schedule(rev=0,count=2,version=1):
 return call("schedule_saved_calculation","schedule_id version revision attempts remaining preview_calls","job",script_id=t,version=version,interval_seconds=10,inputs=params,max_runs=count,archive_result=True,expected_revision=rev)
def history():
 return call("read_scheduled_calculation","attempts remaining active runs revision","hist",schedule_id=j)
def read(i):
 return call("read_workspace_file","file.size content file.sha256",file_id="$hist.runs.%s.result_file_id"%i)
def usage():
 return call("get_storage_usage","used_bytes remaining_bytes")
stream('cycle',base+[schedule(),{"disconnect":24},history(),read(0),read(1),usage(),schedule(1),call("stop_scheduled_calculation","active revision",schedule_id=j,revision=2),{"disconnect":12},history(),call("delete_user_tool","deleted",script_id=t,expected_version=1,confirm_label=label),usage(),*[call("delete_workspace_file",file_id=x,revision=1) for x in ["$hist.runs.0.result_file_id","$hist.runs.1.result_file_id","$doc.file.id"]],usage(),{"finish":True}])
stream('revoke',base+[schedule(),{"disconnect":13}])

