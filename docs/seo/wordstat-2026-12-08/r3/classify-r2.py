#!/usr/bin/env python3
"""Sellrum semantic triage R2. All counts come from the saved provider responses.
WORKING = relevant research keyword, not a production claim or final landing-page decision.
"""
import csv,json,hashlib,collections,pathlib,re,sys
B=pathlib.Path(sys.argv[1]); O=B/'classified-r2';O.mkdir(exist_ok=True)
def norm(s):return ' '.join(str(s).lower().split())
def checked(p):
 r=json.loads(p.read_text());assert hashlib.sha256(r['response_body'].encode()).hexdigest()==r['response_sha256'],p
 return r,json.loads(r['response_body'])
def rx(s):return re.compile(s,re.I)
U={};quotes={};orig=set();supp=set();errors=[]
def row(q):
 q=norm(q)
 if q not in U:U[q]={'phrase':q,'seed':[],'direct':[],'assoc':[]}
 return U[q]
def add(q,k,id,count):
 if not norm(q):return
 row(q)[k].append({'id':id,'count':int(count) if count is not None else None})
for p in sorted((B/'raw').glob('SR-???.json')):
 r,d=checked(p);assert r['http_status']==200
 add(r['request']['phrase'],'seed',r['id'],d.get('totalCount'))
 for key,k in [('results','direct'),('associations','assoc')]:
  for x in d.get(key,[]):add(x['phrase'],k,r['id'],x.get('count'))
orig=set(U);assert len(orig)==2800, len(orig)
for p in sorted((B/'quote').glob('SQ-????.json')):
 r,d=checked(p);assert r['http_status']==200
 q=norm(r['request']['phrase'][1:-1]);assert q in U and q not in quotes
 quotes[q]=(r['id'],d.get('totalCount'),r.get('request_id') or '')
assert len(quotes)==2157
plan=json.loads((B/'serp-and-supplement-plan.json').read_text())
for x in plan['supplement']:
 q=norm(x['phrase']);supp.add(q);row(q)
 p=B/'r2-raw'/(x['id']+'-wide.json')
 if p.exists():
  r,d=checked(p);assert r['http_status']==200 and norm(r['request']['phrase'])==q
  add(q,'seed',r['id'],d.get('totalCount'))
  # This bounded supplement measures requested seeds only. Keep returned expansions in raw evidence.
 p=B/'r2-raw'/(x['id']+'-quote.json')
 if p.exists():
  r,d=checked(p);assert r['http_status']==200 and norm(r['request']['phrase'][1:-1])==q and q not in quotes
  quotes[q]=(r['id'],d.get('totalCount'),r.get('request_id') or '')
 assert q in quotes,('missing supplement quote',q)
 assert U[q]['seed'] or U[q]['direct'],('missing supplement wide',q)
