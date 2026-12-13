(() => {
  const $=(s,r=document)=>r.querySelector(s);
  const form=$('#manager-config-form'), status=$('#source-status'), output=$('#manager-config-result');
  let current=JSON.parse($('#manager-config-data').textContent);
  const token=$('input[name=csrfmiddlewaretoken]',form).value;
  async function call(path,data){
    const r=await fetch('/manager/admin/'+path,{method:data===undefined?'GET':'POST',credentials:'same-origin',cache:'no-store',headers:data===undefined?{}:{'Content-Type':'application/json','X-CSRFToken':token},body:data===undefined?undefined:JSON.stringify(data)});
    const v=await r.json();if(!r.ok)throw Error(v.error||'http_'+r.status);return v;
  }
  function fill(v){current=v;for(const [k,val] of Object.entries(v)){const f=form.elements[k];if(f){if(f.type==='checkbox')f.checked=val===true;else f.value=val}}}
  fill(current);
  $('#admin-theme').addEventListener('click',()=>{document.documentElement.dataset.appearance=document.documentElement.dataset.appearance==='dark'?'light':'dark'});
  form.addEventListener('submit',async e=>{
    e.preventDefault();const b=$('button[type=submit]',form);b.disabled=true;
    const v={revision:current.revision,enabled:form.elements.enabled.checked};
    for(const k of ['source','model','effort','api_budget_usd','api_attempt_reserve_usd'])v[k]=form.elements[k].value;
    for(const k of ['daily_limit','actor_daily_limit','parallel_limit','max_provider_percent','max_output_tokens'])v[k]=Number(form.elements[k].value);
    try{const r=await call('config/',v);fill(r.config);output.textContent='Сохранено. Ревизия '+current.revision}
    catch(e){output.textContent='Не сохранено: '+e.message}
    finally{b.disabled=false}
  });
  function showSource(v){
    status.textContent='Состояние: '+(v.state||'не подтверждено')+(v.error?' · '+v.error:'')+(v.plan?' · '+v.plan:'');
    const models=$('#manager-model-list');models.replaceChildren();
    for(const m of v.models||[]){const o=document.createElement('option');o.value=m.id;models.append(o)}
    const limits=$('#source-limits');limits.replaceChildren();
    for(const row of v.limits||[]){const div=document.createElement('div');div.className='ga-quota';const p=document.createElement('p');p.textContent=row.name+' · осталось '+Math.max(0,100-row.usedPercent).toFixed(1)+'%'+(row.resetsAt?' · обновление '+new Date(row.resetsAt*1000).toLocaleString():'');const progress=document.createElement('progress');progress.max=100;progress.value=Math.max(0,100-row.usedPercent);div.append(p,progress);limits.append(div)}
    const device=$('#manager-device');device.hidden=!(v.state==='pending'&&v.verificationUrl==='https://auth.openai.com/codex/device'&&typeof v.userCode==='string');
    const a=$('#manager-device-url'),code=$('#manager-device-code');a.removeAttribute('href');a.textContent='';code.textContent='';
    if(!device.hidden){a.href=v.verificationUrl;a.textContent=v.verificationUrl;code.textContent=v.userCode}
  }
  async function overview(source){try{showSource(await call('overview/',{source}))}catch(e){status.textContent='Источник: '+e.message}}
  $('#source-overview').addEventListener('click',()=>overview(form.elements.source.value));
  $('#manager-device-check').addEventListener('click',()=>overview('codex-subscription'));
  document.querySelectorAll('[data-cli]').forEach(b=>b.addEventListener('click',async()=>{
    if(b.dataset.cli==='logout'&&!confirm('Отключить отдельный Codex Sellrum?'))return;
    b.disabled=true;try{showSource(await call('authorize/',{action:b.dataset.cli}));output.textContent='Настройки источника изменены. Перед редактированием настроек обновите страницу.'}
    catch(e){status.textContent=e.message}finally{b.disabled=false}
  }));
  document.querySelectorAll('form[data-credential]').forEach(f=>{
    const out=$('output',f);
    f.addEventListener('submit',async e=>{e.preventDefault();const key=f.elements.key.value;
      try{await call('credential/',{source:f.dataset.credential,key,remove:false});out.textContent='Ключ сохранён. Обновите страницу перед изменением конфигурации.'}
      catch(e){out.textContent=e.message}finally{f.elements.key.value=''}
    });
    $('[data-remove]',f).addEventListener('click',async()=>{if(!confirm('Удалить сохранённый ключ источника Sellrum?'))return;
      try{await call('credential/',{source:f.dataset.credential,key:'',remove:true});out.textContent='Ключ удалён. Обновите страницу.'}catch(e){out.textContent=e.message}
    });
  });
  const rf=$('#manager-report-form');
  async function report(){
    try{const r=await call('report/?'+new URLSearchParams(new FormData(rf)));
      for(const e of document.querySelectorAll('[data-summary]')){const k=e.dataset.summary;e.textContent=(k==='totalTokens'?r.summary.usage.totalTokens:r.summary[k])??'—'}
      const body=$('#manager-usage-rows');body.replaceChildren();
      for(const x of r.groups){const tr=document.createElement('tr');const vals=[x.source,x.model,x.mode,x.origin,x.purpose,x.attempts,x.usage.inputTokens,x.usage.cachedInputTokens,x.usage.outputTokens,x.usage.reasoningOutputTokens,x.usage.totalTokens,x.usageUnknown,x.apiCostUsd,x.avgDurationMs];for(const val of vals){const td=document.createElement('td');td.textContent=val??'—';tr.append(td)}body.append(tr)}
      $('#manager-event-counts').textContent=JSON.stringify({...r.events, guest_topics:r.guestTopics, source_diagnostics:r.sourceDiagnostics},null,2);
      $('#manager-history-count').textContent='Всего: '+r.historyCount;
      const history=$('#manager-admin-history');history.replaceChildren();
      for(const t of r.latest){const a=document.createElement('article');a.className='service-integration';const h=document.createElement('strong');h.textContent=t.mode+' · '+t.status+' · '+t.createdAt;const q=document.createElement('p');q.textContent=t.question;const z=document.createElement('p');z.textContent=t.answer||'Ответ отсутствует';a.append(h,q,z);history.append(a)}
      $('#manager-report-result').textContent='Отчёт обновлён';
    }catch(e){$('#manager-report-result').textContent=e.message}
  }
  rf.addEventListener('submit', event => {
    if (event.submitter?.name === 'download') return;
    event.preventDefault();
    report();
  });
  report();
  document.querySelectorAll('form[data-customer-quota]').forEach(f=>f.addEventListener('submit',async e=>{
    e.preventDefault();const n=Number(f.elements.limit_bytes.value);
    if(!Number.isSafeInteger(n)||n<0||!confirm('Изменить квоту рабочего пространства этого клиента?'))return;
    try{const r=await call('customers/'+f.dataset.customerQuota+'/quota/',{expected:Number(f.dataset.expected),limit_bytes:n,confirmed:true});f.dataset.expected=String(r.quota.limit_bytes);$('output',f).textContent='Сохранено: '+r.quota.limit_bytes+' байт'}
    catch(e){$('output',f).textContent=e.message}
  }));
  document.querySelectorAll('form[data-ticket]').forEach(f=>f.addEventListener('submit',async e=>{e.preventDefault();try{const r=await call('tickets/'+f.dataset.ticket+'/',{status:f.elements.status.value});$('output',f).textContent='Сохранено: '+r.status}catch(e){$('output',f).textContent=e.message}}));
})();
