"""Run from the repository root with PYTHONPATH=. against a disposable SQLite DB."""
import sys
from tempfile import TemporaryDirectory
from pathlib import Path
import secrets,os,subprocess,hashlib,datetime,uuid
import django
with TemporaryDirectory(prefix="sellrum-quota-") as root:
    os.environ.update(DJANGO_SETTINGS_MODULE="seller_plugin.settings",PLUGIN_DB_PATH=root+"/tmp.sqlite3",
                      PLUGIN_DJANGO_SECRET=secrets.token_urlsafe(48),PLUGIN_CUSTOMER_SIGNUP_ENABLED="0",
                      PLUGIN_ALLOWED_HOSTS="localhost",PLUGIN_LOOPBACK_STAGE="1")
    django.setup()
    from django.core.management import call_command
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from sellrum_core import storage as store
    from seller_plugin.models import CustomerAccount,WorkspaceFile
    assert Path(settings.DATABASES["default"]["NAME"]).resolve()==Path(root+"/tmp.sqlite3")
    call_command("migrate",verbosity=0)
    user=get_user_model().objects.create_user("acceptance-"+uuid.uuid4().hex)
    CustomerAccount.objects.create(owner=user,email="qa@example.test")
    print(datetime.datetime.now(datetime.timezone.utc).isoformat(),str(uuid.uuid4()),flush=True)
    pk=user.pk
    assert store.quota(pk)==dict(used_bytes=0,limit_bytes=200000000,remaining_bytes=200000000)
    ref=subprocess.check_output(["git","rev-parse","--verify","--end-of-options",sys.argv[1]+"^{commit}"],text=True).strip()
    archive=subprocess.check_output(["git","archive",ref])
    assert len(archive) >= 8000000+25*257, "archive too small for 25 real byte ranges"
    print("GIT",ref,len(archive),hashlib.sha256(archive).hexdigest())
    # Use actual byte ranges from the candidate archive as the storage payload.
    left=199999999
    rows=[]
    while left:
        size=min(8000000,left)
        block=archive[len(rows)*257:len(rows)*257+size]
        assert len(block)==size
        row,new=store.create_file(pk, f"source-{len(rows)}.part",block)
        assert new
        rows.append((row.pk,hashlib.sha256(block).digest()))
        left-=size
    print("BEFORE",store.quota(pk),len(rows),flush=True)
    assert store.quota(pk)['remaining_bytes']==1
    last,_=store.create_file(pk,"last.part",archive[-1:])
    rows.append((last.pk,hashlib.sha256(archive[-1:]).digest()))
    print("FULL",store.quota(pk),len(rows),flush=True)
    assert store.quota(pk)['used_bytes']==200000000
    try:
        store.create_file(pk,"over.part",archive[:1])
    except store.WorkspaceProblem as e:
        assert e.code=="quota_exceeded"
        print("OVER",e.code,e.status,flush=True)
    else: raise AssertionError('extra byte accepted')
    assert WorkspaceFile.objects.filter(owner_id=pk).count()==len(rows)
    total=0
    for key,expected in rows:
        blob=bytes(store.get_file(pk,key,content=True).content)
        total+=len(blob)
        assert hashlib.sha256(blob).digest()==expected
    print("VERIFIED",len(rows),total,store.quota(pk),flush=True)
    assert total==200000000
