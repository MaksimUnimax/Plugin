from pathlib import Path
import csv,json,collections,hashlib,urllib.parse,itertools
b=Path('/var/tmp/sellrum-seo-2026-12-08'); src=b/'classified-r2'; out=b/'final-r3'; out.mkdir(exist_ok=True)
def load(p):return list(csv.DictReader(p.open(encoding='utf-8'),delimiter='\t'))
def save(name,rows,fields=None):
 p=out/name
 with p.open('w',encoding='utf-8',newline='') as f:
  w=csv.DictWriter(f,fieldnames=fields or list(rows[0]),delimiter='\t',lineterminator='\n',extrasaction='raise');w.writeheader();w.writerows(rows)
 return p
rows=load(src/'universe.tsv');assert len(rows)==2827 and len(set(r['phrase'] for r in rows))==2827
ids={r['quote_id']:r for r in rows if r['quote_id']}; byphrase={r['phrase']:r for r in rows}
dec=json.loads((b/'editorial-decisions-r3.json').read_text());ass=json.loads((b/'serp-assessments-r3.json').read_text())
changes=[]
def change(r,state=None,family=None,reason=None):
 before={k:r[k] for k in ('state','family','reason')}
 if state:r['state']=state
 if family:r['family']=family
 if reason:r['reason']=reason
 after={k:r[k] for k in before}
 if before!=after:changes.append({'quote_id':r['quote_id'],'phrase':r['phrase'],**{'old_'+k:v for k,v in before.items()},**{'new_'+k:v for k,v in after.items()}})
for id,reason in dec['exclude'].items():
 assert id in ids,id; change(ids[id],'EXCLUDED',reason=reason)
for id,reason in dec['hold'].items():
 assert id in ids,id;change(ids[id],'REVIEW',reason=reason)
for id,family in dec['move'].items():
 assert id in ids,id;change(ids[id],family=family)
for id,(family,reason) in dec['promote'].items():
 assert ids[id]['quote_state']=='POSITIVE';change(ids[id],'WORKING',family,reason)
plan=json.loads((b/'serp-and-supplement-plan.json').read_text())
positions=load(src/'serp-positions.tsv'); assert len(positions)==460
groups=collections.defaultdict(list)
for p in positions:groups[p['id']].append(p)
assert len(groups)==46
byass={r['id']:r for r in ass}; assert set(groups)==set(byass)
for r in rows:r.update(serp_id='',observed_intent='',page_candidate='',page_owner='HOLD')
serp=[]
for q in plan['serp']:
 id=q['id']; p=sorted(groups[id],key=lambda x:int(x['rank']));assert len(p)==10 and [int(x['rank']) for x in p]==list(range(1,11))
 a=byass[id]; phrase=q['phrase'].strip().lower()
 assert phrase in byphrase,(id,phrase)
 r=byphrase[phrase]; r.update(serp_state='CHECKED',serp_id=id,observed_intent=a['observed_intent'],page_candidate=a['page_candidate'])
 serp.append({'id':id,'phrase':phrase,'family':q['family'],'state':r['state'],'quote_count':r['quote_count'],'positions':len(p),'observed_intent':a['observed_intent'],'page_candidate':a['page_candidate'],'assessment':a['assessment'],'evidence_file':'serp-positions.tsv','page_owner':'HOLD'})
# Every raw frequency stays exactly the same.
old=load(src/'universe.tsv')
for before,after in zip(old,rows):
 for k in ['phrase','broad_count','broad_observations','association_counts','quote_count','quote_state','quote_id','quote_request_id','seed_ids','direct_ids','association_ids','discovery_scope']:
  assert before[k]==after[k],(before['phrase'],k)
working=[r for r in rows if r['state']=='WORKING'];review=[r for r in rows if r['state']=='REVIEW'];excluded=[r for r in rows if r['state']=='EXCLUDED']
assert len(working)+len(review)+len(excluded)==len(rows)
assert all(r['quote_state']=='POSITIVE' and int(r['quote_count'])>0 for r in working)
assert sum(r['serp_state']=='CHECKED' for r in rows)==46
assert all(r['page_owner']=='HOLD' for r in rows)
def canonical(url):
 u=urllib.parse.urlsplit(url);host=u.netloc.lower().removeprefix('www.');q=urllib.parse.parse_qsl(u.query,keep_blank_values=True)
 q=sorted((k,v) for k,v in q if not k.lower().startswith('utm_') and k.lower() not in ('yclid','gclid','fbclid'))
 return host+(u.path.rstrip('/') or '/')+('?' + urllib.parse.urlencode(q) if q else '')
pairs=[]
for a,c in itertools.combinations(sorted(groups),2):
 x={canonical(p['url']) for p in groups[a] if p['url']};y={canonical(p['url']) for p in groups[c] if p['url']}
 n=len(x&y);union=len(x|y)
 pairs.append({'a':a,'b':c,'common_urls':n,'jaccard':round(n/union,6) if union else 0,'a_page_candidate':byass[a]['page_candidate'],'b_page_candidate':byass[c]['page_candidate']})
assert len(pairs)==1035
save('universe.tsv',rows);save('working-core.tsv',working);save('review.tsv',review);save('excluded.tsv',excluded)
save('editorial-delta.tsv',changes);save('serp-intents.tsv',serp);save('serp-positions.tsv',positions);save('serp-overlap.tsv',pairs)
pagemap=[]
for page in sorted(set(a['page_candidate'] for a in ass)):
 items=[r for r in serp if r['page_candidate']==page]
 pagemap.append({'page_candidate':page,'serp_ids':','.join(x['id'] for x in items),'exact_queries':' | '.join(x['phrase'] for x in items),'observed_intents':','.join(x['observed_intent'] for x in items),'status':'PROPOSED_NOT_ASSIGNED','boundary':'Requires exact supported product scenario; no publish without accepted page ownership.'})
save('page-candidates.tsv',pagemap)
stats={'universe':len(rows),'working':len(working),'review':len(review),'excluded':len(excluded),'measured':sum(bool(r['quote_id']) for r in rows),'positive':sum(r['quote_state']=='POSITIVE' for r in rows),'missing_numeric':sum(r['quote_state']=='MISSING_NUMERIC' for r in rows),'family_counts':dict(collections.Counter(r['family'] for r in working)),'intent_counts':dict(collections.Counter(r['intent'] for r in working)),'exact_serp_queries':len(serp),'positions':len(positions),'overlap_pairs':len(pairs),'candidate_pages':len(pagemap),'editorial_delta_events':len(changes),'all_original_frequency_and_lineage_fields_preserved':True,'accepted_page_owners':0,'status':'WORKING_CORE_AND_REPRESENTATIVE_SERP_COMPLETE; FINAL_PAGE_OWNERSHIP_HOLD'}
(out/'qa.json').write_text(json.dumps(stats,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
print(json.dumps(stats,ensure_ascii=False))
print('PAIR_MAX',sorted(pairs,key=lambda r:r['common_urls'],reverse=True)[:12])
print('TOP',[(r['phrase'],r['quote_count'],r['family']) for r in sorted(working,key=lambda r:int(r['quote_count']),reverse=True)[:18]])
