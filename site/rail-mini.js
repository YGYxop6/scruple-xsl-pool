(() => {
  if (document.querySelector('.rail')) return;
  const p = location.pathname;
  const forced = document.body.dataset.project || '';
  const active = forced || (p.startsWith('/xsl') ? 'xsl' : 'neb');

  const nebIcon =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">' +
    '<path d="M12 2.5l8 4.5v9l-8 4.5-8-4.5v-9z"/><path d="M12 2.5v9l8 4.5M12 11.5l-8 4.5"/></svg>';

  const items = [
    ['neb', 'https://argonpool.com/', 'NEB', nebIcon],
    ['xsl', 'https://argonpool.com/xsl/', 'XSL', '℈']
  ];

  const rail = document.createElement('aside');
  rail.className = 'rail';
  rail.setAttribute('aria-label', '项目');
  rail.innerHTML = items.map(([id, href, name, avatar]) =>
    '<a class="proj' + (active === id ? ' on' : '') + '" href="' + href + '" aria-label="' + name + '" title="' + name + '"' +
    (active === id ? ' aria-current="page"' : '') + '>' +
    '<span class="avatar ' + id + '">' + avatar + '</span>' +
    '<span class="tip">' + name + '</span></a>'
  ).join('');

  document.body.prepend(rail);
})();

(() => {
 if (window.__mobfix2) return 'already';
 window.__mobfix2 = 1;
 const mq = matchMedia('(max-width:760px)');
 const rail = document.querySelector('.rail');
 if (!rail) return 'no rail';

 /* ---------- 项目抽屉（元素常驻，>760px 由 CSS 隐藏） ---------- */
 const h = document.createElement('button');
 h.id='rail-handle'; h.className='rail-handle'; h.setAttribute('aria-label','切换项目');
 h.innerHTML='<span></span><span></span><span></span>';
 const bd = document.createElement('div'); bd.className='rail-backdrop';
 document.body.append(h, bd);

 const closeDrawer=()=>{rail.classList.remove('open');document.body.classList.remove('drawer-open')};
 const openDrawer=()=>{rail.classList.add('open');document.body.classList.add('drawer-open')};
 h.addEventListener('click',()=>rail.classList.contains('open')?closeDrawer():openDrawer());
 bd.addEventListener('click',closeDrawer);
 document.addEventListener('keydown',e=>{if(e.key==='Escape'){closeDrawer();setLangOpen(false)}});

 if (mq.matches && !sessionStorage.getItem('rail-guide-done') && !window.__noGuide) {
   sessionStorage.setItem('rail-guide-done','1');
   setTimeout(()=>{openDrawer(); setTimeout(closeDrawer,1200);}, 900);
 }

 /* ---------- 语言折叠 ---------- */
 const lang = document.querySelector('.top nav .lang') || document.querySelector('.lang');
 const top  = lang ? lang.closest('.top') : null;
 let folded=false, btn=null, menu=null, items=[];
 const setLangOpen=(on)=>{ if(!btn) return; lang.classList.toggle('open',on); menu.classList.toggle('show',on); btn.setAttribute('aria-expanded',on);
                           if(on){ requestAnimationFrame(place); setTimeout(place,60); } };
 const place=()=>{
   if(!btn||!menu) return;
   const r=btn.getBoundingClientRect(), mw=menu.offsetWidth, mh=menu.offsetHeight;
   let x=Math.min(Math.max(8, r.right-mw), innerWidth-8-mw);
   let y=r.bottom+6;
   if(y+mh>innerHeight-8) y=Math.max(8, r.top-mh-6);
   menu.style.left=x+'px'; menu.style.top=y+'px';
 };
 function fold(){
   if(folded||!lang) return;
   folded=true;
   items=[...lang.querySelectorAll('a, button[data-lang]')];
   const curEl=items.find(el=>el.classList.contains('on'))||items[0];
   const cur=curEl?curEl.textContent.trim():'中文';
   btn=document.createElement('span'); btn.className='lang-toggle';
   btn.setAttribute('role','button'); btn.setAttribute('tabindex','0');
   btn.setAttribute('aria-label','切换语言'); btn.setAttribute('aria-expanded','false');
   btn.innerHTML='语言 <svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M2 4l4 4 4-4"/></svg>';
   btn.dataset.cur=cur;
   menu=document.createElement('div'); menu.className='lang-menu';
   items.forEach(el=>menu.appendChild(el));
   lang.appendChild(btn); document.body.appendChild(menu);
   btn.addEventListener('click',e=>{e.stopPropagation(); setLangOpen(!menu.classList.contains('show'))});
   btn.addEventListener('keydown',e=>{ if(e.key==='Enter'||e.key===' '){ e.preventDefault(); setLangOpen(!menu.classList.contains('show')); } });
   document.addEventListener('click',e=>{ if(menu&&!menu.contains(e.target)&&!btn.contains(e.target)) setLangOpen(false) });
   addEventListener('scroll',()=>setLangOpen(false),{passive:true,capture:true});
   addEventListener('resize',()=>{ setLangOpen(false); applyMode(); },{passive:true});
 }
 function unfold(){
   if(!folded||!lang) return;
   setLangOpen(false);
   items.forEach(el=>lang.appendChild(el));
   if(btn) btn.remove();
   if(menu) menu.remove();
   btn=menu=null; items=[]; folded=false;
 }
 const applyMode=()=>{ mq.matches ? fold() : unfold(); };
 applyMode();
 mq.addEventListener('change', applyMode);
 return 'ok';
})()
