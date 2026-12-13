"""Join the frozen release plans and observed runs. Keep incomplete coverage visible."""
import hashlib, json,csv,subprocess,collections
from pathlib import Path
here=Path(__file__).resolve().parents[1]
src=here.parent.parent
root=src.parent.parent
digest=lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
def read(p):return json.loads((here/p).read_text())
def dump(p,data):(here/p).write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n')
def rows(name):return list(csv.DictReader((src/(name+'.tsv')).open(),delimiter='\t'))
def tsv(name,data):
 with (here/name).open('w') as f:
    w=csv.DictWriter(f,fieldnames=list(data[0]),delimiter='\t',lineterminator='\n')
    w.writeheader();w.writerows(data)
sources={}
for name in ['release','workspace-checks','core-rewrite','key-access']:
 for row in rows(name):
    sources[row['id']]=(name,row['criterion'])
plan=read("full.json")
candidate=plan['candidate']
assert candidate=="95e977e1ca5a1e01ae72c4c071c8ad2e99615d02"
assert digest(here/'full.json')=='8606dcd652fe8dc95a56215fbad14230c7a43e1d5f8403ad7549bbc248e39133'
assert digest(here/'tech.json')=='e34f0aa851132f2d4006c9920d30f0cf8710e331ebbd8e2f7315375f55db2cf7'
catalog={}
for p in sorted((here/'public').glob('*.json')):
 r=json.loads(p.read_text())
 if p.stem.endswith('_before'):continue
 assert r['candidate']==candidate and r['tree']=='0489b6434f1db40feab9532af53b3384c7df3870'
 catalog[p.stem]=r
assert len(catalog)==34
subprocess.run(['python3',str(here.parent/'l10n-01/verify_switch.py')],check=True)
subprocess.run(['python3',str(here/'probes/fresh_check.py')],check=True)
lang=catalog['language']
assert lang['exit_code']==1 and lang['observations'][-1]['status']=='FAIL'
assert {(x['browser'],x['lang'],x['article'],x['back'],x['disk'],x['connection']) for x in lang['observations'] if x['step']=='roundtrip'}=={('/usr/bin/'+exe,l,'ru','ru','ru','ru') for exe in ['google-chrome','opera'] for l in ['ru','kk']}
subprocess.run(['python3',str(here/'probes/native_check.py')],check=True)
meta={}
def add(cases,status,files,impl,inputs,detail):
 for item in cases.split():
    assert item not in meta,item
    meta[item]=(status,files.split(),impl,inputs,detail)