market=rx(r'маркетпл[еэ]йс|ва[ий]лдбер|валбер|вилдбер|вальдбер|wildberries|(?<!\w)(?:wb|вб|ozon|озон\w*|seller|селлер\w*)(?!\w)')
seller=rx(r'продавц|селлер|seller|магазин\w*\s+(?:на|для)|кабинет|товар\w*\s+на')
ai=rx(r'\b(?:ии|ai|gpt|chatgpt)\b|нейросет|нейроагент|нейроассистент')
role=rx(r'\b(?:менеджер|сотрудник|помощник|ассистент|дизайнер|аналитик|бухгалтер|специалист)\w*\b')
role_noun=rx(r'\b(?:менеджер[ауыов]*|сотрудник[ауыов]*|помощник[ауыов]*|дизайнер[ауыов]*|аналитик|аналитики|аналитикам|аналитиков|бухгалтер[ауыов]*|специалист[ауыов]*)\b')
hire=rx(r'наня[тл]|ищу\s+(?:менеджер|дизайнер|бухгалтер|аналитик|специалист|сотрудник)|найти\s+(?:менеджер|дизайнер|бухгалтер|аналитик|специалист|сотрудник)|подбор\s+(?:менеджер|сотрудник|специалист)|\bуслуг\w*\b|аутсорс|заказат[ь]|под ключ|ведение\s+(?:магазин|кабинет)|\b(?:бухгалтер|менеджер|аналитик|дизайнер|специалист)\s+для\s+(?:селлер|продавц)')
job=rx(r'ваканси|резюме|зарплат|без опыта|сколько зарабатыва|заработок|как зарабатыва|как заработать|можно ли заработать|как стать|трудоустро|подработ|фриланс|портфолио|(?:поиск|найти|искать|брать|где брать|где искать)\s+(?:клиент|заказчик|заказ[ыо]|работ)|(?:клиент|заказчик)\w*\s+для\s+(?:инфограф|дизайн)|продать\s+инфограф|работа\s+(?:для\s+)?(?:дизайнер|аналитик|менеджер|инфограф)|(?:дизайнер|аналитик|менеджер|инфографик|карточк)\w*.*\b(?:работа|удал[её]нно)\s*$|удал[её]нная\s+работа|работа\s+(?:в\s+)?(?:ozon|озон|wildberries|вайлдберриз)\s*$')
course=rx(r'\bкурс[ыаоев]*\b|\bшкола\b|диплом|учебн\w*\s+центр|обучение\s+на\s+(?:дизайнер|менеджер|аналитик)|платное обучение|скиллбокс|skillbox|бруноям|нетологи')
learn=rx(r'\bобучени[еяю]\b|учиться|учебник|уроки')
guide=rx(r'^(?:как|что такое|что делает|что значит|почему|зачем|для чего|где|когда|чем|сколько стоит|можно ли)\b|инструкци|пошагов|примеры|шаблон')
compare=rx(r'сравнен|альтернатив|аналог|лучши|рейтинг|топ\s+(?:сервис|нейросет)|обзор')
foreign_mp=rx(r'\b(?:amazon|ebay|avito|авито|aliexpress|алиэкспресс|temu|lamoda|ламода|megamarket|мегамаркет|сбермегамаркет|kaspi|каспи)\b|яндекс\s*маркет|яндексмаркет')
foreign_sw=rx(r'(?<!\d)1\s*[сc](?=\W|$|\d)|битрикс|мой\s*склад|контур\s+(?:эльба|маркет|fbs)|(?:браузерн\w+\s+)?расширени\w*|встроенн\w+\s+плагин\s+для\s+браузер')
brands=rx(r'\b(?:mpstats|мпстатс|мпстат|маркет\s*гуру|мастер\s+гуру|marketguru|moneyplace|маниплейс|eggheads|sellerfox|sellmonitor|sellstat|sellerstats|селлерстат|selleralert|jafo|mpmanager|mp\s+manager|маяк|mayak|flyvi|флайви|фигма|figma|canva|канва|octoport|октопорт|deepseek|claude|wildbox|вайлдбокс|меркатус|mercatus|shopstat|шопстат|stat4market|sales\s+finder|xway|easy\s+commerce|codemp|wonder\s+card|вб\s+кард|behance|пинтерест|pinterest|фотошоп|photoshop|супа|supа|астра|точка\s+(?:банк|аналитика)|промп\s+рф|миг\s+клик|мрстат|дамир\s+халилов)\b')
consumer=rx(r'интернет\s+магазин|промокод|подарочн\w+\s+карт|кредитн\w+\s+карт|озон\s+банк|банк\s+озон|рассрочк|постоплат|вау\s+(?:балл|цен)|виш\s*лист|вишлист|постамат|майтим|(?:озон|ozon)\s+(?:джоб|job|медика|рокет|химия|fresh|селект|select|профит|финанс|пэй|бай|кэмп)|\b(?:пвз|ппз)\b|пункт\w*\s+выдач|турбо\s+смена|платежн\w+\s+стикер|карт[ауы]\s+озон|карт[ауы]\s+озона|(?:добавить|привязать|оформить|получить|заказать|дизайн)\s+\w*\s*карт(?:у|ы|а)\b|(?:озон|ozon)\s+карт(?:а|ы|у)\b|(?:отменить|отключить|выйти из)\s+.*(?:подписк|клуб)|(?:купить|заказать)\s+(?:\S+\s+){0,3}(?:на|в)\s+(?:валбер|вайлдбер|wildberries|озон|ozon)\w*|^(?:купить на|купить в)\s|(?:валбер|вайлдбер|wildberries|озон|ozon)\w*\s+купить\b|каталог\s+(?:валбер|вайлдбер|wildberries)|сумму\s+выкупа\s+на\s+озон|как\s+написать\s+отзыв|сколько стоит отправить посылку|оформить посылку|доставка через озон|озон\s+часы работы|основатель\s+озон|кто\s+рекламирует\s+озон|озон\s+реклама\s+по\s+телевизору|реферальная программа озон|как рекламировать товары с озон в вк|купить подписку на chatgpt|оплат\w*\s+chatgpt|маркетплейс\s+плагинов\s+для\s+chatgpt|посредник\w*\s+для\s+оплаты|(?:озон|ozon)\s+доставка\s+api|\bozon delivery api\b|ресейл|пфц\s+вайлдбер')
nav=rx(r'\bhttps?\b|\bwww\b|официальн\w+\s+сайт|(?:api\s+(?:seller\s+)?ozon|api\s+wildberries)\s+ru\b|(?:озон|ozon|wb|wildberries)\s+(?:личный|селлерс|экстранет|id|моя страница)\b|вб\s+партнерс|(?:войти|вход|скачать|установить)\s+(?:в\s+)?(?:озон|ozon|валбер|вайлдбер|wildberries)\b|(?:озон|ozon|валбер|вайлдбер|wildberries)\w*\s+(?:войти|скачать|установить)\b')
content=rx(r'инфографик|карточ|фото(?:граф|сесси| |$)|картинк|изображен|описани[ея]\s+(?:для\s+)?товар|seo\s+(?:оптимизац|продвижен|карточ)|нейрофотосесси|слайд\w*\s+для\s+маркетплейс')
finance=rx(r'бухгалтер|налог|ндс|усн|уч[её]т|себестоимост|прибыл|юнит[\s-]*экономик|финансов|расход|доход|рентабельност|взаиморасч|отч[её]т\s+о\s+реализац|сверк|калькулятор|комисси|выручк')
ads=rx(r'биддер|реклам|(?<!\w)дрр\b|ставк|performance|продвижен|поисков\w+\s+кластер')
price=rx(r'репрайсер|ценообразован|(?:управлен|изменен|автоматизац|контрол|мониторинг)\w*\s+(?:\w+\s+){0,2}цен|цен[аыу]\s+конкурент')
stock=rx(r'остатк|поставк|склад|прогнозир|фбс|\bfbs\b|\bfbo\b|отгрузк|синхронизац\w*\s+запас|логистик|инвентаризац')
reviews=rx(r'ответ\w*\s+(?:на\s+)?отзыв|автоответ|отзыв\w*\s+(?:клиент|покупател)|вопрос\w*\s+покупател|анализ\w*\s+отзыв|api\s+отзывы')
external=rx(r'конкурент|анализ\w*\s+ниш|аналитик\w*\s+ниш|поиск\w*\s+ниш|подбор\s+товар|выбор\s+товар|анализ\w*\s+рынк|аналитик\w*\s+рынк|что продавать|внешн\w+\s+аналитик|аналитик\w*\s+спрос|самые продаваемые товары')
auto=rx(r'автоматизац|скрипт|\bapi\b|бот\b|уведомлен|интеграц')
analytics=rx(r'аналитик|анализ|статистик|отч[её]т|продаж|заказ|возврат|выкуп')
mcp=rx(r'\b(?:mcp|chatgpt|gpt)\b')
svc=rx(r'сервис|программ|инструмент|платформ|помощник')
generic_guide=rx(r'как\s+(?:начать\s+)?(?:работать|продавать|торговать|выйти|стать продавцом)|что делает\s+менеджер|обязанност\w*\s+менеджер|как\s+работает\s+маркетплейс')
foreign_uncertain=rx(r'угроза ии агент|аналитика\s+(?:акций|по акциям|по сделкам)\s+(?:ozon|озон|wildberries)|инвестор|озон дата|ozon data|аналитика premium|аналитика plus|бренд\w*\s+аналитик|платформа\s+для\s+инвест|консультация\s+юрист|почему маркетплейсы не платят налоги|отсрочк\w*\s+по?\s*налог|налог на товары с маркетплейсов|плата\s+за\s+вход|биржа\s+инфограф|заказы на инфографику|инфографика.*\bпоиск$|инфографика.*\bгде найти$|фото.*\bпечать|подбор товаров из китая|посредник|маркировк|честный знак|документооборот|электронн\w+\s+подпис')
def family(q):
 # Content, finance, seller operations take precedence over technology words.
 if mcp.search(q) and rx(r'\bmcp\b|подключ|интеграц|плагин|\bapi\b').search(q):return 'MCP'
 if hire.search(q) and rx(r'менеджер|сотрудник|специалист\s+по\s+работе|ведение\s+(?:магазин|кабинет)').search(q):return 'MANAGER'
 if generic_guide.search(q):return 'GUIDE'
 if reviews.search(q):return 'REVIEWS'
 if content.search(q):return 'CONTENT'
 if finance.search(q):return 'FINANCE'
 if external.search(q):return 'MARKET'
 if price.search(q):return 'PRICE'
 if stock.search(q):return 'STOCK'
 if ads.search(q):return 'ADS'
 if auto.search(q):return 'AUTO'
 if rx(r'менеджер|сотрудник|помощник|ведение\s+(?:магазин|кабинет)').search(q) and not ai.search(q):return 'MANAGER'
 if analytics.search(q) and not rx(r'как начать\s+(?:работать|продавать)').search(q):return 'ANALYTICS'
 if mcp.search(q):return 'MCP'
 if ai.search(q):return 'AI'
 if svc.search(q):return 'COMPARE' if compare.search(q) else 'AUTO'
 if guide.search(q):return 'GUIDE'
 return 'UNASSIGNED'
