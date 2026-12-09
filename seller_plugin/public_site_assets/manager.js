(() => {
  const $=(s,root=document)=>root.querySelector(s);
  const form=$('#manager-form'), support=$('#manager-support-form');
  async function post(path,data,scope){
    const token=$('input[name=csrfmiddlewaretoken]',scope)?.value;
    const r=await fetch(path,{method:'POST',credentials:'same-origin',cache:'no-store',headers:{'Content-Type':'application/json','X-CSRFToken':token||''},body:JSON.stringify(data)});
    let result;
    try{result=await r.json()}catch{throw Error('http_'+r.status)}
    if(!r.ok)throw Error(result.error||'http_'+r.status);
    return result;
  }
  const codes={manager_unavailable:'Менеджер пока недоступен. Обычные разделы и поддержка работают.',
    manager_data_not_authorized:'Обработка сообщений пока не разрешена.',private_or_disallowed:'Запрос отклонён защитой. Не отправляйте секреты.',
    provider_unconfirmed:'Ответ источника не подтверждён. Автоматического повтора не будет.',daily_limit:'Достигнут лимит запросов.',
    parallel_limit:'Все доступные места очереди заняты.',conversation_busy:'Предыдущий запрос ещё не подтверждён.',
    budget_limit:'Исчерпан установленный бюджет.',source_not_connected:'Источник не подключён.',rate_limited:'Слишком много запросов.',
    access_changed:'Сессия изменилась. Обновите страницу.'};
  const message=e=>codes[e.message]||('Операция не подтверждена: '+e.message);
  if(form){
    const question=$('#guest-question'),send=$('.guest-send',form),consent=$('#manager-consent'),notice=$('#manager-notice'),list=$('#manager-history'),adopt=$('#manager-adopt');
    let ready=false,busy=false,pending=null;
    const controls=()=>{question.disabled=!ready||busy;send.disabled=!ready||busy||!consent.checked};
    function row(label,txt,cls){
      const div=document.createElement('div');div.className=cls;
      const h=document.createElement('strong');h.textContent=label;
      const p=document.createElement('p');p.textContent=txt; p.style.whiteSpace='pre-wrap';
      div.append(h,p);list.append(div);
    }
    async function refresh(){
      const r=await fetch('/manager/state/',{credentials:'same-origin',cache:'no-store'});
      if(!r.ok)throw Error('http_'+r.status);
      const s=await r.json();
      ready=s.available===true;
      list.replaceChildren();
      for(const t of s.history||[]){
        row('Вы',t.question,'guest-question');
        if(t.status==='completed')row('Менеджер Sellrum',t.answer,'guest-answer');
        else row('Статус',codes[t.error]||t.status,'guest-status');
        if(t.proposal){
          const p=t.proposal, box=document.createElement('div');box.className='guest-diagnostic';
          const label=document.createElement('strong');label.textContent='Предложение: '+({navigate:'открыть раздел',set_language:'сменить язык',support_draft:'создать обращение'}[p.kind]||p.kind);
          const text=document.createElement('p');text.textContent=p.params.text||p.params.section||p.params.language||'';text.style.whiteSpace='pre-wrap';
          box.append(label,text);
          if(p.status==='pending'){
            const b=document.createElement('button');b.type='button';b.textContent='Подтвердить';
            b.addEventListener('click',async()=>{
              if(!confirm('Выполнить показанное действие?'))return;b.disabled=true;
              try{const a=await post('/manager/actions/'+p.id+'/confirm/',{confirmed:true},form);
                if(a.result.location){const u=new URL(a.result.location,location.origin);if(u.origin===location.origin)location.assign(u.href);return}
                if(a.result.language){const u=new URL(location.href);u.searchParams.delete('lang');location.assign(u.href);return}
                await refresh();
              }catch(e){notice.textContent=message(e);b.disabled=false}
            });box.append(b);
          }else{const st=document.createElement('p');st.textContent=p.status==='applied'?'Выполнено: '+JSON.stringify(p.result):p.status;box.append(st)}
          list.append(box);
        }
      }
      $('#manager-chat').classList.toggle('has-turns',Boolean(s.history?.length));
      notice.textContent=ready?'Не отправляйте ключи API или личные данные.':codes.manager_unavailable;
      adopt.hidden=!s.adoptable;
      controls();
    }
    consent.addEventListener('change',controls);
    adopt.addEventListener('click',async()=>{
      if(!confirm('Привязать гостевой диалог к текущему аккаунту?'))return;
      try{await post('/manager/adopt/',{confirmed:true},form);await refresh()}catch(e){notice.textContent=message(e)}
    });
    form.addEventListener('submit',async e=>{
      e.preventDefault();
      const text=question.value.trim();if(!text||!ready||busy||!consent.checked)return;
      if(!pending||pending.text!==text)pending={requestId:crypto.randomUUID(),text,consent:true};
      busy=true;controls();notice.textContent='Менеджер думает…';
      try{
        const t=await post('/manager/send/',pending,form);
        question.value='';pending=null;await refresh();
        if(t.status!=='completed')notice.textContent=codes[t.error]||'Ответ не подтверждён: '+t.status;
      }catch(e){notice.textContent=message(e)}
      finally{busy=false;controls()}
    });
    refresh().catch(e=>{notice.textContent=message(e);controls()});
  }
  if(support){
    let pending=null;
    support.addEventListener('submit',async e=>{
      e.preventDefault();const out=$('#manager-support-result'),button=$('button[type=submit]',support);
      const text=support.elements.text.value.trim();if(!text||!support.elements.confirmed.checked)return;
      if(!pending||pending.text!==text)pending={requestId:crypto.randomUUID(),text,confirmed:true};
      button.disabled=true;
      try{const t=await post('/manager/support/send/',pending,support);out.textContent='Обращение сохранено в Sellrum: '+t.id+' · '+t.status;pending=null;support.reset()}
      catch(e){out.textContent=message(e)}
      finally{button.disabled=false}
    });
  }
})();
