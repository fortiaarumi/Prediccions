(() => {
  const rail=document.getElementById('side-nav'),toggle=document.getElementById('nav-toggle'),shade=document.getElementById('nav-shade'),mobile=matchMedia('(max-width: 800px)');
  let expanded=localStorage.getItem('nav.expanded')!=='false',open=false;
  function paint(){const visible=mobile.matches?open:expanded;document.body.classList.toggle('rail-open',visible);
    rail.inert=!visible;shade.hidden=!mobile.matches||!open;toggle.setAttribute('aria-expanded',String(visible));
    toggle.setAttribute('aria-label',visible?'Plegar menú':'Obrir menú');}
  function close(focus){open=false;paint();if(focus)toggle.focus();}
  toggle.onclick=()=>{if(mobile.matches)open=!open;else{expanded=!expanded;localStorage.setItem('nav.expanded',String(expanded));}
    paint();if(mobile.matches&&open)rail.querySelector('.active')?.focus();};
  shade.onclick=()=>close(true);
  rail.addEventListener('click',e=>{if(e.target.closest('[data-tab]')&&mobile.matches)close(false);});
  document.addEventListener('keydown',e=>{if(!open||!mobile.matches)return;if(e.key==='Escape'){close(true);return;}
    if(e.key==='Tab'){const buttons=rail.querySelectorAll('button');if(e.shiftKey&&document.activeElement===buttons[0]){e.preventDefault();buttons[buttons.length-1].focus();}
      if(!e.shiftKey&&document.activeElement===buttons[buttons.length-1]){e.preventDefault();buttons[0].focus();}}});
  const updateTitle=()=>document.getElementById('nav-location').textContent=rail.querySelector('.active .tab-label')?.textContent||'';
  new MutationObserver(updateTitle).observe(rail,{subtree:true,attributes:true,attributeFilter:['aria-selected']});
  mobile.addEventListener('change',()=>close(false));paint();updateTitle();
})();
