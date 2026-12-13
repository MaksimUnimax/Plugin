"""Real HTTP/SQLite/browser checks of the closed manager candidate.
No provider completion, fake model response or marketplace write.
"""
import argparse, base64, email, email.policy, hashlib, json, os, re, secrets
import sqlite3, subprocess, time, uuid
from pathlib import Path
from datetime import datetime, timezone
from playwright.sync_api import sync_playwright

parser=argparse.ArgumentParser()
parser.add_argument("--django-python",required=True)
parser.add_argument("--evidence",required=True)
parser.add_argument("--port",type=int,default=18765)
args=parser.parse_args()
root=Path(__file__).resolve().parents[1]
evidence=Path(args.evidence)
evidence.mkdir(mode=0o700,parents=True,exist_ok=False)
os.umask(0o077)
outbox=evidence/"outbox";outbox.mkdir()
origin=f"http://127.0.0.1:{args.port}"
db=evidence/"preview.sqlite3"
env={k:v for k,v in os.environ.items() if not k.startswith("PLUGIN_")}
env.update(PYTHONDONTWRITEBYTECODE="1",DJANGO_SETTINGS_MODULE="seller_plugin.settings",
    PLUGIN_DJANGO_SECRET=secrets.token_urlsafe(48),PLUGIN_DB_PATH=str(db),
    PLUGIN_LOOPBACK_STAGE="1",PLUGIN_ALLOWED_HOSTS="127.0.0.1",
    PLUGIN_PUBLIC_ORIGIN=origin,PLUGIN_PUBLIC_SITE_ENABLED="1",PLUGIN_PUBLIC_SITE_INDEXABLE="0",
    PLUGIN_CUSTOMER_SIGNUP_ENABLED="1",PLUGIN_STAGE_OUTBOX=str(outbox),
    PLUGIN_MANAGER_ENABLED="1",PLUGIN_MANAGER_DATA_ALLOWED="1",PLUGIN_MANAGER_CLI_ALLOWED="0",
    PLUGIN_MANAGER_API_ALLOWED="0",PLUGIN_MANAGER_CODEX_SOCKET="/run/sellrum-manager-codex-qa/provider.sock",
    PLUGIN_MANAGER_CREDENTIAL_KEY=base64.b64encode(secrets.token_bytes(32)).decode())
results=[]; proc=None; failure=None
admin="manager-admin@example.invalid"; password=secrets.token_urlsafe(30)
def record(id_,case,passed,observed):
    row={"id":id_,"case":case,"status":"PASS" if passed else "FAIL","observed":observed}
    results.append(row);print(id_,case,row["status"],flush=True)
    if not passed:raise AssertionError(case+": "+str(observed))
def manage(*cmd,extra_env=None):
    e=env.copy();e.update(extra_env or {})
    r=subprocess.run([args.django_python,"-m","django",*cmd],cwd=root,env=e,capture_output=True,text=True)
    if r.returncode:raise RuntimeError("manage "+cmd[0]+" failed: "+r.stderr[-350:])
    return r.stdout
def sql(statement,params=()):
    with sqlite3.connect(db) as c:return c.execute(statement,params).fetchall()
def post(page,path,data,csrf=True):
    token=page.locator('input[name=csrfmiddlewaretoken]').first.get_attribute('value') if csrf else ""
    r=page.request.post(origin+path,data=data,headers={"Content-Type":"application/json","X-CSRFToken":token or ""})
    try:v=r.json()
    except Exception:v={}
    return r.status,v
def get(page,path):
    r=page.request.get(origin+path)
    try:v=r.json()
    except Exception:v={}
    return r.status,v
def login(page,name):
    page.goto(origin+"/login/")
    page.locator("input[name=username]").fill(name)
    page.locator("input[name=password]").fill(password)
    page.locator("form button[type=submit]").click()
    page.wait_for_url(origin+"/")
