/* Shared by the HTML build and the browser. Only public, dated posts. */
(function(){
  // Verified against the published post. The salary feed only carries the publication date.
  const shifts={486:{place:'Клинский район',when:'31 декабря, <time style="white-space:nowrap">11:00–02:00</time>',start:Date.parse('2026-12-31T11:00:00+03:00')/1000}};
  const limit=5, lifetime=14*86400;
  const names={cook:"Повар",bar:"Бармен",barista:"Бариста",waiter:"Официант",kalyan:"Кальянный мастер",staff:"Хозперсонал",hostess:"Хостес"};
  const labels = {admin_cashier:"Администратор-кассир",admin:"Администратор",bar_waiter:"Бармен-официант",
                  room_attendant:"Горничная",hot_cook:"Повар горячего цеха",runner:"Раннер",senior_barista:"Старший бариста"};
  const labelFor = job => typeof job.label==="string" && Object.hasOwn(labels,job.label) ? labels[job.label] : names[job.prof];
  const date=t=>new Date(t*1000).toLocaleDateString("ru-RU",{timeZone:"Europe/Moscow",day:"numeric",month:"long"});
  const esc=s=>s.replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;");
  function render(config,data,now){
    const {town,near,area,source}=config;
    const url="https://t.me/delaidelo24bot?start="+source+"-podbor";
    const valid=Number.isInteger(data?.updated)&&data.updated<=now+3600&&now-data.updated<=36*3600&&Array.isArray(data.jobs);
    const seen=new Set();
    function select(places){
      const posts=new Map();
      if(valid) for(const j of data.jobs){
        if(!Number.isSafeInteger(j?.id)||j.id<=0||seen.has(j.id)||typeof j.prof!=="string"||!Object.hasOwn(names,j.prof)||
           !Number.isInteger(j.date)||j.date>data.updated||now-j.date>=lifetime||
           !Array.isArray(j.cities)||typeof j.pay!=="string"||!j.pay.includes("₽"))continue;
        const city=places.find(p=>j.cities.includes(p));
        const shift=shifts[j.id];
        if(shift && now>=shift.start)continue;
        if(!city)continue;
        if(!posts.has(j.id))posts.set(j.id,{...j,city:shift?.place||city,when:shift?.when,offers:[]});
        const post=posts.get(j.id);
        if(post.city!==(shift?.place||city)||post.date!==j.date)continue;
        const name=labelFor(j);
        if(!post.offers.some(o=>o.name===name&&o.pay===j.pay))post.offers.push({name,pay:j.pay});
      }
      for(const id of posts.keys())seen.add(id);
      return [...posts.values()].sort((a,b)=>b.date-a.date||b.id-a.id);
    }
    const local=select([town]), other=select(near.split("|").filter(Boolean));
    function card(j){
      const expires=Math.min(j.date+lifetime,shifts[j.id]?.start??Infinity);
      const place=esc(j.city)+' · '+(j.when||('опубликовано '+date(j.date)));
      const rows=j.offers.map(o=>'<span class="offer-row"><strong>'+o.name+'</strong><b>'+esc(o.pay)+'</b></span>').join("");
      return '<a data-expires="'+expires+'" href="https://t.me/delaidelojob/'+j.id+'"><span>'+rows+
        '<small>'+place+'</small></span><i aria-hidden="true">↗</i></a>';
    }
    const group=(title,items,max)=>!items.length?"":'<h2>'+title+'</h2><div class="joblist">'+items.slice(0,max).map(card).join("")+'</div>';
    let html="";
    if(local.length>=5&&!area){
      const counts={};
      for(const j of local){
        for(const name of new Set(j.offers.map(o=>o.name)))counts[name]=(counts[name]||0)+1;
      }
      const top=Object.keys(counts).sort((a,b)=>counts[b]-counts[a]).slice(0,3);
      const plural=new Intl.PluralRules("ru").select(local.length);
      const noun={one:"публикация",few:"публикации",many:"публикаций"}[plural];
      html+='<p class="city-stats">'+esc(town)+' · на '+date(data.updated)+' в подборке <b>'+local.length+' '+noun+'</b> за последние 14 дней.</p>'+
        '<ul class="roles-count" aria-label="Частые профессии">'+top.map(k=>'<li>'+k+' <b>'+counts[k]+'</b></li>').join("")+'</ul>';
    }
    const shiftOnly=local.length && local.every(j=>j.when);
    html+=group(shiftOnly?"Разовая смена":area?"Вакансии по всей Москве":"Вакансии · <em>"+esc(town)+"</em>",local,limit);
    if(local.length<limit)html+=group("В соседних городах и районах",other,limit-local.length);
    if(html)html+='<p class="job-note">Нажми на вакансию, чтобы открыть условия и контакты заведения в Telegram.</p>';
    return html+'<div class="city-alert"><div><strong>Получай вакансии по своим условиям</strong><p>Выбери профессию, график и минимальную ставку. После подбора включи уведомления — бот пришлёт подходящие вакансии в Telegram.</p></div><a class="btn btn-main" data-pick href="'+url+'">Настроить подбор</a></div>';
  }
  if(typeof module!=="undefined"){module.exports=render;return}
  const panel=document.querySelector("[data-city-board]");
  const update=data=>{
    panel.innerHTML=render(panel.dataset,data,Date.now()/1000);
    const jump=document.querySelector('a[href="#offers"]');
    if(jump)jump.textContent=panel.querySelector(".joblist")?"Посмотреть предложения ↓":"Как получать вакансии ↓";
  };
  panel.addEventListener("click",e=>{const a=e.target.closest("[data-pick]");if(a&&typeof ddGo==="function"&&ddGo(e,a,"bot_click")===false)e.preventDefault()});
  let stamp=Number(panel.dataset.snapshot), latest=null;
  function expire(){
    const now=Date.now()/1000;
    if(now-stamp>36*3600){
      if(panel.querySelector(".joblist"))update(null);
      return;
    }
    for(const card of panel.querySelectorAll("[data-expires]")){
      if(now>=Number(card.dataset.expires)){
        if(latest){update(latest);return}
        const list=card.parentElement;
        card.remove();
        if(!list.children.length){list.previousElementSibling.remove();list.remove()}
        if(!panel.querySelector(".joblist"))update(null);
      }
    }
  }
  expire();
  setInterval(expire, 15000);
  document.addEventListener("visibilitychange",expire);
  document.addEventListener("job:feed",e=>{
    const data=e.detail;
    if(!Array.isArray(data.jobs)||data.updated<stamp||(latest&&data.updated===stamp))return;
    stamp=data.updated;
    latest=data;
    update(data);
  });
})();
