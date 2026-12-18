"""SR15 file storage migration. Run from the checksum-verified staged release."""
from pathlib import Path
from contextlib import closing
from hashlib import sha256
import json, os, shutil, sqlite3, stat, subprocess, sys, tempfile, time
from datetime import datetime, timezone

release = Path(__file__).resolve().parent
base = Path('/opt/sellrum/versions/kz-cfe71df67e')
db = Path('/var/lib/sellrum/cabinet.sqlite3')
safe = release / 'rollback'
saved = safe / 'cabinet.sqlite3'
api, compat, jobs = units = ['sellrum.service', 'sellrum-compat.service', 'sellrum-jobs.service']
hosts = [('sellrum.kz',38847),('sellerrum.kz',38849)]
paths = [Path('/etc/nginx/conf.d/sellrum-domain.conf'), Path('/etc/nginx/sites-enabled/sellrum-http').resolve()]
expected = ['d6880bf981a5104ed14fff5de521f7fffb1e3d00b6fb9f540db02bbc2713a107','14e48f4f34ca4120e2b776a229e992edbb6f8bbef2b593a2fd3ed4a051a4b12b']
drop = [Path('/etc/systemd/system',u+'.d','95-workspace-release.conf') for u in units]

def log(*msg):
    print(datetime.now(timezone.utc).isoformat(),*msg,flush=True)

def check(value, msg):
    if not value:
        raise RuntimeError(msg)

def run(*args, cwd=None, timeout=70):
    r = subprocess.run(args,cwd=cwd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout)
    if r.returncode:
        raise RuntimeError('failed '+str(args[:3])+' exit '+str(r.returncode))
    return r.stdout.decode().strip()

def digest(path):
    with path.open('rb') as f:
        h=sha256()
        while data:=f.read(524288):
            h.update(data)
        return h.hexdigest()

def replace(path,text):
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as t:
        t.write(text.encode())
        os.fchmod(t.fileno(),0o644)
        t.flush()
        os.fsync(t.fileno())
    os.replace(t.name,path)

def configs():
    old, hold, done = [], [], []
    for path,sha,(_,port) in zip(paths,expected,hosts):
        check(digest(path)==sha,'nginx changed')
        original=path.read_text()
        i=original.index('    location / {\n        proxy_pass http://127.0.0.1:'+str(port)+';')
        end=original.index('\n    }',i)+6
        block=original[i:end]
        ingress=block.replace('location / {','location ~ "^/(?:mcp|workspace/(?:[0-9a-fA-F-]{36}/)?)$" {\n        client_max_body_size 0;\n        proxy_request_buffering off;')
        old.append(original)
        hold.append(original[:i]+'    location / { return 503; }'+original[end:])
        done.append(original[:i]+ingress+'\n'+original[i:])
    return old,hold,done

def proxy(texts):
    for p,s in zip(paths,texts):
        replace(p,s)
    run('nginx','-t')
    run('systemctl','reload','nginx.service')

def probe(domain,port,local=False,maintenance=False):
    uri='/.well-known/oauth-protected-resource/mcp'
    opts=['curl','-sS','--noproxy','*','--max-time','3','-w','\n%{http_code}']
    if local:
        opts += ['-H','Host: '+domain,'-H','X-Forwarded-Proto: https','http://127.0.0.1:'+str(port)+uri]
    else:
        opts += ['--resolve',domain+':443:127.0.0.1','https://'+domain+uri]
    for _ in range(60):
        try:
            body,code=run(*opts).rsplit('\n',1)
            if maintenance and code=='503':
                return
            if not maintenance and code=='200' and json.loads(body)['resource']=='https://'+domain+'/mcp':
                return
        except (ValueError,KeyError,RuntimeError):
            pass
        time.sleep(.15)
    raise RuntimeError('resource validation failed for '+domain)

def inspect_services(where, targets):
    for unit in targets:
        run('systemctl','is-active',unit)
        pid=int(run('systemctl','show','-p','MainPID','--value',unit))
        check(pid>1 and Path('/proc',str(pid),'cwd').resolve()==where/'app','unexpected process location '+unit)
        log(unit,pid,where.name)

def readonly(path):
    return sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=4)

def idle(c):
    check(not c.execute("SELECT 1 FROM seller_plugin_scripttick WHERE status='running' LIMIT 1").fetchone(),'running tick')
    check(not c.execute("SELECT 1 FROM seller_plugin_scriptschedule WHERE engine=2 AND enabled=1 AND (remaining IS NULL OR remaining>0) LIMIT 1").fetchone(),'active schedule')
    check(c.execute("select max(name) from django_migrations where app='seller_plugin'").fetchone()[0]=='0022_direct_connection_status','schema changed')
    check(c.execute('pragma journal_mode').fetchone()[0]=='delete','journal mode changed')

def integrity(c):
    check(c.execute('pragma integrity_check').fetchall()==[('ok',)],'database integrity failure')
    check(c.execute('pragma foreign_key_check').fetchone() is None,'foreign key issue')

