(() => {
  const body=document.body, q=s=>document.querySelector(s);
  const compact=matchMedia('(max-width:960px)');
  const menu=q('#public-menu-toggle'), chat=q('#public-chat-toggle'), info=q('#public-info-toggle');
  const content=q('#public-info-content'), title=q('#public-panel-title');
  let desktopSurface='split', desktopMenu='open', mobileSurface=new URL(location.href).searchParams.get('panel')==='chat'?'chat':'info', mobileMenu='closed';
  let navigation=0;
  function render(){
    body.dataset.layoutReady='true';
    const surface=compact.matches?mobileSurface:desktopSurface;
    const nav=compact.matches?mobileMenu:desktopMenu;
    body.dataset.publicSurface=surface;body.dataset.publicNav=nav;
    const expanded=nav==='open';
    const host=q(expanded?'#public-menu-heading':surface==='info'?'#public-info-heading':'#public-chat-heading');
    const focused=document.activeElement===menu;
    if(menu.parentElement!==host){if(expanded)host.append(menu);else host.prepend(menu);}
    menu.textContent=document.documentElement.lang==='kk'?(expanded?'Жию':'Мәзір'):(expanded?'Свернуть':'Меню');
    menu.setAttribute('aria-expanded',String(expanded));
    if(focused&&document.activeElement!==menu)menu.focus({preventScroll:true});
    chat.setAttribute('aria-pressed',String(surface!=='info'));info.setAttribute('aria-pressed',String(surface!=='chat'));
  }
  function show(which,toggle=false){
    if(compact.matches)mobileSurface=which;
    else{const other=which==='chat'?'info':'chat';if(desktopSurface===other)desktopSurface='split';else if(desktopSurface==='split'&&toggle)desktopSurface=other;}
    render();
  }
  menu.addEventListener('click',()=>{if(compact.matches)mobileMenu=mobileMenu==='open'?'closed':'open';else desktopMenu=desktopMenu==='open'?'closed':'open';render();});
  chat.addEventListener('click',()=>show('chat',true));info.addEventListener('click',()=>show('info',true));
  q('#public-open-chat').addEventListener('click',()=>show('chat'));q('#public-open-info').addEventListener('click',()=>show('info'));
  q('#guest-theme').addEventListener('click',()=>{const root=document.documentElement;root.dataset.appearance=root.dataset.appearance==='dark'?'light':'dark';});
  const member=body.dataset.managerMode==='member';
  const paths=new Set(Array.from(document.querySelectorAll('#public-menu [data-public-panel]'),a=>new URL(a.href).pathname));paths.add('/');
  async function select(url,push=true){
    const id=++navigation;
    try{
      const response=await fetch(url.pathname+url.search,{credentials:'same-origin',headers:{Accept:'text/html'}});
      if(!response.ok)throw Error('navigation');
      const parsed=new DOMParser().parseFromString(await response.text(),'text/html');
      const node=parsed.querySelector('#public-info-content'), heading=parsed.querySelector('#public-panel-title');
      if(!node||!heading||parsed.documentElement.lang!==document.documentElement.lang)throw Error('not a matching public page');
      if(id!==navigation)return;
      content.replaceChildren(...Array.from(node.childNodes));title.textContent=heading.textContent;
      document.title=parsed.title;body.dataset.publicKey=parsed.body.dataset.publicKey;
      for(const selector of ['meta[name=description]','link[rel=canonical]','meta[property="og:title"]','meta[property="og:description"]','meta[property="og:url"]','meta[name=robots]']){
        const source=parsed.querySelector(selector),target=q(selector);
        if(source&&target)target.replaceWith(source.cloneNode(true));else if(source)document.head.append(source.cloneNode(true));else if(target)target.remove();
      }
      document.head.querySelectorAll('link[rel="alternate"][hreflang]').forEach(link=>link.remove());
      for(const link of parsed.head.querySelectorAll('link[rel="alternate"][hreflang]'))document.head.append(link.cloneNode(true));
      const languages=parsed.querySelector('#public-language-links'),targetLanguages=q('#public-language-links');
      if(languages&&targetLanguages)targetLanguages.replaceChildren(...languages.children);
      const registration=parsed.querySelector('#public-menu [data-public-registration]'),menuRegistration=q('#public-menu [data-public-registration]');
      if(registration&&menuRegistration)menuRegistration.setAttribute('href',registration.getAttribute('href'));
      for(const a of document.querySelectorAll('#public-menu [data-public-panel]')){
        if(a.dataset.publicPanel===body.dataset.publicKey)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current');
      }
      if(push)history.pushState({},'',url.pathname+url.search+url.hash);
      show('info');content.scrollTop=0;
    }catch{if(id===navigation)location.assign(url.href);}
  }
  document.addEventListener('click',e=>{
    if(e.defaultPrevented||e.button!==0||e.ctrlKey||e.metaKey||e.shiftKey||e.altKey)return;
    const a=e.target.closest('a');if(!a||a.target||a.hasAttribute('download'))return;
    const url=new URL(a.href,location.href);if(url.origin!==location.origin)return;
    if(a.hasAttribute('data-public-chat')){e.preventDefault();show('chat');return;}
    if(!member&&a.hasAttribute('data-public-panel')&&paths.has(url.pathname)){e.preventDefault();select(url);}
  });
  addEventListener('popstate',()=>{if(member)return;const url=new URL(location.href);if(paths.has(url.pathname))select(url,false);else location.reload();});
  compact.addEventListener('change',()=>{if(compact.matches)mobileSurface=desktopSurface==='split'?'info':desktopSurface;render();});
  render();
})();
