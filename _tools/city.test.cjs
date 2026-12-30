const check=require('node:assert/strict');
const test=require('node:test');
const render=require('../city-board.js');
const time=Date.parse('2026-12-30T10:00:00+03:00')/1000;
const cfg={town:'Клин',near:'Высоковск',area:'',source:'site_geo_klin'};
const job={id:22,prof:'cook',cities:['Клин'],date:time-200,pay:'4 000 ₽/смена'};
const page=(jobs,config=cfg,now=time,updated=now)=>render(config,{jobs,updated},now);
test('local first, distinct posts, nearby accurately labelled',()=>{
 const html=page([{...job,cities:['Высоковск'],id:23},job,job]);
 check.ok(html.indexOf('/22')<html.indexOf('/23'));
 check.equal(html.match(/\/22"/g).length,1);
 check.match(html,/В соседних городах и районах.*Высоковск/);
});
test('no local posts, expired data and invalid values leave the call to action',()=>{
 for(const html of [page([]),page([job],cfg,time,time-37*3600),page([{...job,date:time-15*86400}]),page([{...job,cities:['Москва']}]),page([{...job,id:0}])]){
  check.doesNotMatch(html,/joblist|Недостаточно|нет данных/i);
  check.match(html,/site_geo_klin-podbor/);
 }
});
test('districts label broader matches and escape amounts',()=>{
 const html=page([{...job,pay:'500 ₽<img>'}],{...cfg,area:'district'});
 check.match(html,/по всей Москве/);check.doesNotMatch(html,/<img>/);
});
test('one-off shift expires at start in Moscow time',()=>{
 const shift={...job,id:486};
 const start=Date.parse('2026-12-31T11:00:00+03:00')/1000;
 check.match(page([shift],cfg,start-1),/Клинский район · 31 декабря/);
 check.doesNotMatch(page([shift],cfg,start),/\/486/);
});
test('statistics require five distinct publications, cards capped at five',()=>{
 const jobs=Array.from({length:7},(_,i)=>({...job,id:i+1}));
 check.doesNotMatch(page(jobs.slice(0,4)),/city-stats/);
 check.equal(page(jobs).match(/t.me\/delaidelojob\//g).length,5);
 check.match(page(jobs),/7 публикаций/);
});
test('five across groups, expire at exactly two weeks',()=>{
 const near=Array.from({length:6},(_,i)=>({...job,id:i+1,cities:['Высоковск']}));
 const ids=html=>[...html.matchAll(/delaidelojob\/(\d+)/g)].map(m=>Number(m[1]));
 check.deepEqual(ids(page([job,...near])),[22,6,5,4,3]);
 check.deepEqual(ids(page([{...job,date:time-14*86400}])),[]);
 check.deepEqual(ids(page(near,{...cfg,town:'Высоковск',area:'district'})),[6,5,4,3,2]);
});
test('open page refresh replaces oldest card without reload',async()=>{
 const fs=require('node:fs'),vm=require('node:vm');
 const jobs=Array.from({length:5},(_,i)=>({...job,id:i+1,date:time-100+i}));
 const panel={dataset:{...cfg,snapshot:String(time)},addEventListener(){},querySelectorAll(){return []}};
 const timers={},events={};
 const document={querySelector:s=>s==='[data-city-board]'?panel:null,querySelectorAll:()=>[],
   addEventListener:(k,fn)=>events[k]=fn,dispatchEvent:e=>events[e.type](e)};
 let now=time;
 const ctx=vm.createContext({document, Date:class extends Date{static now(){return now*1000}},
   CustomEvent:class{constructor(type,{detail}){Object.assign(this,{type,detail})}},
   setInterval:(fn,n)=>timers[n]=fn,
   fetch:async()=>({ok:true,json:async()=>({updated:now,days:30,profs:{},jobs})})});
 for(const name of ['city-board','salary-data'])vm.runInContext(fs.readFileSync(require.resolve('../'+name+'.js'),'utf8'),ctx);
 await new Promise(setImmediate);
 check.match(panel.innerHTML,/delaidelojob\/1"/);
 now+=60;
 jobs.push({...job,id:6,date:now});
 timers[60000]();
 await new Promise(setImmediate);
 check.doesNotMatch(panel.innerHTML,/delaidelojob\/1"/);
 check.match(panel.innerHTML,/delaidelojob\/6"/);
 check.equal(panel.innerHTML.match(/delaidelojob\//g).length,5);
});

test('titles use only recognized profession codes regardless of post formatting',()=>{
 const roles={cook:'Повар',bar:'Бармен',barista:'Бариста',waiter:'Официант',kalyan:'Кальянный мастер',hostess:'Хостес',staff:'Хозперсонал'};
 for(const [prof,label] of Object.entries(roles)){
   const html=page([{...job,prof,title:'<img>\n#tag',text:'🔥 <b>Акция</b>'}]);
   check.ok(html.includes('<strong>'+label+'</strong>'));
   check.doesNotMatch(html,/<img>|#tag|Акция/);
 }
 for(const prof of [null,'__proto__','cook\n',['bar'],'<img>'])check.doesNotMatch(page([{...job,prof}]),/joblist/);
});

test('two real positions in one post keep their own pay and share one link',()=>{
 const base={...job,prof:'bar',label:'bar_waiter',pay:'3 500 ₽/смена + % и чаевые'};
 const jobs=[base,{...base,prof:'waiter'},{...job,prof:'kalyan',pay:'2 000 ₽/смена + %'}];
 const html=page(jobs);
 check.equal(html.match(/delaidelojob\/22"/g).length,1);
 check.equal(html.match(/Бармен-официант/g).length,1);
 check.match(html,/Бармен-официант<\/strong><b>3 500 ₽/);
 check.match(html,/Кальянный мастер<\/strong><b>2 000 ₽/);
 check.doesNotMatch(html,/Официант<\/strong>/);
 check.doesNotMatch(page([...jobs,{...base,cities:['Высоковск'],pay:'9 999 ₽'}]),/9 999/);
});
test('canonical names override categories without accepting free text',()=>{
 check.match(page([{...job,prof:'hostess',label:'admin_cashier'}]),/Администратор-кассир/);
 check.match(page([{...job,prof:'staff',label:'room_attendant'}]),/Горничная/);
 for(const label of ['__proto__','<img>',null,['admin']]){
  const html=page([{...job,label}]);
  check.match(html,/<strong>Повар<\/strong>/);
  check.doesNotMatch(html,/<img>|Администратор/);
 }
});
test('multi-role publications do not consume multiple places or inflate publication counts',()=>{
 const jobs=Array.from({length:6},(_,i)=>({...job,id:i+1}));
 const html=page([...jobs,{...jobs[5],prof:'bar',pay:'4 800 ₽/смена'}]);
 check.match(html,/6 публикаций/);
 check.equal(html.match(/t.me\/delaidelojob\//g).length,5);
 check.match(html,/4 800 ₽/);
 check.doesNotMatch(html,/delaidelojob\/1"/);
});

test('legacy city feed shows both salaries in one link and filters aliases on role pages',async()=>{
 const fs=require('node:fs'),vm=require('node:vm');
 const js=fs.readFileSync(require.resolve('../salary-data.js'),'utf8');
 const updated=Math.floor(Date.now()/1000);
 const base={...job,date:updated-50,label:'bar_waiter',prof:'bar'};
 const jobs=[base,{...base,prof:'waiter'},{...base,prof:'kalyan',label:undefined,pay:'2 000 ₽/смена'}];
 for(const role of ['', 'waiter']){
  const links=[];
  const panel={dataset:{place:'Клин',role},append(){}};
  const document={querySelector:s=>s==='[data-jobs]'?panel:null,querySelectorAll:()=>[{}],
    createElement(tag){const el={append(){}};if(tag==='a')links.push(el);return el}};
  vm.runInNewContext(js,{document,fetch:async()=>({ok:true,json:async()=>({updated,days:30,profs:{},jobs})})});
  await new Promise(setImmediate);
  check.equal(links.length,1);
  check.equal(links[0].textContent.match(/Бармен-официант/g).length,1);
  check.equal(links[0].textContent.includes('2 000 ₽'),!role);
 }
});