def classify(q,entry,n):
 f=family(q);direct=bool(entry['seed'] or entry['direct']) or q in supp
 em=bool(hire.search(q)); info=bool(guide.search(q)); cmp=bool(compare.search(q))
 intent='INFORMATIONAL' if info else 'EMPLOYER_SERVICE' if em else 'COMPARISON' if cmp else 'COMMERCIAL_OR_TASK'
 tags=[]
 if ai.search(q):tags.append('AI')
 if mcp.search(q):tags.append('MCP')
 if em:tags.append('SERVICE')
 if info:tags.append('GUIDE')
 if rx(r'бесплатн').search(q):tags.append('FREE')
 if cmp:tags.append('COMPARISON')
 def ret(s,why,i=intent):return s,f,i,why,','.join(tags)
 if q in ('sellrum','селлрум','селлерум'):return ret('BRAND','own_brand','NAVIGATION')
 if job.search(q) and not (em and not rx(r'ваканси|резюме|без опыта|как стать|как заработать|заработок|поиск клиент|найти заказчик').search(q)):return ret('EXCLUDED','explicit_job_or_freelancer_acquisition','JOB_SEEKER')
 if course.search(q) and not (info and not rx(r'курс|школа|учебн\w*\s+центр|диплом').search(q)):return ret('EXCLUDED','explicit_course_search','COURSE_OR_CAREER')
 if foreign_mp.search(q):return ret('REVIEW' if cmp and market.search(q) else 'EXCLUDED','cross_platform_comparison' if cmp else 'unsupported_marketplace_referent','OTHER_PLATFORM')
 if foreign_sw.search(q):return ret('REVIEW' if cmp else 'EXCLUDED','other_software_comparison' if cmp else 'explicit_other_software_or_browser_extension','OTHER_SOFTWARE')
 if brands.search(q):return ret('REVIEW' if cmp else 'EXCLUDED','named_comparison_requires_serp' if cmp else 'named_third_party_product','FOREIGN_NAVIGATION')
 if consumer.search(q):return ret('EXCLUDED','explicit_consumer_pvz_or_unrelated','CONSUMER_OR_OTHER')
 if nav.search(q):return ret('REVIEW','official_endpoint_or_login_not_clear_product_intent','TECH_NAVIGATION')
 if n is None or n<=0:return ret('REVIEW','not_measured' if q not in quotes else 'no_numeric_positive_quote')
 if learn.search(q) and not info and not em:return ret('REVIEW','training_intent_needs_disambiguation','TRAINING_OR_GUIDE')
 if foreign_uncertain.search(q):return ret('REVIEW','task_or_source_boundary_unresolved')
 if role_noun.search(q) and not (em or info or ai.search(q) or svc.search(q) or auto.search(q)):return ret('REVIEW','human_hiring_vs_job_or_tool','ROLE_AMBIGUITY')
 if f=='UNASSIGNED':return ret('REVIEW','insufficient_seller_task')
 if not market.search(q):
  if not (direct and ((f=='CONTENT' and rx(r'товар').search(q)) or (f=='REVIEWS' and rx(r'нейросет|автоответ').search(q)))):return ret('REVIEW','marketplace_context_not_explicit')
 if f=='AUTO' and rx(r'\bapi\b').search(q) and not rx(r'автоматизац|подключ|интеграц|скрипт|chatgpt|mcp|сервис|программ|работа\s+с\s+api').search(q):return ret('REVIEW','api_docs_vs_seller_workflow','TECH_OR_DEVELOPER')
 if f=='GUIDE' and not generic_guide.search(q):return ret('REVIEW','guide_seller_intent_unresolved')
 if not direct:
  # Associations are leads, not default KEEP. Admit only explicit and verifiable seller tasks.
  clear=bool(seller.search(q) and (content.search(q) or finance.search(q) or analytics.search(q) or ads.search(q) or stock.search(q) or auto.search(q))) or bool(generic_guide.search(q)) or bool(em and role.search(q)) or bool(rx(r'калькулятор\s+(?:прибыли|юнит)|почему\s+упали\s+продажи').search(q))
  if not clear:return ret('REVIEW','association_only_requires_context')
 if f=='ANALYTICS' and rx(r'\bаналитик\s+(?:маркетплейсов|ozon|wildberries|вайлдберриз|озон)\s*$').search(q) and not (em or ai.search(q) or svc.search(q)):return ret('REVIEW','human_hiring_vs_job_or_tool','ROLE_AMBIGUITY')
 if f=='MANAGER' and not (em or info):return ret('REVIEW','human_hiring_vs_job_or_tool','ROLE_AMBIGUITY')
 if f=='MCP' and rx(r'\b(?:ru|server)\b').search(q) and not rx(r'сервер|server|интеграц').search(q):return ret('REVIEW','technical_navigation_referent')
 if f=='MARKET':boundary='source_limited_external_intelligence'
 elif f=='FINANCE':boundary='verify_complete_inputs_and_applicable_law'
 elif f in ('ADS','PRICE','STOCK','REVIEWS','AUTO','CONTENT'):boundary='verify_endpoint_permission_and_product_readiness'
 elif f=='MCP':boundary='verify_supported_chatgpt_surface_and_referent'
 else:boundary='serp_intent_and_product_fit_to_verify'
 return ret('WORKING',boundary)