def state(c,blocks=False):
    acc=sha256()
    count=versions=size=0
    for row in c.execute('SELECT id,owner_id,name,size,digest,previous_size,previous_digest,revision,updated_at,text_indexed FROM seller_plugin_workspacefile ORDER BY id'):
        acc.update(repr(row).encode())
        count+=1
        for field,n,sha in [('content',row[3],row[4]),('previous_content',row[5],row[6])]:
            if not sha:
                check(not n and field=='previous_content','digest missing')
                continue
            h=sha256()
            pos=0
            if blocks:
                for off,part in c.execute('SELECT offset,data FROM seller_plugin_workspaceblock WHERE file_id=? and digest=? ORDER BY offset',(row[0],sha)):
                    check(off==pos,'gap')
                    pos+=len(part)
                    h.update(part)
            else:
                part=c.execute('SELECT '+field+' FROM seller_plugin_workspacefile WHERE id=?',(row[0],)).fetchone()[0]
                pos=len(part)
                h.update(part)
            check(n==pos and h.hexdigest()==sha,'content mismatch')
            versions+=1
            size+=n
    for model in ('workspacequota','personalscript','scriptversion','scriptschedule','scripttick'):
        for row in c.execute('SELECT * FROM seller_plugin_'+model+' ORDER BY rowid'):
            acc.update(repr(row).encode())
    return count,versions,size,acc.digest()

def capture():
    check(not saved.exists() and not saved.is_symlink(),'snapshot already present')
    with closing(readonly(db)) as live, closing(sqlite3.connect(saved)) as target:
        idle(live)
        live.backup(target)
        integrity(target)
        baseline=state(target)
        check(baseline==state(live),'snapshot mismatch')
    check(stat.S_IMODE(saved.stat().st_mode)==0o600,'backup permissions')
    h=digest(saved)
    (safe/'backup.sha256').write_text(h+'  cabinet.sqlite3\n')
    log('BACKUP',saved.stat().st_size,h,'file counts/versions/bytes',baseline[:3])
    return baseline

def restore():
    check(digest(saved)==(safe/'backup.sha256').read_text().split()[0],'backup checksum mismatch')
    with closing(readonly(saved)) as origin, closing(sqlite3.connect(db)) as target:
        origin.backup(target)
        integrity(target)
        idle(target)
        check(state(origin)==state(target),'restore verification failed')

def rollout():
    check(os.geteuid()==0 and safe.stat().st_mode & 0o077==0,'requires private backup path')
    os.umask(0o077)
    check(not any(p.exists() or p.is_symlink() for p in drop),'existing override')
    check(not saved.exists(),'prior backup present')
    for folder,h in [(base,'cfe71df67e020d71632f520b5074738f5202d826ec4a33e5f99868d824dfff5c'),(release,'4c583de06c8fe40406bbd2895f7e2ddd9bd3643e8ba9ece4d32191e8bc7ef0a8')]:
        check(digest(folder/'site.sha256')==h,'release manifest')
        run('sha256sum','-c','--quiet','../site.sha256',cwd=folder/'app')
    check(digest(release/'dependency.sha256')=='da37ec223cdcd7ec0fbda3c52a387b85257decf794c0c8d298f6fe5a4bcc2c11','dependency changed')
    run('sha256sum','-c','--quiet','../dependency.sha256',cwd=release/'app')
    check(digest(release/'workspace.patch')=='6e0bf24ea82a9a156f404c7cdf6408cff8038826da5f56c83efdd4a9f390ad6d','wrong patch')
    inspect_services(base,units)
    run('nginx','-t')
    old,hold,done=configs()
    for path,data in zip(paths,old):
        (safe/path.name).write_text(data)
    for host in hosts:
        probe(*host)
    with closing(readonly(db)) as c:
        idle(c)
        integrity(c)
    check(shutil.disk_usage(db.parent).free > db.stat().st_size*4,'space for migration')
    log('PREFLIGHT OK')
    if sys.argv[1:]!=['--apply']:
        return
    paused=switched=opened=False
    try:
        log('BEGIN maintenance')
        proxy(hold)
        for host in hosts:
            probe(*host,maintenance=True)
        paused=True
        run('systemctl','stop',jobs,compat,api)
        check(all(run('systemctl','show','--property=ActiveState','--value',u)=='inactive' for u in units),'could not quiesce')
        baseline=capture()
        for p in drop:
            replace(p,'[Service]\nWorkingDirectory='+str(release/'app')+'\n')
        run('systemctl','daemon-reload')
        switched=True
        # The existing API ExecStartPre runs Django migrate --noinput.
        run('systemctl','start',api,compat)
        for host in hosts:
            probe(*host,local=True)
        inspect_services(release,[api,compat])
        with closing(readonly(db)) as c:
            integrity(c)
            check(c.execute("SELECT max(name) FROM django_migrations WHERE app='seller_plugin'").fetchone()[0]=='0023_workspace_blocks','new schema missing')
            check(state(c,True)==baseline,'workspace or jobs changed')
        run('systemctl','start',jobs)
        time.sleep(1.2)
        inspect_services(release,units)
        log('MIGRATION OK, verified two entry points, database, worker')
        proxy(done)
        opened=True
        for host in hosts:
            probe(*host)
        log('ONLINE confirmed')
    except BaseException:
        if opened:
            log('Post-open proxy error, retain verified app and data. Restore original proxy routes only.')
            proxy(old)
            raise
        log('Rolling back before reopening')
        if paused:
            run('systemctl','stop',jobs,compat,api)
            if switched:
                restore()
            for p in drop:
                p.unlink(missing_ok=True)
            run('systemctl','daemon-reload')
            run('systemctl','start',api,compat,jobs)
        proxy(old)
        for host in hosts:
            probe(*host)
        inspect_services(base,units)
        log('ROLLED BACK')
        raise

if __name__=='__main__':
    rollout()