def signup(page,name):
    page.goto(origin+"/register/")
    page.locator("input[name=email]").fill(name)
    page.locator("form button[type=submit]").click()
    page.wait_for_url("**/register/sent/")
    link=None
    for f in outbox.iterdir():
        msg=email.message_from_bytes(f.read_bytes(),policy=email.policy.default)
        if name not in str(msg.get("To","")):continue
        b=msg.get_body(preferencelist=("plain",))
        content=b.get_content() if b else msg.get_content()
        found=re.search(r"http://127\.0\.0\.1:"+str(args.port)+r"/register/confirm/[^\s]+",content)
        if found:link=found.group(0);break
    if not link:raise AssertionError("activation link not found")
    page.goto(link);page.wait_for_url("**/register/confirm/")
    page.locator("input[name=new_password1]").fill(password)
    page.locator("input[name=new_password2]").fill(password)
    page.locator("form button[type=submit]").click();page.wait_for_url("**/login/")
    login(page,name)
try:
    manage("migrate","--noinput")
    manage("migrate","seller_plugin","0009","--noinput")
    manage("createsuperuser","--noinput","--username",admin,"--email",admin,extra_env={"DJANGO_SUPERUSER_PASSWORD":password})
    pre=sql("select count(*) from auth_user")
    manage("migrate","--noinput")
    record("MGR-P2-02","existing account survives migration",sql("select count(*) from auth_user")==pre,{"before":pre,"after":sql("select count(*) from auth_user")})
    record("MGR-P2-02","django check","no issues" in manage("check").lower(),"Django system check")
    record("MGR-P2-02","migration definition","No changes detected" in manage("makemigrations","--check","--dry-run"),"no schema delta")
    log=(evidence/"server.log").open("w")
    proc=subprocess.Popen([args.django_python,"-m","django","runserver",f"127.0.0.1:{args.port}","--noreload"],cwd=root,env=env,stdout=log,stderr=subprocess.STDOUT)
    with sync_playwright() as pw:
        br=pw.chromium.launch(executable_path="/usr/bin/google-chrome",headless=True,args=["--no-sandbox","--disable-dev-shm-usage"])
        guest=br.new_page(viewport={"width":1440,"height":900})
        for _ in range(100):
            try:guest.goto(origin+"/",timeout=2000);break
            except Exception:
                if proc.poll() is not None:raise RuntimeError("server stopped")
                time.sleep(.2)
        guest.locator("#manager-notice").wait_for()
        code,v=get(guest,"/manager/state/")
        record("MGR-P2-02","guest state",code==200 and v["mode"]=="guest" and not v["available"],{"HTTP":code,"mode":v.get("mode"),"available":v.get("available")})
        record("MGR-P2-02","guest cannot access admin",get(guest,"/manager/admin/")[0]==404,"HTTP 404")
        record("MGR-P2-02","guest cannot read account state",get(guest,"/manager/own-state/")[0]==403,"HTTP 403")
        rid=str(uuid.uuid4());data={"requestId":rid,"text":"Как подключить мой ChatGPT к Sellrum?","consent":True}
        record("MGR-P2-02","CSRF missing",post(guest,"/manager/send/",data,False)[0]==403,"HTTP 403")
        code,v=post(guest,"/manager/send/",{**data,"consent":False})
        record("MGR-P2-02","consent missing",code==403 and v.get("error")=="consent_required",v)
        code,v=post(guest,"/manager/send/",data)
        record("MGR-P2-02","generation closed",code==503 and v.get("error")=="manager_unavailable",v)
        record("MGR-P2-02","no model attempt on refusal",sql("select count(*) from seller_plugin_managerattempt")==[(0,)],"0 ledger rows")
        guest.screenshot(path=str(evidence/"guest-desktop.png"))
        guest.goto(origin+"/manager/support/")
        code,v=post(guest,"/manager/support/send/",{"requestId":str(uuid.uuid4()),"text":"Прошу помочь с подключением Sellrum.","confirmed":False})
        record("MGR-P2-03","support confirmation required",code==403 and v.get("error")=="confirmation_required",v)
        guest.locator('textarea[name=text]').fill("Проверка закрытого стенда: нужна помощь с инструкцией подключения ChatGPT.")
        guest.locator('input[name=confirmed]').check()
        with guest.expect_response(lambda r:r.url.endswith("/manager/support/send/")) as response:
            guest.locator("#manager-support-form button").click()
        r=response.value;v=r.json();sent=r.request.post_data_json;ticket=v["id"]
        record("MGR-P2-03","actual support form",r.status==200 and v["delivery"]=="stored_in_sellrum_support" and v["status"]=="open",{"HTTP":r.status,"ticket":ticket})
        code,v=post(guest,"/manager/support/send/",sent)
        record("MGR-P2-03","support repeat",code==200 and v["id"]==ticket,{"HTTP":code,"ticket":v.get("id")})
        code,v=post(guest,"/manager/support/send/",{**sent,"text":"Изменённое обращение"})
        record("MGR-P2-03","support changed duplicate refused",code==409 and v.get("error")=="request_id_conflict",v)
        record("MGR-P2-03","guest cannot read member ticket",get(guest,f"/manager/support/{ticket}/")[0]==403,"HTTP 403")
        signup(guest,"manager-client-a@example.invalid")
        code,v=get(guest,"/manager/state/")
        record("MGR-P2-03","existing registration and login with guest claim",code==200 and v.get("mode")=="member" and v.get("adoptable") is True,v)
        record("MGR-P2-03","adoption requires confirmation",post(guest,"/manager/adopt/",{"confirmed":False})[0]==403,"HTTP 403")
        code,v=post(guest,"/manager/adopt/",{"confirmed":True})
        record("MGR-P2-03","adopt guest conversation",code==200 and "conversationId" in v,v)
        code,v=get(guest,f"/manager/support/{ticket}/")
        record("MGR-P2-03","own ticket after adoption",code==200 and v["status"]=="open",v)
        code,v=get(guest,"/manager/own-state/")
        record("MGR-P2-03","actual own account state",code==200 and v["stores"]=={} and v["workspaceQuota"]["limit_bytes"]==200000000 and v["workspaceQuota"]["used_bytes"]==0,v)
        record("MGR-P2-03","member admin access denied",get(guest,"/manager/admin/")[0]==404,"HTTP 404")
        record("MGR-P2-03","member admin POST denied",post(guest,"/manager/admin/overview/",{"source":"codex-subscription"})[0]==404,"HTTP 404")
        other=br.new_page(viewport={"width":1440,"height":900})
        signup(other,"b"*64+"@example.invalid")
        record("MGR-P2-03","other account ticket denied",get(other,f"/manager/support/{ticket}/")[0]==404,"HTTP 404")
        record("MGR-P2-03","other account cannot adopt",post(other,"/manager/adopt/",{"confirmed":True})[0]==404,"HTTP 404")
        code,v=get(other,"/manager/state/")
        record("MGR-P2-03","other account history isolated",code==200 and v["history"]==[] and not v["adoptable"],v)
        guest.locator('#public-menu form[action="/logout/"] button').click()
        guest.wait_for_url("**/login/")
        record("MGR-P2-03","logout revokes ticket access",get(guest,f"/manager/support/{ticket}/")[0]==403,"HTTP 403")
        adm=br.new_page(viewport={"width":1440,"height":900});login(adm,admin);adm.goto(origin+"/manager/admin/")
        adm.locator("#manager-report-result").wait_for()
        record("MGR-P2-04","admin page real login",adm.locator("#manager-config-form").count()==1,"HTML admin form")
        cfg=json.loads(adm.locator("#manager-config-data").text_content())
        initial=cfg.copy()
        cfg.update(source="deepseek-api",model="deepseek-flash",effort="none",daily_limit=12,actor_daily_limit=3,enabled=False)
        code,v=post(adm,"/manager/admin/config/",cfg)
        record("MGR-P2-04","save source selection disabled",code==200 and v["config"]["source"]=="deepseek-api" and not v["config"]["enabled"],v)
        current=v["config"]
        record("MGR-P2-04","persisted config separate read",sql("select source,model,enabled,daily_limit,actor_daily_limit from seller_plugin_managerconfig")==[("deepseek-api","deepseek-flash",0,12,3)],"SQLite readback")
        code,v=post(adm,"/manager/admin/config/",initial)
        record("MGR-P2-04","stale config rejected",code==409 and v.get("error")=="revision_conflict",v)
        code,v=post(adm,"/manager/admin/config/",{**current,"enabled":True})
        record("MGR-P2-04","generation cannot be enabled without deployment grant",code==403 and v.get("error")=="generation_not_authorized",v)
        for source in ("deepseek-api","openrouter-api","codex-subscription"):
            code,v=post(adm,"/manager/admin/overview/",{"source":source})
            record("MGR-P2-04","actual source status "+source,code==200 and v.get("state")=="disconnected",{"HTTP":code,"state":v.get("state"),"catalogStatus":v.get("catalogStatus")})
        code,v=post(adm,"/manager/admin/credential/",{"source":"deepseek-api","key":"","remove":False})
        record("MGR-P2-04","empty API credential rejected",code==400 and sql("select count(*) from seller_plugin_managersourcecredential")==[(0,)],v)
        code,v=post(adm,f"/manager/admin/tickets/{ticket}/",{"status":"resolved"})
        record("MGR-P2-04","admin resolves actual ticket",code==200 and v["status"]=="resolved",v)
        login(guest,"manager-client-a@example.invalid")
        code,v=get(guest,f"/manager/support/{ticket}/")
        record("MGR-P2-04","client reads changed status",code==200 and v["status"]=="resolved",v)
        # Actual administrator and independent client readback; no manufactured model receipt.
        code,v=get(adm,"/manager/admin/customers/")
        customer=next((u for u in v.get("customers",[]) if u["email"]=="manager-client-a@example.invalid"),None)
        record("MGR-P2-06","real customer appears in admin",code==200 and customer is not None and customer["quota"]["limit_bytes"]==200000000,{"HTTP":code,"found":customer is not None})
        route=f"/manager/admin/customers/{customer['id']}/quota/"
        change={"expected":200000000,"limit_bytes":190000000,"confirmed":True}
        record("MGR-P2-06","client cannot change administrative quota",post(guest,route,change)[0]==404,"HTTP 404")
        record("MGR-P2-06","quota confirmation required",post(adm,route,{**change,"confirmed":False})[0]==403,"HTTP 403")
        code,v=post(adm,route,change)
        record("MGR-P2-06","admin saves real workspace quota",code==200 and v["quota"]["limit_bytes"]==190000000,v)
        code,v=get(guest,"/manager/own-state/")
        record("MGR-P2-06","customer sees quota through existing workspace core",code==200 and v["workspaceQuota"]["limit_bytes"]==190000000 and v["workspaceQuota"]["used_bytes"]==0,v)
        record("MGR-P2-06","quota independent DB read",sql("select limit_bytes from seller_plugin_workspacequota where owner_id=?",(customer["id"],))==[(190000000,)],"SQLite readback")
        record("MGR-P2-06","stale quota change refused",post(adm,route,change)[0]==409,"HTTP 409")
        code,v=get(other,"/manager/own-state/")
        record("MGR-P2-06","second account quota unchanged",code==200 and v["workspaceQuota"]["limit_bytes"]==200000000,"second account retains default")
        code,v=post(adm,route,{"expected":190000000,"limit_bytes":200000000,"confirmed":True})
        record("MGR-P2-06","restore test quota",code==200 and v["quota"]["limit_bytes"]==200000000,v)
        code,v=get(guest,"/manager/own-state/")
        record("MGR-P2-06","restored quota readback",code==200 and v["workspaceQuota"]["limit_bytes"]==200000000,v["workspaceQuota"])
        unknown=str(uuid.uuid4())
        action_path=f"/manager/actions/{unknown}/confirm/"
        code,v=post(guest,action_path,{"confirmed":False})
        record("MGR-P2-07","action confirmation required",code==403 and v.get("error")=="confirmation_required",v)
        code,v=post(guest,action_path,{"confirmed":True})
        record("MGR-P2-07","unissued action refused",code==404,v)
        code,v=post(guest,action_path,{"confirmed":True,"action":"navigate","location":"https://example.invalid/"})
        record("MGR-P2-07","arbitrary action/URL cannot be supplied",code==400,v)
        record("MGR-P2-07","no fabricated model action or expense",sql("select count(*) from seller_plugin_manageraction")==[(0,)] and sql("select count(*) from seller_plugin_managerattempt")==[(0,)],"0 proposals, 0 model attempts")

        code,v=get(adm,"/manager/admin/report/?period=all")
        counts=dict(sql("select kind,count(*) from seller_plugin_managerevent group by kind"))
        record("MGR-P2-05","events reconcile with SQLite",code==200 and v["events"]==counts and counts.get("register_success")==2 and counts.get("support_created")==1 and counts.get("guest_history_adopted")==1,{"report":v.get("events"),"db":counts})
        record("MGR-P2-05","unknown tokens and cost not zero",v["summary"]["attempts"]==0 and all(x is None for x in v["summary"]["usage"].values()) and v["summary"]["apiCostUsd"] is None,"0 attempts; null usage/cost")
        code,v=get(adm,"/manager/admin/report/?period=all&origin=public")
        record("MGR-P2-05","test traffic excluded from public report",code==200 and not v["events"] and v["summary"]["attempts"]==0,v["events"])
        record("MGR-P2-05","admin audit recorded",sql("select count(*) from seller_plugin_manageradminaudit")[0][0]>=7,"audit records exist")
        adm.reload();adm.locator("#manager-report-result").wait_for()
        adm.screenshot(path=str(evidence/"Chromium-admin-desktop.png"))
        adm.set_viewport_size({"width":390,"height":844});adm.reload()
        adm.get_by_text("Отчёт обновлён", exact=True).wait_for()
        record("MGR-P2-05","Chromium admin mobile no document overflow",adm.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth"),"390px")
        adm.screenshot(path=str(evidence/"Chromium-admin-mobile.png"))
        br.close()
        opera=pw.chromium.launch(executable_path="/usr/bin/opera",headless=True,args=["--no-sandbox","--disable-dev-shm-usage"])
        try:
            page=opera.new_page(viewport={"width":1440,"height":900});login(page,admin);page.goto(origin+"/manager/admin/")
            record("MGR-P2-05","Opera real admin page",page.locator("#manager-config-form").is_visible(),"admin form visible")
            page.screenshot(path=str(evidence/"Opera-admin-desktop.png"))
            page.set_viewport_size({"width":390,"height":844});page.reload()
            page.get_by_text("Отчёт обновлён", exact=True).wait_for()
            record("MGR-P2-05","Opera admin mobile no document overflow",page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth"),"390px")
            page.screenshot(path=str(evidence/"Opera-admin-mobile.png"))
        finally:opera.close()
except Exception as exc:
    failure=type(exc).__name__+": "+str(exc)[:350];print("FAIL",failure,flush=True)
finally:
    if proc:
        proc.terminate();proc.wait(timeout=15);log.close()
    receipt={"run_id":evidence.name,"utc":datetime.now(timezone.utc).isoformat(),
             "baseline":subprocess.check_output(["git","rev-parse","HEAD"],cwd=root,text=True).strip(),
             "scope":"Closed real Django/SQLite/Chromium/Opera and disconnected isolated CLI; no model generation or paid API/marketplace calls",
             "observations":results,"failure":failure}
    (evidence/"receipt.json").write_text(json.dumps(receipt,ensure_ascii=False,indent=2)+"\n")
    print("RESULT",json.dumps({"PASS":sum(x["status"]=="PASS" for x in results),"FAIL":sum(x["status"]=="FAIL" for x in results),"failure":failure,"evidence":str(evidence)},ensure_ascii=False),flush=True)
if failure:raise SystemExit(1)