rows=[]
for q,e in U.items():
 qid,val,rid=quotes.get(q,('','', ''));n=int(val) if val not in (None,'') else None
 a={x['count'] for x in e['seed'] if x['count'] is not None};d={x['count'] for x in e['direct'] if x['count'] is not None};asv={x['count'] for x in e['assoc'] if x['count'] is not None}
 preferred=a or d;wide=next(iter(preferred)) if len(preferred)==1 else None
 s,f,i,why,tags=classify(q,e,n)
 rows.append(dict(phrase=q,state=s,family=f,intent=i,reason=why,tags=tags,broad_count=wide,broad_observations=','.join(map(str,sorted(a|d))),association_counts=','.join(map(str,sorted(asv))),quote_count=n,quote_state=('UNMEASURED' if not qid else 'MISSING_NUMERIC' if n is None else 'POSITIVE' if n>0 else 'ZERO'),quote_id=qid,quote_request_id=rid,seed_ids=','.join(sorted({x['id'] for x in e['seed']})),direct_ids=','.join(sorted({x['id'] for x in e['direct']})),association_ids=','.join(sorted({x['id'] for x in e['assoc']})),discovery_scope='BASE' if q in orig else 'SUPPLEMENT_SEED',serp_state='NOT_RUN',page_owner='HOLD'))