P='PASS'
B='BLOCKED'
N='NOT_RUN'
disk='seller_plugin/disk'
web='seller_plugin/views.py'
auth='seller_plugin/direct_oauth.py'
scripts='sellrum_core/versions.py'
jobs='sellrum_core/jobs.py'
gw='sellrum_core/gateway.py'
ui='seller_plugin/public_site.py'
rt='sellrum_core/runtime.py'
server='sellrum_core/server.py'
tg='seller_plugin/telegram.py'
doc='docs/RELEASE-PLAN.md'
add('AUTH-01 AUTH-03',N,'disk recovery_4s discovery',auth,'Два аккаунта и две очереди','Разделение файлов и результатов проверено. Нет полного прохода всех типов объектов и магазинов для двух продавцов.')
add('AUTH-02',P,'oauth revoke',auth,'DCR, обновление, перекрытие, отзыв и очередь','Истёкшее перекрытие отклонено. Отозванная семья отключена. Очередь вернула connection_revoked без операций.')
add('AUTH-04 AUTH-04.DISCOVERY AUTH-05',N,'discovery',web,'Копия QA с 3 подключениями','На копии три connected, показаны права ключа в RU/KK. Нужен свежий выбор и подключение ключа владельцем в ЛК с сопоставлением версии и выдачи MCP.')
add('AUTH-06 AUTH-06.RECHECK AUTH-07 AUTH-08',N,'revoke discovery parity',gw,'Ключи копии QA, отдельный отзыв OAuth','Отзыв OAuth остановил задание. Не завершены парная проверка в программе, смена ключа и отказ самой площадки.')
add('BILL-01',B,'',doc,'Тариф и оплата','Платный запуск отложен владельцем до обратной связи. Транзакций нет.')
add('BILL-02',N,'recovery',gw,'Лимиты исполнения и API','Подтверждён лимит песочницы. Лимиты и расходы платных методов площадок не сверены.')
add('DATA-01',P,'race disk binary',disk,'Таблица Git TSV, документы, изображения','Создание, поиск, чтение, замена, ZIP, восстановление и удаление. Содержимое после перезапуска сверено побайтно.')
add('DATA-01.RESULT',B,'race',disk,'Сохранение результата из обычного чата','Нужны реальные результаты площадок, второй чат на Full QA и квитанции.')
add('DATA-02 DATA-02.ACCOUNT',P,'quota verify disk control mutation core',disk,'Архив Git, два аккаунта, один свободный байт и 8 конкурирующих записей','1 запись, 7 отказов, превышение на байт 413, 26 файлов без повреждений. Отдельно учтены версии, код, расписание и результаты.')
add('DATA-03',N,'disk race',disk,'Файлы и ZIP','Есть проверка владельца и экспорта. Полный набор проверок имён, путей и архива отсутствует.')
add('DATA-04',P,'atomic recovery_4s cutover',jobs,'Обрыв процесса до commit, восстановление из SQLite backup и возврат двух рабочих очередей','Незавершённые изменения четырёх объектов отменены. Подтверждены восемь сроков в аварийном тесте и 24 в отдельном восстановлении. Файлы, квоты и версии прочитаны заново.')
add('DATA-04.CONTINUITY',P,'scheduled_switch continuity cutover recovery_4s atomic cycle',jobs,'95e977e → 49d428f → 95e977e, один вход, два файла и два процесса очереди на каждом этапе','Три отдельных срока по 10 секунд, по одной квитанции и одному архиву. Четвёртый запуск после остановки отсутствует. История, версии, квота, оба UUID и контрольные суммы совпали после переключения и отката. Результат ограничен проверенной парой версий.')
add('DATA-04.CUTOVER',P,'cutover discovery verify','tools/check_core_cutover.py','Копия QA 0016 → 0019 → 0016 → 0019','Сверены 10 таблиц, владельцы и квоты. Две старые версии и одно расписание не допускаются к исполнению. Возврат после нового черновика отклонён. Проверена копия.')
add('RULE-01 RULE-01.PERSONAL RULE-02 RULE-03 RULE-04 A',B,'',doc,'Продавец и новый чат со своими правилами','Нужна приёмка с поручением продавца в обычном ChatGPT. Встроенные формулы не поставляются.')
add('API-01 API-01.COVERAGE API-01.DEPENDENT API-02 API-02.CHUNKS API-03 API-03.SOURCES',N,'discovery',gw,'Три живые проверки на копии QA','Связь установлена. Нужны квитанции фактических запросов этого сценария из программы клиента. Отдельного каталога методов нет.')
add('API-04 API-04.EFFECT BID-02 BID-03 BID-04 BID-04.RECONCILE BID-05 B',B,'revoke',gw,'Изменения во внешнем магазине','Нет отдельного допуска на конкретную операцию записи, объект и предел расхода. Площадка не изменялась.')
add('BID-01 TPL-01 TPL-02 TPL-02.OWNERSHIP C C.CHANGE',B,'versions cycle',scripts,'Пользовательские поручения в разных чатах','Есть технические прогоны без модели. Нужно фактическое изменение программы самой моделью по задаче клиента без разработки сценариев продавца в Sellrum.')
add('TPL-01.EMPTY TPL-02.CLEAN',P,'full_qa wire cycle','seller_plugin/asgi.py','Чистая база, пустой аккаунт, собственный документ','DCR и 37 схем. Загружены новое ядро и модуль диска. Созданы и исполнены собственная версия и расписание без примеров и резервного обработчика.')
add('TPL-02.REVIEW',N,'wire full_qa',server,'Состав сборки, очереди и команд','Подтверждены пути вызовов. Нет пары пользовательских поручений и полного журнала до и после обоих.')
add('TPL-03 TPL-03.ONESHOT',P,'versions more parity',scripts,'Занять оба слота, повторить запись и выполнить разовый запуск','Два идентификатора. Повторный слот отклонён, разовый ответ совпал с Git. Обновления сохраняют ID, после удаления 0 байт.')
add('TPL-04',P,'versions more',scripts,'Ошибка v2, принятие v3, восстановление v1 как v4','При ошибке активна v1. Проверены предпросмотр и запуск v4. Устаревшее удаление отклонено.')
add('TPL-05 TPL-05.PREVIEW',N,'parity versions cycle',rt,'Предпросмотр файла и назначения','Предпросмотр не создаёт файл. Нужна полная сверка внешних эффектов на подключённых источниках и доставке.')
add('SEC-01 SEC-02 SEC-03 SEC-04 SEC-04.BOUNDARY SEC-05 SEC-06 SEC-07 D',N,'parity recovery_4s disk',rt,'Отдельный процесс, два пользователя, файловые операции','Рабочая изоляция при штатных вызовах зафиксирована. Полного независимого заключения по этому требованию на текущей сборке нет.')
add('CLOUD-04 E',P,'cloud native','seller_plugin/event_transport.py','Work Cloud, реальная подписка script.completed на один script_id, один срок, текст из Git','Одна доставка с первой попытки, одна завершённая облачная задача. Два самостоятельных чтения подтверждены в журнале. Возвращены run_id, 478 байт, версия 1 и точное planned_at. Подписка отключена.')
add('CLOUD-05 CLOUD-06',N,'cloud recovery','seller_plugin/event_transport.py','Реальная доставка и отзыв подписки','Подписка, фильтр, единичная доставка и отключение прошли. Полный цикл TTL, изменения порядка, повторов и ошибок доставки не проверен.')
add('CLOUD-01 CLOUD-02 CLOUD-03 CLOUD-07 DOT-01 DOT-02 CAP-02 CAP-03 CAP-03.DIRECT PLAN-01',B,'native cloud',server,'Нативное подключение Full QA','Есть проверка обычного ChatGPT, Work и установки через Dot. Нет полного пользовательского прохода для этой поверхности, тарифа и задачи с реальными источниками.')
add('C.OFFLINE',B,'full_qa cycle recovery_4s',jobs,'Периоды 10 секунд, закрытие клиента','Два периода после отключения MCP прошли. Нужен запуск из обычного чата с меняющимся источником и повторным открытием.')
add('C.PARITY',P,'verify cycle full_qa parity',rt,'Git WORKSPACE-CONTRACT.md, одинаковая программа чтения файла','Совпали байты и хеш результата в разовом, сохранённом и двух плановых исполнениях. Площадки не вызываются в этом задании.')
add('TG-01 TG-02 TG-02.DELIVERY L10N-02',B,'versions',tg,'Назначение без привязки, отчёт RU/KK','telegram_not_linked, назначение не создано. Нет разрешённого адресата для реальной доставки и отзыва на этом стенде.')
add('LOAD-01',N,'load more',rt,'Сравнение сред на общей задаче','Измерен выбранный движок. Нет сравнения альтернатив на этой выборке.')
add('LOAD-02 LOAD-02.RUNTIME',N,'recovery_4s recovery more load',jobs,'Две очереди, 24 срока, нагрузка 2 и 4 секунды','Сняты ограничение 30 в минуту, восстановление, задержки и ресурсы. Не определены длительная ёмкость и ожидание настоящего API.')
add('ADMIN-01',N,'core', 'seller_plugin/workspace_admin.py','Живые Chrome и Opera','Квота, права и журнал проверены частично. Нужны сводные метрики расходов, остановка и весь цикл администрирования.')
add('PUBLISH-01 PUBLISH-01.CONTRACT',N,'wire full_qa',server,'Получение реального списка MCP и схем','37 полных троек аннотаций. Открыта независимая оценка универсального обращения и исполнения программ для каталога.')
add('PUBLISH-02',N,'wire','catalog-draft','Манифесты и 5 + 3 сценария','Локальная сверка пройдена. Нет подтверждённых публичных документов, кабинета проверяющего, демонстрации и валидации порталом.')
add('PUBLISH-03 MIG-05',B,'',doc,'Независимая установка','Нужна публикация в каталоге и контрольный клиент.')
add('KZ-01 KZ-02 KZ-03 DUAL-01 RELEASE-02',B,'',doc,'Целевая площадка Казахстана','Домен sellerrum.kz вернул NXDOMAIN. Нужны DNS владельца, проверка размещения, передачи данных и согласованный выпуск общей версии.')
add('RELEASE-01',B,'full_qa',doc,'Порядок первого выпуска','Решением владельца Easyscript оставлен для QA. Публичный запуск перенесён на Казахстан через каталог. Строка сохранена для истории.')
add('L10N-01','FAIL','language parity shell discovery','seller_plugin/templates/seller_plugin/cabinet.html','Chrome и Opera, RU и KK, кабинет → о сервисе → кабинет → файлы → подключение','На 95e977e в обоих браузерах ссылка Sellrum туралы ведёт на /about/. После возврата язык сеанса изменяется с kk на ru. Две подписи остались русскими. Исправление проверять на своей версии.')
add('ONBOARD-03 ONBOARD-04',P,'native onboarding full_qa',auth,'Dot в облачном Chrome, OAuth Primary, пять вызовов из обычного ChatGPT и пять отдельных из Work','Пустой аккаунт без магазинов, DCR и активный доступ. Совпали ID, время, состояние linked и показания обеих поверхностей. Параметры OAuth вручную не потребовались.')
add('ONBOARD-01',B,'native discovery',auth,'Новая регистрация с подключением магазинов','Вход по приглашению выполнен. Магазины на Full QA не подключены. Нужна проверка самостоятельной регистрации с магазинами на обеих локалях.')
add('ONBOARD-02',N,'native onboarding',auth,'Независимая установка','Установка по приглашению и реальные обращения прошли. Открыты самостоятельный маршрут без приглашения и сравнение числа шагов.')
add('ONBOARD-05',P,'relink_kk oauth revoke',auth,'Временный отдельный аккаунт, два согласия и отзыв в ЛК, регрессия обновления','Кабинет сменил connected на unlinked и снова подтвердил новый ID. Исходный документ с тем же UUID, размером и SHA после нового OAuth. На копии проверены refresh и запрет после отзыва.')
add('ONBOARD-06',P,'diagnose relink_kk native',web,'Chrome и Opera RU/KK, диагностика ЛК и самостоятельная проверка','В обоих браузерах доступны разделы авторизации, прав магазинов и тарифа, а также запрос для самопроверки. Состояния pending, connected, unlinked проверены на живом кабинете.')
add('MIG-01 MIG-02 MIG-03 MIG-04 MIG-06 MIG-07 MIG-08 MIG-09 MIG-10',B,'cutover recovery_4s',doc,'Тестовый перенос на копии','Есть проверка схемы и восстановления. Владелец выбрал старт сразу в KZ. Перенос клиентских данных между площадками не проводился.')
add('CAP-01',N,'',doc,'Возможности поверхностей','Нет полного актуального реестра с проверкой каждой поверхности.')
add('FILE-02',P,'images',disk,'Оригинал и правка в генераторе ChatGPT Work, пакет из двух PNG','Оба PNG возвращены по частям. Имена, размеры, содержимое и SHA-256 совпали. Оба тестовых изображения убраны после проверки.')
add('FILE-03',P,'office cloud',disk,'Реальная квитанция CLOUD-04 в PDF, DOCX, XLSX, PPTX, TXT, CSV, JSON из Work','Прямой ввод через MCP и выдача оригиналов. Открыты все 7 документов, сверены 49 полей, байты и SHA-256. Суммарно 97 041 байт.')
add('FILE-01',B,'office images binary',disk,'Оригиналы от пользователя','Есть документы и изображения из Work. Нет серии исходных пользовательских вложений всех требуемых форматов.')
add('FILE-04',B,'fresh office cloud',disk,'Новый обычный чат, созданная в Work таблица XLSX и контрольный PNG','Сверены 7 полей, SHA-256 и обе заявленные квитанции XLSX. В журнале ещё одна выдача без установленного источника. Нужна проверка изображения в новом чате и доступности после истечения исходной ссылки.')
add('FILE-07',B,'fresh office images',disk,'Повторный ввод пользовательского оригинала','XLSX открыт через прямую выдачу. Резервный путь с оригиналом и повторным прикреплением пользователем ещё не пройден.')
add('FILE-06',N,'race disk',disk,'Проверки доступа и целостности','Отдельные проверки прав и целостности пройдены. Набор проверок входных файлов из разных аккаунтов не завершён.')
add('FILE-05',P,'race binary',disk,'PDF из Git, PNG двух браузеров, TSV. Два конкурента на одну ревизию','Для каждого формата одно обновление и один конфликт. ZIP сверены, восстановлены исходники, после перезапуска верны обе версии. Итог 0 байт.')
assert set(meta)=={c.removesuffix('.BASE') for children in plan['cases'].values() for c in children}
groups=[];audit=[];results={};aux=[]
for parent,children in plan['cases'].items():
 for case in children:
    key=case.removesuffix('.BASE')
    status,ids,impl,inp,detail=meta[key]
    assert (root/impl).exists() or (here/impl).exists()
    name,criterion=sources[key]
    files=['public/'+k+'.json' for k in ids]
    if parent.startswith('KZ-'):files.append('kz.log')
    if parent=='PUBLISH-02':files.append('catalog-draft/check.log')
    first=catalog[ids[0]] if ids else None
    record={'status':status}
    where='Easyscript, Full QA HTTPS' if 'full_qa' in ids[:1] else 'Easyscript, отдельная база'
    if ids and ids[0] in ('native','cloud','office','images','relink_kk','diagnose','fresh'):where={'fresh':'Full QA · новый обычный чат и Work','native':'Full QA · Dot, обычный ChatGPT и Work','cloud':'Full QA · Work Cloud','office':'Full QA · ChatGPT Work','images':'Full QA · ChatGPT Work','diagnose':'Full QA · Chrome и Opera','relink_kk':'Full QA · отдельный аккаунт, HTTPS и DCR'}[ids[0]]
    if ids and ids[0]=='scheduled_switch':where='Easyscript, временная база с переключением 95e977e → 49d428f → 95e977e'
    if status==P:
        assert ids and all(catalog[item]['exit_code']==0 for item in ids)
        receipt=dict(path=files[0],sha256=digest(here/files[0]))
        record.update(candidate=candidate,kind='live',exit_code=0,environment=where,run_id=first['run_id'],observed_at=first['time'],inputs=inp,expected=criterion,observed=detail,evidence=receipt)
    else:
        record['reason']=detail
    results[case]=record
    audit.append(dict(id=parent,case=case,source='../../'+name+'.tsv',implementation=impl,inputs=inp,expected=criterion,observed=detail,status=status,candidate=candidate,environment=where if ids else '—',primary_run=first['run_id'] if ids else '—',time=first['time'] if ids else '—',evidence=' '.join(files) or 'README.md',runs=' '.join(ids) or '—'))
 statuses={results[c]['status'] for c in children}
 state=next(x for x in ('FAIL',N,B,P) if x in statuses)
 groups.append(dict(id=parent,status=state,passed=sum(results[c]['status']==P for c in children),total=len(children),checks=' '.join(children)))
