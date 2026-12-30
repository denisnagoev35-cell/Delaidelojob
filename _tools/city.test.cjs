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
