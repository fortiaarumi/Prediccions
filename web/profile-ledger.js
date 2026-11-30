'use strict';
const ProfileLedger = (() => {
  const kinds = {single:'Apostes individuals',combo:'Combinades',surebet:'Surebets'};
  const states = {pending:'Pendent',won:'Guanyada',lost:'Perduda',void:'Anul·lada',manual:'Liquidació manual (retorn real)'};
  const euro = cents => (cents / 100).toLocaleString('ca-ES',{style:'currency', currency:'EUR'});
  const cents = value => Math.round((Number(value) + Number.EPSILON) * 100);
  const el = id => document.getElementById(id);
  const esc = value => escapeHtml(String(value ?? ''));
  const token = () => window.SUPABASE_CONFIG?.profileJwt;
  let rows = [], draft = null, generation = 0, tab = 'all', afterLogin = null;
  function accounting(ticket) {
    const stake = cents(ticket.stake);
    if (ticket.status === 'pending') return {stake,pending:stake,settled:0,profit:0};
    const returns = {won:cents(ticket.stake * ticket.odd), lost:0, void:stake, manual:cents(ticket.returned || 0)};
    return {stake,pending:0,settled:stake,profit:returns[ticket.status]-stake};
  }
  function profileChanged() {
    generation++;
    rows = [];
    el('profile-email').value = '';
    el('profile-password').value = '';
    if (!token()) window.SUPABASE_CONFIG.profileEmail = null;
    el('profile-link').textContent=window.SUPABASE_CONFIG.profileEmail || 'El meu perfil';
    el('ledger-auth').hidden=Boolean(token());
    el('ledger-logout').hidden=!token();
    if (afterLogin && token()) {const resume=afterLogin;afterLogin=null;queueMicrotask(resume);}
    else if (!token()) afterLogin=null;
    if (el('ledger-body')) render();
    if (document.querySelector('#section-bankroll.active')) refresh();
  }
  async function login(event) {
    event.preventDefault();
    const cfg=window.SUPABASE_CONFIG;
    el('profile-feedback').textContent='';
    const response=await fetch(cfg.url.replace(/\/$/,'')+'/auth/v1/token?grant_type=password',{
      method:'POST',cache:'no-store',headers:{apikey:cfg.publishableKey,'Content-Type':'application/json'},
      body:JSON.stringify({email:el('profile-email').value.trim(),password:el('profile-password').value})
    });
    if(!response.ok)throw Error('Credencial Supabase no vàlida o perfil no disponible.');
    const data=await response.json();
    if(!data.access_token)throw Error('Supabase no ha retornat una sessió autenticada.');
    cfg.profileJwt=data.access_token;cfg.profileEmail=data.user?.email || el('profile-email').value.trim();
    sessionStorage.setItem('profile_bet_session',JSON.stringify({access_token:data.access_token,email:cfg.profileEmail,expires_at:Date.now()+Number(data.expires_in||3600)*1000}));
    profileChanged();
  }
  function logout() {
    const cfg=window.SUPABASE_CONFIG;
    if(cfg?.url && token()) fetch(cfg.url.replace(/\/$/,'')+'/auth/v1/logout',{method:'POST',
      headers:{apikey:cfg.publishableKey,Authorization:'Bearer '+token()}}).catch(()=>{});
    if(cfg){cfg.profileJwt=null;cfg.profileEmail=null;}
    sessionStorage.removeItem('profile_bet_session');
    profileChanged();
  }
  async function api(query, method='GET', data) {
    const cfg = window.SUPABASE_CONFIG;
    if (!token()) throw Error('Inicia sessió amb el teu compte Supabase per accedir al perfil.');
    const response = await fetch(cfg.url.replace(/\/$/,'')+'/rest/v1/profile_bets'+query,{
      method, cache:'no-store',headers:{apikey:cfg.publishableKey,Authorization:'Bearer '+token(),
        'Content-Type':'application/json',Prefer:'return=representation'}, body:data && JSON.stringify(data)
    });
    if (response.status === 409) throw Error('Aquesta aposta ja és al perfil.');
    if (response.status === 401) {logout(); throw Error('La sessió ha caducat. Torna a iniciar-la.');}
    if (!response.ok) throw Error('El registre personal no està disponible ('+response.status+').');
    return response.status===204?[]:response.json();
  }
  async function refresh() {
    const request = ++generation;
    if (!token()) { rows=[]; render(); return; }
    try {
      const next=[];
      for(let offset=0;;offset+=500) {
        const page=await api('?select=*&order=placed_at.desc,id.asc&limit=500&offset='+offset);
        if(request!==generation)return;
        next.push(...page);if(page.length<500)break;
      }
      rows=next;render();
    } catch(e) {if(request===generation){rows=[];render();el('ledger-message').textContent=e.message;}}
  }
  function ticket(book,selection,odd) {return {book,selection,odd,stake:'',status:'pending'};}
  function open(kind,identity,title,source,tickets) {
    if (!token()) {afterLogin=()=>open(kind,identity,title,source,tickets);switchTab('bankroll');return;}
    draft={kind,identity,snapshot:{title,source:structuredClone(source)},tickets};editor();
  }
  function openValue(index) {
    const b=window.valueCards[index],label=describeSelection(b);
    open('single',[b.date,b.matchup,label],b.matchup,b,[ticket('Winamax',label,b._activeOdd)]);
  }
  function openCombo(key) {
    const c=window.combosRegistry[key],selections=c.legs.map(l=>cleanMatchup(l.matchup,l)+' · '+describeSelection(l));
    open('combo',c.id||selections,c.profile,c,[ticket('Winamax',selections.join('\n'),c.boosted_odd||c.combined_odd_winamax)]);
  }
  function openSurebet(key) {
    const a=window.arbitrageRegistry[key];
    if (!a || !isPublishedSurebetCurrent(a, Date.now())) { renderArbitrage(); return; }
    const {amount,mode}=simSettings(a);
    const simulation=simulateStakes(a,amount,mode);
    open('surebet',a.id||[a.date,a.matchup,a.market_name,a.legs.map(l=>[l.bookmaker,l.selection])],a.matchup,a,
      a.legs.map((l,i)=>({...ticket(l.bookmaker,l.selection,l.odd),stake:simulation?.roundStakes[i] ?? ''})));
  }
  function edit(id) {draft=structuredClone(rows.find(r=>r.id===id));editor();}
  function options(map,current) {return Object.entries(map).map(([k,v])=>`<option value="${esc(k)}" ${k===current?'selected':''}>${esc(v)}</option>`).join('');}
  function editor() {
    el('ledger-title').textContent=draft.id?'Editar o liquidar':'Afegir al perfil';
    el('ledger-event').textContent=draft.snapshot.title;el('ledger-feedback').textContent='';
    el('ledger-fields').innerHTML=draft.tickets.map((t,i)=>`<fieldset><legend>${draft.tickets.length>1?'Pota '+(i+1):kinds[draft.kind]}</legend>
      <p class="ticket-selection">${esc(t.selection)}</p>
      <label>Casa<input name="book" required maxlength="100" value="${esc(t.book)}"></label>
      <label>Import real (€)<input name="stake" type="number" required min=".01" step=".01" value="${esc(t.stake)}"></label>
      <label>Quota real<input name="odd" type="number" required min="1.000001" step="any" value="${esc(t.odd)}"></label>
      <label>Estat<select name="status">${options(states,t.status)}</select></label>
      <label ${t.status==='manual'?'':'hidden'}>Retorn abonat, inclòs l'import recuperat (€)<input name="returned" type="number" step=".01" min="0" value="${esc(t.returned)}" ${t.status==='manual'?'required':''}></label>
    </fieldset>`).join('');
    el('ledger-delete').hidden=!draft.id;el('ledger-dialog').showModal();
  }
  async function save(remove=false) {
    const current=draft,form=el('ledger-form');
    if(!current||form.dataset.busy||!remove&&!form.reportValidity())return;
    if(remove&&!confirm('Vols eliminar aquesta aposta del perfil?'))return;
    form.dataset.busy='1';
    try {
      const tickets=[...form.querySelectorAll('fieldset')].map((f,i)=>{
        const v=k=>f.elements.namedItem(k).value,status=v('status');
        return {book:v('book').trim(),stake:Number(v('stake')),odd:Number(v('odd')),status,selection:current.tickets[i].selection,
          returned:status==='manual'?Number(v('returned')):null,settled_at:status==='pending'?null:(current.tickets[i].settled_at||new Date().toISOString())};
      });
      if(current.id){
        const result=await api('?id=eq.'+encodeURIComponent(current.id)+'&revision=eq.'+current.revision,remove?'DELETE':'PATCH',remove?undefined:{tickets});
        if(!result.length)throw Error('El registre ha canviat. Tanca i torna a carregar el recompte.');
      } else {
        const hash=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(JSON.stringify(current.identity)));
        if(draft!==current)return;
        const source_key=Array.from(new Uint8Array(hash),n=>n.toString(16).padStart(2,'0')).join('');
        let theoretical_cents=null;
        if(current.kind==='surebet'){
          const legs=current.snapshot.source.legs,stakes=tickets.map(t=>t.stake);
          theoretical_cents=cents(Math.min(...legs.map((l,i)=>calculateScenarioPnL(legs,stakes,i))));
        }
        await api('','POST',{kind:current.kind,snapshot:{...current.snapshot,theoretical_cents},source_key,tickets});
      }
      if(draft!==current)return;
      el('ledger-dialog').close();showToast(remove?'Aposta eliminada':'Aposta desada');await refresh();
    } catch(e) {if(draft===current)el('ledger-feedback').textContent=e.message;}
    finally {delete form.dataset.busy;}
  }
  function render() {
    const box=el('ledger-body');if(!box)return;
    el('ledger-message').textContent=token()?'':'Inicia sessió amb el teu compte Supabase per consultar les teves apostes.';
    el('ledger-auth').hidden=Boolean(token());el('ledger-logout').hidden=!token();
    const bookSelect=el('ledger-book'),selectedBook=bookSelect.value;
    const books=[...new Set(rows.flatMap(r=>r.tickets.map(t=>t.book)))].sort();
    bookSelect.innerHTML='<option value="">Totes les cases</option>'+options(Object.fromEntries(books.map(b=>[b,b])),selectedBook);
    const from=el('ledger-from').value,to=el('ledger-to').value,type=el('ledger-kind').value;
    const daily={},byBook={},items=[];let staked=0,pending=0,settled=0,profit=0;
    const localDay=s=>new Date(s).toLocaleDateString('sv-SE',{timeZone:'Europe/Madrid'});
    for(const r of rows){
      const date=localDay(r.placed_at);
      if(from&&date<from||to&&date>to||type&&r.kind!==type||tab!=='all'&&r.kind!==tab)continue;
      const relevant=r.tickets.filter(t=>!bookSelect.value||t.book===bookSelect.value);if(!relevant.length)continue;
      for(const t of relevant){
        const a=accounting(t);staked+=a.stake;pending+=a.pending;settled+=a.settled;profit+=a.profit;
        byBook[t.book]=(byBook[t.book]||0)+a.profit;
        if(t.status!=='pending'){const day=localDay(t.settled_at||r.placed_at);daily[day]=(daily[day]||0)+a.profit;}
      }
      const roi=Number(r.snapshot.source?.profit_pct);
      items.push(`<article class="ledger-entry"><h3>${esc(r.snapshot.title)}</h3><small>${date} · ${kinds[r.kind]}</small>
        ${r.kind==='surebet'&&Number.isFinite(roi)?`<p>Benefici teòric inicial · ${euro(r.snapshot.theoretical_cents||0)} · ROI de la captura ${roi.toLocaleString('ca-ES')} %</p>`:''}
        ${r.tickets.map(t=>`<p><strong>${esc(t.book)}</strong> · ${esc(t.selection)}<br>${euro(cents(t.stake))} a ${esc(t.odd)} · ${states[t.status]} · ${t.status==='pending'?'Pendent':euro(accounting(t).profit)}</p>`).join('')}
        <button data-edit="${esc(r.id)}">Editar o liquidar</button></article>`);
    }
    const kpis=[['Benefici net',euro(profit)],['Total apostat',euro(staked)],['Pendent',euro(pending)],['ROI liquidat',settled?(profit/settled*100).toLocaleString('ca-ES',{maximumFractionDigits:2})+' %':'—']];
    let sum=0;box.innerHTML=`<div class="ledger-kpis">${kpis.map(([k,v])=>`<div><small>${k}</small><strong>${v}</strong></div>`).join('')}</div>
      ${Object.keys(byBook).length?`<details><summary>Benefici per casa</summary>${Object.entries(byBook).map(([k,v])=>`<p>${esc(k)} · ${euro(v)}</p>`).join('')}</details>`:''}
      ${Object.keys(daily).length?`<details><summary>Evolució del benefici acumulat</summary>${Object.keys(daily).sort().map(day=>`<p>${day} · ${euro(sum+=daily[day])}</p>`).join('')}</details>`:''}
      ${items.join('')||(token()?'<p>Cap aposta registrada amb aquests filtres.</p>':'')}`;
  }
  document.addEventListener('DOMContentLoaded',()=>{
    el('ledger-auth-form').onsubmit=async e=>{e.preventDefault();el('profile-feedback').textContent='';
      try{await login(e);}catch(err){el('profile-feedback').textContent=err.message;}};
    el('ledger-logout').onclick=logout;
    const saved=sessionStorage.getItem('profile_bet_session');
    if(saved)try{const x=JSON.parse(saved);if(x.expires_at>Date.now()){window.SUPABASE_CONFIG.profileJwt=x.access_token;window.SUPABASE_CONFIG.profileEmail=x.email;}else sessionStorage.removeItem('profile_bet_session');}catch{sessionStorage.removeItem('profile_bet_session');}
    profileChanged();
    el('ledger-form').onsubmit=e=>{e.preventDefault();save();};
    el('ledger-fields').onchange=e=>{if(e.target.name==='status'){const input=e.target.closest('fieldset').elements.returned;input.required=e.target.value==='manual';input.parentElement.hidden=!input.required;}};
    el('ledger-close').onclick=()=>el('ledger-dialog').close();el('ledger-dialog').onclose=()=>{draft=null;};
    el('ledger-delete').onclick=()=>save(true);
    el('ledger-filters').onchange=render;
    el('ledger-tabs').onclick=e=>{if(!e.target.dataset.tabKind)return;tab=e.target.dataset.tabKind;
      for(const b of el('ledger-tabs').children)b.setAttribute('aria-pressed',String(b===e.target));render();};
    el('ledger-body').onclick=e=>{if(e.target.dataset.edit)edit(e.target.dataset.edit);};
    refresh();
  });
  return {openValue,openCombo,openSurebet,refresh,profileChanged,accounting};
})();
window.ProfileLedger=ProfileLedger;