assert len(groups)==len(rows('release'))==96 and len(results)==123
tsv('matrix.tsv',audit)
tsv('requirements.tsv',groups)
def counts(data):return dict(collections.Counter(d['status'] for d in data))
print('checks',counts(audit),'requirements',counts(groups))
print('pass',[k for k,r in results.items() if r['status']==P])
def gate(label,cmd):
 proc=subprocess.run(['python3',*cmd],cwd=root,text=True,capture_output=True)
 (here/(label+'.log')).write_text(proc.stdout+proc.stderr)
 print((proc.stdout+proc.stderr).splitlines()[-1])
 assert proc.returncode==1 and 'NOT_ACCEPTED' in proc.stdout
for mode in ('full','tech'):
 subset={c:results[c] for children in read(mode+'.json')['cases'].values() for c in children}
 path=here/(mode+'-results.json')
 sig=digest(here/(mode+'.json'))
 dump(path,dict(candidate=candidate,plan_sha256=sig,results=subset))
 gates=['TECH'] if mode=='tech' else 'TECH RELEASE-1 CLOUD-FOLLOWUP KZ-INSTANCE CATALOG MIGRATION POST-FEEDBACK'.split()
 gate(mode+'-gate',['tools/check_release_acceptance.py','--candidate',candidate,*[arg for x in gates for arg in ('--gate',x)],'--plan',here/(mode+'.json'),'--plan-sha256',sig,'--results',path])