rows.sort(key=lambda r:(r['state']!='WORKING',r['family'],-(r['quote_count'] or 0),r['phrase']))
lookup={r['phrase']:r for r in rows}
assert len(rows)==len(U)==len(lookup)==len(orig|supp)
assert sum(bool(r['quote_id']) for r in rows)==len(quotes)
core=[r for r in rows if r['state']=='WORKING']
assert all(r['quote_count'] is not None and r['quote_count']>0 for r in core)
assert all(r['page_owner']=='HOLD' for r in rows)
checks={}
for q in ['кто рекламирует озон','кто рекламирует озон по телевизору','реферальная программа озон','купить подписку на chatgpt для маркетплейсов','дизайнер карточек для маркетплейсов вакансии','клиенты для инфографике инфографика маркетплейсов','карточки товаров для маркетплейсов создание работа','ozon доставка api','сервис для селлеров яндекс маркета','маяк аналитики маркетплейсов','инфографика для маркетплейсов найти заказчиков','как сделать портфолио для инфографики для маркетплейс']:
 assert q in lookup,q;checks[q]=lookup[q]['state'];assert checks[q]!='WORKING',(q,checks[q])
for q in ['создание карточек товаров для маркетплейсов','инфографика для маркетплейсов','бухгалтерия для маркетплейсов','ии агент для маркетплейсов','нанять менеджера маркетплейсов','услуги менеджера маркетплейсов','как начать работать с маркетплейсами','сервис для работы с маркетплейсами','калькулятор прибыли вб','анализ ниши для маркетплейсов','mcp ozon']:
 assert q in lookup,q;checks[q]=lookup[q]['state'];assert checks[q]=='WORKING',(q,checks[q],lookup[q]['reason'])