mgr=rows('manager-r6')
for row in mgr:
    key=row['id']
    file='shell' if key.startswith(('GUEST','SEO-')) else 'discovery' if key in ['MGR-03','INT-02'] else 'core'
    model=key in 'GUEST-03 GUEST-04 GUEST-06 GUEST-07 MGR-03 MGR-04 MGR-07 MGR-09 MGR-10 MGR-11 MGR-12 MGR-13 MGR-14 INT-05 INT-06'.split()
    release=key=='SEO-SITE-06'
    missing='Публичный домен не подключён.' if release else 'Нужны разрешённый источник модели и реальные квитанции на общей сборке.' if model else 'Не завершены все ветви и независимое ревью. Частичная регрессия в приложении.'
    path='public/'+file+'.json'
    row.update(status=B if release or model else N,candidate_sha=candidate,implementation='seller_plugin/public_site.py' if file=='shell' else 'seller_plugin/manager_views.py',observed=missing+' Открыто требование «'+row['criterion']+'»',run_id=catalog[file]['run_id'],evidence=digest(here/path)+' '+path)
tsv('manager.tsv',mgr)
gate('manager-gate',['tools/check_manager_acceptance.py','--candidate',candidate,'--evidence-dir',here,'--results',here/'manager.tsv'])
commands={key:'python -B -u probes/'+key+'.py' for key in 'wire parity mutation recovery recovery_4s atomic onboarding'.split()}
commands.update({k:'python -B -u probes/'+k+'.py "$R"' for k in 'binary race verify verify_more'.split()})
commands['more']=commands['verify_more']
commands.update(cutover='python tools/check_core_cutover.py',discovery='SELLRUM_REFRESH_COPY=1 SELLRUM_LOGIC_PROBE=full python tools/probe_direct_mcp.py',disk='python tools/probe_disk.py',quota='python tools/check_core_quota.py HEAD',control='python tools/check_core_quota.py HEAD',full_qa='python -B -u probes/full_qa.py',oauth='python tools/probe_direct_mcp.py')
for k in ['versions','load','cycle','revoke']:
 commands[k]=('SELLRUM_REVOKE_COPY=1 ' if k=='revoke' else '')+'python tools/probe_direct_mcp.py < "$R/'+k+'.jsonl"'
for k,port in [('core',19255),('shell',19254)]:
 commands[k]=f'python tools/test_manager_{k}.py --django-python "$PY" --evidence "$R/{k}" --port {port}'
commands.update(continuity='python -Bu ../l10n-01/continuity.py FIXTURES',scheduled_switch='python -Bu ../l10n-01/scheduled_switch.py FIXTURES',fresh='python -B probes/fresh_check.py плюс штатный поиск и выдача в отдельном чате',language='python -Bu ../l10n-01/check.py',relink_kk='python -B -u probes/relink_kk.py',diagnose='python -B -u probes/diagnose.py',native='Dot OAuth → ChatGPT → Work → журнал и кабинет',cloud='subscribe_to_events → schedule_saved_calculation → Work Cloud → update_subscription',office='probes/artifacts.py generate и check, save_attached_file(s), download_workspace_file',images='ImageGen → save_attached_files → read_workspace_file по 16 КиБ → cmp')
for key,item in catalog.items():
 path='public/'+key+'.json'
 aux.append(dict(run=key,command=commands[key],run_id=item['run_id'],started=item['time'],exit_code=item['exit_code'],candidate=item['candidate'],path=path,sha256=digest(here/path)))
tsv('runs.tsv',aux)