def write(name,rs):
 with (O/name).open('w',encoding='utf-8',newline='') as h:
  w=csv.DictWriter(h,fieldnames=list(rows[0]),delimiter='\t',lineterminator='\n');w.writeheader();w.writerows(rs)
write('universe.tsv',rows);write('core.tsv',core);write('review.tsv',[r for r in rows if r['state']=='REVIEW'])
states=collections.Counter(r['state'] for r in rows);families=collections.Counter(r['family'] for r in core)
summary={'base_phrases':len(orig),'supplement_seeds':len(supp),'new_unique_supplement_seeds':len(supp-orig),'unique':len(rows),'measured':len(quotes),'positive':sum(r['quote_state']=='POSITIVE' for r in rows),'missing':sum(r['quote_state']=='MISSING_NUMERIC' for r in rows),'states':dict(states),'families':dict(families),'intents':dict(collections.Counter(r['intent'] for r in core)),'qa_examples':checks,'top':{fam:[{'phrase':r['phrase'],'quote_count':r['quote_count'],'wide':r['broad_count'],'intent':r['intent']} for r in sorted([z for z in core if z['family']==fam],key=lambda z:-z['quote_count'])[:8]] for fam in sorted(families)}}
(O/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n')
print(json.dumps(summary,ensure_ascii=False))
